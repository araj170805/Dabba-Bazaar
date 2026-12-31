"""Customer address management business logic, locking, and transactions."""

import uuid

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import (
    BadRequestError,
    ConflictError,
    NotFoundError,
)
from app.core.logging import get_logger
from app.models import CustomerAddress, User
from app.schemas.address import (
    CustomerAddressCreateRequest,
    CustomerAddressResponse,
    CustomerAddressUpdateRequest,
)

logger = get_logger(__name__)

_ADDRESS_USER_FK_CONSTRAINT = "fk_customer_addresses_user_id_users"
_ADDRESS_DEFAULT_UNIQUE_INDEX = "uq_customer_addresses_default_per_user"
_ADDRESS_CHECK_CONSTRAINTS = frozenset(
    {
        "ck_customer_addresses_label_not_empty",
        "ck_customer_addresses_latitude_range",
        "ck_customer_addresses_longitude_range",
    }
)
_PG_FOREIGN_KEY_VIOLATION_SQLSTATE = "23503"


def _extract_pg_diag(exc: IntegrityError) -> tuple[str | None, str | None, str | None]:
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None)
    diag = getattr(orig, "diag", None)
    constraint_name = getattr(diag, "constraint_name", None)
    table_name = getattr(diag, "table_name", None)
    return sqlstate, constraint_name, table_name


def _map_address_write_integrity_error(
    exc: IntegrityError,
) -> BadRequestError | ConflictError | None:
    _, constraint_name, _ = _extract_pg_diag(exc)
    if constraint_name == _ADDRESS_DEFAULT_UNIQUE_INDEX:
        return ConflictError(
            message="Another default address already exists for this account",
            code="DEFAULT_ADDRESS_CONFLICT",
        )
    if constraint_name in _ADDRESS_CHECK_CONSTRAINTS:
        return BadRequestError(
            message="Address data violates database constraints",
            code="INVALID_ADDRESS_DATA",
        )
    return None


def _get_owned_address(
    db: Session,
    address_id: uuid.UUID,
    user_id: uuid.UUID,
) -> CustomerAddress:
    address = db.scalar(
        select(CustomerAddress).where(
            CustomerAddress.id == address_id,
            CustomerAddress.user_id == user_id,
        )
    )
    if address is None:
        raise NotFoundError(
            message="Address not found",
            code="ADDRESS_NOT_FOUND",
        )
    return address


def _lock_user(db: Session, user_id: uuid.UUID) -> None:
    """Acquire row lock on the parent User row to serialize default-address updates."""
    db.execute(select(User.id).where(User.id == user_id).with_for_update()).scalar_one()


def _clear_default_addresses(db: Session, user_id: uuid.UUID) -> None:
    """Clear any existing default address for the given user."""
    db.execute(
        update(CustomerAddress)
        .where(
            CustomerAddress.user_id == user_id,
            CustomerAddress.is_default.is_(True),
        )
        .values(is_default=False)
    )


def create_address(
    db: Session,
    user: User,
    payload: CustomerAddressCreateRequest,
) -> CustomerAddressResponse:
    """Create a delivery address for the authenticated customer."""
    address = CustomerAddress(
        user_id=user.id,
        label=payload.label,
        recipient_name=payload.recipient_name,
        phone_number=payload.phone_number,
        address_line=payload.address_line,
        landmark=payload.landmark,
        city=payload.city,
        state=payload.state,
        postal_code=payload.postal_code,
        latitude=payload.latitude,
        longitude=payload.longitude,
        is_default=payload.is_default,
    )
    try:
        if payload.is_default:
            _lock_user(db, user.id)
            _clear_default_addresses(db, user.id)
        db.add(address)
        db.commit()
        db.refresh(address)
    except IntegrityError as exc:
        db.rollback()
        mapped = _map_address_write_integrity_error(exc)
        if mapped is not None:
            raise mapped from exc
        raise
    except Exception:
        db.rollback()
        raise

    logger.info(
        "Customer address created",
        extra={
            "address_id": str(address.id),
            "user_id": str(user.id),
            "is_default": address.is_default,
        },
    )
    return CustomerAddressResponse.model_validate(address)


