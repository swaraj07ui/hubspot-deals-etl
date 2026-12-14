"""Edge case tests covering all scenarios from TEST-GUIDELINES-V1.md Section 7."""

import time
from unittest.mock import MagicMock
import pytest
import requests

from models.models import JobStatus
from services.hubspot_api_service import HubSpotServerError
from tests.conftest import SAMPLE_5_DEALS, SAMPLE_DEAL_PROPERTIES


class TestEdgeCases:
    def test_missing_empty_and_malformed_api_token(self, client):
        # Missing auth
        res1 = client.post(
            "/api/v1/scan/start",
            json={"config": {"scanId": "bad-tok-1", "organizationId": "org-1", "type": ["deal"]}},
        )
        assert res1.status_code == 400

        # Empty / short token
        res2 = client.post(
            "/api/v1/scan/start",
            json={
                "config": {
                    "scanId": "bad-tok-2",
                    "organizationId": "org-1",
                    "type": ["deal"],
                    "auth": {"accessToken": ""},
                }
            },
        )
        assert res2.status_code == 400

        # Whitespace-containing token
        res3 = client.post(
            "/api/v1/scan/start",
            json={
                "config": {
                    "scanId": "bad-tok-3",
                    "organizationId": "org-1",
                    "type": ["deal"],
                    "auth": {"accessToken": "bad token with spaces"},
                }
            },
        )
        assert res3.status_code == 400

    def test_unauthorized_api_token_returns_401(self, client, extraction_service):
        extraction_service.api_service.check_token_status = MagicMock(
            return_value=(False, 401, "Invalid or expired HubSpot Private App token")
        )
        resp = client.post(
            "/api/v1/scan/start",
            json={
                "config": {
                    "scanId": "unauth-scan-001",
                    "organizationId": "org-1",
                    "type": ["deal"],
                    "auth": {"accessToken": "pat-na1-unauthorized-token"},
                }
            },
        )
        assert resp.status_code == 401
        assert "unauthorized" in resp.get_json()["message"].lower() or "invalid" in resp.get_json()["message"].lower()

    def test_non_existent_job_id_returns_404_everywhere(self, client):
        missing_id = "does-not-exist-999"
        assert client.get(f"/api/v1/scan/status/{missing_id}").status_code == 404
        assert client.get(f"/api/v1/scan/result/{missing_id}").status_code == 404
        assert client.get(f"/api/results/{missing_id}/tables").status_code == 404
        assert client.post(f"/api/v1/scan/cancel/{missing_id}").status_code == 404
        assert client.post(f"/api/scan/{missing_id}/pause").status_code == 404
        assert client.post(f"/api/scan/{missing_id}/resume").status_code == 404
        assert client.delete(f"/api/v1/scan/remove/{missing_id}").status_code == 404

    def test_accessing_results_for_incomplete_job_returns_409(self, client, seed_job):
        seed_job("incomplete-pending", status=JobStatus.PENDING)
        seed_job("incomplete-running", status=JobStatus.RUNNING)

        res1 = client.get("/api/v1/scan/result/incomplete-pending")
        assert res1.status_code == 409
        assert "not completed" in res1.get_json()["message"].lower()

        res2 = client.get("/api/results/incomplete-running/tables")
        assert res2.status_code == 409

    def test_cancelling_completed_or_failed_job_returns_409(self, client, seed_job):
        seed_job("done-job", status=JobStatus.COMPLETED)
        seed_job("failed-job", status=JobStatus.FAILED)

        assert client.post("/api/v1/scan/cancel/done-job").status_code == 409
        assert client.post("/api/v1/scan/cancel/failed-job").status_code == 409

    def test_duplicate_concurrent_scan_start_returns_409(self, client, extraction_service):
        extraction_service.api_service.check_token_status = MagicMock(return_value=(True, 200, None))
        extraction_service.api_service.get_deal_properties = MagicMock(return_value={"results": SAMPLE_DEAL_PROPERTIES})
        extraction_service.api_service.get_deals = MagicMock(return_value={"results": [], "paging": {}})

        payload = {
            "config": {
                "scanId": "dup-scan-001",
                "organizationId": "org-dup",
                "type": ["deal"],
                "auth": {"accessToken": "pat-na1-valid-token-123"},
            }
        }
        first = client.post("/api/v1/scan/start", json=payload)
        assert first.status_code == 202

        second = client.post("/api/v1/scan/start", json=payload)
        assert second.status_code == 409
        assert "already exists" in second.get_json()["message"].lower()

    def test_large_data_volume_pagination_stress(self, client, seed_job, seed_deals_table):
        large_dataset = [
            {
                "id": f"bulk-deal-{i:04d}",
                "dealname": f"Bulk Deal #{i}",
                "amount": float(1000 + i),
                "dealstage": "qualifiedtobuy",
            }
            for i in range(250)
        ]
        seed_deals_table("stress-scan-250", "org-stress", large_dataset)
        seed_job("stress-scan-250", organization_id="org-stress", status=JobStatus.COMPLETED, records_extracted=250)

        collected_ids = []
        offset = 0
        limit = 50
        while True:
            resp = client.get(f"/api/v1/scan/result/stress-scan-250?tableName=deals&limit={limit}&offset={offset}")
            assert resp.status_code == 200
            data = resp.get_json()["data"]
            collected_ids.extend(r["id"] for r in data["records"])
            if not data["pagination"]["hasMore"]:
                break
            offset += limit

        assert len(collected_ids) == 250
        assert len(set(collected_ids)) == 250

    def test_external_api_downtime_marks_job_failed_with_error_details(self, client, extraction_service):
        mock_api = extraction_service.api_service
        mock_api.check_token_status = MagicMock(return_value=(True, 503, "Upstream unavailable"))
        mock_api.get_deal_properties = MagicMock(side_effect=HubSpotServerError("HubSpot 503 Service Unavailable", status_code=503))

        start_resp = client.post(
            "/api/v1/scan/start",
            json={
                "config": {
                    "scanId": "downtime-scan-001",
                    "organizationId": "org-down",
                    "type": ["deal"],
                    "auth": {"accessToken": "pat-na1-valid-token-123"},
                }
            },
        )
        assert start_resp.status_code == 202

        deadline = time.monotonic() + 5.0
        status_data = None
        while time.monotonic() < deadline:
            s = client.get("/api/v1/scan/status/downtime-scan-001").get_json()["data"]
            if s["status"] == "failed":
                status_data = s
                break
            time.sleep(0.05)

        assert status_data is not None
        assert status_data["status"] == "failed"
        assert "503" in status_data["errorMessage"]

    def test_malformed_request_body_and_invalid_type(self, client):
        # Invalid JSON syntax
        bad_json = client.post("/api/v1/scan/start", data="{not-valid-json", content_type="application/json")
        assert bad_json.status_code == 400

        # Missing mandatory fields and wrong scan type
        invalid_type = client.post(
            "/api/v1/scan/start",
            json={
                "config": {
                    "scanId": "bad-type-001",
                    "organizationId": "org-1",
                    "type": ["unsupported_type"],
                    "auth": {"accessToken": "pat-na1-valid-token-123"},
                }
            },
        )
        assert invalid_type.status_code == 400

    def test_id_injection_and_sql_injection_attempts_rejected(self, client):
        for malicious_id in (
            "abc'; DROP TABLE jobs;--",
            "id with spaces",
            "x" * 300,
        ):
            assert client.get(f"/api/v1/scan/status/{malicious_id}").status_code == 400
            assert client.get(f"/api/v1/scan/result/{malicious_id}").status_code == 400

        # Invalid tableName injection attempt on valid completed scan
        resp = client.get("/api/v1/scan/result/nonexistent-ok-id?tableName=deals;DROP TABLE jobs")
        assert resp.status_code in (400, 404)

    def test_rate_limit_429_during_extraction_recovers_and_completes(self, client, extraction_service):
        mock_session = MagicMock(spec=requests.Session)
        mock_session.headers = {}

        ok_props = MagicMock(spec=requests.Response, status_code=200, headers={}, text="{}")
        ok_props.json.return_value = {"results": SAMPLE_DEAL_PROPERTIES}

        rate_limited = MagicMock(
            spec=requests.Response,
            status_code=429,
            headers={"Retry-After": "0.02"},
            text='{"message":"Rate limit"}',
        )
        rate_limited.json.return_value = {"message": "Rate limit"}

        ok_deals = MagicMock(spec=requests.Response, status_code=200, headers={}, text="{}")
        ok_deals.json.return_value = {"results": SAMPLE_5_DEALS, "paging": {}}

        mock_session.request.side_effect = [
            ok_deals,      # validate_scan_credentials
            ok_props,      # get_deal_properties
            rate_limited,  # get_deals attempt 1 -> 429
            ok_deals,      # get_deals attempt 2 -> 200
        ]
        extraction_service.api_service.session = mock_session
        extraction_service.api_service.retry_delay = 0.01

        start_resp = client.post(
            "/api/v1/scan/start",
            json={
                "config": {
                    "scanId": "ratelimit-recover-001",
                    "organizationId": "org-rl",
                    "type": ["deal"],
                    "auth": {"accessToken": "pat-na1-valid-token-123"},
                }
            },
        )
        assert start_resp.status_code == 202

        deadline = time.monotonic() + 5.0
        final = None
        while time.monotonic() < deadline:
            s = client.get("/api/v1/scan/status/ratelimit-recover-001").get_json()["data"]
            if s["status"] in ("completed", "failed"):
                final = s
                break
            time.sleep(0.05)

        assert final is not None
        assert final["status"] == "completed"
        assert final["recordsExtracted"] == 5
