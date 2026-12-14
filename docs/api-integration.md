# HubSpot Deals DLT Service - Integration with HubSpot CRM API v3

This document explains the HubSpot CRM API v3 endpoints, authentication, rate limiting, error handling, and deal property schema used by the **HubSpot Deals DLT Extraction Service** (`hubspot_deals`) to extract Deal records from HubSpot portals.

---

## Overview

The `hubspot_deals` service integrates with HubSpot CRM API v3 to extract deals, deal property metadata, and incremental date-filtered deal sets.

### Required Endpoints

| API Endpoint | HTTP Method | Purpose | Version | Required Scope | Usage |
|---|---|---|---|---|---|
| `/crm/v3/objects/deals` | `GET` | List and paginate deals with properties | `v3` | `crm.objects.deals.read` | **Required** |
| `/crm/v3/properties/deals` | `GET` | Retrieve deal property schema and validate credentials | `v3` | `crm.objects.deals.read` | **Required** |

### Optional Endpoints (Advanced Features)

| API Endpoint | HTTP Method | Purpose | Version | Required Scope | Usage |
|---|---|---|---|---|---|
| `/crm/v3/objects/deals/{dealId}` | `GET` | Retrieve a single deal by ID | `v3` | `crm.objects.deals.read` | Optional |
| `/crm/v3/objects/deals/search` | `POST` | Filter deals by `createdate` or `hs_lastmodifieddate` | `v3` | `crm.objects.deals.read` | Optional |
| `/account-info/v3/details` | `GET` | Retrieve HubSpot portal/account metadata | `v3` | `oauth` / account info | Optional |

---

## Authentication Requirements

### Private App Access Tokens (Bearer Authentication)

HubSpot Private Apps use static scoped bearer tokens passed in the `Authorization` header:

```http
Authorization: Bearer pat-na1-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
Content-Type: application/json
Accept: application/json
```

### Private App / Service Key Setup Summary

> **Note (2026 HubSpot Portal Update)**: Newly created HubSpot accounts have deprecated Legacy Private Apps (`Legacy apps aren't available on this account. Service keys and project-based apps have replaced legacy apps.`) and instead provide **Service Keys** (`https://app-na2.hubspot.com/service-keys/<portal_id>`), which issue an identical `pat-...` bearer token with the same `crm.objects.deals.read` scope.

1. Open your HubSpot Developer / Test Account (portal `248363829`).
2. Navigate to **Settings** -> **Integrations** -> **Private Apps** (or **Service Keys** on newer HubSpot portals).
3. Create an app / service key named **`DLT Deals Extractor`**.
4. Under the **Scopes** tab, enable:
   - **`crm.objects.deals.read`** (Required — read access to CRM deals)
   - **`crm.schemas.deals.read`** (Recommended — read deal property schema definitions)
5. Generate the access token and provide it via request `config.auth.accessToken` (encrypted at rest using Fernet) or local `.env` during testing. **Never commit tokens to version control.**

---

## HubSpot CRM API v3 Deals Endpoints

### 1. List Deals — `GET /crm/v3/objects/deals` (Required)

**Purpose**: Retrieve a paginated list of deals and their requested properties.

**Full URL**:
```text
https://api.hubapi.com/crm/v3/objects/deals
```

**Query Parameters**:

| Parameter | Type | Required | Default | Description |
|---|---|---|---|---|
| `limit` | integer | No | `10` (service uses `100`) | Maximum number of results per page (`1`–`100`). |
| `after` | string | No | `None` | Paging cursor token returned in `paging.next.after` of the previous response. |
| `properties` | string (CSV) | No | Default deal properties | Comma-separated list of internal property names to return. |
| `archived` | boolean | No | `false` | Whether to return only archived (`true`) or active (`false`) deals. |
| `associations` | string (CSV) | No | `None` | Optional comma-separated associated object types (e.g., `contacts,companies`). |

**Request Example**:
```http
GET https://api.hubapi.com/crm/v3/objects/deals?limit=100&properties=dealname,amount,dealstage,pipeline,closedate,createdate,hs_lastmodifieddate,dealtype,description&archived=false
Authorization: Bearer pat-na1-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
Content-Type: application/json
Accept: application/json
```

