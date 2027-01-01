"""add_coordinate_pairing_constraints

Revision ID: 7a7ade9d9629
Revises: 42992761fb1a
Create Date: 2027-01-02 00:02:03.555617

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '7a7ade9d9629'
down_revision: Union[str, Sequence[str], None] = '42992761fb1a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        """
        DO $$
        DECLARE
            invalid_provider_count bigint;
            invalid_address_count bigint;
        BEGIN
            SELECT count(*) INTO invalid_provider_count
            FROM provider_profiles
            WHERE (latitude IS NULL) <> (longitude IS NULL);

            IF invalid_provider_count > 0 THEN
                RAISE EXCEPTION
                    'Migration aborted: % existing row(s) in provider_profiles have only one coordinate set (latitude or longitude is NULL without the other). Fix or clear incomplete coordinates before applying ck_provider_profiles_coordinates_pair.',
                    invalid_provider_count
                    USING ERRCODE = 'check_violation';
            END IF;

            SELECT count(*) INTO invalid_address_count
            FROM customer_addresses
            WHERE (latitude IS NULL) <> (longitude IS NULL);

            IF invalid_address_count > 0 THEN
                RAISE EXCEPTION
                    'Migration aborted: % existing row(s) in customer_addresses have only one coordinate set (latitude or longitude is NULL without the other). Fix or clear incomplete coordinates before applying ck_customer_addresses_coordinates_pair.',
                    invalid_address_count
                    USING ERRCODE = 'check_violation';
            END IF;
        END $$;
        """
    )

    op.create_check_constraint(
        op.f("ck_provider_profiles_coordinates_pair"),
        "provider_profiles",
        "(latitude IS NULL AND longitude IS NULL) OR (latitude IS NOT NULL AND longitude IS NOT NULL)",
    )
    op.create_check_constraint(
        op.f("ck_customer_addresses_coordinates_pair"),
        "customer_addresses",
        "(latitude IS NULL AND longitude IS NULL) OR (latitude IS NOT NULL AND longitude IS NOT NULL)",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(
        op.f("ck_customer_addresses_coordinates_pair"),
        "customer_addresses",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_provider_profiles_coordinates_pair"),
        "provider_profiles",
        type_="check",
    )
