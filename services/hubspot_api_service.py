"""HubSpot CRM API v3 client service for deals extraction."""

from collections import deque
from datetime import datetime, timezone
import threading
import time
from typing import Any, Deque, Dict, List, Optional, Tuple
import requests

from loki_logger import get_logger, log_api_call


class HubSpotAPIError(Exception):
    """Base exception for HubSpot API errors."""

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        response_body: Optional[str] = None,
    ):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.response_body = response_body


class HubSpotAuthenticationError(HubSpotAPIError):
    """Raised when authentication fails (401) or scopes are insufficient (403)."""


class HubSpotRateLimitError(HubSpotAPIError):
    """Raised when HubSpot rate limit (429) retries are exhausted."""


class HubSpotNotFoundError(HubSpotAPIError):
    """Raised when a requested HubSpot resource does not exist (404)."""


class HubSpotServerError(HubSpotAPIError):
    """Raised when HubSpot returns 5xx errors or network communication fails."""


class SlidingWindowRateLimiter:
    """Thread-safe sliding window rate limiter (default: 150 requests / 10 seconds)."""

    def __init__(self, max_requests: int = 150, window_seconds: float = 10.0):
        self.max_requests = max(1, int(max_requests))
        self.window_seconds = max(0.1, float(window_seconds))
        self._timestamps: Deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> float:
        """Acquire permission to send a request, sleeping if window limit is reached."""
        slept = 0.0
        while True:
            wait_time = 0.0
            with self._lock:
                now = time.monotonic()
                cutoff = now - self.window_seconds
                while self._timestamps and self._timestamps[0] <= cutoff:
                    self._timestamps.popleft()

                if len(self._timestamps) < self.max_requests:
                    self._timestamps.append(now)
                    return slept

                oldest = self._timestamps[0]
                wait_time = max(0.01, (oldest + self.window_seconds) - now)

            time.sleep(wait_time)
            slept += wait_time


