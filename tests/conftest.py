"""Shared pytest fixtures for Seeded, E2E, Unit, and Edge-Case tests."""

from datetime import datetime, timedelta, timezone
import json
import os
os.environ.setdefault("FLASK_ENV", "testing")
import pytest
from sqlalchemy import Boolean, Column, Float, Integer, MetaData, String, Table, Text

from app import create_app
from config import TestingConfig
from models.database import close_database, get_db_manager, get_db_session_scope
from models.models import Job, JobCheckpoint, JobStatus
from utils import build_dataset_name


SAMPLE_5_DEALS = [
    {
        "id": "100001",
        "createdAt": "2026-01-10T09:00:00.000Z",
        "updatedAt": "2026-01-12T10:00:00.000Z",
        "archived": False,
        "properties": {
            "hs_object_id": "100001",
            "dealname": "Starter Package - Acme SMB",
            "amount": "5000",
            "dealstage": "qualifiedtobuy",
            "pipeline": "default",
            "dealtype": "newbusiness",
            "closedate": "2026-03-15T17:00:00.000Z",
            "createdate": "2026-01-10T09:00:00.000Z",
            "hs_lastmodifieddate": "2026-01-12T10:00:00.000Z",
            "description": "Entry level analytics package for Acme SMB",
            "hs_is_closed": "false",
            "hs_is_closed_won": "false",
            "num_associated_contacts": "2",
        },
    },
    {
        "id": "100002",
        "createdAt": "2026-01-15T11:30:00.000Z",
        "updatedAt": "2026-01-18T14:00:00.000Z",
        "archived": False,
        "properties": {
            "hs_object_id": "100002",
            "dealname": "Mid-Market Expansion - Beta Corp",
            "amount": "25000",
            "dealstage": "presentationscheduled",
            "pipeline": "default",
            "dealtype": "existingbusiness",
            "closedate": "2026-04-30T17:00:00.000Z",
            "createdate": "2026-01-15T11:30:00.000Z",
            "hs_lastmodifieddate": "2026-01-18T14:00:00.000Z",
            "description": "Mid-market platform expansion with presentation scheduled",
            "hs_is_closed": "false",
            "hs_is_closed_won": "false",
            "num_associated_contacts": "4",
        },
    },
    {
        "id": "100003",
        "createdAt": "2026-01-20T08:15:00.000Z",
        "updatedAt": "2026-02-01T16:45:00.000Z",
        "archived": False,
        "properties": {
            "hs_object_id": "100003",
            "dealname": "Annual Growth License - Gamma Inc",
            "amount": "50000",
            "dealstage": "closedwon",
            "pipeline": "default",
            "dealtype": "newbusiness",
            "closedate": "2026-02-01T16:45:00.000Z",
            "createdate": "2026-01-20T08:15:00.000Z",
            "hs_lastmodifieddate": "2026-02-01T16:45:00.000Z",
            "description": "Signed annual enterprise analytics license",
            "hs_is_closed": "true",
            "hs_is_closed_won": "true",
            "num_associated_contacts": "5",
        },
    },
    {
        "id": "100004",
        "createdAt": "2026-01-25T13:00:00.000Z",
        "updatedAt": "2026-02-05T09:20:00.000Z",
        "archived": False,
        "properties": {
            "hs_object_id": "100004",
            "dealname": "Enterprise Suite - Delta Systems",
            "amount": "75000",
            "dealstage": "closedlost",
            "pipeline": "default",
            "dealtype": "newbusiness",
            "closedate": "2026-02-05T09:20:00.000Z",
            "createdate": "2026-01-25T13:00:00.000Z",
            "hs_lastmodifieddate": "2026-02-05T09:20:00.000Z",
            "description": "Budget deferred to next fiscal year",
            "hs_is_closed": "true",
            "hs_is_closed_won": "false",
            "num_associated_contacts": "3",
        },
    },
    {
        "id": "100005",
        "createdAt": "2026-02-01T10:00:00.000Z",
        "updatedAt": "2026-02-10T18:00:00.000Z",
        "archived": False,
        "properties": {
            "hs_object_id": "100005",
            "dealname": "Global Multi-Year Contract - Omega Holdings",
            "amount": "100000",
            "dealstage": "closedwon",
            "pipeline": "default",
            "dealtype": "existingbusiness",
            "closedate": "2026-02-10T18:00:00.000Z",
            "createdate": "2026-02-01T10:00:00.000Z",
            "hs_lastmodifieddate": "2026-02-10T18:00:00.000Z",
            "description": "Multi-year global HubSpot DLT analytics deployment",
            "hs_is_closed": "true",
            "hs_is_closed_won": "true",
            "num_associated_contacts": "8",
        },
    },
]

