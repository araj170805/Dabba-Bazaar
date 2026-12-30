"""Shared Pydantic validation and normalization helpers."""

import re

_PHONE_RE = re.compile(r"^\+?[0-9][0-9\s\-]{5,18}[0-9]$")


def normalize_required_text(value: str, field_name: str, *, min_length: int = 1) -> str:
    """Trim required text and enforce non-blank minimum length."""
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} cannot be blank")
    if len(cleaned) < min_length:
        raise ValueError(f"{field_name} must be at least {min_length} characters")
    return cleaned


def normalize_optional_text(value: str | None) -> str | None:
    """Trim optional text, converting blank strings to None."""
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def normalize_email(value: str) -> str:
    """Normalize email addresses consistently for storage and lookup."""
    return value.strip().lower()


def validate_phone(value: str | None, *, required: bool = False) -> str | None:
    """Validate and normalize phone numbers (7-20 digits with optional '+' prefix)."""
    if value is None:
        if required:
            raise ValueError("Phone number is required")
        return None
    cleaned = re.sub(r"[\s\-]+", "", value.strip())
    if not cleaned:
        if required:
            raise ValueError("Phone number cannot be blank")
        return None
    if not _PHONE_RE.match(value.strip()) or len(cleaned) < 7 or len(cleaned) > 20:
        raise ValueError("Phone number must be 7 to 20 digits with optional '+' prefix")
    return cleaned
