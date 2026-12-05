"""zen_objects.scte35_insertion

Revision ID: c3e8a5d17b20
Revises: b7d41c2e9f10
Create Date: 2026-12-05 14:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c3e8a5d17b20"
down_revision: Union[str, None] = "b7d41c2e9f10"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("zen_objects", schema=None) as batch_op:
        batch_op.add_column(sa.Column("scte35_insertion", sa.Boolean(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("zen_objects", schema=None) as batch_op:
        batch_op.drop_column("scte35_insertion")
