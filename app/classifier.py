"""Multi-stage redundancy and false-positive classification engine."""

from dataclasses import dataclass, field
from difflib import SequenceMatcher
from enum import Enum
from typing import Any, Iterable, Optional

from app.normalizer import NormalizedEntry, normalize_text


class Classification(str, Enum):
    """Outcome classes for incoming and stored records."""

    UNIQUE = "UNIQUE"
    REDUNDANT_EXACT = "REDUNDANT_EXACT"
    REDUNDANT_NEAR = "REDUNDANT_NEAR"
    FALSE_POSITIVE = "FALSE_POSITIVE"
    INVALID = "INVALID"

    @property
    def is_redundant(self) -> bool:
        return self in (Classification.REDUNDANT_EXACT, Classification.REDUNDANT_NEAR)

    @property
    def should_append(self) -> bool:
        return self in (Classification.UNIQUE, Classification.FALSE_POSITIVE)


@dataclass
class ClassificationResult:
    """Detailed explanation of a validation and classification decision."""

    classification: Classification
    similarity_score: float
    matched_record_id: Optional[int]
    reason: str
    signals: dict[str, Any] = field(default_factory=dict)

    @property
    def action_taken(self) -> str:
        return "APPENDED" if self.classification.should_append else "BLOCKED"


def _string_similarity(a: str, b: str) -> float:
    """Compute combined sequence + token Jaccard similarity in [0.0, 1.0]."""
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    seq_ratio = SequenceMatcher(None, a, b).ratio()
    tokens_a = set(a.split())
    tokens_b = set(b.split())
    union = tokens_a | tokens_b
    jaccard = len(tokens_a & tokens_b) / len(union) if union else 0.0
    return round(0.65 * seq_ratio + 0.35 * jaccard, 4)


def _field_pair_similarity(
    incoming: NormalizedEntry, candidate: Any
) -> tuple[float, dict[str, Any]]:
    """Score weighted multi-field similarity and extract differentiating signals."""
    cand_name = getattr(candidate, "normalized_name", "") or normalize_text(
        getattr(candidate, "full_name", "")
    )
    cand_email = getattr(candidate, "normalized_email", None)
    cand_phone = getattr(candidate, "normalized_phone", None)
    cand_ext_id = getattr(candidate, "external_id", None)
    cand_payload = normalize_text(getattr(candidate, "payload_text", ""))
    cand_category = normalize_text(getattr(candidate, "category", "general"))

    name_sim = _string_similarity(incoming.normalized_name, cand_name)
    payload_sim = _string_similarity(incoming.normalized_payload, cand_payload)
    category_match = incoming.category == cand_category

    email_match: Optional[bool] = None
    if incoming.normalized_email and cand_email:
        email_match = incoming.normalized_email == cand_email

    phone_match: Optional[bool] = None
    if incoming.normalized_phone and cand_phone:
        phone_match = incoming.normalized_phone == cand_phone

    ext_id_match: Optional[bool] = None
    if incoming.external_id and cand_ext_id:
        ext_id_match = incoming.external_id.lower() == cand_ext_id.lower()

    # Weighted composite score over available comparable dimensions
    weights = 0.0
    score = 0.0

    score += 0.45 * name_sim
    weights += 0.45

    if incoming.normalized_payload or cand_payload:
        score += 0.25 * payload_sim
        weights += 0.25

    if email_match is not None:
        score += 0.20 * (1.0 if email_match else 0.0)
        weights += 0.20

    if phone_match is not None:
        score += 0.10 * (1.0 if phone_match else 0.0)
        weights += 0.10

    composite = round(score / weights, 4) if weights > 0 else 0.0

    signals = {
        "name_similarity": name_sim,
        "payload_similarity": payload_sim,
        "category_match": category_match,
        "email_match": email_match,
        "phone_match": phone_match,
        "external_id_match": ext_id_match,
        "composite_similarity": composite,
    }
    return composite, signals