**Sample Response JSON**:
```json
{
  "results": [
    {
      "id": "19482736451",
      "properties": {
        "amount": "25000",
        "closedate": "2026-06-30T17:00:00Z",
        "createdate": "2026-01-15T09:15:30.123Z",
        "dealname": "Enterprise Analytics Expansion",
        "dealstage": "presentationscheduled",
        "dealtype": "existingbusiness",
        "description": "Annual platform expansion for analytics team",
        "hs_lastmodifieddate": "2026-02-01T14:22:10.456Z",
        "hs_object_id": "19482736451",
        "pipeline": "default"
      },
      "createdAt": "2026-01-15T09:15:30.123Z",
      "updatedAt": "2026-02-01T14:22:10.456Z",
      "archived": false
    },
    {
      "id": "19482736452",
      "properties": {
        "amount": "100000",
        "closedate": "2026-03-31T17:00:00Z",
        "createdate": "2026-01-20T11:00:00.000Z",
        "dealname": "Global Multi-Year Contract",
        "dealstage": "closedwon",
        "dealtype": "newbusiness",
        "description": "Enterprise multi-year deal",
        "hs_lastmodifieddate": "2026-02-10T16:45:00.000Z",
        "hs_object_id": "19482736452",
        "pipeline": "default"
      },
      "createdAt": "2026-01-20T11:00:00.000Z",
      "updatedAt": "2026-02-10T16:45:00.000Z",
      "archived": false
    }
  ],
  "paging": {
    "next": {
      "after": "NTI1Cg%3D%3D",
      "link": "https://api.hubapi.com/crm/v3/objects/deals?limit=100&after=NTI1Cg%3D%3D"
    }
  }
}
```

### 2. Get Deal Properties — `GET /crm/v3/properties/deals` (Required)

**Purpose**: Discover all standard and custom deal properties available in the portal and perform lightweight credential validation.

**Request Example**:
```http
GET https://api.hubapi.com/crm/v3/properties/deals?archived=false
Authorization: Bearer pat-na1-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
Accept: application/json
```

**Sample Response JSON**:
```json
{
  "results": [
    {
      "name": "dealname",
      "label": "Deal Name",
      "type": "string",
      "fieldType": "text",
      "groupName": "dealinformation",
      "description": "The name you have given this deal.",
      "options": []
    },
    {
      "name": "amount",
      "label": "Amount",
      "type": "number",
      "fieldType": "number",
      "groupName": "dealinformation",
      "description": "The total amount of the deal.",
      "options": []
    }
  ]
}
```

### 3. Search Deals — `POST /crm/v3/objects/deals/search` (Optional / Date Range Filtering)

Used when `filters.dateRange` (`startDate` / `endDate`) is provided in scan configuration:

```json
{
  "filterGroups": [
    {
      "filters": [
        {
          "propertyName": "hs_lastmodifieddate",
          "operator": "GTE",
          "value": "2026-01-01T00:00:00Z"
        },
        {
          "propertyName": "hs_lastmodifieddate",
          "operator": "LTE",
          "value": "2026-12-31T23:59:59Z"
        }
      ]
    }
  ],
  "properties": ["dealname", "amount", "dealstage", "pipeline", "closedate", "createdate"],
  "limit": 100,
  "after": "0"
}
```

> **Note**: HubSpot Search API limits results to 10,000 total records per query and 5 requests/second per portal. For full portal extraction without date filters, the service uses `GET /crm/v3/objects/deals`.

---

## Rate Limits and Error Handling

### HubSpot API Rate Limits

| Tier / Limit Type | Limit | Window / Scope | Service Handling |
|---|---|---|---|
| **Burst Rate Limit** | **150 requests** | **10 seconds** (per Private App / portal) | Proactive sliding-window rate limiter in `HubSpotAPIService` |
| **Daily Limit** | 250,000–1,000,000+ (tier dependent) | 24 hours | Monitored via `X-HubSpot-RateLimit-Daily-Remaining` |
| **Search API Burst** | 5 requests | 1 second | Automatic throttling and `429` backoff |

**Rate Limit Response Headers**:
- `X-HubSpot-RateLimit-Max`: Maximum requests per interval (e.g. `150`)
- `X-HubSpot-RateLimit-Remaining`: Remaining requests in current interval
- `X-HubSpot-RateLimit-Interval-Milliseconds`: Window duration (`10000`)
- `X-HubSpot-RateLimit-Daily`: Daily quota
- `X-HubSpot-RateLimit-Daily-Remaining`: Remaining daily quota
- `Retry-After`: Seconds to wait after a `429` response

### Error Handling Strategy

