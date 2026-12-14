"""Unit tests for HubSpotAPIService (auth, pagination, rate limiting, retries, errors)."""

from unittest.mock import MagicMock, patch
import pytest
import requests

from services.hubspot_api_service import (
    HubSpotAPIError,
    HubSpotAPIService,
    HubSpotAuthenticationError,
    HubSpotNotFoundError,
    HubSpotRateLimitError,
    HubSpotServerError,
    SlidingWindowRateLimiter,
)


def _mock_response(status_code: int, json_body=None, headers=None, text: str = ""):
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.headers = headers or {}
    resp.text = text or ("" if json_body is None else str(json_body))
    if json_body is not None:
        resp.json.return_value = json_body
    else:
        resp.json.side_effect = ValueError("No JSON")
    return resp


class TestHubSpotAPIService:
    def test_authenticate_rejects_empty_token(self):
        service = HubSpotAPIService()
        with pytest.raises(HubSpotAuthenticationError):
            service.authenticate("")
        with pytest.raises(HubSpotAuthenticationError):
            service.authenticate("   ")

    def test_get_deals_passes_expected_params_and_headers(self):
        mock_session = MagicMock(spec=requests.Session)
        mock_session.headers = {}
        mock_session.request.return_value = _mock_response(
            200,
            {"results": [{"id": "1", "properties": {"dealname": "D1"}}], "paging": {"next": {"after": "cur-2"}}},
        )
        service = HubSpotAPIService(session=mock_session, retry_delay=0.01)

        res = service.get_deals(
            access_token="pat-na1-valid-token-123",
            limit=50,
            after="cur-1",
            properties=["dealname", "amount"],
            archived=True,
        )

        assert len(res["results"]) == 1
        assert res["paging"]["next"]["after"] == "cur-2"
        call_kwargs = mock_session.request.call_args.kwargs
        assert call_kwargs["method"] == "GET"
        assert call_kwargs["url"] == "https://api.hubapi.com/crm/v3/objects/deals"
        assert call_kwargs["params"] == {
            "limit": 50,
            "properties": "dealname,amount",
            "archived": "true",
            "after": "cur-1",
        }
        assert call_kwargs["headers"]["Authorization"] == "Bearer pat-na1-valid-token-123"

    def test_get_deal_properties_and_single_deal_lookup(self):
        mock_session = MagicMock(spec=requests.Session)
        mock_session.headers = {}
        mock_session.request.side_effect = [
            _mock_response(200, {"results": [{"name": "dealname", "type": "string"}]}),
            _mock_response(404, {"message": "Deal not found"}),
        ]
        service = HubSpotAPIService(session=mock_session, retry_delay=0.01)

        props = service.get_deal_properties("pat-na1-valid-token-123")
        assert props["results"][0]["name"] == "dealname"
        assert service.get_deal_by_id("pat-na1-valid-token-123", "missing-id") is None

    def test_search_deals_builds_date_filters(self):
        mock_session = MagicMock(spec=requests.Session)
        mock_session.headers = {}
        mock_session.request.return_value = _mock_response(200, {"results": [], "total": 0})
        service = HubSpotAPIService(session=mock_session, retry_delay=0.01)

        service.search_deals(
            access_token="pat-na1-valid-token-123",
            start_date="2026-01-01",
            end_date="2026-06-30",
            limit=25,
        )

        call_kwargs = mock_session.request.call_args.kwargs
        assert call_kwargs["method"] == "POST"
        assert call_kwargs["url"].endswith("/crm/v3/objects/deals/search")
        filters = call_kwargs["json"]["filterGroups"][0]["filters"]
        assert filters[0]["operator"] == "GTE"
        assert filters[1]["operator"] == "LTE"

    def test_401_and_403_raise_auth_error_without_retry(self):
        mock_session = MagicMock(spec=requests.Session)
        mock_session.headers = {}
        mock_session.request.return_value = _mock_response(401, {"message": "Invalid OAuth token"})
        service = HubSpotAPIService(session=mock_session, retry_attempts=3, retry_delay=0.01)

        with pytest.raises(HubSpotAuthenticationError) as exc_info:
            service.get_deals("pat-na1-bad-token-123")

        assert exc_info.value.status_code == 401
        assert mock_session.request.call_count == 1
        assert service.validate_credentials("pat-na1-bad-token-123") is False

    def test_429_rate_limit_retries_and_succeeds(self):
        mock_session = MagicMock(spec=requests.Session)
        mock_session.headers = {}
        mock_session.request.side_effect = [
            _mock_response(429, {"message": "Rate limit"}, headers={"Retry-After": "0.05"}),
            _mock_response(200, {"results": [{"id": "100001", "properties": {}}]}),
        ]
        service = HubSpotAPIService(session=mock_session, retry_attempts=3, retry_delay=0.01)

        res = service.get_deals("pat-na1-valid-token-123")
        assert len(res["results"]) == 1
        assert mock_session.request.call_count == 2

    def test_429_exhausted_raises_rate_limit_error(self):
        mock_session = MagicMock(spec=requests.Session)
        mock_session.headers = {}
        mock_session.request.return_value = _mock_response(
            429, {"message": "Too many requests"}, headers={"X-HubSpot-RateLimit-Interval-Milliseconds": "50"}
        )
        service = HubSpotAPIService(session=mock_session, retry_attempts=2, retry_delay=0.01)

        with pytest.raises(HubSpotRateLimitError):
            service.get_deals("pat-na1-valid-token-123")
        assert mock_session.request.call_count == 2

    def test_5xx_retries_with_backoff_then_raises_server_error(self):
        mock_session = MagicMock(spec=requests.Session)
        mock_session.headers = {}
        mock_session.request.return_value = _mock_response(503, {"message": "Service unavailable"})
        service = HubSpotAPIService(session=mock_session, retry_attempts=3, retry_delay=0.01)

        with pytest.raises(HubSpotServerError):
            service.get_deals("pat-na1-valid-token-123")
        assert mock_session.request.call_count == 3

    def test_network_timeout_retries_then_raises_server_error(self):
        mock_session = MagicMock(spec=requests.Session)
        mock_session.headers = {}
        mock_session.request.side_effect = requests.exceptions.Timeout("timed out")
        service = HubSpotAPIService(session=mock_session, retry_attempts=2, retry_delay=0.01)

        with pytest.raises(HubSpotServerError):
            service.get_deals("pat-na1-valid-token-123")
        assert mock_session.request.call_count == 2

    def test_sliding_window_rate_limiter_throttles_burst(self):
        limiter = SlidingWindowRateLimiter(max_requests=2, window_seconds=0.15)
        assert limiter.acquire() == 0.0
        assert limiter.acquire() == 0.0
        slept = limiter.acquire()
        assert slept > 0.0

    def test_api_usage_and_connection_diagnostics(self):
        mock_session = MagicMock(spec=requests.Session)
        mock_session.headers = {}
        headers = {
            "X-HubSpot-RateLimit-Max": "150",
            "X-HubSpot-RateLimit-Remaining": "149",
            "X-HubSpot-RateLimit-Interval-Milliseconds": "10000",
            "X-HubSpot-RateLimit-Daily": "500000",
            "X-HubSpot-RateLimit-Daily-Remaining": "499999",
        }
        mock_session.request.side_effect = [
            _mock_response(200, {"results": []}),
            _mock_response(200, {"portalId": 99999}),
        ]
        mock_session.get.return_value = _mock_response(200, {"results": []}, headers=headers)
        service = HubSpotAPIService(session=mock_session, retry_delay=0.01)

        diag = service.test_connection("pat-na1-valid-token-123")
        assert diag["token_valid"] is True
        assert diag["data_accessible"] is True
        assert diag["account_info"]["portalId"] == 99999
        assert diag["usage_info"]["interval_limit"] == "150"