def list_addresses(db: Session, user: User) -> list[CustomerAddressResponse]:
    """List the authenticated customer's addresses (default first, then newest first)."""
    stmt = (
        select(CustomerAddress)
        .where(CustomerAddress.user_id == user.id)
        .order_by(
            CustomerAddress.is_default.desc(),
            CustomerAddress.created_at.desc(),
            CustomerAddress.id.desc(),
        )
    )
    addresses = db.scalars(stmt).all()
    return [CustomerAddressResponse.model_validate(addr) for addr in addresses]


def get_address(
    db: Session,
    user: User,
    address_id: uuid.UUID,
) -> CustomerAddressResponse:
    """Fetch a single delivery address owned by the authenticated customer."""
    address = _get_owned_address(db, address_id, user.id)
    return CustomerAddressResponse.model_validate(address)


def update_address(
    db: Session,
    user: User,
    address_id: uuid.UUID,
    payload: CustomerAddressUpdateRequest,
) -> CustomerAddressResponse:
    """Partially update an address owned by the authenticated customer."""
    address = _get_owned_address(db, address_id, user.id)
    updates = payload.model_dump(exclude_unset=True)

    resulting_latitude = (
        updates["latitude"] if "latitude" in updates else address.latitude
    )
    resulting_longitude = (
        updates["longitude"] if "longitude" in updates else address.longitude
    )
    if (resulting_latitude is None) != (resulting_longitude is None):
        raise BadRequestError(
            message="Latitude and longitude must both be set or both be null",
            code="INVALID_COORDINATES",
        )

    for field, value in updates.items():
        setattr(address, field, value)

    try:
        db.commit()
        db.refresh(address)
    except IntegrityError as exc:
        db.rollback()
        mapped = _map_address_write_integrity_error(exc)
        if mapped is not None:
            raise mapped from exc
        raise
    except Exception:
        db.rollback()
        raise

    logger.info(
        "Customer address updated",
        extra={
            "address_id": str(address.id),
            "user_id": str(user.id),
            "updated_fields": sorted(updates.keys()),
        },
    )
    return CustomerAddressResponse.model_validate(address)


def set_default_address(
    db: Session,
    user: User,
    address_id: uuid.UUID,
) -> CustomerAddressResponse:
    """Atomically and idempotently set an owned address as the customer's default."""
    try:
        # Lock parent User row first to preserve consistent lock ordering.
        _lock_user(db, user.id)

        address = _get_owned_address(db, address_id, user.id)
        if address.is_default:
            db.rollback()
            return CustomerAddressResponse.model_validate(address)

        _clear_default_addresses(db, user.id)
        address.is_default = True
        db.commit()
        db.refresh(address)
    except IntegrityError as exc:
        db.rollback()
        mapped = _map_address_write_integrity_error(exc)
        if mapped is not None:
            raise mapped from exc
        raise
    except Exception:
        db.rollback()
        raise

    logger.info(
        "Customer default address updated",
        extra={"address_id": str(address.id), "user_id": str(user.id)},
    )
    return CustomerAddressResponse.model_validate(address)


def delete_address(
    db: Session,
    user: User,
    address_id: uuid.UUID,
) -> None:
    """Hard-delete an address owned by the authenticated customer."""
    address = _get_owned_address(db, address_id, user.id)
    try:
        db.delete(address)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        sqlstate, constraint_name, table_name = _extract_pg_diag(exc)
        is_referencing_fk = (
            sqlstate == _PG_FOREIGN_KEY_VIOLATION_SQLSTATE
            and constraint_name is not None
            and constraint_name != _ADDRESS_USER_FK_CONSTRAINT
            and table_name != "customer_addresses"
        )
        if is_referencing_fk:
            raise ConflictError(
                message="Address cannot be deleted because it is referenced by other records",
                code="ADDRESS_IN_USE",
            ) from exc
        raise
    except Exception:
        db.rollback()
        raise

    logger.info(
        "Customer address deleted",
        extra={"address_id": str(address_id), "user_id": str(user.id)},
    )
