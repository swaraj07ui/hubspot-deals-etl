# HubSpot Deals DLT Service - Database Schema Documentation

This document defines the PostgreSQL database schema for the **HubSpot Deals DLT Extraction Service** (`hubspot_deals`), covering job orchestration tables, extracted HubSpot deal tables, type mappings, performance indexes, and multi-tenant isolation.

---

## Overview

The PostgreSQL persistence layer consists of two logical groups:

1. **Control / Orchestration Tables (in default `public` / service schema)**:
   - **`jobs`** (`Job` model) — Tracks extraction scan lifecycle, encrypted auth config, filters, heartbeats, record counts, and status transitions.
   - **`job_checkpoints`** (`JobCheckpoint` model) — Persists cursor-based pagination checkpoints for pause/resume and crash recovery.
2. **Extracted Tenant Data Tables (isolated per tenant schema `hubspot_deals_<organization_id>`)**:
   - **`deals`** — Flattened, strongly typed HubSpot deal records with ETL metadata (`_extracted_at`, `_scan_id`, `_tenant_id`) and DLT tracking fields.
   - **`deal_properties`** — HubSpot deal property schema definitions extracted from `/crm/v3/properties/deals`.

---

## HubSpot to PostgreSQL Data Type Mapping

| HubSpot Property Type | HubSpot Field Examples | PostgreSQL Data Type | Transformation Rule |
|---|---|---|---|
| `string` (short identifier / stage) | `id`, `dealname`, `dealstage`, `pipeline`, `dealtype` | `VARCHAR(255)` | Trimmed string; `""` normalized to `NULL` if empty optional field |
| `string` (long text) | `description`, `closed_lost_reason`, `closed_won_reason` | `TEXT` | Preserved UTF-8 string |
| `number` (currency / decimal) | `amount`, `hs_forecast_amount`, `hs_projected_amount`, `hs_closed_amount` | `NUMERIC(18, 2)` | Parsed to `float`/`Decimal`; empty string `""` -> `NULL` |
| `number` (probability / float) | `hs_deal_stage_probability`, `hs_forecast_probability`, `days_to_close` | `DOUBLE PRECISION` | Parsed to `float`; empty string `""` -> `NULL` |
| `number` (integer counts / IDs) | `num_associated_contacts`, `num_notes`, `num_contacted_notes` | `INTEGER` | Parsed to `int`; empty string `""` -> `NULL` |
| `datetime` / `date` | `createdate`, `closedate`, `hs_lastmodifieddate`, `created_at`, `updated_at` | `TIMESTAMPTZ` | Parsed from ISO-8601 (`Z`/offset) or HubSpot epoch milliseconds to UTC ISO-8601 |
| `bool` | `archived`, `hs_is_closed`, `hs_is_closed_won`, `hs_is_deal_split` | `BOOLEAN` | `"true"` / `True` -> `TRUE`, `"false"` / `False` -> `FALSE`, `""` -> `NULL` |
| `enumeration` | `deal_currency_code`, `hs_priority`, `hubspot_owner_id`, `hs_analytics_source` | `VARCHAR(100)` | String enumeration value |
| `json` / `array` | `raw_properties`, `associations` | `JSONB` | JSON serialized dictionary/array |

---

## Table Schemas & DDL Statements

### 1. Control Tables (`jobs` and `job_checkpoints`)

```sql
CREATE TABLE IF NOT EXISTS jobs (
    id VARCHAR(255) PRIMARY KEY,
    "organizationId" VARCHAR(255) NOT NULL,
    type VARCHAR(50) NOT NULL DEFAULT 'deal',
    status VARCHAR(50) NOT NULL DEFAULT 'pending',
    "startTime" TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    "endTime" TIMESTAMPTZ NULL,
    "lastHeartbeat" TIMESTAMPTZ NULL,
    "recordsExtracted" INTEGER DEFAULT 0,
    "errorMessage" TEXT NULL,
    config JSONB NULL,
    job_metadata JSONB NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_organization ON jobs ("organizationId");
CREATE INDEX IF NOT EXISTS idx_jobs_status_start ON jobs (status, "startTime" DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_heartbeat ON jobs (status, "lastHeartbeat");

CREATE TABLE IF NOT EXISTS job_checkpoints (
    id SERIAL PRIMARY KEY,
    job_id VARCHAR(255) NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    "createdAt" TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    phase VARCHAR(50) NOT NULL,
    "recordsProcessed" INTEGER DEFAULT 0,
    "totalEstimated" INTEGER NULL,
    cursor VARCHAR(500) NULL,
    "pageNumber" INTEGER DEFAULT 0,
    "batchSize" INTEGER DEFAULT 100,
    "lastProcessedId" VARCHAR(255) NULL,
    "lastProcessedTimestamp" TIMESTAMPTZ NULL,
    checkpoint_data JSONB NULL
);

CREATE INDEX IF NOT EXISTS idx_job_checkpoints_job_created
    ON job_checkpoints (job_id, "createdAt" DESC);
```

