"""Input validation, canonical normalization, and cryptographic fingerprinting."""

from dataclasses import dataclass
import hashlib
import json
import re
import unicodedata
from typing import Any, Optional

EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
NON_ALNUM_SPACE_RE = re.compile(r"[^\w\s]", re.UNICODE)
MULTISPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class NormalizedEntry:
    """Canonicalized representation of an incoming data record."""

    external_id: Optional[str]
    full_name: str
    email: Optional[str]
    phone: Optional[str]
    category: str
    payload_text: str
    source: str
    normalized_name: str
    normalized_email: Optional[str]
    normalized_phone: Optional[str]
    normalized_payload: str
    content_hash: str

    def summary(self) -> str:
        """Short human-readable identifier for logs."""
        ident = self.email or self.external_id or self.phone or "no-id"
        return f"{self.full_name} ({ident}) [{self.category}]"


def normalize_whitespace(value: Optional[str]) -> str:
    """Normalize unicode and collapse repeated whitespace."""
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", str(value)).strip()
    return MULTISPACE_RE.sub(" ", text)


def normalize_text(value: Optional[str]) -> str:
    """Lowercase, remove punctuation, and normalize whitespace for comparison."""
    cleaned = normalize_whitespace(value).lower()
    cleaned = NON_ALNUM_SPACE_RE.sub(" ", cleaned)
    return MULTISPACE_RE.sub(" ", cleaned).strip()


def normalize_email(value: Optional[str]) -> Optional[str]:
    """Canonicalize email address or return None when absent."""
    cleaned = normalize_whitespace(value).lower()
    return cleaned or None


def normalize_phone(value: Optional[str]) -> Optional[str]:
    """Strip formatting from phone numbers, keeping digits (last 10 if >=10)."""
    if not value:
        return None
    digits = re.sub(r"\D", "", str(value))
    if not digits:
        return None
    # Normalize US/international prefix differences like +1-555-010-9999 vs 5550109999
    if len(digits) > 10 and digits.startswith("1") and len(digits) == 11:
        return digits[1:]
    return digits


def validate_and_normalize(raw: dict[str, Any]) -> tuple[Optional[NormalizedEntry], Optional[str]]:
    """Validate required fields and produce a NormalizedEntry or an error string."""
    if not isinstance(raw, dict):
        return None, "Payload must be a JSON object."

    full_name = normalize_whitespace(raw.get("full_name") or raw.get("name"))
    payload_text = normalize_whitespace(raw.get("payload_text") or raw.get("description") or raw.get("data"))
    email_raw = normalize_whitespace(raw.get("email"))
    phone_raw = normalize_whitespace(raw.get("phone"))
    external_id_raw = normalize_whitespace(raw.get("external_id"))
    category = normalize_text(raw.get("category") or "general") or "general"
    source = normalize_whitespace(raw.get("source") or "api") or "api"

    if not full_name and not payload_text:
        return None, "Record must include at least 'full_name' (or 'name') or 'payload_text'."

    if not full_name:
        full_name = payload_text[:80]

    if email_raw and not EMAIL_REGEX.match(email_raw):
        return None, f"Invalid email format: '{email_raw}'."

    if phone_raw:
        digits = re.sub(r"\D", "", phone_raw)
        if len(digits) < 7:
            return None, f"Invalid phone number (fewer than 7 digits): '{phone_raw}'."

    norm_name = normalize_text(full_name)
    norm_email = normalize_email(email_raw)
    norm_phone = normalize_phone(phone_raw)
    norm_payload = normalize_text(payload_text)
    norm_ext_id = external_id_raw.lower() if external_id_raw else None

    canonical_obj = {
        "external_id": norm_ext_id or "",
        "name": norm_name,
        "email": norm_email or "",
        "phone": norm_phone or "",
        "category": category,
        "payload": norm_payload,
    }
    canonical_json = json.dumps(canonical_obj, sort_keys=True, ensure_ascii=False)
    content_hash = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()

    return (
        NormalizedEntry(
            external_id=external_id_raw or None,
            full_name=full_name,
            email=email_raw or None,
            phone=phone_raw or None,
            category=category,
            payload_text=payload_text,
            source=source,
            normalized_name=norm_name,
            normalized_email=norm_email,
            normalized_phone=norm_phone,
            normalized_payload=norm_payload,
            content_hash=content_hash,
        ),
        None,
    )
