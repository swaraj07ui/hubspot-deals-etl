# HubSpot Deals DLT Extraction Service - API Documentation

## Table of Contents
1. [Overview](#overview)
2. [Authentication](#authentication)
3. [Base URLs](#base-urls)
4. [Common Response Formats](#common-response-formats)
5. [Scan Operations](#scan-operations)
6. [Results Operations](#results-operations)
7. [Pipeline & Maintenance Operations](#pipeline--maintenance-operations)
8. [Health & Stats Endpoints](#health--stats-endpoints)
9. [Error Handling & Status Codes](#error-handling--status-codes)
10. [Example Requests](#example-requests)

---

## Overview

The **HubSpot Deals DLT Extraction Service** exposes a Flask-RESTX REST API to orchestrate asynchronous extraction of HubSpot CRM Deals into PostgreSQL using DLT (Data Load Tool), with cursor-based pagination, checkpoint pause/resume, multi-tenant schema isolation, and Swagger documentation.

- **Version**: `1.0.0`
- **API Prefixes**: `/api` (primary Flask-RESTX routes) and `/api/v1` (versioned compatibility routes)
- **Content Type**: `application/json`
- **Interactive Swagger Docs**: `/docs/` (e.g., `http://localhost:5200/docs/`)

---

## Authentication

Extraction requests supply HubSpot Private App credentials per scan inside the request payload (`config.auth.accessToken`).

- **Credential Type**: HubSpot Private App Access Token (e.g., `pat-na1-...`)
- **Required HubSpot Scope**: `crm.objects.deals.read`
- **Credential Protection**:
  - Tokens are validated before starting the job (returning `401 Unauthorized` if rejected by HubSpot).
  - Tokens are encrypted at rest with Fernet (`Encrypter`) before saving `jobs.config` in the database and are never logged in plain text or returned in `GET /scan/{scan_id}/status` responses.

---

## Base URLs

| Environment | Base URL | Port |
|---|---|---|
| **Development** | `http://localhost:5200` | `5200` |
| **Staging** | `http://localhost:5201` | `5201` |
| **Production** | `http://localhost:5202` | `5202` |
| **Swagger UI** | `http://localhost:5200/docs/` | `5200` |

---

## Common Response Formats

### Success Response
```json
{
  "success": true,
  "data": {},
  "message": "Operation completed successfully"
}
```

### Error Response
```json
{
  "success": false,
  "message": "Validation failed",
  "error": "Validation failed",
  "validation_errors": {}
}
```

### Pagination Object
```json
{
  "total": 150,
  "limit": 100,
  "offset": 0,
  "hasMore": true,
  "totalPages": 2,
  "returned": 100
}
```

---

## Scan Operations

### 1. Start a New Scan
- **POST** `/api/scan/start` (also `/api/v1/scan/start`)
- Initiates an asynchronous HubSpot Deals extraction scan.

#### Request Body
```json
{
  "config": {
    "scanId": "hubspot-deals-scan-001",
    "organizationId": "org-12345",
    "type": ["deal"],
    "auth": {
      "accessToken": "pat-na1-your-hubspot-private-app-token"
    },
    "filters": {
      "properties": [
        "dealname",
        "amount",
        "dealstage",
        "pipeline",
        "closedate",
        "createdate",
        "dealtype",
        "description"
      ],
      "archived": false,
      "batchSize": 100,
      "checkpointInterval": 5,
      "dateRange": {
        "startDate": "2026-01-01",
        "endDate": "2026-12-31"
      }
    }
  }
}
```

#### Request Fields
| Field | Type | Required | Description |
|---|---|---|---|
| `config.scanId` | string | Yes | Unique alphanumeric/hyphen/underscore ID (`1`–`255` chars) |
| `config.organizationId` | string | Yes | Tenant / HubSpot Portal ID (`1`–`255` chars) |
| `config.type` | array[string] | Yes | Extraction type (`["deal"]` or `["deals"]`) |
| `config.auth.accessToken` | string | Yes | HubSpot Private App access token (`>= 10` chars) |
| `config.filters.properties` | array[string] | No | Specific HubSpot deal properties to extract |
| `config.filters.archived` | boolean | No | Include archived deals (`false` by default; `includeArchived` alias supported) |
| `config.filters.dateRange` | object | No | Optional `startDate` and `endDate` (`YYYY-MM-DD`) |
| `config.filters.batchSize` | integer | No | HubSpot API page size (`1`–`100`, default `100`) |
| `config.filters.checkpointInterval` | integer | No | Save checkpoint every N pages (`1`–`100`, default `5`) |

#### Response (`202 Accepted`)
```json
{
  "success": true,
  "scanId": "hubspot-deals-scan-001",
  "status": "pending",
  "message": "Scan initialization accepted and is now processing in the background."
}
```

#### Status Codes
- `202 Accepted`: Scan accepted and queued
- `400 Bad Request`: Invalid JSON or schema validation failure
- `401 Unauthorized`: Invalid or unauthorized HubSpot access token
- `409 Conflict`: A scan with `scanId` already exists

---

### 2. Get Scan Status
- **GET** `/api/scan/{scan_id}/status` (also `/api/v1/scan/status/{scan_id}`)

#### Response (`200 OK`)
```json
{
  "success": true,
  "data": {
    "scanId": "hubspot-deals-scan-001",
    "organizationId": "org-12345",
    "type": "deal",
    "status": "completed",
    "startTime": "2026-12-13T10:00:00+00:00",
    "endTime": "2026-12-13T10:00:04+00:00",
    "lastHeartbeat": "2026-12-13T10:00:04+00:00",
    "recordsExtracted": 5,
    "duration": 4.12,
    "errorMessage": null,
    "metadata": {
      "pipeline_name": "hubspot_deals_extraction",
      "destination": "postgres",
      "dataset_name": "hubspot_deals_org_12345",
      "source_type": "hubspot_deals",
      "extraction_summary": {
        "total_records": 5
      }
    },
    "checkpointInfo": {
      "latestCheckpoint": {
        "phase": "deals_completed",
        "recordsProcessed": 5,
        "pageNumber": 1,
        "cursor": null
      }
    }
  }
}
```

#### Status Codes
- `200 OK`: Status returned (`pending`, `running`, `paused`, `resuming`, `completed`, `failed`, `cancelled`, `crashed`)
- `400 Bad Request`: Invalid `scan_id` format
- `404 Not Found`: Scan not found

---

### 3. Cancel / Pause / Resume / Remove Scan
- **POST** `/api/scan/{scan_id}/cancel` (also `/api/v1/scan/cancel/{scan_id}`) -> `200 OK`, `404 Not Found`, `409 Conflict` (cannot cancel already completed/failed/cancelled scan)
- **POST** `/api/scan/{scan_id}/pause` (also `/api/v1/scan/pause/{scan_id}`) -> `200 OK`, `404 Not Found`, `409 Conflict`
- **POST** `/api/scan/{scan_id}/resume` (also `/api/v1/scan/resume/{scan_id}`) -> `202 Accepted` / `200 OK`, `404 Not Found`, `409 Conflict`
- **DELETE** `/api/scan/{scan_id}/remove` (also `/api/v1/scan/remove/{scan_id}`) -> `200 OK`, `400`/`409` (if active scan), `404 Not Found`

### 4. List Scans & Statistics
- **GET** `/api/scan/list?organizationId={org}&limit=20&offset=0` (also `/api/v1/jobs/jobs`) -> `200 OK`
- **GET** `/api/scan/statistics?organizationId={org}` (also `/api/v1/jobs/statistics`) -> `200 OK`

---

## Results Operations

### 1. Get Available Tables
- **GET** `/api/results/{scan_id}/tables` (also `/api/v1/results/{scan_id}/tables`)

#### Response (`200 OK`)
```json
{
  "success": true,
  "data": {
    "scanId": "hubspot-deals-scan-001",
    "datasetName": "hubspot_deals_org_12345",
    "tables": [
      { "name": "deals", "rowCount": 5, "extractedCount": 5 },
      { "name": "deal_properties", "rowCount": 82, "extractedCount": 82 }
    ],
    "totalTables": 2
  }
}
```

### 2. Get Extracted Scan Results
- **GET** `/api/results/{scan_id}/result?tableName=deals&limit=100&offset=0` (also `/api/v1/scan/result/{scan_id}`)

#### Query Parameters
| Parameter | Type | Default | Description |
|---|---|---|---|
| `tableName` | string | `deals` | Extracted table (`deals` or `deal_properties`) |
| `limit` | integer | `100` | Records per page (`1`–`500`) |
| `offset` | integer | `0` | Records to skip (`>= 0`) |

#### Response (`200 OK`)
```json
{
  "success": true,
  "data": {
    "scanId": "hubspot-deals-scan-001",
    "tableName": "deals",
    "records": [
      {
        "id": "19482736451",
        "dealname": "Enterprise Analytics Expansion",
        "amount": 25000.0,
        "dealstage": "presentationscheduled",
        "pipeline": "default",
        "dealtype": "existingbusiness",
        "closedate": "2026-06-30T17:00:00+00:00",
        "createdate": "2026-01-15T09:15:30.123000+00:00",
        "_extracted_at": "2026-12-13T10:00:03+00:00",
        "_scan_id": "hubspot-deals-scan-001",
        "_tenant_id": "org-12345"
      }
    ],
    "pagination": {
      "total": 5,
      "limit": 100,
      "offset": 0,
      "hasMore": false,
      "totalPages": 1
    },
    "availableTables": ["deals", "deal_properties"],
    "columns": ["id", "dealname", "amount", "dealstage", "pipeline", "closedate", "_extracted_at", "_scan_id", "_tenant_id"]
  }
}
```

#### Status Codes
- `200 OK`: Results returned
- `400 Bad Request`: Invalid pagination or invalid table name
- `404 Not Found`: Scan or table not found
- `409 Conflict`: Scan is not yet completed (`pending`, `running`, `paused`, etc.)

---

## Pipeline & Maintenance Operations

- **GET** `/api/pipeline/info` — Returns DLT pipeline name, destination (`postgres`), source type (`hubspot_deals`), database health, and checkpoint support.
- **POST** `/api/maintenance/cleanup` — Removes scans older than `daysOld` (`1`–`365`, default `7`).
- **POST** `/api/maintenance/detect-crashed?timeoutMinutes=10` — Marks stale `running` jobs without recent heartbeat as `crashed`.

---

## Health & Stats Endpoints

- **GET** `/health`, `/api/health`, `/api/v1/health` — Returns service health (`200 OK` when healthy, `503 Service Unavailable` when database is unhealthy).
- **GET** `/api/stats`, `/api/v1/stats` — Returns aggregated job and database statistics.

---

## Error Handling & Status Codes

| HTTP Status | Scenario |
|---|---|
| `200 OK` | Request succeeded |
| `202 Accepted` | Async extraction or resume job accepted |
| `400 Bad Request` | Malformed JSON, invalid `scanId`, invalid pagination, missing required field |
| `401 Unauthorized` | Invalid, expired, or insufficiently scoped HubSpot access token |
| `404 Not Found` | `scanId` or table does not exist |
| `409 Conflict` | Duplicate `scanId`, requesting results before completion, or invalid state transition (e.g. cancelling a completed job) |
| `500 Internal Server Error` | Unexpected server error |
| `503 Service Unavailable` | Database health check failed |

---

## Example Requests

### Start a Deal Extraction Scan
```bash
curl -X POST http://localhost:5200/api/scan/start \
  -H "Content-Type: application/json" \
  -d '{
    "config": {
      "scanId": "hubspot-deals-test-001",
      "organizationId": "portal-123456",
      "type": ["deal"],
      "auth": {
        "accessToken": "pat-na1-your-token-here"
      },
      "filters": {
        "properties": ["dealname", "amount", "dealstage", "pipeline", "closedate", "dealtype", "description"],
        "archived": false
      }
    }
  }'
```

### Poll Scan Status
```bash
curl http://localhost:5200/api/scan/hubspot-deals-test-001/status
```

### Retrieve Extracted Deals
```bash
curl "http://localhost:5200/api/results/hubspot-deals-test-001/result?tableName=deals&limit=20&offset=0"
```

### Health Check & Swagger UI
```bash
curl http://localhost:5200/health
# Open http://localhost:5200/docs/ in browser
```
