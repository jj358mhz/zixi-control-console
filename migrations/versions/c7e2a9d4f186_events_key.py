"""ZEN accounts: an optional second, read-only key for the events log

Revision ID: c7e2a9d4f186
Revises: b8d3f6a2c915
Create Date: 2026-12-15 16:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c7e2a9d4f186"
down_revision: Union[str, None] = "b8d3f6a2c915"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("zen_accounts") as batch:
        batch.add_column(sa.Column("events_key_encrypted", sa.Text(), nullable=True))
        batch.add_column(sa.Column("events_key_expires_on", sa.Date(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("zen_accounts") as batch:
        batch.drop_column("events_key_expires_on")
        batch.drop_column("events_key_encrypted")