class HubSpotAPIService:
    """Client service for interacting with HubSpot CRM API v3 Deals endpoints."""

    DEFAULT_DEAL_PROPERTIES: Tuple[str, ...] = (
        'hs_object_id',
        'dealname',
        'amount',
        'deal_currency_code',
        'dealstage',
        'pipeline',
        'dealtype',
        'description',
        'hs_priority',
        'hs_next_step',
        'createdate',
        'closedate',
        'hs_lastmodifieddate',
        'days_to_close',
        'hs_deal_stage_probability',
        'hs_forecast_amount',
        'hs_forecast_probability',
        'hs_projected_amount',
        'hs_closed_amount',
        'hs_is_closed',
        'hs_is_closed_won',
        'hs_is_closed_lost',
        'closed_won_reason',
        'closed_lost_reason',
        'hubspot_owner_id',
        'hubspot_team_id',
        'hs_created_by_user_id',
        'hs_updated_by_user_id',
        'num_associated_contacts',
        'num_contacted_notes',
        'num_notes',
        'notes_last_updated',
        'notes_last_contacted',
        'hs_analytics_source',
    )

    def __init__(
        self,
        base_url: str = "https://api.hubapi.com",
        timeout: int = 30,
        rate_limit: int = 150,
        rate_limit_window: float = 10.0,
        retry_attempts: int = 3,
        retry_delay: float = 1.0,
        test_delay_seconds: float = 0.0,
        session: Optional[requests.Session] = None,
    ):
        self.base_url = base_url.rstrip('/')
        self.timeout = max(1, int(timeout))
        self.retry_attempts = max(1, int(retry_attempts))
        self.retry_delay = max(0.0, float(retry_delay))
        self.test_delay_seconds = max(0.0, float(test_delay_seconds))
        self.logger = get_logger(__name__)
        self.session = session or requests.Session()
        self.rate_limiter = SlidingWindowRateLimiter(
            max_requests=rate_limit,
            window_seconds=rate_limit_window,
        )

        self.session.headers.update({
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            'User-Agent': 'HubSpot-Deals-DLT-Service/1.0',
        })

        self.logger.debug(
            "HubSpotAPIService initialized",
            extra={
                'operation': 'hubspot_api_init',
                'base_url': self.base_url,
                'timeout': self.timeout,
                'rate_limit': rate_limit,
                'rate_limit_window': rate_limit_window,
            },
        )

    def authenticate(self, access_token: str) -> Dict[str, str]:
        """Validate token presence and return Bearer authentication headers."""
        if not access_token or not isinstance(access_token, str) or not access_token.strip():
            raise HubSpotAuthenticationError("HubSpot access token is required", status_code=401)
        clean_token = access_token.strip()
        return {
            'Authorization': f'Bearer {clean_token}',
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }

    def set_access_token(self, token: str) -> None:
        """Set default Authorization header on the underlying HTTP session."""
        headers = self.authenticate(token)
        self.session.headers.update(headers)
        self.logger.debug("HubSpot session access token updated", extra={'operation': 'token_set'})

    @staticmethod
    def _extract_error_message(response: requests.Response) -> str:
        """Extract clean error detail from HubSpot JSON error response."""
        try:
            payload = response.json()
            if isinstance(payload, dict):
                return payload.get('message') or payload.get('category') or response.text
        except ValueError:
            pass
        return response.text or f"HTTP {response.status_code}"

    @staticmethod
    def _calculate_rate_limit_wait(response: requests.Response, attempt: int, base_delay: float) -> float:
        """Compute wait time from HubSpot rate-limit headers with exponential fallback."""
        retry_after = response.headers.get('Retry-After')
        if retry_after:
            try:
                return max(0.05, float(retry_after))
            except ValueError:
                pass

        interval_ms = response.headers.get('X-HubSpot-RateLimit-Interval-Milliseconds')
        if interval_ms:
            try:
                return max(0.05, float(interval_ms) / 1000.0)
            except ValueError:
                pass

        return max(0.05, base_delay * (2 ** attempt))

    def _request(
        self,
        method: str,
        endpoint: str,
        access_token: str,
        params: Optional[Dict[str, Any]] = None,
        json_data: Optional[Dict[str, Any]] = None,
        operation_name: str = "hubspot_request",
    ) -> Dict[str, Any]:
        """Execute an HTTP request against HubSpot API with rate limiting, retries, and logging."""
        headers = self.authenticate(access_token)
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        start_time = datetime.now(timezone.utc)
        last_error: Optional[Exception] = None

        for attempt in range(self.retry_attempts):
            if self.test_delay_seconds > 0:
                time.sleep(self.test_delay_seconds)

            slept = self.rate_limiter.acquire()
            if slept > 0:
                self.logger.debug(
                    "Proactive rate limiter paused request",
                    extra={'operation': operation_name, 'sleep_seconds': round(slept, 3)},
                )

            try:
                response = self.session.request(
                    method=method.upper(),
                    url=url,
                    params=params,
                    json=json_data,
                    headers=headers,
                    timeout=self.timeout,
                )
            except requests.exceptions.RequestException as exc:
                last_error = exc
                duration_ms = (datetime.now(timezone.utc) - start_time).total_seconds() * 1000
                self.logger.warning(
                    "HubSpot network request error",
                    extra={
                        'operation': operation_name,
                        'attempt': attempt + 1,
                        'max_attempts': self.retry_attempts,
                        'error': str(exc),
                        'duration_ms': round(duration_ms, 2),
                    },
                )
                if attempt < self.retry_attempts - 1:
                    time.sleep(self.retry_delay * (2 ** attempt))
                    continue
                log_api_call(self.logger, operation_name, method=method, status_code=503, duration_ms=round(duration_ms, 2))
                raise HubSpotServerError(f"HubSpot API connection failed: {exc}", status_code=503) from exc

            duration_ms = (datetime.now(timezone.utc) - start_time).total_seconds() * 1000
            status = response.status_code

            if status in (401, 403):
                detail = self._extract_error_message(response)
                log_api_call(self.logger, operation_name, method=method, status_code=status, duration_ms=round(duration_ms, 2))
                raise HubSpotAuthenticationError(
                    f"HubSpot authentication/authorization failed ({status}): {detail}",
                    status_code=status,
                    response_body=response.text,
                )

            if status == 404:
                detail = self._extract_error_message(response)
                log_api_call(self.logger, operation_name, method=method, status_code=status, duration_ms=round(duration_ms, 2))
                raise HubSpotNotFoundError(
                    f"HubSpot resource not found (404): {detail}",
                    status_code=404,
                    response_body=response.text,
                )

            if status == 429:
                wait_seconds = self._calculate_rate_limit_wait(response, attempt, self.retry_delay)
                self.logger.warning(
                    "HubSpot API rate limit exceeded (429)",
                    extra={
                        'operation': operation_name,
                        'attempt': attempt + 1,
                        'wait_seconds': wait_seconds,
                    },
                )
                if attempt < self.retry_attempts - 1:
                    time.sleep(wait_seconds)
                    continue
                log_api_call(self.logger, operation_name, method=method, status_code=429, duration_ms=round(duration_ms, 2))
                raise HubSpotRateLimitError(
                    "HubSpot API rate limit exceeded after maximum retries",
                    status_code=429,
                    response_body=response.text,
                )

            if status >= 500:
                detail = self._extract_error_message(response)
                self.logger.warning(
                    "HubSpot API server error",
                    extra={
                        'operation': operation_name,
                        'status_code': status,
                        'attempt': attempt + 1,
                        'detail': detail,
                    },
                )
                if attempt < self.retry_attempts - 1:
                    time.sleep(self.retry_delay * (2 ** attempt))
                    continue
                log_api_call(self.logger, operation_name, method=method, status_code=status, duration_ms=round(duration_ms, 2))
                raise HubSpotServerError(
                    f"HubSpot API server error ({status}): {detail}",
                    status_code=status,
                    response_body=response.text,
                )

            if status >= 400:
                detail = self._extract_error_message(response)
                log_api_call(self.logger, operation_name, method=method, status_code=status, duration_ms=round(duration_ms, 2))
                raise HubSpotAPIError(
                    f"HubSpot API client error ({status}): {detail}",
                    status_code=status,
                    response_body=response.text,
                )

            log_api_call(self.logger, operation_name, method=method, status_code=status, duration_ms=round(duration_ms, 2))
            return response.json()

        raise HubSpotServerError(f"HubSpot API request failed: {last_error}", status_code=503)

    def get_deal_properties(self, access_token: str, archived: bool = False) -> Dict[str, Any]:
        """Retrieve all available HubSpot deal property definitions."""
        params = {'archived': str(bool(archived)).lower()}
        data = self._request(
            'GET',
            '/crm/v3/properties/deals',
            access_token,
            params=params,
            operation_name='hubspot_get_deal_properties',
        )
        self.logger.info(
            "Retrieved HubSpot deal properties",
            extra={'operation': 'get_deal_properties', 'count': len(data.get('results', []))},
        )
        return data

    def get_deals(
        self,
        access_token: str,
        limit: int = 100,
        after: Optional[str] = None,
        properties: Optional[List[str]] = None,
        archived: bool = False,
        associations: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Fetch a paginated page of HubSpot deals via /crm/v3/objects/deals."""
        effective_props = properties if properties else list(self.DEFAULT_DEAL_PROPERTIES)
        params: Dict[str, Any] = {
            'limit': max(1, min(int(limit), 100)),
            'properties': ','.join(effective_props),
            'archived': str(bool(archived)).lower(),
        }
        if after:
            params['after'] = after
        if associations:
            params['associations'] = ','.join(associations)

        data = self._request(
            'GET',
            '/crm/v3/objects/deals',
            access_token,
            params=params,
            operation_name='hubspot_get_deals',
        )
        self.logger.debug(
            "Fetched HubSpot deals page",
            extra={
                'operation': 'get_deals',
                'count': len(data.get('results', [])),
                'has_next': bool(data.get('paging', {}).get('next', {}).get('after')),
            },
        )
        return data

    def get_deal_by_id(
        self,
        access_token: str,
        deal_id: str,
        properties: Optional[List[str]] = None,
        archived: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Fetch a single deal by ID, returning None if not found."""
        effective_props = properties if properties else list(self.DEFAULT_DEAL_PROPERTIES)
        params = {
            'properties': ','.join(effective_props),
            'archived': str(bool(archived)).lower(),
        }
        try:
            return self._request(
                'GET',
                f'/crm/v3/objects/deals/{deal_id}',
                access_token,
                params=params,
                operation_name='hubspot_get_deal_by_id',
            )
        except HubSpotNotFoundError:
            return None

    def search_deals(
        self,
        access_token: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        limit: int = 100,
        after: Optional[str] = None,
        properties: Optional[List[str]] = None,
        date_field: str = "hs_lastmodifieddate",
    ) -> Dict[str, Any]:
        """Search HubSpot deals filtered by dateRange via /crm/v3/objects/deals/search."""
        filters = []
        if start_date:
            start_iso = start_date if 'T' in start_date else f"{start_date}T00:00:00Z"
            filters.append({'propertyName': date_field, 'operator': 'GTE', 'value': start_iso})
        if end_date:
            end_iso = end_date if 'T' in end_date else f"{end_date}T23:59:59Z"
            filters.append({'propertyName': date_field, 'operator': 'LTE', 'value': end_iso})

        body: Dict[str, Any] = {
            'limit': max(1, min(int(limit), 100)),
            'properties': properties if properties else list(self.DEFAULT_DEAL_PROPERTIES),
        }
        if filters:
            body['filterGroups'] = [{'filters': filters}]
        if after:
            body['after'] = after

        return self._request(
            'POST',
            '/crm/v3/objects/deals/search',
            access_token,
            json_data=body,
            operation_name='hubspot_search_deals',
        )

    def check_token_status(self, access_token: str) -> Tuple[bool, Optional[int], Optional[str]]:
        """
        Check HubSpot access token validity.

        Returns:
            (is_valid, status_code, error_message)
            Note: Network/5xx errors return (True, None, None) or status 503 depending on caller handling;
            specifically returns status_code=401/403 when HubSpot rejects credentials.
        """
        try:
            self.authenticate(access_token)
            self._request(
                'GET',
                '/crm/v3/objects/deals',
                access_token,
                params={'limit': 1},
                operation_name='hubspot_validate_credentials',
            )
            return True, 200, None
        except HubSpotAuthenticationError as exc:
            self.logger.warning(
                "HubSpot credential validation failed",
                extra={'operation': 'validate_credentials', 'status_code': exc.status_code},
            )
            return False, exc.status_code, exc.message
        except HubSpotAPIError as exc:
            self.logger.warning(
                "HubSpot credential check encountered API/upstream error",
                extra={'operation': 'validate_credentials', 'status_code': exc.status_code, 'error': exc.message},
            )
            return False, exc.status_code, exc.message

    def validate_credentials(self, access_token: str) -> bool:
        """Return True if the HubSpot access token can query deals."""
        is_valid, _, _ = self.check_token_status(access_token)
        return is_valid

    # Template compatibility alias
    validate_token = validate_credentials

    def get_account_info(self, access_token: str) -> Optional[Dict[str, Any]]:
        """Retrieve HubSpot account/portal details when available."""
        try:
            return self._request(
                'GET',
                '/account-info/v3/details',
                access_token,
                operation_name='hubspot_get_account_info',
            )
        except HubSpotAPIError as exc:
            self.logger.debug("Account info unavailable", extra={'error': exc.message})
            return None

    def get_api_usage(self, access_token_or_auth: Any) -> Optional[Dict[str, Any]]:
        """Extract HubSpot rate-limit headers from a lightweight deals request."""
        token = (
            access_token_or_auth.get('accessToken')
            if isinstance(access_token_or_auth, dict)
            else access_token_or_auth
        )
        try:
            headers = self.authenticate(token)
            self.rate_limiter.acquire()
            response = self.session.get(
                f"{self.base_url}/crm/v3/objects/deals",
                params={'limit': 1},
                headers=headers,
                timeout=self.timeout,
            )
            if response.status_code != 200:
                return None

            header_map = {
                'daily_limit': 'X-HubSpot-RateLimit-Daily',
                'daily_remaining': 'X-HubSpot-RateLimit-Daily-Remaining',
                'interval_ms': 'X-HubSpot-RateLimit-Interval-Milliseconds',
                'interval_limit': 'X-HubSpot-RateLimit-Max',
                'interval_remaining': 'X-HubSpot-RateLimit-Remaining',
            }
            usage = {
                out_key: response.headers[hdr]
                for out_key, hdr in header_map.items()
                if hdr in response.headers
            }
            if usage:
                usage['timestamp'] = datetime.now(timezone.utc).isoformat()
                return usage
            return None
        except Exception as exc:
            self.logger.debug("Could not fetch API usage", extra={'error': str(exc)})
            return None

    def test_connection(self, access_token: str) -> Dict[str, Any]:
        """Run end-to-end HubSpot API connectivity and permissions diagnostic."""
        result: Dict[str, Any] = {
            'token_valid': False,
            'api_reachable': False,
            'data_accessible': False,
            'account_info': None,
            'usage_info': None,
            'error': None,
        }
        is_valid, status_code, error_msg = self.check_token_status(access_token)
        result['token_valid'] = is_valid
        result['api_reachable'] = status_code is not None and status_code < 500

        if is_valid:
            result['data_accessible'] = True
            result['account_info'] = self.get_account_info(access_token)
            result['usage_info'] = self.get_api_usage(access_token)
        else:
            result['error'] = error_msg

        return result
