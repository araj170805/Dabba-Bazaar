"""Pure Python unit tests for app.utils.geo and coordinate registration schemas."""

from decimal import Decimal
import math

from pydantic import ValidationError
import pytest

from app.schemas.auth import ProviderRegisterRequest
from app.schemas.validators import validate_coordinate_pair
from app.utils.geo import (
    EARTH_RADIUS_KM,
    calculate_bounding_box,
    haversine_distance_km,
)


def test_normal_bounding_box_calculation() -> None:
    lat = 12.9716
    lon = 77.5946
    radius_km = 10.0

    bbox = calculate_bounding_box(lat, lon, radius_km)
    theta = radius_km / EARTH_RADIUS_KM
    expected_delta_lat = math.degrees(theta)
    expected_delta_lon = math.degrees(math.asin(math.sin(theta) / math.cos(math.radians(lat))))

    assert bbox.omit_longitude_filter is False
    assert bbox.wraps_antimeridian is False
    assert bbox.min_lat == pytest.approx(lat - expected_delta_lat)
    assert bbox.max_lat == pytest.approx(lat + expected_delta_lat)
    assert bbox.min_lon == pytest.approx(lon - expected_delta_lon)
    assert bbox.max_lon == pytest.approx(lon + expected_delta_lon)


def test_bounding_box_pole_coverage_and_latitude_clamping() -> None:
    north = calculate_bounding_box(89.5, 45.0, 100.0)
    assert north.max_lat == 90.0
    assert north.min_lat > 88.0
    assert north.omit_longitude_filter is True
    assert north.wraps_antimeridian is False
    assert north.min_lon is None
    assert north.max_lon is None

    south = calculate_bounding_box(-89.5, -120.0, 100.0)
    assert south.min_lat == -90.0
    assert south.max_lat < -88.0
    assert south.omit_longitude_filter is True
    assert south.wraps_antimeridian is False
    assert south.min_lon is None
    assert south.max_lon is None

    exact_pole = calculate_bounding_box(90.0, 0.0, 10.0)
    assert exact_pole.max_lat == 90.0
    assert exact_pole.omit_longitude_filter is True

    whole_globe = calculate_bounding_box(0.0, 0.0, 25000.0)
    assert whole_globe.min_lat == -90.0
    assert whole_globe.max_lat == 90.0
    assert whole_globe.omit_longitude_filter is True


def test_bounding_box_antimeridian_wrapping() -> None:
    east_wrap = calculate_bounding_box(0.0, 179.8, 50.0)
    assert east_wrap.omit_longitude_filter is False
    assert east_wrap.wraps_antimeridian is True
    assert east_wrap.min_lon is not None and east_wrap.max_lon is not None
    assert 179.0 < east_wrap.min_lon < 179.8
    assert -180.0 < east_wrap.max_lon < -179.0

    west_wrap = calculate_bounding_box(0.0, -179.8, 50.0)
    assert west_wrap.omit_longitude_filter is False
    assert west_wrap.wraps_antimeridian is True
    assert west_wrap.min_lon is not None and west_wrap.max_lon is not None
    assert 179.0 < west_wrap.min_lon < 180.0
    assert -179.8 < west_wrap.max_lon < -179.0


@pytest.mark.parametrize(
    ("lat", "lon", "radius"),
    [
        (-90.0001, 0.0, 5.0),
        (90.0001, 0.0, 5.0),
        (float("nan"), 0.0, 5.0),
        (float("inf"), 0.0, 5.0),
        (0.0, -180.0001, 5.0),
        (0.0, 180.0001, 5.0),
        (0.0, float("nan"), 5.0),
        (0.0, float("-inf"), 5.0),
        (0.0, 0.0, 0.0),
        (0.0, 0.0, -10.0),
        (0.0, 0.0, float("nan")),
        (0.0, 0.0, float("inf")),
        (True, 0.0, 5.0),
        (0.0, 0.0, True),
    ],
)
def test_calculate_bounding_box_rejects_invalid_inputs(
    lat: float | bool,
    lon: float | bool,
    radius: float | bool,
) -> None:
    with pytest.raises(ValueError):
        calculate_bounding_box(lat, lon, radius)


