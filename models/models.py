from enum import Enum
from typing import Any, Dict, Optional
from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
)
from sqlalchemy.orm import declarative_base, relationship
from sqlalchemy.sql import func

Base = declarative_base()


class JobStatus(Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    PAUSED = "paused"
    FAILED = "failed"
    CANCELLED = "cancelled"
    CRASHED = "crashed"
    RESUMING = "resuming"


class Job(Base):
    __tablename__ = "jobs"

    id = Column(String(255), primary_key=True)  # This is the scanId
    organizationId = Column(String(255), nullable=False, index=True)
    type = Column(String(50), nullable=False, default="deal")
    status = Column(String(50), nullable=False, default=JobStatus.PENDING.value)
    startTime = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    endTime = Column(DateTime(timezone=True), nullable=True)
    lastHeartbeat = Column(DateTime(timezone=True), nullable=True)
    recordsExtracted = Column(Integer, default=0)
    errorMessage = Column(Text, nullable=True)
    config = Column(JSON, nullable=True)
    job_metadata = Column(JSON, nullable=True)

    checkpoints = relationship(
        "JobCheckpoint", back_populates="job", cascade="all, delete-orphan"
    )

    def to_dict(self, sanitize_auth: bool = False) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        config_data = self.config
        if sanitize_auth and isinstance(config_data, dict):
            config_data = dict(config_data)
            if "auth" in config_data:
                config_data["auth"] = {"configured": bool(config_data["auth"])}

        return {
            "scanId": self.id,
            "organizationId": self.organizationId,
            "type": self.type,
            "status": self.status,
            "startTime": self.startTime.isoformat() if self.startTime else None,
            "endTime": self.endTime.isoformat() if self.endTime else None,
            "lastHeartbeat": self.lastHeartbeat.isoformat() if self.lastHeartbeat else None,
            "recordsExtracted": self.recordsExtracted,
            "errorMessage": self.errorMessage,
            "config": config_data,
            "metadata": self.job_metadata,
        }

    @classmethod
    def from_request_data(cls, request_config: Dict[str, Any]):
        """Create Job from validated API request data."""
        scan_id = request_config["scanId"]
        organization_id = request_config["organizationId"]
        job_type = request_config["type"][0] if request_config.get("type") else "deal"

        complete_config = {
            "auth": request_config.get("auth", {}),
            "filters": request_config.get("filters", {}),
            "type": request_config.get("type", ["deal"]),
        }

        return cls(
            id=scan_id,
            organizationId=organization_id,
            type=job_type,
            config=complete_config,
        )

    def get_latest_checkpoint(self):
        """Get the most recent checkpoint for this job."""
        if self.checkpoints:
            return max(self.checkpoints, key=lambda cp: cp.createdAt)
        return None


class JobCheckpoint(Base):
    __tablename__ = "job_checkpoints"

    id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(String(255), ForeignKey("jobs.id"), nullable=False, index=True)
    createdAt = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    phase = Column(String(50), nullable=False)
    recordsProcessed = Column(Integer, default=0)
    totalEstimated = Column(Integer, nullable=True)

    cursor = Column(String(500), nullable=True)
    pageNumber = Column(Integer, default=0)
    batchSize = Column(Integer, default=100)

    lastProcessedId = Column(String(255), nullable=True)
    lastProcessedTimestamp = Column(DateTime(timezone=True), nullable=True)
    checkpoint_data = Column(JSON, nullable=True)

    job = relationship("Job", back_populates="checkpoints")

    def to_dict(self) -> Dict[str, Any]:
        """Convert checkpoint to dictionary for JSON serialization."""
        return {
            "id": self.id,
            "job_id": self.job_id,
            "createdAt": self.createdAt.isoformat() if self.createdAt else None,
            "phase": self.phase,
            "recordsProcessed": self.recordsProcessed,
            "totalEstimated": self.totalEstimated,
            "cursor": self.cursor,
            "pageNumber": self.pageNumber,
            "batchSize": self.batchSize,
            "lastProcessedId": self.lastProcessedId,
            "lastProcessedTimestamp": (
                self.lastProcessedTimestamp.isoformat()
                if self.lastProcessedTimestamp
                else None
            ),
            "checkpoint_data": self.checkpoint_data,
            "progress_percentage": self.get_progress_percentage(),
        }

    def get_progress_percentage(self) -> Optional[float]:
        """Calculate progress percentage if total is known."""
        if self.totalEstimated and self.totalEstimated > 0:
            return min(100.0, (self.recordsProcessed / self.totalEstimated) * 100.0)
        return None

    @classmethod
    def create_checkpoint(cls, job_id: str, phase: str, **kwargs):
        """Create a new checkpoint record."""
        return cls(
            job_id=job_id,
            phase=phase,
            recordsProcessed=kwargs.get("records_processed", 0),
            totalEstimated=kwargs.get("total_estimated"),
            cursor=kwargs.get("cursor"),
            pageNumber=kwargs.get("page_number", 0),
            batchSize=kwargs.get("batch_size", 100),
            lastProcessedId=kwargs.get("last_processed_id"),
            lastProcessedTimestamp=kwargs.get("last_processed_timestamp"),
            checkpoint_data=kwargs.get("checkpoint_data", {}),
        )