### 2. Extracted Deals Table (`<tenant_schema>.deals`)

Each tenant schema (e.g., `hubspot_deals_org_12345`) stores normalized deals with mandatory ETL metadata columns (`_extracted_at`, `_scan_id`, `_tenant_id`) and DLT lineage columns (`_dlt_load_id`, `_dlt_id`):

```sql
CREATE SCHEMA IF NOT EXISTS hubspot_deals_org_12345;

CREATE TABLE IF NOT EXISTS hubspot_deals_org_12345.deals (
    -- HubSpot Primary Key & Timestamps
    id VARCHAR(64) PRIMARY KEY,
    hs_object_id VARCHAR(64),
    created_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ,
    archived BOOLEAN NOT NULL DEFAULT FALSE,

    -- Core Deal Fields
    dealname VARCHAR(512),
    amount NUMERIC(18, 2),
    deal_currency_code VARCHAR(16),
    dealstage VARCHAR(128),
    pipeline VARCHAR(128),
    dealtype VARCHAR(128),
    description TEXT,
    hs_priority VARCHAR(64),
    hs_next_step TEXT,

    -- Business Lifecycle Dates & Metrics
    closedate TIMESTAMPTZ,
    createdate TIMESTAMPTZ,
    hs_lastmodifieddate TIMESTAMPTZ,
    days_to_close DOUBLE PRECISION,
    hs_deal_stage_probability DOUBLE PRECISION,
    hs_forecast_amount NUMERIC(18, 2),
    hs_forecast_probability DOUBLE PRECISION,
    hs_projected_amount NUMERIC(18, 2),
    hs_closed_amount NUMERIC(18, 2),
    hs_is_closed BOOLEAN,
    hs_is_closed_won BOOLEAN,
    closed_won_reason TEXT,
    closed_lost_reason TEXT,

    -- Ownership & Engagement Fields
    hubspot_owner_id VARCHAR(64),
    hubspot_team_id VARCHAR(64),
    hs_created_by_user_id VARCHAR(64),
    hs_updated_by_user_id VARCHAR(64),
    num_associated_contacts INTEGER,
    num_contacted_notes INTEGER,
    num_notes INTEGER,
    notes_last_updated TIMESTAMPTZ,
    notes_last_contacted TIMESTAMPTZ,
    hs_analytics_source VARCHAR(128),

    -- Full Raw / Custom Properties Snapshot
    raw_properties JSONB,

    -- Mandatory ETL Metadata Fields
    _extracted_at TIMESTAMPTZ NOT NULL,
    _scan_id VARCHAR(255) NOT NULL,
    _tenant_id VARCHAR(255) NOT NULL,
    _page_number INTEGER,
    _source_service VARCHAR(64) NOT NULL DEFAULT 'hubspot_deals',

    -- DLT System Metadata
    _dlt_load_id VARCHAR(64),
    _dlt_id VARCHAR(128)
);
```

### 3. Deal Properties Metadata Table (`<tenant_schema>.deal_properties`)

```sql
CREATE TABLE IF NOT EXISTS hubspot_deals_org_12345.deal_properties (
    name VARCHAR(255) PRIMARY KEY,
    label VARCHAR(255),
    type VARCHAR(64),
    field_type VARCHAR(64),
    group_name VARCHAR(128),
    description TEXT,
    calculated BOOLEAN,
    external_options BOOLEAN,
    has_unique_value BOOLEAN,
    hidden BOOLEAN,
    hubspot_defined BOOLEAN,
    options JSONB,

    -- ETL Metadata Fields
    _extracted_at TIMESTAMPTZ NOT NULL,
    _scan_id VARCHAR(255) NOT NULL,
    _tenant_id VARCHAR(255) NOT NULL,
    _extraction_type VARCHAR(64) NOT NULL DEFAULT 'deal_property',

    -- DLT System Metadata
    _dlt_load_id VARCHAR(64),
    _dlt_id VARCHAR(128)
);
```