def test_haversine_distance_km_edge_cases_and_stability() -> None:
    # Same-coordinate distance is exactly 0
    assert haversine_distance_km(12.9716, 77.5946, 12.9716, 77.5946) == 0.0
    assert (
        haversine_distance_km(
            Decimal("12.971600"),
            Decimal("77.594600"),
            Decimal("12.971600"),
            Decimal("77.594600"),
        )
        == 0.0
    )

    # Decimal bounding box calculation matches float calculation
    dec_bbox = calculate_bounding_box(
        Decimal("12.971600"), Decimal("77.594600"), Decimal("10")
    )
    flt_bbox = calculate_bounding_box(12.9716, 77.5946, 10.0)
    assert dec_bbox == flt_bbox

    # Small distance (~111 meters for 0.001 degree latitude)
    short_km = haversine_distance_km(12.9716, 77.5946, 12.9726, 77.5946)
    assert 0.110 < short_km < 0.112

    # Antipodal points (clamping protects asin(sqrt(a)) from domain errors)
    antipodal_equator = haversine_distance_km(0.0, 0.0, 0.0, 180.0)
    assert antipodal_equator == pytest.approx(math.pi * EARTH_RADIUS_KM, rel=1e-12)

    poles = haversine_distance_km(90.0, 123.0, -90.0, -45.0)
    assert poles == pytest.approx(math.pi * EARTH_RADIUS_KM, rel=1e-12)

    # Tiny perturbation must stay finite and non-negative
    micro = haversine_distance_km(12.9716, 77.5946, 12.9716 + 1e-12, 77.5946 - 1e-12)
    assert math.isfinite(micro)
    assert 0.0 <= micro < 1e-6

    with pytest.raises(ValueError):
        haversine_distance_km(91.0, 0.0, 0.0, 0.0)
    with pytest.raises(ValueError):
        haversine_distance_km(0.0, 0.0, 0.0, -181.0)


def test_provider_register_request_coordinate_validation_unit() -> None:
    base = {
        "full_name": "Annapurna Devi",
        "email": "kitchen@example.com",
        "password": "KitchenPass123",
        "business_name": "Annapurna Kitchen",
        "contact_phone": "+919811112222",
        "address_line_1": "42 Indiranagar",
        "city": "Bengaluru",
        "state": "Karnataka",
        "postal_code": "560038",
    }

    # Both omitted succeeds
    omitted = ProviderRegisterRequest(**base)
    assert omitted.latitude is None
    assert omitted.longitude is None

    # Both valid 6-decimal coordinates succeed
    paired = ProviderRegisterRequest(
        **base,
        latitude=Decimal("12.971600"),
        longitude=Decimal("77.594600"),
    )
    assert paired.latitude == Decimal("12.971600")
    assert paired.longitude == Decimal("77.594600")

    # Unpaired, out-of-range, excessive precision, NaN, Infinity rejected
    invalid_cases = [
        {"latitude": Decimal("12.971600")},
        {"longitude": Decimal("77.594600")},
        {"latitude": Decimal("12.971600"), "longitude": None},
        {"latitude": None, "longitude": Decimal("77.594600")},
        {"latitude": Decimal("-90.000001"), "longitude": Decimal("77.594600")},
        {"latitude": Decimal("90.000001"), "longitude": Decimal("77.594600")},
        {"latitude": Decimal("12.971600"), "longitude": Decimal("-180.000001")},
        {"latitude": Decimal("12.971600"), "longitude": Decimal("180.000001")},
        {"latitude": Decimal("12.9716001"), "longitude": Decimal("77.594600")},
        {"latitude": Decimal("12.971600"), "longitude": Decimal("77.5946001")},
        {"latitude": Decimal("12.9716000"), "longitude": Decimal("77.594600")},
        {"latitude": Decimal("NaN"), "longitude": Decimal("77.594600")},
        {"latitude": Decimal("Infinity"), "longitude": Decimal("77.594600")},
        {"latitude": Decimal("12.971600"), "longitude": Decimal("-Infinity")},
    ]
    for coords in invalid_cases:
        with pytest.raises(ValidationError):
            ProviderRegisterRequest(**base, **coords)

    # Shared helper rejects malformed values directly
    with pytest.raises(ValueError):
        validate_coordinate_pair(Decimal("NaN"), Decimal("77.0"))
    with pytest.raises(ValueError):
        validate_coordinate_pair(Decimal("12.1234567"), Decimal("77.0"))
