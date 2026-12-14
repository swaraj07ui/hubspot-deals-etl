"""Orchestration service for HubSpot Deals DLT extraction pipelines."""

from datetime import datetime, timezone
import os
import threading
from typing import Any, Dict, List, Optional, Tuple
import dlt
from sqlalchemy import Column, Float, Integer, MetaData, String, Table, Boolean, Text, text
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from loki_logger import get_logger, log_business_event, log_security_event
from models.database import check_database_health, get_db_manager
from models.models import JobStatus
from utils import (
    build_dataset_name,
    build_dlt_env_vars,
    deep_serialize,
    enhance_filters_with_metadata,
    validate_identifier,
)
from .data_source import create_data_source
from .database_service import DatabaseService
from .hubspot_api_service import HubSpotAPIService
from .job_service import JobService


class ExtractionService:
    """Service for orchestrating HubSpot Deals data extraction pipelines using DLT."""

    def __init__(self, config: Dict[str, Any], source_type: str = "hubspot_deals"):
        self.config = config
        self.source_type = source_type
        self.job_service = JobService()
        self.logger = get_logger(__name__)

        self.api_service = HubSpotAPIService(
            base_url=config.get("hubspot_api_base_url", "https://api.hubapi.com"),
            timeout=config.get("hubspot_api_timeout", 30),
            rate_limit=config.get("hubspot_api_rate_limit", 150),
            rate_limit_window=config.get("hubspot_rate_limit_window", 10),
            retry_attempts=config.get("hubspot_retry_attempts", 3),
            retry_delay=config.get("hubspot_retry_delay", 1.0),
        )

        self._setup_dlt_environment()

        self.pipeline_name = config.get("pipeline_name") or f"{source_type}_extraction"
        self.destination = dlt.destinations.postgres()
        self.db_service = DatabaseService(self.pipeline_name, self.destination)
        self._scan_locks_guard = threading.Lock()
        self._scan_locks: Dict[str, threading.Lock] = {}

        self.logger.debug(
            "Extraction service initialized",
            extra={
                "operation": "service_init",
                "source_type": source_type,
                "pipeline_name": self.pipeline_name,
            },
        )

    def _is_sqlite_mode(self) -> bool:
        """Check whether the active database engine is SQLite (testing mode)."""
        try:
            manager = get_db_manager()
            return manager.engine is not None and manager.engine.dialect.name == "sqlite"
        except Exception:
            db_url = self.config.get("database_url", "")
            return str(db_url).startswith("sqlite")

    def _setup_dlt_environment(self):
        """Set DLT environment variables from configuration."""
        try:
            dlt_env_vars = build_dlt_env_vars(self.config)
            for key, value in dlt_env_vars.items():
                if not os.environ.get(key):
                    os.environ[key] = value
        except Exception as exc:
            self.logger.error("Failed to setup DLT environment: %s", exc, exc_info=True)

    def validate_scan_credentials(self, access_token: str) -> Tuple[bool, Optional[int], Optional[str]]:
        """
        Validate HubSpot credentials prior to queueing an extraction job.

        Returns (True, 200, None) if valid; (False, 401/403, msg) when HubSpot explicitly
        rejects credentials; (True, None, None) if transient/5xx error occurs so background
        job execution records the failure state accurately per test guidelines.
        """
        is_valid, status_code, error_msg = self.api_service.check_token_status(access_token)
        if is_valid:
            return True, 200, None
        if status_code in (401, 403):
            return False, 401, error_msg or "Invalid or unauthorized HubSpot access token"
        return True, status_code, error_msg

    def create_source_with_checkpoints(
        self,
        auth_config: Dict[str, Any],
        job_config: Dict[str, Any],
        filters: Dict[str, Any],
        job_id: str,
    ):
        """Create DLT data source resources with checkpointing, pause, and cancel callbacks."""
        resume_from = None
        latest_checkpoint = self.job_service.get_latest_checkpoint(job_id)

        if latest_checkpoint and latest_checkpoint.get("cursor"):
            resume_from = {
                "cursor": latest_checkpoint["cursor"],
                "page_number": latest_checkpoint.get("pageNumber", 0),
                "records_processed": latest_checkpoint.get("recordsProcessed", 0),
            }
            self.logger.info(
                "Resuming from checkpoint",
                extra={
                    "operation": "create_source",
                    "job_id": job_id,
                    "resume_page": resume_from["page_number"],
                },
            )

        def checkpoint_callback(job_id_from_source: str, checkpoint_data: Dict[str, Any]):
            try:
                self.job_service.save_checkpoint(job_id_from_source, checkpoint_data)
                self.job_service.update_job_heartbeat(job_id_from_source)
            except Exception as exc:
                self.logger.warning(
                    "Checkpoint callback failed",
                    extra={"job_id": job_id_from_source, "error": str(exc)},
                )

        def check_cancel_callback(job_id_from_source: str) -> bool:
            try:
                job = self.job_service.get_job(job_id_from_source)
                return bool(job and job.get("status") == JobStatus.CANCELLED.value)
            except Exception:
                return False

        def check_pause_callback(job_id_from_source: str) -> bool:
            try:
                job = self.job_service.get_job(job_id_from_source)
                return bool(job and job.get("status") == JobStatus.PAUSED.value)
            except Exception:
                return False

        enhanced_filters = enhance_filters_with_metadata(
            filters,
            scan_id=job_id,
            organization_id=job_config.get("organizationId"),
        )
        if 'checkpoint_interval' not in enhanced_filters and 'checkpointInterval' not in enhanced_filters:
            enhanced_filters['checkpoint_interval'] = self.config.get('checkpoint_interval', 5)

        return create_data_source(
            job_config=job_config,
            auth_config=auth_config,
            filters=enhanced_filters,
            checkpoint_callback=checkpoint_callback,
            check_cancel_callback=check_cancel_callback,
            check_pause_callback=check_pause_callback,
            resume_from=resume_from,
            api_service=self.api_service,
        )

    def create_scan_job(self, request_config: Dict[str, Any]) -> Dict[str, Any]:
        """Synchronously create a PENDING scan job in the database."""
        return self.job_service.create_job(request_config)

    def _get_scan_lock(self, scan_id: str) -> threading.Lock:
        """Return a per-scan lock to serialize pause/resume and execution transitions."""
        with self._scan_locks_guard:
            if scan_id not in self._scan_locks:
                self._scan_locks[scan_id] = threading.Lock()
            return self._scan_locks[scan_id]

    def run_scan_sync(self, scan_id: str) -> None:
        """Execute setup and DLT pipeline synchronously (intended for ThreadPoolExecutor)."""
        with self._get_scan_lock(scan_id):
            try:
                if not check_database_health().get('healthy'):
                    self.job_service.fail_job(scan_id, "Database is not available")
                    return

                existing_job = self.job_service.get_job(scan_id)
                if not existing_job:
                    self.logger.error("Scan job %s not found for execution", scan_id)
                    return

                if existing_job["status"] == JobStatus.CANCELLED.value:
                    self.logger.info("Scan %s cancelled prior to start", scan_id)
                    return

                if existing_job["status"] == JobStatus.CRASHED.value:
                    self.job_service.update_job_status(scan_id, JobStatus.RESUMING)

                self.job_service.update_job_status(scan_id, JobStatus.RUNNING)
                self.job_service.update_job_heartbeat(scan_id)
                self._execute_scan_sync(scan_id)

            except Exception as exc:
                self.logger.error("Scan setup failed for %s: %s", scan_id, exc, exc_info=True)
                self.job_service.fail_job(
                    scan_id,
                    str(exc),
                    {
                        "error_details": {
                            "error_type": type(exc).__name__,
                            "error_message": str(exc),
                            "failed_at": datetime.now(timezone.utc).isoformat(),
                            "failure_stage": "setup",
                        }
                    },
                )

    async def start_scan(self, request_config: Dict[str, Any]) -> Dict[str, Any]:
        """Compatibility async wrapper that creates and executes a scan."""
        scan_id = request_config.get("scanId", "unknown")
        if not self.job_service.get_job(scan_id):
            self.create_scan_job(request_config)
        self.run_scan_sync(scan_id)
        return {
            "success": True,
            "scanId": scan_id,
            "status": "completed",
            "message": f"{self.source_type} extraction scan processed",
        }

    def _run_sqlite_resources(
        self,
        source_functions: List[Any],
        dataset_name: str,
    ) -> Dict[str, int]:
        """
        Execute DLT resource generators and persist rows into SQLite test tables.

        Allows full end-to-end testing of extraction, transformations, checkpoints,
        pause/resume, and result retrieval without requiring a live PostgreSQL instance.
        """
        manager = get_db_manager()
        safe_dataset = validate_identifier(dataset_name, "dataset_name")
        table_counts: Dict[str, int] = {}
        metadata_obj = MetaData()

        for resource_fn in source_functions:
            resource_name = getattr(resource_fn, "name", None) or resource_fn.__name__.replace("get_", "")
            safe_table = validate_identifier(resource_name, "table_name")
            physical_name = f"{safe_dataset}__{safe_table}"

            rows = list(resource_fn())
            table_counts[safe_table] = len(rows)

            if not rows:
                continue

            # Collect union of keys across rows for schema creation
            all_keys: List[str] = []
            seen_keys = set()
            for row in rows:
                for key in row.keys():
                    if key not in seen_keys:
                        seen_keys.add(key)
                        all_keys.append(key)

            pk_col = "name" if safe_table == "deal_properties" else "id"
            columns = []
            for key in all_keys:
                sample_val = next((r.get(key) for r in rows if r.get(key) is not None), None)
                if key == pk_col:
                    col_type = String(255)
                elif isinstance(sample_val, bool):
                    col_type = Boolean
                elif isinstance(sample_val, int):
                    col_type = Integer
                elif isinstance(sample_val, float):
                    col_type = Float
                else:
                    col_type = Text
                columns.append(Column(key, col_type, primary_key=(key == pk_col)))

            tbl = Table(physical_name, metadata_obj, *columns, extend_existing=True)
            with manager.engine.begin() as conn:
                if safe_table == "deal_properties":
                    conn.execute(text(f'DROP TABLE IF EXISTS "{physical_name}"'))
                metadata_obj.create_all(conn, tables=[tbl])

                # Ensure any new columns exist on existing table during resume
                existing_cols = {
                    row[1] for row in conn.execute(text(f'PRAGMA table_info("{physical_name}")')).fetchall()
                }
                for key in all_keys:
                    if key not in existing_cols:
                        conn.execute(text(f'ALTER TABLE "{physical_name}" ADD COLUMN "{key}" TEXT'))

                for row in rows:
                    normalized_row = {k: row.get(k) for k in all_keys}
                    stmt = sqlite_insert(tbl).values(**normalized_row)
                    update_dict = {k: stmt.excluded[k] for k in all_keys if k != pk_col}
                    if update_dict:
                        stmt = stmt.on_conflict_do_update(index_elements=[pk_col], set_=update_dict)
                    conn.execute(stmt)

        return table_counts

    def _execute_scan_sync(self, job_id: str) -> None:
        """Execute the DLT extraction pipeline for a job."""
        try:
            job = self.job_service.get_job(job_id, decrypt=True)
            if not job:
                self.logger.error("Job not found for execution: %s", job_id)
                return

            job_config = job.get("config") or {}
            auth_config = job_config.get("auth") or {}
            filters = job_config.get("filters") or {}

            enhanced_job_config = {
                "organizationId": job["organizationId"],
                "scanId": job["scanId"],
                **job_config,
            }

            source_functions = self.create_source_with_checkpoints(
                auth_config=auth_config,
                job_config=enhanced_job_config,
                filters=filters,
                job_id=job["scanId"],
            )

            dataset_name = build_dataset_name(job["organizationId"], prefix="hubspot_deals")
            self.job_service.update_job_heartbeat(job_id)

            if self._is_sqlite_mode():
                table_counts = self._run_sqlite_resources(source_functions, dataset_name)
                destination_name = "sqlite"
            else:
                pipeline = dlt.pipeline(
                    pipeline_name=self.pipeline_name,
                    destination=self.destination,
                    dataset_name=dataset_name,
                )
                pipeline.run(source_functions)
                table_counts = {}
                destination_name = "postgres"

            latest_checkpoint = self.job_service.get_latest_checkpoint(job_id)
            checkpoint_phase = (latest_checkpoint or {}).get("phase", "")

            current_job = self.job_service.get_job(job_id)
            if (
                current_job
                and current_job.get("status") in (JobStatus.CANCELLED.value, JobStatus.PAUSED.value)
            ) or checkpoint_phase.startswith(("deals_paused", "deals_cancelled")):
                self.logger.info(
                    "Job %s ended with status=%s phase=%s; skipping completion",
                    job_id,
                    current_job.get("status") if current_job else None,
                    checkpoint_phase,
                )
                return

            if latest_checkpoint and latest_checkpoint.get("recordsProcessed") is not None:
                records_extracted = latest_checkpoint["recordsProcessed"]
            else:
                records_extracted = table_counts.get("deals", 0)

            metadata = {
                "pipeline_name": self.pipeline_name,
                "destination": destination_name,
                "dataset_name": dataset_name,
                "source_type": self.source_type,
                "table_record_counts": table_counts,
                "extraction_summary": {"total_records": records_extracted},
                "completed_at": datetime.now(timezone.utc).isoformat(),
            }

            self.job_service.complete_job(job_id, records_extracted, metadata)
            log_business_event(
                self.logger,
                "scan_completed",
                job_id=job_id,
                records_extracted=records_extracted,
            )

        except Exception as exc:
            self.logger.error("Scan execution failed for %s: %s", job_id, exc, exc_info=True)
            error_metadata = {
                "error_details": {
                    "error_type": type(exc).__name__,
                    "error_message": str(exc),
                    "failed_at": datetime.now(timezone.utc).isoformat(),
                }
            }
            self.job_service.fail_job(job_id, str(exc), error_metadata)
            log_business_event(self.logger, "scan_failed", job_id=job_id, error=str(exc))

    def pause_scan(self, scan_id: str) -> Dict[str, Any]:
        return self.job_service.pause_job(scan_id)

    def prepare_resume_scan(self, scan_id: str) -> Dict[str, Any]:
        """Mark paused/crashed job as resuming after any active paused run finishes exiting."""
        with self._get_scan_lock(scan_id):
            return self.job_service.resume_job(scan_id)

    async def resume_scan(self, scan_id: str) -> Dict[str, Any]:
        result = self.prepare_resume_scan(scan_id)
        if result.get("success"):
            self.run_scan_sync(scan_id)
        return result

    def get_scan_status(self, scan_id: str) -> Optional[Dict[str, Any]]:
        return self.job_service.get_job_status(scan_id)

    def cancel_scan(self, scan_id: str) -> Dict[str, Any]:
        result = self.job_service.cancel_job(scan_id)
        if result.get("success"):
            log_business_event(self.logger, "scan_cancelled", scan_id=scan_id)
        return result

    def list_scans(
        self, organization_id: Optional[str] = None, limit: int = 50, offset: int = 0
    ) -> List[Dict[str, Any]]:
        return self.job_service.list_jobs(organization_id, limit, offset)

    def count_scans(self, organization_id: Optional[str] = None) -> int:
        return self.job_service.count_jobs(organization_id)

    def detect_crashed_jobs(self, timeout_minutes: int = 10) -> List[str]:
        crashed_jobs = self.job_service.detect_crashed_jobs(timeout_minutes)
        return [job.get("scanId") for job in crashed_jobs if job.get("scanId")]

    def cleanup_old_scans(self, days_old: int = 7) -> int:
        result = self.job_service.cleanup_old_jobs(days_old)
        return result.get("deleted_jobs", 0)

    def get_scan_statistics(self, organization_id: Optional[str] = None) -> Dict[str, Any]:
        return self.job_service.get_job_statistics(organization_id)

    def get_scan_results(
        self, scan_id: str, table_name: str = "deals", limit: int = 100, offset: int = 0
    ) -> Dict[str, Any]:
        """Get paginated results for a completed scan."""
        job = self.job_service.get_job(scan_id)
        if not job:
            return {"success": False, "error_type": "not_found", "message": "Scan not found"}

        if job["status"] != JobStatus.COMPLETED.value:
            return {
                "success": False,
                "error_type": "invalid_state",
                "message": f"Scan not completed. Current status: {job['status']}",
            }

        metadata = job.get("metadata") or {}
        dataset_name = metadata.get("dataset_name") or build_dataset_name(job["organizationId"], prefix="hubspot_deals")

        result = self.db_service.get_scan_data(dataset_name, table_name, limit, offset)
        if result.get("success"):
            result["data"]["scanId"] = scan_id
            result["data"] = deep_serialize(result["data"])
        elif "not found" in (result.get("message") or "").lower():
            result["error_type"] = "not_found"
        return result

    def get_available_tables(self, scan_id: str) -> Dict[str, Any]:
        """Get available tables for a completed scan."""
        job = self.job_service.get_job(scan_id)
        if not job:
            return {"success": False, "error_type": "not_found", "message": "Scan not found"}

        if job["status"] != JobStatus.COMPLETED.value:
            return {
                "success": False,
                "error_type": "invalid_state",
                "message": f"Scan not completed. Current status: {job['status']}",
            }

        metadata = job.get("metadata") or {}
        dataset_name = metadata.get("dataset_name") or build_dataset_name(job["organizationId"], prefix="hubspot_deals")
        table_info = metadata.get("table_record_counts", {})
        tables = self.db_service.get_tables_with_counts(dataset_name, table_info)

        return {
            "success": True,
            "data": deep_serialize({
                "scanId": scan_id,
                "datasetName": dataset_name,
                "tables": tables,
                "totalTables": len(tables),
            }),
        }

    def get_pipeline_info(self) -> Dict[str, Any]:
        """Get DLT pipeline configuration and database health."""
        db_health = check_database_health()
        destination_type = "sqlite" if self._is_sqlite_mode() else "postgres"
        return deep_serialize({
            "pipeline_name": self.pipeline_name,
            "destination_type": destination_type,
            "source_type": self.source_type,
            "uses_api_service": True,
            "database_health": bool(db_health.get("healthy")),
            "supports_checkpoints": True,
        })

    def remove_scan(self, scan_id: str) -> Dict[str, Any]:
        """Remove scan metadata and associated extracted records."""
        job = self.job_service.get_job(scan_id)
        if not job:
            return {"success": False, "error_type": "not_found", "message": "Scan not found"}

        if job["status"] in [JobStatus.RUNNING.value, JobStatus.PENDING.value]:
            return {
                "success": False,
                "error_type": "invalid_state",
                "message": "Cannot remove active scan. Please cancel first.",
            }

        metadata = job.get("metadata") or {}
        dataset_name = metadata.get("dataset_name") or build_dataset_name(job["organizationId"], prefix="hubspot_deals")
        records_removed = self.db_service.remove_dataset_tables(dataset_name, scan_id)
        removed = self.job_service.remove_job(scan_id)

        if removed:
            return {
                "success": True,
                "message": f"Scan {scan_id} successfully removed",
                "data": {
                    "scanId": scan_id,
                    "tablesRemoved": records_removed,
                    "metadataRemoved": True,
                },
            }
        return {"success": False, "message": "Failed to remove scan metadata"}

    def get_service_statistics(self) -> Dict[str, Any]:
        """Get comprehensive service statistics."""
        job_stats = self.job_service.get_job_statistics()
        db_info = self.db_service.get_database_info()
        return deep_serialize({
            "service": {
                "name": "hubspot_deals_extraction_service",
                "source_type": self.source_type,
                "uptime": datetime.now(timezone.utc).isoformat(),
            },
            "jobs": job_stats,
            "database": db_info,
            "performance": {
                "total_records_extracted": job_stats.get("total_records_extracted", 0),
            },
        })