SAMPLE_DEAL_PROPERTIES = [
    {
        "name": "dealname",
        "label": "Deal Name",
        "type": "string",
        "fieldType": "text",
        "groupName": "dealinformation",
        "description": "The name you have given this deal.",
        "options": [],
    },
    {
        "name": "amount",
        "label": "Amount",
        "type": "number",
        "fieldType": "number",
        "groupName": "dealinformation",
        "description": "The total amount of the deal.",
        "options": [],
    },
    {
        "name": "dealstage",
        "label": "Deal Stage",
        "type": "enumeration",
        "fieldType": "select",
        "groupName": "dealinformation",
        "description": "The stage of the deal.",
        "options": [],
    },
]


@pytest.fixture
def app(tmp_path, monkeypatch):
    """Create a Flask test app backed by an isolated SQLite database."""
    db_file = tmp_path / "test_hubspot_deals.db"
    monkeypatch.setenv("FLASK_ENV", "testing")
    monkeypatch.setattr(TestingConfig, "DATABASE_URL", f"sqlite:///{db_file}")

    flask_app = create_app("testing")
    yield flask_app
    close_database()


@pytest.fixture
def client(app):
    """Flask test client."""
    return app.test_client()


@pytest.fixture
def extraction_service(app):
    """Access the active ExtractionService bound to the test app."""
    return app.extensions["extraction_service"]


@pytest.fixture
def seed_deals_table(app):
    """Helper fixture to create and populate seeded SQLite deal records."""
    def _seed(scan_id: str, organization_id: str, records: list):
        dataset_name = build_dataset_name(organization_id, prefix="hubspot_deals")
        physical_table = f"{dataset_name}__deals"
        manager = get_db_manager()
        metadata = MetaData()
        tbl = Table(
            physical_table,
            metadata,
            Column("id", String(255), primary_key=True),
            Column("dealname", String(255)),
            Column("amount", Float),
            Column("dealstage", String(128)),
            Column("pipeline", String(128)),
            Column("dealtype", String(128)),
            Column("closedate", String(64)),
            Column("createdate", String(64)),
            Column("description", Text),
            Column("hs_is_closed", Boolean),
            Column("hs_is_closed_won", Boolean),
            Column("num_associated_contacts", Integer),
            Column("_extracted_at", String(64)),
            Column("_scan_id", String(255)),
            Column("_tenant_id", String(255)),
        )
        with manager.engine.begin() as conn:
            metadata.create_all(conn, tables=[tbl])
            for row in records:
                conn.execute(
                    tbl.insert().values(
                        id=str(row["id"]),
                        dealname=row.get("dealname"),
                        amount=row.get("amount"),
                        dealstage=row.get("dealstage"),
                        pipeline=row.get("pipeline", "default"),
                        dealtype=row.get("dealtype", "newbusiness"),
                        closedate=row.get("closedate"),
                        createdate=row.get("createdate"),
                        description=row.get("description"),
                        hs_is_closed=row.get("hs_is_closed", False),
                        hs_is_closed_won=row.get("hs_is_closed_won", False),
                        num_associated_contacts=row.get("num_associated_contacts", 1),
                        _extracted_at=row.get("_extracted_at", datetime.now(timezone.utc).isoformat()),
                        _scan_id=scan_id,
                        _tenant_id=organization_id,
                    )
                )
        return dataset_name

    return _seed


@pytest.fixture
def seed_job(app):
    """Helper fixture to insert seeded Job and optional JobCheckpoint records."""
    def _seed(
        scan_id: str,
        organization_id: str = "org-seeded-1",
        status: JobStatus = JobStatus.PENDING,
        records_extracted: int = 0,
        hours_ago: int = 1,
        metadata: dict = None,
        checkpoint_cursor: str = None,
        error_message: str = None,
    ):
        now = datetime.now(timezone.utc)
        start_time = now - timedelta(hours=hours_ago)
        end_time = (
            start_time + timedelta(seconds=12)
            if status in (JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED)
            else None
        )
        dataset_name = build_dataset_name(organization_id, prefix="hubspot_deals")
        job_meta = metadata if metadata is not None else {
            "dataset_name": dataset_name,
            "pipeline_name": "hubspot_deals_extraction",
            "source_type": "hubspot_deals",
        }
        with get_db_session_scope() as db:
            job = Job(
                id=scan_id,
                organizationId=organization_id,
                type="deal",
                status=status.value,
                startTime=start_time,
                endTime=end_time,
                lastHeartbeat=now,
                recordsExtracted=records_extracted,
                errorMessage=error_message,
                config={"auth": {"configured": True}, "filters": {}, "type": ["deal"]},
                job_metadata=job_meta,
            )
            db.add(job)
            if checkpoint_cursor is not None or status == JobStatus.COMPLETED:
                cp = JobCheckpoint(
                    job_id=scan_id,
                    phase="deals_completed" if status == JobStatus.COMPLETED else "deals",
                    recordsProcessed=records_extracted,
                    cursor=checkpoint_cursor,
                    pageNumber=1,
                    batchSize=100,
                    checkpoint_data={"service": "hubspot_deals"},
                )
                db.add(cp)
        return scan_id

    return _seed