| HTTP Status | Meaning | Service Behavior |
|---|---|---|
| `400 Bad Request` | Invalid query parameter or malformed property name | Raise `HubSpotAPIError` immediately (no retry) |
| `401 Unauthorized` | Invalid, expired, or revoked Private App token | Raise `HubSpotAuthenticationError` immediately (no retry) |
| `403 Forbidden` | Missing required scope (`crm.objects.deals.read`) | Raise `HubSpotAuthenticationError` immediately (no retry) |
| `404 Not Found` | Deal ID or resource does not exist | Raise `HubSpotNotFoundError` / return `None` for single lookup |
| `429 Too Many Requests` | Burst or daily rate limit exceeded | Wait `Retry-After` or `X-HubSpot-RateLimit-Interval-Milliseconds / 1000` (with exponential backoff) and retry |
| `500` / `502` / `503` / `504` | HubSpot upstream or gateway error | Retry with exponential backoff (`1s`, `2s`, `4s`) up to `HUBSPOT_RETRY_ATTEMPTS`, then raise `HubSpotServerError` |
| Network / Timeout | Connection timeout or reset | Retry with exponential backoff, then mark job `failed` with checkpoint preserved |

---

## Standard HubSpot Deal Properties Reference

Below is the comprehensive list of standard HubSpot CRM Deal properties documented by HubSpot (`GET /crm/v3/properties/deals`):

### Core Deal Information
| Property Name | Label | HubSpot Type | Description |
|---|---|---|---|
| `hs_object_id` | Record ID | `number` | Unique HubSpot CRM deal identifier |
| `dealname` | Deal Name | `string` | Name given to the deal |
| `amount` | Amount | `number` | Total monetary value of the deal |
| `deal_currency_code` | Currency | `enumeration` | ISO currency code for the deal |
| `dealstage` | Deal Stage | `enumeration` | Current pipeline stage (`appointmentscheduled`, `qualifiedtobuy`, `presentationscheduled`, `decisionmakerboughtin`, `contractsent`, `closedwon`, `closedlost`) |
| `pipeline` | Pipeline | `enumeration` | Pipeline containing the deal (`default` or custom pipeline ID) |
| `dealtype` | Deal Type | `enumeration` | Deal categorization (`newbusiness`, `existingbusiness`) |
| `description` | Deal Description | `string` | Detailed description of the deal |
| `hs_priority` | Priority | `enumeration` | Priority level (`low`, `medium`, `high`) |
| `hs_next_step` | Next Step | `string` | Next action planned for the deal |

### Dates & Lifecycle Timestamps
| Property Name | Label | HubSpot Type | Description |
|---|---|---|---|
| `createdate` | Create Date | `datetime` | Timestamp when the deal was created |
| `closedate` | Close Date | `datetime` | Expected or actual close date |
| `hs_lastmodifieddate` | Last Modified Date | `datetime` | Timestamp of the most recent property update |
| `days_to_close` | Days to Close | `number` | Number of days from creation to close |
| `hs_days_to_close_raw` | Days to Close (Raw) | `number` | Unrounded days from create date to close date |
| `notes_last_updated` | Last Activity Date | `datetime` | Timestamp of the last logged engagement |
| `notes_last_contacted` | Last Contacted | `datetime` | Timestamp of the last outbound contact |
| `notes_next_activity_date` | Next Activity Date | `datetime` | Date of the next scheduled activity |
| `hs_date_entered_<stage>` | Date Entered Stage | `datetime` | Timestamp when the deal entered a given stage |
| `hs_date_exited_<stage>` | Date Exited Stage | `datetime` | Timestamp when the deal exited a given stage |
| `hs_time_in_<stage>` | Cumulative Time in Stage | `number` | Milliseconds spent in a given stage |

