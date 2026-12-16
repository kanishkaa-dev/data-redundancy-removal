"""High-level orchestration pipeline for data validation and redundancy removal."""

import hashlib
import json
import time
from typing import Any

from app.classifier import Classification, ClassificationResult, RedundancyClassifier
from app.config import SystemConfig
from app.database import CloudDatabaseManager
from app.normalizer import validate_and_normalize


class RedundancyRemovalPipeline:
    """Validates, classifies, and selectively persists incoming data to the cloud database."""

    def __init__(self, config: SystemConfig | None = None) -> None:
        self.config = config or SystemConfig()
        self.db = CloudDatabaseManager(self.config.database_url)
        self.classifier = RedundancyClassifier(
            candidate_threshold=self.config.candidate_threshold,
            redundancy_threshold=self.config.redundancy_threshold,
        )

    def ingest_one(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Validate a single record against existing cloud DB data and act accordingly."""
        start = time.perf_counter()
        entry, error = validate_and_normalize(payload)

        if error or entry is None:
            latency_ms = (time.perf_counter() - start) * 1000.0
            raw_hash = hashlib.sha256(
                json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
            ).hexdigest()
            summary = str(payload.get("full_name") or payload.get("name") or "invalid-payload")[:200]
            with self.db.session_scope() as session:
                self.db.add_validation_log(
                    session=session,
                    incoming_summary=summary,
                    incoming_hash=raw_hash,
                    classification=Classification.INVALID,
                    action_taken="BLOCKED",
                    similarity_score=0.0,
                    matched_record_id=None,
                    reason=error or "Validation failed.",
                    details_json=json.dumps({"error": error}),
                    latency_ms=latency_ms,
                )
            return {
                "accepted": False,
                "classification": Classification.INVALID.value,
                "action_taken": "BLOCKED",
                "similarity_score": 0.0,
                "matched_record_id": None,
                "reason": error or "Validation failed.",
                "signals": {},
                "record": None,
                "latency_ms": round(latency_ms, 3),
            }

        with self.db.session_scope() as session:
            candidates = self.db.find_candidates(session, entry)
            result: ClassificationResult = self.classifier.classify(entry, candidates)

            saved_record = None
            action_taken = result.action_taken

            if result.classification.should_append:
                saved_record, duplicate_race = self.db.insert_verified_record(
                    session, entry, result.classification
                )
                if duplicate_race:
                    # Concurrent write hit DB unique constraint
                    result = ClassificationResult(
                        classification=Classification.REDUNDANT_EXACT,
                        similarity_score=1.0,
                        matched_record_id=saved_record.id if saved_record else None,
                        reason="Blocked by database-level UNIQUE content_hash constraint.",
                        signals={"db_constraint_guard": True},
                    )
                    action_taken = "BLOCKED"
                    saved_record = None

            latency_ms = (time.perf_counter() - start) * 1000.0
            self.db.add_validation_log(
                session=session,
                incoming_summary=entry.summary(),
                incoming_hash=entry.content_hash,
                classification=result.classification,
                action_taken=action_taken,
                similarity_score=result.similarity_score,
                matched_record_id=result.matched_record_id,
                reason=result.reason,
                details_json=json.dumps(result.signals),
                latency_ms=latency_ms,
            )

            return {
                "accepted": saved_record is not None,
                "classification": result.classification.value,
                "action_taken": action_taken,
                "similarity_score": result.similarity_score,
                "matched_record_id": result.matched_record_id,
                "reason": result.reason,
                "signals": result.signals,
                "record": saved_record.to_dict() if saved_record else None,
                "latency_ms": round(latency_ms, 3),
            }

    def ingest_batch(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        """Process a batch of records sequentially, preserving intra-batch deduplication."""
        results = [self.ingest_one(item) for item in items]
        summary = {
            "total": len(results),
            "appended": sum(1 for r in results if r["accepted"]),
            "blocked": sum(1 for r in results if not r["accepted"]),
            "by_classification": {},
        }
        for res in results:
            cls_name = res["classification"]
            summary["by_classification"][cls_name] = (
                summary["by_classification"].get(cls_name, 0) + 1
            )
        return {"summary": summary, "results": results}

    def run_scrub(self) -> dict[str, Any]:
        """Trigger database-wide redundancy removal on existing stored records."""
        return self.db.scrub_redundancies(self.classifier)

    def get_dashboard_state(self) -> dict[str, Any]:
        """Return metrics, verified records, and recent audit logs."""
        return {
            "metrics": self.db.get_metrics(),
            "records": self.db.list_records(limit=100),
            "logs": self.db.list_logs(limit=100),
            "thresholds": {
                "candidate_threshold": self.config.candidate_threshold,
                "redundancy_threshold": self.config.redundancy_threshold,
            },
        }
