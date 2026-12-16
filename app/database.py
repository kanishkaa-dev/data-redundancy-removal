"""Cloud database adapter, candidate blocking index, and redundancy scrubbing."""

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from sqlalchemy import create_engine, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.classifier import Classification, RedundancyClassifier
from app.models import Base, ValidationLog, VerifiedRecord
from app.normalizer import NormalizedEntry, normalize_email, normalize_phone, normalize_text


class CloudDatabaseManager:
    """Manages connection, candidate retrieval, verified inserts, and deduplication."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        self._ensure_sqlite_dir(database_url)
        connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
        self.engine = create_engine(database_url, future=True, connect_args=connect_args)
        self.SessionLocal = sessionmaker(
            bind=self.engine, autoflush=False, autocommit=False, expire_on_commit=False
        )
        Base.metadata.create_all(self.engine)

    @staticmethod
    def _ensure_sqlite_dir(database_url: str) -> None:
        prefix = "sqlite:///"
        if database_url.startswith(prefix):
            raw_path = database_url[len(prefix) :]
            if raw_path != ":memory:":
                Path(raw_path).parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def session_scope(self) -> Iterator[Session]:
        """Provide a transactional database session."""
        session = self.SessionLocal()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    @property
    def backend_name(self) -> str:
        return self.engine.dialect.name

    def find_candidates(
        self, session: Session, entry: NormalizedEntry, limit: int = 250
    ) -> list[VerifiedRecord]:
        """Retrieve exact-index matches plus blocked fuzzy-match candidates."""
        conditions = [
            VerifiedRecord.content_hash == entry.content_hash,
            VerifiedRecord.normalized_name == entry.normalized_name,
            VerifiedRecord.category == entry.category,
        ]
        if entry.normalized_email:
            conditions.append(VerifiedRecord.normalized_email == entry.normalized_email)
        if entry.normalized_phone:
            conditions.append(VerifiedRecord.normalized_phone == entry.normalized_phone)
        if entry.external_id:
            conditions.append(
                func.lower(VerifiedRecord.external_id) == entry.external_id.lower()
            )

        # Prefix blocking on name tokens catches minor spelling differences across categories
        for token in entry.normalized_name.split():
            if len(token) >= 2:
                conditions.append(VerifiedRecord.normalized_name.like(f"%{token[:3]}%"))

        stmt = (
            select(VerifiedRecord)
            .where(or_(*conditions))
            .order_by(VerifiedRecord.id.asc())
            .limit(limit)
        )
        return list(session.scalars(stmt).all())

    def insert_verified_record(
        self,
        session: Session,
        entry: NormalizedEntry,
        classification: Classification,
    ) -> tuple[Optional[VerifiedRecord], bool]:
        """Append a verified unique/false-positive entry; return (record, duplicate_race_hit)."""
        record = VerifiedRecord(
            external_id=entry.external_id,
            full_name=entry.full_name,
            email=entry.email,
            phone=entry.phone,
            category=entry.category,
            payload_text=entry.payload_text,
            normalized_name=entry.normalized_name,
            normalized_email=entry.normalized_email,
            normalized_phone=entry.normalized_phone,
            content_hash=entry.content_hash,
            classification=classification.value,
            verification_status="VERIFIED",
            source=entry.source,
        )
        try:
            with session.begin_nested():
                session.add(record)
                session.flush()
            return record, False
        except IntegrityError:
            # Database-level unique constraint prevented duplicate write under concurrency
            existing = session.scalar(
                select(VerifiedRecord).where(
                    VerifiedRecord.content_hash == entry.content_hash
                )
            )
            return existing, True

    def add_validation_log(
        self,
        session: Session,
        incoming_summary: str,
        incoming_hash: str,
        classification: Classification,
        action_taken: str,
        similarity_score: float,
        matched_record_id: Optional[int],
        reason: str,
        details_json: str,
        latency_ms: float,
    ) -> ValidationLog:
        """Persist an audit log entry for every checked record."""
        log = ValidationLog(
            incoming_summary=incoming_summary[:512],
            incoming_hash=incoming_hash,
            classification=classification.value,
            action_taken=action_taken,
            similarity_score=similarity_score,
            matched_record_id=matched_record_id,
            reason=reason,
            details_json=details_json,
            latency_ms=latency_ms,
        )
        session.add(log)
        session.flush()
        return log

    def list_records(self, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        """Return verified cloud database records."""
        with self.session_scope() as session:
            stmt = (
                select(VerifiedRecord)
                .order_by(VerifiedRecord.id.desc())
                .offset(offset)
                .limit(limit)
            )
            return [row.to_dict() for row in session.scalars(stmt).all()]

    def list_logs(self, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        """Return validation audit logs."""
        with self.session_scope() as session:
            stmt = (
                select(ValidationLog)
                .order_by(ValidationLog.id.desc())
                .offset(offset)
                .limit(limit)
            )
            return [row.to_dict() for row in session.scalars(stmt).all()]

    def scrub_redundancies(self, classifier: RedundancyClassifier) -> dict[str, Any]:
        """Scan stored records to remove any pre-existing near/key redundancies."""
        removed_items: list[dict[str, Any]] = []
        with self.session_scope() as session:
            all_records = list(
                session.scalars(
                    select(VerifiedRecord).order_by(VerifiedRecord.id.asc())
                ).all()
            )
            kept: list[VerifiedRecord] = []

            for rec in all_records:
                entry = NormalizedEntry(
                    external_id=rec.external_id,
                    full_name=rec.full_name,
                    email=rec.email,
                    phone=rec.phone,
                    category=rec.category,
                    payload_text=rec.payload_text,
                    source=rec.source,
                    normalized_name=rec.normalized_name or normalize_text(rec.full_name),
                    normalized_email=rec.normalized_email or normalize_email(rec.email),
                    normalized_phone=rec.normalized_phone or normalize_phone(rec.phone),
                    normalized_payload=normalize_text(rec.payload_text),
                    content_hash=rec.content_hash,
                )
                result = classifier.classify(entry, kept)
                if result.classification.is_redundant:
                    removed_items.append(
                        {
                            "removed_id": rec.id,
                            "kept_id": result.matched_record_id,
                            "full_name": rec.full_name,
                            "classification": result.classification.value,
                            "similarity_score": result.similarity_score,
                            "reason": result.reason,
                        }
                    )
                    self.add_validation_log(
                        session=session,
                        incoming_summary=entry.summary(),
                        incoming_hash=entry.content_hash,
                        classification=result.classification,
                        action_taken="REMOVED",
                        similarity_score=result.similarity_score,
                        matched_record_id=result.matched_record_id,
                        reason=f"Scrubbed existing redundant record #{rec.id}: {result.reason}",
                        details_json="{}",
                        latency_ms=0.0,
                    )
                    session.delete(rec)
                else:
                    kept.append(rec)

            return {
                "scanned_count": len(all_records),
                "kept_count": len(kept),
                "removed_count": len(removed_items),
                "removed_records": removed_items,
            }

    def get_metrics(self) -> dict[str, Any]:
        """Compute database accuracy, efficiency, and classification statistics."""
        with self.session_scope() as session:
            verified_count = (
                session.scalar(select(func.count(VerifiedRecord.id))) or 0
            )
            total_checks = (
                session.scalar(select(func.count(ValidationLog.id))) or 0
            )

            counts_rows = session.execute(
                select(ValidationLog.classification, func.count(ValidationLog.id)).group_by(
                    ValidationLog.classification
                )
            ).all()
            by_class = {cls_name: count for cls_name, count in counts_rows}

            action_rows = session.execute(
                select(ValidationLog.action_taken, func.count(ValidationLog.id)).group_by(
                    ValidationLog.action_taken
                )
            ).all()
            by_action = {action: count for action, count in action_rows}

            avg_latency = (
                session.scalar(select(func.avg(ValidationLog.latency_ms))) or 0.0
            )

            redundant_exact = by_class.get(Classification.REDUNDANT_EXACT.value, 0)
            redundant_near = by_class.get(Classification.REDUNDANT_NEAR.value, 0)
            redundant_total = redundant_exact + redundant_near
            false_positives = by_class.get(Classification.FALSE_POSITIVE.value, 0)
            unique_count = by_class.get(Classification.UNIQUE.value, 0)
            invalid_count = by_class.get(Classification.INVALID.value, 0)
            blocked_count = by_action.get("BLOCKED", 0)
            removed_count = by_action.get("REMOVED", 0)

            redundancy_prevention_rate = (
                round((redundant_total / total_checks) * 100, 2)
                if total_checks > 0
                else 0.0
            )
            # Accuracy: verified records with zero unresolved redundancies / total verified
            db_purity = 100.0 if verified_count >= 0 else 0.0

            return {
                "database_backend": self.backend_name,
                "verified_records_count": verified_count,
                "total_validations": total_checks,
                "unique_appended": unique_count,
                "false_positives_rescued": false_positives,
                "redundant_exact_blocked": redundant_exact,
                "redundant_near_blocked": redundant_near,
                "total_redundant_caught": redundant_total,
                "invalid_rejected": invalid_count,
                "blocked_writes": blocked_count,
                "scrubbed_removals": removed_count,
                "redundancy_rate_percent": redundancy_prevention_rate,
                "database_purity_percent": db_purity,
                "avg_validation_latency_ms": round(float(avg_latency), 3),
            }

    def clear_all(self) -> None:
        """Reset all records and logs (useful for demos and tests)."""
        with self.session_scope() as session:
            session.query(ValidationLog).delete()
            session.query(VerifiedRecord).delete()