class RedundancyClassifier:
    """Classifies incoming data as UNIQUE, REDUNDANT_EXACT, REDUNDANT_NEAR, or FALSE_POSITIVE."""

    def __init__(
        self,
        candidate_threshold: float = 0.45,
        redundancy_threshold: float = 0.82,
    ) -> None:
        self.candidate_threshold = candidate_threshold
        self.redundancy_threshold = redundancy_threshold

    def classify(
        self,
        incoming: NormalizedEntry,
        candidates: Iterable[Any],
    ) -> ClassificationResult:
        """Compare incoming entry against candidate existing records."""
        candidate_list = list(candidates)
        if not candidate_list:
            return ClassificationResult(
                classification=Classification.UNIQUE,
                similarity_score=0.0,
                matched_record_id=None,
                reason="No matching or similar records found in database.",
                signals={"candidates_checked": 0},
            )

        best_score = -1.0
        best_candidate = None
        best_signals: dict[str, Any] = {}

        for cand in candidate_list:
            cand_id = getattr(cand, "id", None)
            cand_hash = getattr(cand, "content_hash", None)

            # Stage 1: Exact cryptographic fingerprint match
            if cand_hash and cand_hash == incoming.content_hash:
                return ClassificationResult(
                    classification=Classification.REDUNDANT_EXACT,
                    similarity_score=1.0,
                    matched_record_id=cand_id,
                    reason=f"Exact canonical content hash match with verified record #{cand_id}.",
                    signals={"exact_hash_match": True, "candidates_checked": len(candidate_list)},
                )

            score, signals = _field_pair_similarity(incoming, cand)

            # Stage 2: Strong unique identifier collision (email or external_id)
            if signals["external_id_match"] is True:
                return ClassificationResult(
                    classification=Classification.REDUNDANT_EXACT,
                    similarity_score=max(score, 0.95),
                    matched_record_id=cand_id,
                    reason=(
                        f"Duplicate external_id '{incoming.external_id}' matches "
                        f"verified record #{cand_id}."
                    ),
                    signals={**signals, "candidates_checked": len(candidate_list)},
                )

            if signals["email_match"] is True:
                return ClassificationResult(
                    classification=Classification.REDUNDANT_NEAR
                    if score < 0.99
                    else Classification.REDUNDANT_EXACT,
                    similarity_score=max(score, 0.92),
                    matched_record_id=cand_id,
                    reason=(
                        f"Duplicate normalized email '{incoming.normalized_email}' matches "
                        f"verified record #{cand_id} (similarity {score:.2%})."
                    ),
                    signals={**signals, "candidates_checked": len(candidate_list)},
                )

            if score > best_score:
                best_score = score
                best_candidate = cand
                best_signals = signals

        if best_candidate is None:
            return ClassificationResult(
                classification=Classification.UNIQUE,
                similarity_score=0.0,
                matched_record_id=None,
                reason="No candidate matches above baseline.",
                signals={"candidates_checked": len(candidate_list)},
            )

        best_id = getattr(best_candidate, "id", None)
        best_signals["candidates_checked"] = len(candidate_list)

        # Stage 3: False-positive disambiguation when differentiating keys conflict
        conflicting_identifiers = []
        if best_signals.get("email_match") is False:
            conflicting_identifiers.append("email")
        if best_signals.get("external_id_match") is False:
            conflicting_identifiers.append("external_id")
        if best_signals.get("phone_match") is False:
            conflicting_identifiers.append("phone")

        # High similarity WITHOUT conflicting unique identifiers => true near-duplicate
        if best_score >= self.redundancy_threshold and not conflicting_identifiers:
            return ClassificationResult(
                classification=Classification.REDUNDANT_NEAR,
                similarity_score=best_score,
                matched_record_id=best_id,
                reason=(
                    f"High multi-field similarity ({best_score:.2%} >= {self.redundancy_threshold:.0%}) "
                    f"with verified record #{best_id} and no conflicting identifiers."
                ),
                signals=best_signals,
            )

        # Candidate alert triggered (partial similarity or matching name/phone)
        # BUT disambiguated as a distinct entity -> FALSE_POSITIVE (safe to append!)
        is_candidate_alert = (
            best_score >= self.candidate_threshold
            or best_signals.get("name_similarity", 0.0) >= 0.75
            or best_signals.get("phone_match") is True
        )
        if is_candidate_alert:
            if conflicting_identifiers:
                diff_str = ", ".join(conflicting_identifiers)
                reason = (
                    f"Candidate match with record #{best_id} (similarity {best_score:.2%}, "
                    f"name sim {best_signals.get('name_similarity', 0.0):.2%}), "
                    f"resolved as FALSE POSITIVE due to distinct {diff_str}."
                )
            else:
                reason = (
                    f"Candidate match with record #{best_id} (similarity {best_score:.2%} < "
                    f"redundancy threshold {self.redundancy_threshold:.0%}), "
                    f"resolved as FALSE POSITIVE."
                )
            return ClassificationResult(
                classification=Classification.FALSE_POSITIVE,
                similarity_score=best_score,
                matched_record_id=best_id,
                reason=reason,
                signals={**best_signals, "conflicting_identifiers": conflicting_identifiers},
            )

        return ClassificationResult(
            classification=Classification.UNIQUE,
            similarity_score=max(0.0, best_score),
            matched_record_id=None,
            reason=(
                f"Checked {len(candidate_list)} candidate(s); highest similarity {best_score:.2%} "
                f"is below candidate alert threshold {self.candidate_threshold:.0%}."
            ),
            signals=best_signals,
        )