### Forecasting, Revenue & Closure Metrics
| Property Name | Label | HubSpot Type | Description |
|---|---|---|---|
| `hs_deal_stage_probability` | Deal Stage Probability | `number` | Win probability (`0.0`–`1.0`) derived from stage |
| `hs_forecast_amount` | Forecast Amount | `number` | Deal amount weighted by forecast probability |
| `hs_forecast_probability` | Forecast Probability | `number` | Custom forecast win probability |
| `hs_manual_forecast_category` | Forecast Category | `enumeration` | Forecast bucket (`OMIT`, `PIPELINE`, `BEST_CASE`, `COMMIT`, `CLOSED`) |
| `hs_projected_amount` | Projected Amount | `number` | Amount multiplied by stage probability |
| `hs_projected_amount_in_home_currency` | Projected Amount (Home Currency) | `number` | Projected amount converted to portal home currency |
| `amount_in_home_currency` | Amount in Company Currency | `number` | Deal amount in portal default currency |
| `hs_acv` | Annual Contract Value | `number` | Annualized value of the contract |
| `hs_arr` | Annual Recurring Revenue | `number` | Annual recurring revenue value |
| `hs_mrr` | Monthly Recurring Revenue | `number` | Monthly recurring revenue value |
| `hs_tcv` | Total Contract Value | `number` | Total value across contract duration |
| `hs_closed_amount` | Closed Amount | `number` | Final closed deal amount |
| `hs_closed_amount_in_home_currency` | Closed Amount (Home Currency) | `number` | Closed amount in portal currency |
| `hs_is_closed` | Is Closed | `bool` | Whether the deal is in a closed stage |
| `hs_is_closed_won` | Is Closed Won | `bool` | Whether the deal is closed-won |
| `hs_is_closed_lost` | Is Closed Lost | `bool` | Whether the deal is closed-lost |
| `closed_won_reason` | Closed Won Reason | `string` | Reason recorded when winning the deal |
| `closed_lost_reason` | Closed Lost Reason | `string` | Reason recorded when losing the deal |

### Ownership, Attribution & Engagement Counts
| Property Name | Label | HubSpot Type | Description |
|---|---|---|---|
| `hubspot_owner_id` | Deal Owner | `enumeration` | HubSpot user ID assigned as primary owner |
| `hubspot_owner_assigneddate` | Owner Assigned Date | `datetime` | Timestamp when the owner was assigned |
| `hubspot_team_id` | HubSpot Team | `enumeration` | Team ID associated with the deal owner |
| `hs_all_owner_ids` | All Owner IDs | `enumeration` | All owner IDs associated with the deal |
| `hs_all_team_ids` | All Team IDs | `enumeration` | All team IDs associated with the deal |
| `hs_user_ids_of_all_owners` | All Owner User IDs | `enumeration` | User IDs of all deal owners |
| `hs_created_by_user_id` | Created by User ID | `number` | HubSpot user ID that created the deal |
| `hs_updated_by_user_id` | Updated by User ID | `number` | HubSpot user ID that last updated the deal |
| `num_associated_contacts` | Number of Associated Contacts | `number` | Count of contacts linked to the deal |
| `num_contacted_notes` | Number of Sales Activities | `number` | Count of calls, emails, and meetings logged |
| `num_notes` | Number of Times Contacted | `number` | Total engagement notes on the deal |
| `hs_is_deal_split` | Is Deal Split | `bool` | Whether revenue is split across owners |
| `hs_analytics_source` | Original Traffic Source | `enumeration` | Primary attribution source |
| `hs_analytics_source_data_1` | Original Source Drill-Down 1 | `string` | Secondary attribution detail |
| `hs_analytics_source_data_2` | Original Source Drill-Down 2 | `string` | Tertiary attribution detail |
| `hs_campaign` | Campaign | `string` | Campaign identifier associated with the deal |
| `hs_merged_object_ids` | Merged Deal IDs | `string` | Semicolon-separated list of merged deal IDs |
| `hs_unique_creation_key` | Unique Creation Key | `string` | System deduplication identifier |

---

## Testing HubSpot Integration Directly

```bash
# Test Deal Properties (validates token + crm.objects.deals.read scope)
curl -X GET "https://api.hubapi.com/crm/v3/properties/deals?archived=false" \
  -H "Authorization: Bearer $HUBSPOT_ACCESS_TOKEN" \
  -H "Content-Type: application/json"

# Test Deals Extraction (first 5 deals)
curl -X GET "https://api.hubapi.com/crm/v3/objects/deals?limit=5&properties=dealname,amount,dealstage,pipeline,closedate,createdate,dealtype,description&archived=false" \
  -H "Authorization: Bearer $HUBSPOT_ACCESS_TOKEN" \
  -H "Content-Type: application/json"
```

---

## Support Resources

- [HubSpot CRM Deals API v3 Documentation](https://developers.hubspot.com/docs/api/crm/deals)
- [HubSpot Private Apps Authentication Guide](https://developers.hubspot.com/docs/api/private-apps)
- [HubSpot API Rate Limits & Usage Guidelines](https://developers.hubspot.com/docs/api/usage-details)
