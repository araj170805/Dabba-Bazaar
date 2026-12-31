"""add_pg_trgm_search_indexes

Revision ID: 42992761fb1a
Revises: 588cb5ebec22
Create Date: 2026-12-31 23:24:42.366473

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '42992761fb1a'
down_revision: Union[str, Sequence[str], None] = '588cb5ebec22'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.create_index('ix_meals_name_trgm', 'meals', ['name'], unique=False, postgresql_using='gin', postgresql_ops={'name': 'gin_trgm_ops'})
    op.create_index('ix_provider_profiles_business_name_trgm', 'provider_profiles', ['business_name'], unique=False, postgresql_using='gin', postgresql_ops={'business_name': 'gin_trgm_ops'})


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_provider_profiles_business_name_trgm', table_name='provider_profiles', postgresql_using='gin', postgresql_ops={'business_name': 'gin_trgm_ops'})
    op.drop_index('ix_meals_name_trgm', table_name='meals', postgresql_using='gin', postgresql_ops={'name': 'gin_trgm_ops'})
    # Only drop pg_trgm if the current role owns it and no other database objects depend on it.
    op.execute(
        """
        DO $$
        DECLARE
            ext_oid oid;
            ext_owner name;
            dep_count bigint;
        BEGIN
            SELECT e.oid, r.rolname
            INTO ext_oid, ext_owner
            FROM pg_extension e
            JOIN pg_roles r ON r.oid = e.extowner
            WHERE e.extname = 'pg_trgm';

            IF ext_oid IS NOT NULL AND ext_owner = current_user THEN
                SELECT count(*)
                INTO dep_count
                FROM pg_depend d
                WHERE d.refobjid = ext_oid
                  AND d.deptype IN ('n', 'a', 'i');

                IF dep_count = 0 THEN
                    DROP EXTENSION IF EXISTS pg_trgm;
                END IF;
            END IF;
        END $$;
        """
    )
