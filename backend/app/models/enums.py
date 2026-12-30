"""Domain enumeration types for database models."""

from enum import StrEnum


class UserRole(StrEnum):
    """Supported account roles in TiffinConnect."""

    CUSTOMER = "customer"
    PROVIDER = "provider"
    ADMIN = "admin"


class UserStatus(StrEnum):
    """Account lifecycle states."""

    PENDING = "pending"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    DEACTIVATED = "deactivated"


class VerificationStatus(StrEnum):
    """Verification states for tiffin provider profiles."""

    PENDING = "pending"
    VERIFIED = "verified"
    REJECTED = "rejected"
    SUSPENDED = "suspended"
