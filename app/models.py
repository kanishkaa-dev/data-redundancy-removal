"""SQLAlchemy models representing the verified cloud database and audit logs."""

from datetime import datetime, timezone
from sqlalchemy import (
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase


def utc_now() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """Base declarative class for all ORM models."""


class VerifiedRecord(Base):
    """Stores only unique and verified data entries in the cloud database."""

    __tablename__ = "verified_records"
    __table_args__ = (
        UniqueConstraint("content_hash", name="uq_verified_records_content_hash"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    external_id = Column(String(128), nullable=True, index=True)
    full_name = Column(String(256), nullable=False, index=True)
    email = Column(String(256), nullable=True, index=True)
    phone = Column(String(64), nullable=True, index=True)
    category = Column(String(128), nullable=False, default="general")
    payload_text = Column(Text, nullable=False, default="")
    # Normalized canonical fields for fast candidate lookup & auditing
    normalized_name = Column(String(256), nullable=False, index=True)
    normalized_email = Column(String(256), nullable=True, index=True)
    normalized_phone = Column(String(64), nullable=True, index=True)
    content_hash = Column(String(64), nullable=False, unique=True, index=True)
    classification = Column(String(32), nullable=False, default="UNIQUE")
    verification_status = Column(String(32), nullable=False, default="VERIFIED")
    source = Column(String(128), nullable=False, default="api")
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    def to_dict(self) -> dict:
        """Serialize record into JSON-friendly dictionary."""
        return {
            "id": self.id,
            "external_id": self.external_id,
            "full_name": self.full_name,
            "email": self.email,
            "phone": self.phone,
            "category": self.category,
            "payload_text": self.payload_text,
            "content_hash": self.content_hash,
            "classification": self.classification,
            "verification_status": self.verification_status,
            "source": self.source,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class ValidationLog(Base):
    """Audit trail of every validation check and classification outcome."""

    __tablename__ = "validation_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    incoming_summary = Column(String(512), nullable=False)
    incoming_hash = Column(String(64), nullable=False, index=True)
    classification = Column(String(32), nullable=False, index=True)
    action_taken = Column(String(32), nullable=False)  # APPENDED | BLOCKED | REMOVED
    similarity_score = Column(Float, nullable=False, default=0.0)
    matched_record_id = Column(
        Integer, ForeignKey("verified_records.id", ondelete="SET NULL"), nullable=True
    )
    reason = Column(Text, nullable=False)
    details_json = Column(Text, nullable=False, default="{}")
    latency_ms = Column(Float, nullable=False, default=0.0)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    def to_dict(self) -> dict:
        """Serialize validation log entry."""
        return {
            "id": self.id,
            "incoming_summary": self.incoming_summary,
            "incoming_hash": self.incoming_hash,
            "classification": self.classification,
            "action_taken": self.action_taken,
            "similarity_score": round(self.similarity_score, 4),
            "matched_record_id": self.matched_record_id,
            "reason": self.reason,
            "details_json": self.details_json,
            "latency_ms": round(self.latency_ms, 3),
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
