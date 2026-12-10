"""ZEN account API key expiry date

Revision ID: a5c9e1f3b724
Revises: f4b8d2c6e013
Create Date: 2026-12-10 10:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a5c9e1f3b724"
down_revision: Union[str, None] = "f4b8d2c6e013"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("zen_accounts") as batch:
        batch.add_column(sa.Column("api_key_expires_on", sa.Date(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("zen_accounts") as batch:
        batch.drop_column("api_key_expires_on")
