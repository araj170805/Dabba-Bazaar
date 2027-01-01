"""Shared Pydantic validation and normalization helpers."""

from decimal import Decimal, InvalidOperation
import re

_PHONE_RE = re.compile(r"^\+?[0-9][0-9\s\-]{5,18}[0-9]$")
_MAX_COORDINATE_DECIMAL_PLACES = 6
_MIN_LATITUDE = Decimal("-90")
_MAX_LATITUDE = Decimal("90")
_MIN_LONGITUDE = Decimal("-180")
_MAX_LONGITUDE = Decimal("180")


def _coerce_coordinate(value: Decimal | int | float | str | None, field_name: str) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a valid decimal coordinate")
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"{field_name} must be a valid decimal coordinate") from exc


def validate_coordinate_pair(
    latitude: Decimal | int | float | str | None,
    longitude: Decimal | int | float | str | None,
) -> tuple[Decimal | None, Decimal | None]:
    """Validate coordinate pairing, finiteness, bounds, and Numeric(9,6) precision."""
    lat = _coerce_coordinate(latitude, "latitude")
    lon = _coerce_coordinate(longitude, "longitude")

    if (lat is None) != (lon is None):
        raise ValueError("Latitude and longitude must both be provided together")
    if lat is None or lon is None:
        return None, None

    if not lat.is_finite() or not lon.is_finite():
        raise ValueError("Latitude and longitude must be finite numbers")
    if lat < _MIN_LATITUDE or lat > _MAX_LATITUDE:
        raise ValueError("Latitude must be between -90 and 90")
    if lon < _MIN_LONGITUDE or lon > _MAX_LONGITUDE:
        raise ValueError("Longitude must be between -180 and 180")

    for field_name, value in (("latitude", lat), ("longitude", lon)):
        exponent = value.as_tuple().exponent
        if isinstance(exponent, int) and exponent < -_MAX_COORDINATE_DECIMAL_PLACES:
            raise ValueError(
                f"{field_name} must have at most {_MAX_COORDINATE_DECIMAL_PLACES} decimal places"
            )

    return lat, lon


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