---

## Performance Indexing Strategy

Indexes target tenant isolation, date-range reporting, stage funnel analytics, and scan management:

```sql
-- Tenant isolation and multi-tenant filtering
CREATE INDEX IF NOT EXISTS idx_deals_tenant_id
    ON hubspot_deals_org_12345.deals (_tenant_id);

-- Scan-level lookup and cleanup/deletion (used by DELETE /scan/{scan_id}/remove)
CREATE INDEX IF NOT EXISTS idx_deals_scan_id
    ON hubspot_deals_org_12345.deals (_scan_id);

-- Stage and pipeline funnel queries
CREATE INDEX IF NOT EXISTS idx_deals_tenant_stage
    ON hubspot_deals_org_12345.deals (_tenant_id, dealstage, pipeline);

-- Date-based filtering and incremental sync queries
CREATE INDEX IF NOT EXISTS idx_deals_tenant_closedate
    ON hubspot_deals_org_12345.deals (_tenant_id, closedate);

CREATE INDEX IF NOT EXISTS idx_deals_createdate
    ON hubspot_deals_org_12345.deals (createdate);

CREATE INDEX IF NOT EXISTS idx_deals_lastmodified
    ON hubspot_deals_org_12345.deals (hs_lastmodifieddate);

-- Extraction ordering used by paginated results API
CREATE INDEX IF NOT EXISTS idx_deals_extracted_at_id
    ON hubspot_deals_org_12345.deals (_extracted_at DESC, id);

-- Owner and amount analytics
CREATE INDEX IF NOT EXISTS idx_deals_owner_amount
    ON hubspot_deals_org_12345.deals (hubspot_owner_id, amount);
```

---

## Multi-Tenant Data Isolation Plan

The service enforces **two layers of tenant isolation**:

1. **Schema-Level Isolation (DLT Dataset Naming)**:
   - Every scan specifies `organizationId` (e.g., HubSpot Portal ID or internal tenant ID).
   - `build_dataset_name(organization_id, prefix="hubspot_deals")` maps `organizationId` to a sanitized PostgreSQL schema: `hubspot_deals_<sanitized_org_id>`.
   - Tenant A (`hubspot_deals_org_1001`) and Tenant B (`hubspot_deals_org_2002`) never share physical tables, completely preventing cross-tenant schema pollution or accidental data leaks.
2. **Row-Level Tenant Tagging (`_tenant_id` & `_scan_id`)**:
   - Every record written by DLT includes `_tenant_id` (matching `organizationId`) and `_scan_id`.
   - `DELETE /api/scan/{scan_id}/remove` removes records scoped strictly to `WHERE _scan_id = :scan_id` inside that tenant's schema, leaving other scans and tenants untouched.
   - Encrypted credentials (`auth.accessToken`) are stored per job via Fernet (`PBKDF2HMAC` + AES-128-CBC/HMAC) in `jobs.config` and decrypted only in memory during active extraction.
3. **Optional PostgreSQL Row-Level Security (RLS)** for shared reporting views:
   ```sql
   ALTER TABLE deals ENABLE ROW LEVEL SECURITY;
   CREATE POLICY tenant_isolation_policy ON deals
       USING (_tenant_id = current_setting('app.current_tenant_id', true));
   ```

---

## Common Verification & Analytical Queries

```sql
-- Verify extracted test deals and metadata
SELECT
    id,
    dealname,
    amount,
    dealstage,
    dealtype,
    closedate,
    _extracted_at,
    _scan_id,
    _tenant_id
FROM hubspot_deals_org_12345.deals
ORDER BY amount DESC;

-- Pipeline summary by stage
SELECT
    dealstage,
    COUNT(*) AS deal_count,
    SUM(amount) AS total_value
FROM hubspot_deals_org_12345.deals
WHERE _tenant_id = 'org-12345'
GROUP BY dealstage
ORDER BY total_value DESC;
```
