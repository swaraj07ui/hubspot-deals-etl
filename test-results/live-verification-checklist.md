# Live Verification Checklist (Docker + HubSpot Test Account)

Run these steps once Docker Desktop is running and you have created your HubSpot Developer Test Account, Private App (`DLT Deals Extractor`, scope `crm.objects.deals.read`), and 5 test deals.

## 1. Configure Local `.env` (Never Commit)

```bash
cp .env.example .env
# Optionally set HUBSPOT_ACCESS_TOKEN in .env for shell scripts
```

## 2. Start Services via Docker Compose

```bash
docker-compose up -d --build
```

## 3. Verify Health & Swagger Docs

```bash
curl http://localhost:5200/health
curl http://localhost:5200/api/health
# Open http://localhost:5200/docs/
```

## 4. Trigger Live HubSpot Deals Extraction

```bash
curl -X POST http://localhost:5200/api/scan/start \
  -H "Content-Type: application/json" \
  -d '{
    "config": {
      "scanId": "live-hubspot-deals-001",
      "organizationId": "YOUR_PORTAL_ID",
      "type": ["deal"],
      "auth": { "accessToken": "YOUR_PRIVATE_APP_TOKEN" },
      "filters": {
        "properties": ["dealname", "amount", "dealstage", "pipeline", "closedate", "createdate", "dealtype", "description"],
        "archived": false
      }
    }
  }'
```

## 5. Monitor Status & Inspect Extracted Results

```bash
curl http://localhost:5200/api/scan/live-hubspot-deals-001/status
curl http://localhost:5200/api/results/live-hubspot-deals-001/tables
curl "http://localhost:5200/api/results/live-hubspot-deals-001/result?tableName=deals&limit=20&offset=0"
```

## 6. Verify PostgreSQL Records Directly

```bash
docker-compose exec postgres_dev psql -U postgres -d hubspot_deals_data_dev -c \
  "SELECT id, dealname, amount, dealstage, _extracted_at, _scan_id, _tenant_id FROM hubspot_deals_YOUR_PORTAL_ID.deals;"
```

## 7. Run Optional Live Pytest Suite

```bash
export HUBSPOT_ACCESS_TOKEN="YOUR_PRIVATE_APP_TOKEN"
pytest -v -m live
```
