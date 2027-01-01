"""Shared spherical bounding-box and PostgreSQL Haversine geographic helpers."""

from dataclasses import dataclass
from decimal import Decimal
import math

from sqlalchemy import (
    ColumnElement,
    Float,
    Numeric,
    and_,
    cast,
    func,
    literal,
    or_,
)

# Mean spherical Earth radius in kilometers (IUGG / WGS84 mean radius).
EARTH_RADIUS_KM: float = 6371.0


@dataclass(frozen=True, slots=True)
class BoundingBox:
    """Spherical bounding box enclosing a circle of radius_km around (lat, lon)."""

    min_lat: float
    max_lat: float
    min_lon: float | None
    max_lon: float | None
    wraps_antimeridian: bool
    omit_longitude_filter: bool


def _to_finite_float(value: float | int | Decimal, field_name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a finite number")
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a finite number") from exc
    if not math.isfinite(numeric):
        raise ValueError(f"{field_name} must be a finite number")
    return numeric


def _validate_point(
    latitude: float | int | Decimal,
    longitude: float | int | Decimal,
) -> tuple[float, float]:
    lat = _to_finite_float(latitude, "latitude")
    lon = _to_finite_float(longitude, "longitude")
    if lat < -90.0 or lat > 90.0:
        raise ValueError("latitude must be between -90 and 90")
    if lon < -180.0 or lon > 180.0:
        raise ValueError("longitude must be between -180 and 180")
    return lat, lon


def calculate_bounding_box(
    latitude: float | int | Decimal,
    longitude: float | int | Decimal,
    radius_km: float | int | Decimal,
) -> BoundingBox:
    """Compute a spherical bounding box for a circle centered at (latitude, longitude).

    Handles latitude clamping at +/-90 degrees, circles covering either pole
    (where longitude bounds span all 360 degrees and must be omitted), and
    antimeridian (+/-180 degrees) wrapping.
    """
    lat, lon = _validate_point(latitude, longitude)
    radius = _to_finite_float(radius_km, "radius_km")
    if radius <= 0.0:
        raise ValueError("radius_km must be greater than 0")

    theta = radius / EARTH_RADIUS_KM
    if theta >= math.pi:
        return BoundingBox(
            min_lat=-90.0,
            max_lat=90.0,
            min_lon=None,
            max_lon=None,
            wraps_antimeridian=False,
            omit_longitude_filter=True,
        )

    delta_lat = math.degrees(theta)
    raw_min_lat = lat - delta_lat
    raw_max_lat = lat + delta_lat
    min_lat = max(-90.0, raw_min_lat)
    max_lat = min(90.0, raw_max_lat)

    covers_pole = raw_min_lat <= -90.0 or raw_max_lat >= 90.0
    lat_rad = math.radians(lat)
    cos_lat = math.cos(lat_rad)
    if covers_pole or cos_lat <= 1e-12:
        return BoundingBox(
            min_lat=min_lat,
            max_lat=max_lat,
            min_lon=None,
            max_lon=None,
            wraps_antimeridian=False,
            omit_longitude_filter=True,
        )

    sin_ratio = math.sin(theta) / cos_lat
    if abs(sin_ratio) >= 1.0:
        return BoundingBox(
            min_lat=min_lat,
            max_lat=max_lat,
            min_lon=None,
            max_lon=None,
            wraps_antimeridian=False,
            omit_longitude_filter=True,
        )

    delta_lon = math.degrees(math.asin(sin_ratio))
    raw_min_lon = lon - delta_lon
    raw_max_lon = lon + delta_lon

    if raw_min_lon < -180.0:
        return BoundingBox(
            min_lat=min_lat,
            max_lat=max_lat,
            min_lon=raw_min_lon + 360.0,
            max_lon=raw_max_lon,
            wraps_antimeridian=True,
            omit_longitude_filter=False,
        )
    if raw_max_lon > 180.0:
        return BoundingBox(
            min_lat=min_lat,
            max_lat=max_lat,
            min_lon=raw_min_lon,
            max_lon=raw_max_lon - 360.0,
            wraps_antimeridian=True,
            omit_longitude_filter=False,
        )

    return BoundingBox(
        min_lat=min_lat,
        max_lat=max_lat,
        min_lon=raw_min_lon,
        max_lon=raw_max_lon,
        wraps_antimeridian=False,
        omit_longitude_filter=False,
    )


def haversine_distance_km(
    latitude_1: float | int | Decimal,
    longitude_1: float | int | Decimal,
    latitude_2: float | int | Decimal,
    longitude_2: float | int | Decimal,
) -> float:
    """Compute great-circle Haversine distance in kilometers with numerical clamping."""
    lat1_deg, lon1_deg = _validate_point(latitude_1, longitude_1)
    lat2_deg, lon2_deg = _validate_point(latitude_2, longitude_2)

    lat1 = math.radians(lat1_deg)
    lon1 = math.radians(lon1_deg)
    lat2 = math.radians(lat2_deg)
    lon2 = math.radians(lon2_deg)

    delta_lat = lat2 - lat1
    delta_lon = lon2 - lon1

    a = (
        math.sin(delta_lat / 2.0) ** 2
        + math.cos(lat1) * math.cos(lat2) * (math.sin(delta_lon / 2.0) ** 2)
    )
    clamped_a = min(1.0, max(0.0, a))
    return 2.0 * EARTH_RADIUS_KM * math.asin(math.sqrt(clamped_a))


def bounding_box_predicate(
    lat_col: ColumnElement[Decimal | None],
    lon_col: ColumnElement[Decimal | None],
    bbox: BoundingBox,
) -> ColumnElement[bool]:
    """Build SQLAlchemy bounding-box predicates preserving Numeric column index usage."""
    min_lat_lit = literal(Decimal(repr(bbox.min_lat)), type_=Numeric)
    max_lat_lit = literal(Decimal(repr(bbox.max_lat)), type_=Numeric)

    lat_pred = and_(
        lat_col.is_not(None),
        lon_col.is_not(None),
        lat_col >= min_lat_lit,
        lat_col <= max_lat_lit,
    )
    if bbox.omit_longitude_filter or bbox.min_lon is None or bbox.max_lon is None:
        return lat_pred

    min_lon_lit = literal(Decimal(repr(bbox.min_lon)), type_=Numeric)
    max_lon_lit = literal(Decimal(repr(bbox.max_lon)), type_=Numeric)

    if bbox.wraps_antimeridian:
        lon_pred = or_(lon_col >= min_lon_lit, lon_col <= max_lon_lit)
    else:
        lon_pred = and_(lon_col >= min_lon_lit, lon_col <= max_lon_lit)

    return and_(lat_pred, lon_pred)


def haversine_distance_sql(
    target_lat_col: ColumnElement[Decimal | None],
    target_lon_col: ColumnElement[Decimal | None],
    origin_latitude: float | int | Decimal,
    origin_longitude: float | int | Decimal,
) -> ColumnElement[float]:
    """Build a PostgreSQL-safe clamped Haversine SQL distance expression in kilometers."""
    lat1_deg, lon1_deg = _validate_point(origin_latitude, origin_longitude)

    lat1_rad = func.radians(literal(lat1_deg, type_=Float))
    lon1_rad = func.radians(literal(lon1_deg, type_=Float))
    lat2_rad = func.radians(cast(target_lat_col, Float))
    lon2_rad = func.radians(cast(target_lon_col, Float))

    delta_lat = lat2_rad - lat1_rad
    delta_lon = lon2_rad - lon1_rad

    half = literal(2.0, type_=Float)
    square = literal(2.0, type_=Float)
    a = (
        func.pow(func.sin(delta_lat / half), square)
        + func.cos(lat1_rad)
        * func.cos(lat2_rad)
        * func.pow(func.sin(delta_lon / half), square)
    )
    clamped_a = func.greatest(
        literal(0.0, type_=Float),
        func.least(literal(1.0, type_=Float), a),
    )
    return literal(2.0 * EARTH_RADIUS_KM, type_=Float) * func.asin(
        func.sqrt(clamped_a)
    )


def haversine_distance_numeric_sql(
    target_lat_col: ColumnElement[Decimal | None],
    target_lon_col: ColumnElement[Decimal | None],
    origin_latitude: float | int | Decimal,
    origin_longitude: float | int | Decimal,
) -> ColumnElement[Decimal]:
    """Cast Haversine distance (km) to Numeric(12,6) for internal filtering and pagination."""
    return cast(
        haversine_distance_sql(
            target_lat_col,
            target_lon_col,
            origin_latitude,
            origin_longitude,
        ),
        Numeric(12, 6),
    )
