# HubSpot Deals DLT Extraction Service (`hubspot-deals-etl`)

A Flask-RESTX + DLT (Data Load Tool) microservice for extracting **HubSpot CRM Deals** and deal property schemas into PostgreSQL with multi-tenant schema isolation, cursor-based pagination, rate-limit protection (`150 requests / 10 seconds`), checkpoint pause/resume recovery, and Swagger API documentation.

---

## Key Features

- **HubSpot CRM API v3 Integration** (`services/hubspot_api_service.py`):
  - Private App Bearer Token authentication (`crm.objects.deals.read`)
  - Paginated extraction via `GET /crm/v3/objects/deals` and property discovery via `GET /crm/v3/properties/deals`
  - Date-range search via `POST /crm/v3/objects/deals/search`
  - Proactive sliding-window rate limiter (`150 req / 10s`) + reactive `429 Retry-After` and `5xx` exponential backoff retries
- **DLT Pipeline & Data Transformation** (`services/data_source.py`):
  - DLT resources `deals` (`primary_key="id"`, `write_disposition="merge"`) and `deal_properties`
  - Cursor-based pagination with configurable checkpointing every `N` pages and pause/cancel support
  - Data type normalization (numeric amounts/probabilities, integer engagement counts, booleans, UTC ISO-8601 timestamps)
  - Mandatory ETL metadata (`_extracted_at`, `_scan_id`, `_tenant_id`)
- **REST API & Swagger UI** (`api/routes.py`):
  - Full scan lifecycle (`start`, `status`, `pause`, `resume`, `cancel`, `remove`, `list`, `statistics`)
  - Paginated result queries (`tables`, `result`), maintenance (`cleanup`, `detect-crashed`), `/health`, `/stats`, and Swagger at `/docs/`
  - Both `/api/...` and `/api/v1/...` routes supported
- **Multi-Environment Docker Support**:
  - `dev` (`5200`), `stage` (`5201`), `prod` (`5202`)

---

## Project Structure

```text
hubspot-deals-etl/
├── app.py                          # Flask application factory & root /health endpoint
├── wsgi.py                         # Gunicorn WSGI entry point
├── config.py                       # Environment-aware configuration (dev/test/stage/prod)
├── utils.py                        # SQL helpers, dataset naming, validation, type parsers
├── encrypter.py                    # Fernet encryption for HubSpot tokens at rest
├── loki_logger.py                  # Structured JSON logging
├── docker-compose.yml              # Multi-environment Docker Compose setup
├── Dockerfile.dev / .stage / .prod # Environment Dockerfiles
├── requirements.txt                # Runtime dependencies
├── requirements-test.txt           # Test dependencies (pytest)
├── .env.example                    # Safe environment variables template
├── api/
│   ├── routes.py                   # Flask-RESTX endpoints & /api/v1 blueprint
│   ├── schemas.py                  # Marshmallow request/pagination validation
│   └── swagger_schemas.py          # OpenAPI/Swagger models
├── models/
│   ├── database.py                 # SQLAlchemy connection manager (PostgreSQL & SQLite test mode)
│   └── models.py                   # Job and JobCheckpoint ORM models
├── services/
│   ├── hubspot_api_service.py      # HubSpot CRM API v3 client with rate limiting & retries
│   ├── data_source.py              # DLT resources, cursor pagination, checkpoints, transformations
│   ├── extraction_service.py       # Scan orchestration and DLT execution
│   ├── database_service.py         # Extracted data querying and scan cleanup
│   ├── job_service.py              # Job state machine and checkpoint persistence
│   └── api_service.py              # Compatibility export for HubSpotAPIService
├── docs/
│   ├── api-integration.md          # HubSpot Deals API v3 integration guide
│   ├── database-schema.md          # PostgreSQL schema, type mapping, indexes, multi-tenancy
│   └── api-documentation.md        # Service REST API reference & examples
├── tests/                          # Seeded, E2E, unit, and edge-case tests (per TEST-GUIDELINES-V1.md)
└── test-results/                   # Recorded test reports, logs, and verification artifacts
```

---

## Documentation

- [HubSpot Deals API Integration](docs/api-integration.md)
- [Database Schema & Multi-Tenant Design](docs/database-schema.md)
- [Service REST API Documentation](docs/api-documentation.md)

---

## Setup Instructions

### 1. HubSpot Private App Prerequisites

1. Create a HubSpot developer account and test portal at [https://developers.hubspot.com/](https://developers.hubspot.com/).
2. In your test portal, go to **Settings -> Integrations -> Private Apps**.
3. Create a Private App named **`DLT Deals Extractor`** with scope **`crm.objects.deals.read`**.
4. Copy the generated Private App access token (`pat-na1-...`) securely. **Never commit `.env` or real tokens to git.**
5. Create 5 test deals across varied stages (`qualifiedtobuy`, `presentationscheduled`, `closedwon`, `closedlost`) and amounts (`$5K`, `$25K`, `$50K`, `$75K`, `$100K`).

### 2. Environment Configuration

```bash
cp .env.example .env
# Edit .env with your local database password and test token (do not commit .env)
```

### 3. Run with Docker Compose

```bash
# Development (port 5200)
docker-compose up -d --build

# Verify service health and Swagger docs
curl http://localhost:5200/health
# Open http://localhost:5200/docs/
```

Staging (`5201`) and production (`5202`):
```bash
docker-compose --profile stage up -d --build
docker-compose --profile prod up -d --build
```

### 4. Local Python Development & Automated Tests

```bash
# Create virtual environment (Python 3.11)
python -m venv .venv
# Windows: .venv\Scripts\activate  |  Linux/macOS: source .venv/bin/activate

pip install -r requirements.txt
pip install -r requirements-test.txt

# Run the complete automated test suite (Seeded, Unit, E2E, Edge Case)
pytest -v
```

To also run optional live HubSpot API verification (if `HUBSPOT_ACCESS_TOKEN` is set in your shell):
```bash
pytest -v -m live
```

---

## Quick API Usage Example

```bash
# 1. Start extraction scan
curl -X POST http://localhost:5200/api/scan/start \
  -H "Content-Type: application/json" \
  -d '{
    "config": {
      "scanId": "hubspot-deals-scan-001",
      "organizationId": "portal-test-001",
      "type": ["deal"],
      "auth": { "accessToken": "pat-na1-your-token-here" },
      "filters": {
        "properties": ["dealname", "amount", "dealstage", "pipeline", "closedate", "dealtype", "description"],
        "archived": false
      }
    }
  }'

# 2. Poll scan status
curl http://localhost:5200/api/scan/hubspot-deals-scan-001/status

# 3. Fetch extracted deals
curl "http://localhost:5200/api/results/hubspot-deals-scan-001/result?tableName=deals&limit=20&offset=0"
```
