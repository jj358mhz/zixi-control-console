"""ZEN accounts: an optional administrator key for workbook plan and apply

Revision ID: a3c5e7b9d104
Revises: c7e2a9d4f186
Create Date: 2026-12-16 18:30:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a3c5e7b9d104"
down_revision: Union[str, None] = "c7e2a9d4f186"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("zen_accounts") as batch:
        batch.add_column(sa.Column("admin_key_encrypted", sa.Text(), nullable=True))
        batch.add_column(sa.Column("admin_key_expires_on", sa.Date(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("zen_accounts") as batch:
        batch.drop_column("admin_key_expires_on")
        batch.drop_column("admin_key_encrypted")
