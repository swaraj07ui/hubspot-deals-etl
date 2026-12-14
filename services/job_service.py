"""Job lifecycle and checkpoint management service."""

from datetime import datetime, timedelta, timezone
import json
from typing import Any, Dict, List, Optional
from sqlalchemy.sql import func

from encrypter import Encrypter
from loki_logger import get_logger, log_business_event, log_security_event
from models.database import get_db_session_scope
from models.models import Job, JobCheckpoint, JobStatus
from utils import calculate_duration, deep_serialize


class JobService:
    """Service for managing extraction job lifecycle and checkpoints."""

    def __init__(self):
        self.logger = get_logger(__name__)
        self.encrypter = Encrypter()

    def create_job(self, request_config: Dict[str, Any]) -> Dict[str, Any]:
        """Create a new extraction job with encrypted auth config."""
        try:
            with get_db_session_scope() as db:
                job = Job.from_request_data(request_config)
                auth = request_config.get("auth")
                encrypted_auth = self.encrypter.encrypt(auth)
                job.config = {
                    **(job.config or {}),
                    "auth": encrypted_auth,
                }
                job.status = JobStatus.PENDING.value
                db.add(job)
                db.flush()

                job_dict = job.to_dict(sanitize_auth=True)
                self.logger.info(
                    "Job created",
                    extra={
                        "operation": "create_job",
                        "job_id": job.id,
                        "organization_id": job.organizationId,
                        "job_type": job.type,
                    },
                )
                log_business_event(
                    self.logger,
                    "job_created",
                    job_id=job.id,
                    organization_id=job.organizationId,
                )
                return deep_serialize(job_dict)
        except Exception as exc:
            self.logger.error(
                "Failed to create job",
                extra={"operation": "create_job", "error": str(exc)},
                exc_info=True,
            )
            raise

    def get_job(self, job_id: str, decrypt: bool = False) -> Optional[Dict[str, Any]]:
        """Retrieve a job by scanId; optionally decrypt auth credentials for execution."""
        try:
            with get_db_session_scope() as db:
                job = db.query(Job).filter(Job.id == job_id).first()
                if not job:
                    return None

                job_dict = job.to_dict(sanitize_auth=not decrypt)
                if decrypt and isinstance(job_dict.get("config"), dict) and job_dict["config"].get("auth"):
                    try:
                        job_dict["config"]["auth"] = self.encrypter.decrypt(job_dict["config"]["auth"])
                    except Exception as exc:
                        self.logger.error(
                            "Failed to decrypt job auth",
                            extra={"operation": "get_job", "job_id": job_id, "error": str(exc)},
                        )
                return job_dict
        except Exception as exc:
            self.logger.error(
                "Error retrieving job",
                extra={"operation": "get_job", "job_id": job_id, "error": str(exc)},
            )
            return None

    def update_job_status(
        self, job_id: str, status: JobStatus, **kwargs
    ) -> Optional[Dict[str, Any]]:
        """Update job status and optional fields."""
        try:
            with get_db_session_scope() as db:
                job = db.query(Job).filter(Job.id == job_id).first()
                if not job:
                    return None

                old_status = job.status
                job.status = status.value

                for field, value in kwargs.items():
                    if field == "metadata":
                        setattr(job, "job_metadata", value)
                    elif hasattr(job, field):
                        setattr(job, field, value)

                db.flush()
                self.logger.info(
                    "Job status updated",
                    extra={
                        "operation": "update_job_status",
                        "job_id": job_id,
                        "old_status": old_status,
                        "new_status": status.value,
                    },
                )
                return deep_serialize(job.to_dict(sanitize_auth=True))
        except Exception as exc:
            self.logger.error(
                "Failed to update job status",
                extra={"operation": "update_job_status", "job_id": job_id, "error": str(exc)},
                exc_info=True,
            )
            return None

    def update_job_heartbeat(self, job_id: str) -> Optional[Dict[str, Any]]:
        """Update job heartbeat timestamp."""
        try:
            with get_db_session_scope() as db:
                job = db.query(Job).filter(Job.id == job_id).first()
                if not job:
                    return None
                job.lastHeartbeat = func.now()
                db.flush()
                return deep_serialize(job.to_dict(sanitize_auth=True))
        except Exception as exc:
            self.logger.warning("Failed to update heartbeat: %s", exc)
            return None

    def complete_job(
        self, job_id: str, records_extracted: int, metadata: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Mark job as completed with extracted count and metadata."""
        result = self.update_job_status(
            job_id,
            JobStatus.COMPLETED,
            endTime=func.now(),
            recordsExtracted=records_extracted,
            metadata=deep_serialize(metadata),
        )
        if result:
            log_business_event(
                self.logger,
                "job_completed",
                job_id=job_id,
                records_extracted=records_extracted,
            )
        return result

    def fail_job(
        self, job_id: str, error_message: str, metadata: Optional[Dict[str, Any]] = None
    ) -> Optional[Dict[str, Any]]:
        """Mark job as failed with error message and optional diagnostic metadata."""
        result = self.update_job_status(
            job_id,
            JobStatus.FAILED,
            endTime=func.now(),
            errorMessage=error_message,
            metadata=deep_serialize(metadata or {}),
        )
        if result:
            log_business_event(
                self.logger, "job_failed", job_id=job_id, error_message=error_message
            )
        return result

    def cancel_job(self, job_id: str) -> Dict[str, Any]:
        """Cancel a pending, running, paused, or resuming job."""
        try:
            with get_db_session_scope() as db:
                job = db.query(Job).filter(Job.id == job_id).first()
                if not job:
                    return {
                        "success": False,
                        "error_type": "not_found",
                        "message": f"Job not found: {job_id}",
                    }

                if job.status in [
                    JobStatus.COMPLETED.value,
                    JobStatus.FAILED.value,
                    JobStatus.CANCELLED.value,
                ]:
                    return {
                        "success": False,
                        "error_type": "invalid_state",
                        "message": f"Cannot cancel job with status: {job.status}",
                    }

                job.status = JobStatus.CANCELLED.value
                job.endTime = func.now()
                existing_metadata = job.job_metadata if isinstance(job.job_metadata, dict) else {}
                job.job_metadata = deep_serialize({
                    **existing_metadata,
                    "cancelled_at": datetime.now(timezone.utc).isoformat(),
                })
                db.flush()

                log_business_event(self.logger, "job_cancelled", job_id=job_id)
                return deep_serialize({
                    "success": True,
                    "scanId": job_id,
                    "status": job.status,
                    "message": "Job cancelled successfully",
                })
        except Exception as exc:
            self.logger.error("Error cancelling job %s: %s", job_id, exc, exc_info=True)
            return {"success": False, "message": f"Failed to cancel job: {exc}"}

    def pause_job(self, job_id: str) -> Dict[str, Any]:
        """Pause a running or pending job."""
        try:
            with get_db_session_scope() as db:
                job = db.query(Job).filter(Job.id == job_id).first()
                if not job:
                    return {
                        "success": False,
                        "error_type": "not_found",
                        "message": f"Job not found: {job_id}",
                    }

                current_status = job.status
                if current_status not in [JobStatus.RUNNING.value, JobStatus.PENDING.value]:
                    return {
                        "success": False,
                        "error_type": "invalid_state",
                        "message": f"Cannot pause job with status: {current_status}. Only running or pending jobs can be paused.",
                    }

                job.status = JobStatus.PAUSED.value
                pause_metadata = {
                    "paused_at": datetime.now(timezone.utc).isoformat(),
                    "paused_from_status": current_status,
                    "pause_reason": "user_requested",
                }
                existing_metadata = job.job_metadata or {}
                if isinstance(existing_metadata, str):
                    try:
                        existing_metadata = json.loads(existing_metadata)
                    except ValueError:
                        existing_metadata = {}
                existing_metadata.update(pause_metadata)
                job.job_metadata = deep_serialize(existing_metadata)
                db.flush()

                latest_checkpoint = self.get_latest_checkpoint(job_id)
                progress_info = {}
                if latest_checkpoint:
                    progress_info = {
                        "recordsProcessed": latest_checkpoint.get("recordsProcessed", 0),
                        "currentPage": latest_checkpoint.get("pageNumber", 0),
                        "phase": latest_checkpoint.get("phase", "unknown"),
                        "progressPercentage": latest_checkpoint.get("progress_percentage"),
                    }

                log_business_event(
                    self.logger,
                    "job_paused",
                    job_id=job_id,
                    previous_status=current_status,
                )
                return deep_serialize({
                    "success": True,
                    "scanId": job_id,
                    "message": f"Job {job_id} has been paused successfully",
                    "data": {
                        "scanId": job_id,
                        "previousStatus": current_status,
                        "currentStatus": JobStatus.PAUSED.value,
                        "pausedAt": pause_metadata["paused_at"],
                        "progress": progress_info,
                    },
                })
        except Exception as exc:
            self.logger.error("Error pausing job %s: %s", job_id, exc, exc_info=True)
            return {"success": False, "message": f"Failed to pause job: {exc}"}

    def get_job_status(self, job_id: str) -> Optional[Dict[str, Any]]:
        """Get full sanitized job status including latest checkpoint info."""
        try:
            with get_db_session_scope() as db:
                job = db.query(Job).filter(Job.id == job_id).first()
                if not job:
                    return None

                result = job.to_dict(sanitize_auth=True)
                if result.get("endTime"):
                    duration = calculate_duration(result["startTime"], result["endTime"])
                    if duration is not None:
                        result["duration"] = duration

                latest_checkpoint = self.get_latest_checkpoint(job_id)
                if latest_checkpoint:
                    result["checkpointInfo"] = {
                        "latestCheckpoint": latest_checkpoint,
                        "progress": latest_checkpoint.get("progress_percentage"),
                        "lastCheckpointAt": latest_checkpoint.get("createdAt"),
                    }
                return deep_serialize(result)
        except Exception as exc:
            self.logger.error("Error getting job status: %s", exc, exc_info=True)
            return None

    def list_jobs(
        self, organization_id: Optional[str] = None, limit: int = 50, offset: int = 0
    ) -> List[Dict[str, Any]]:
        """List jobs ordered by start time descending."""
        try:
            with get_db_session_scope() as db:
                query = db.query(Job)
                if organization_id:
                    query = query.filter(Job.organizationId == organization_id)

                jobs = (
                    query.order_by(Job.startTime.desc())
                    .offset(offset)
                    .limit(limit)
                    .all()
                )
                result = []
                for job in jobs:
                    job_dict = job.to_dict(sanitize_auth=True)
                    if job_dict.get("endTime"):
                        duration = calculate_duration(job_dict["startTime"], job_dict["endTime"])
                        if duration is not None:
                            job_dict["duration"] = duration
                    result.append(deep_serialize(job_dict))
                return result
        except Exception as exc:
            self.logger.error("Error listing jobs: %s", exc, exc_info=True)
            return []

    def count_jobs(self, organization_id: Optional[str] = None) -> int:
        """Count total jobs optionally filtered by organizationId."""
        try:
            with get_db_session_scope() as db:
                query = db.query(Job)
                if organization_id:
                    query = query.filter(Job.organizationId == organization_id)
                return query.count()
        except Exception as exc:
            self.logger.error("Error counting jobs: %s", exc)
            return 0

    def detect_crashed_jobs(self, timeout_minutes: int = 10) -> List[Dict[str, Any]]:
        """Mark running jobs with stale heartbeats as crashed."""
        try:
            cutoff_time = datetime.now(timezone.utc) - timedelta(minutes=timeout_minutes)
            with get_db_session_scope() as db:
                crashed_jobs = (
                    db.query(Job)
                    .filter(
                        Job.status == JobStatus.RUNNING.value,
                        Job.lastHeartbeat < cutoff_time,
                    )
                    .all()
                )
                crashed_job_dicts = []
                for job in crashed_jobs:
                    job.status = JobStatus.CRASHED.value
                    crashed_job_dicts.append(deep_serialize(job.to_dict(sanitize_auth=True)))

                if crashed_job_dicts:
                    log_security_event(
                        self.logger,
                        "crashed_jobs_detected",
                        severity="WARNING",
                        crashed_count=len(crashed_job_dicts),
                        timeout_minutes=timeout_minutes,
                    )
                return crashed_job_dicts
        except Exception as exc:
            self.logger.error("Error detecting crashed jobs: %s", exc, exc_info=True)
            return []

    def save_checkpoint(
        self, job_id: str, checkpoint_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Persist a new job checkpoint."""
        with get_db_session_scope() as db:
            checkpoint = JobCheckpoint.create_checkpoint(job_id, **checkpoint_data)
            db.add(checkpoint)
            db.flush()
            return deep_serialize(checkpoint.to_dict())

    def get_latest_checkpoint(self, job_id: str) -> Optional[Dict[str, Any]]:
        """Retrieve the most recent checkpoint for a job."""
        try:
            with get_db_session_scope() as db:
                checkpoint = (
                    db.query(JobCheckpoint)
                    .filter(JobCheckpoint.job_id == job_id)
                    .order_by(JobCheckpoint.id.desc())
                    .first()
                )
                return deep_serialize(checkpoint.to_dict()) if checkpoint else None
        except Exception as exc:
            self.logger.error("Failed to get latest checkpoint: %s", exc)
            return None

    def cleanup_old_jobs(self, days_old: int = 7) -> Dict[str, Any]:
        """Delete jobs older than days_old."""
        try:
            cutoff_date = datetime.now(timezone.utc) - timedelta(days=days_old)
            with get_db_session_scope() as db:
                old_jobs = db.query(Job).filter(Job.startTime < cutoff_date).all()
                deleted_count = len(old_jobs)
                for job in old_jobs:
                    db.delete(job)

            log_security_event(
                self.logger,
                "jobs_cleanup_performed",
                deleted_count=deleted_count,
                days_old=days_old,
            )
            return {
                "deleted_jobs": deleted_count,
                "cutoff_date": cutoff_date.isoformat(),
            }
        except Exception as exc:
            self.logger.error("Error during cleanup: %s", exc, exc_info=True)
            return {"deleted_jobs": 0, "error": str(exc)}

    def get_job_statistics(self, organization_id: Optional[str] = None) -> Dict[str, Any]:
        """Compute aggregate job counts, status breakdown, and average extraction duration."""
        try:
            with get_db_session_scope() as db:
                query = db.query(Job)
                if organization_id:
                    query = query.filter(Job.organizationId == organization_id)

                jobs = query.all()
                total_jobs = len(jobs)
                status_counts = {status.value: 0 for status in JobStatus}
                total_records = 0
                durations: List[float] = []
                week_ago = datetime.now(timezone.utc) - timedelta(days=7)
                recent_jobs = 0

                for job in jobs:
                    if job.status in status_counts:
                        status_counts[job.status] += 1
                    else:
                        status_counts[job.status] = status_counts.get(job.status, 0) + 1
                    total_records += job.recordsExtracted or 0
                    if job.startTime:
                        start_dt = job.startTime if job.startTime.tzinfo else job.startTime.replace(tzinfo=timezone.utc)
                        if start_dt >= week_ago:
                            recent_jobs += 1
                        if job.endTime:
                            end_dt = job.endTime if job.endTime.tzinfo else job.endTime.replace(tzinfo=timezone.utc)
                            durations.append((end_dt - start_dt).total_seconds())

                avg_duration = round(sum(durations) / len(durations), 3) if durations else 0.0

                return deep_serialize({
                    "total_jobs": total_jobs,
                    "completed_jobs": status_counts.get(JobStatus.COMPLETED.value, 0),
                    "status_breakdown": status_counts,
                    "recent_jobs_7_days": recent_jobs,
                    "total_records_extracted": total_records,
                    "average_extraction_time_seconds": avg_duration,
                    "organization_filter": organization_id,
                    "generated_at": datetime.now(timezone.utc).isoformat(),
                })
        except Exception as exc:
            self.logger.error("Error getting job statistics: %s", exc, exc_info=True)
            return {
                "error": str(exc),
                "generated_at": datetime.now(timezone.utc).isoformat(),
            }

    def remove_job(self, job_id: str) -> bool:
        """Delete a job and all its checkpoints."""
        try:
            with get_db_session_scope() as db:
                db.query(JobCheckpoint).filter(JobCheckpoint.job_id == job_id).delete()
                deleted_jobs = db.query(Job).filter(Job.id == job_id).delete()
                if deleted_jobs > 0:
                    log_business_event(self.logger, "job_removed", job_id=job_id)
                    return True
                return False
        except Exception as exc:
            self.logger.error("Error removing job %s: %s", job_id, exc, exc_info=True)
            return False

    def resume_job(self, job_id: str) -> Dict[str, Any]:
        """Prepare a paused or crashed job to resume from its latest checkpoint."""
        try:
            with get_db_session_scope() as db:
                job = db.query(Job).filter(Job.id == job_id).first()
                if not job:
                    return {
                        "success": False,
                        "error_type": "not_found",
                        "message": f"Job not found: {job_id}",
                    }

                current_status = job.status
                if current_status not in [JobStatus.PAUSED.value, JobStatus.CRASHED.value]:
                    return {
                        "success": False,
                        "error_type": "invalid_state",
                        "message": f"Cannot resume job with status: {current_status}. Only paused or crashed jobs can be resumed.",
                    }

                latest_checkpoint = self.get_latest_checkpoint(job_id)
                if not latest_checkpoint:
                    return {
                        "success": False,
                        "error_type": "invalid_state",
                        "message": "No checkpoint found to resume from",
                    }

                job.status = JobStatus.RESUMING.value
                job.lastHeartbeat = func.now()

                resume_metadata = {
                    "resumed_at": datetime.now(timezone.utc).isoformat(),
                    "resumed_from_status": current_status,
                    "resume_checkpoint": {
                        "page": latest_checkpoint.get("pageNumber", 0),
                        "records_processed": latest_checkpoint.get("recordsProcessed", 0),
                        "phase": latest_checkpoint.get("phase", "unknown"),
                    },
                }
                existing_metadata = job.job_metadata or {}
                if isinstance(existing_metadata, str):
                    try:
                        existing_metadata = json.loads(existing_metadata)
                    except ValueError:
                        existing_metadata = {}
                existing_metadata.update(resume_metadata)
                job.job_metadata = deep_serialize(existing_metadata)
                db.flush()

                log_business_event(
                    self.logger,
                    "job_resumed",
                    job_id=job_id,
                    previous_status=current_status,
                    resume_page=latest_checkpoint.get("pageNumber", 0),
                )

                return deep_serialize({
                    "success": True,
                    "scanId": job_id,
                    "message": f"Job {job_id} is resuming from checkpoint",
                    "data": {
                        "scanId": job_id,
                        "previousStatus": current_status,
                        "currentStatus": JobStatus.RESUMING.value,
                        "resumedAt": resume_metadata["resumed_at"],
                        "resumePoint": {
                            "page": latest_checkpoint.get("pageNumber", 0),
                            "recordsProcessed": latest_checkpoint.get("recordsProcessed", 0),
                            "phase": latest_checkpoint.get("phase", "unknown"),
                            "cursor": latest_checkpoint.get("cursor"),
                        },
                    },
                })
        except Exception as exc:
            self.logger.error("Error resuming job %s: %s", job_id, exc, exc_info=True)
            return {"success": False, "message": f"Failed to resume job: {exc}"}
