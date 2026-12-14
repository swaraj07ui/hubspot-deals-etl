# Test Results & Verification Artifacts

This directory stores verification evidence and test execution logs for the **HubSpot Deals DLT Extraction Service**.

## Contents

- [`pytest-report.txt`](pytest-report.txt): Full automated pytest output covering unit, seeded data, simulated E2E, checkpoint pause/resume, and edge-case tests (`TEST-GUIDELINES-V1.md`).
- [`pytest-live-report.txt`](pytest-live-report.txt): Live HubSpot API pytest run (`pytest -v -m live`) verifying real extraction against HubSpot portal `248363829`.
- [`live-extraction-report.json`](live-extraction-report.json): Complete redacted end-to-end live API & database verification report from `http://localhost:5200` (health check, scan lifecycle, 3-page cursor pagination & checkpoints, 208 deal properties, and all 5 extracted test deals).
- [`hubspot-test-deals.json`](hubspot-test-deals.json): Portal metadata (`248363829`) and all 5 test deal IDs created in HubSpot CRM.
- [`local-server-smoke-check.txt`](local-server-smoke-check.txt): Verified HTTP `200` checks for `/health`, `/docs/`, `/api/swagger.json`, and `/api/pipeline/info` on port `5200`.
- [`live-verification-checklist.md`](live-verification-checklist.md): Commands for Docker Compose + PostgreSQL validation once Docker Desktop is installed.

## Notes on Deviations Observed During Testing
- **HubSpot Service Keys vs. Legacy Private Apps**: In HubSpot portal `248363829` (`na2`), navigating to Private Apps redirected to Legacy Apps with HubSpot's notice that legacy private apps are disabled on new accounts and replaced by **Service Keys** / project-based apps. A **Service Key** (`DLT Deals Extractor`, ID `66763680`, scopes `crm.objects.deals.read`, `crm.schemas.deals.read`) was generated and verified to authenticate identically via `Authorization: Bearer pat-na2-...`.
- **Database Environment**: Local live verification ran against SQLite (`local_dev.db`) because Docker Desktop and PostgreSQL are not installed on the local Windows host. PostgreSQL schema/DDL and DLT `postgres` destination support remain ready in `docker-compose.yml` and `services/extraction_service.py`.
