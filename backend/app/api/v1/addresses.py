"""Customer delivery address API v1 endpoints."""

import uuid

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.api.dependencies.auth import require_customer
from app.database.session import get_db
from app.models import User
from app.schemas.address import (
    CustomerAddressCreateRequest,
    CustomerAddressResponse,
    CustomerAddressUpdateRequest,
)
from app.services import address_service

router = APIRouter(prefix="/addresses", tags=["Addresses"])


@router.post(
    "",
    response_model=CustomerAddressResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a delivery address for the authenticated customer",
)
def create_address(
    payload: CustomerAddressCreateRequest,
    current_user: User = Depends(require_customer),
    db: Session = Depends(get_db),
) -> CustomerAddressResponse:
    """Create a new delivery address owned by the authenticated active customer."""
    return address_service.create_address(db, current_user, payload)


@router.get(
    "",
    response_model=list[CustomerAddressResponse],
    status_code=status.HTTP_200_OK,
    summary="List delivery addresses for the authenticated customer",
)
def list_addresses(
    current_user: User = Depends(require_customer),
    db: Session = Depends(get_db),
) -> list[CustomerAddressResponse]:
    """List owned delivery addresses ordered default-first, then newest-first."""
    return address_service.list_addresses(db, current_user)


@router.get(
    "/{address_id}",
    response_model=CustomerAddressResponse,
    status_code=status.HTTP_200_OK,
    summary="Get a delivery address owned by the authenticated customer",
)
def get_address(
    address_id: uuid.UUID,
    current_user: User = Depends(require_customer),
    db: Session = Depends(get_db),
) -> CustomerAddressResponse:
    """Retrieve a single delivery address owned by the authenticated customer."""
    return address_service.get_address(db, current_user, address_id)


@router.patch(
    "/{address_id}",
    response_model=CustomerAddressResponse,
    status_code=status.HTTP_200_OK,
    summary="Update a delivery address owned by the authenticated customer",
)
def update_address(
    address_id: uuid.UUID,
    payload: CustomerAddressUpdateRequest,
    current_user: User = Depends(require_customer),
    db: Session = Depends(get_db),
) -> CustomerAddressResponse:
    """Partially update a delivery address owned by the authenticated customer."""
    return address_service.update_address(db, current_user, address_id, payload)


@router.delete(
    "/{address_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a delivery address owned by the authenticated customer",
)
def delete_address(
    address_id: uuid.UUID,
    current_user: User = Depends(require_customer),
    db: Session = Depends(get_db),
) -> Response:
    """Delete a delivery address owned by the authenticated customer."""
    address_service.delete_address(db, current_user, address_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch(
    "/{address_id}/default",
    response_model=CustomerAddressResponse,
    status_code=status.HTTP_200_OK,
    summary="Set an owned delivery address as the default address",
)
def set_default_address(
    address_id: uuid.UUID,
    current_user: User = Depends(require_customer),
    db: Session = Depends(get_db),
) -> CustomerAddressResponse:
    """Atomically set an owned delivery address as the customer's default."""
    return address_service.set_default_address(db, current_user, address_id)
