"""Compatibility shim exporting HubSpotAPIService as APIService."""

from .hubspot_api_service import (
    HubSpotAPIError,
    HubSpotAPIService,
    HubSpotAuthenticationError,
    HubSpotNotFoundError,
    HubSpotRateLimitError,
    HubSpotServerError,
)


class APIService(HubSpotAPIService):
    """Backward-compatible alias pointing to HubSpotAPIService."""

    def get_data(self, access_token: str, limit: int = 100, after=None, **kwargs):
        return self.get_deals(access_token=access_token, limit=limit, after=after, **kwargs)


__all__ = [
    'APIService',
    'HubSpotAPIService',
    'HubSpotAPIError',
    'HubSpotAuthenticationError',
    'HubSpotNotFoundError',
    'HubSpotRateLimitError',
    'HubSpotServerError',
]
