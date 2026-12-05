"""zen_objects.muted_until for timed mutes

Revision ID: b7d41c2e9f10
Revises: aab977eefb55
Create Date: 2026-12-05 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b7d41c2e9f10"
down_revision: Union[str, None] = "aab977eefb55"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("zen_objects", schema=None) as batch_op:
        batch_op.add_column(sa.Column("muted_until", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("zen_objects", schema=None) as batch_op:
        batch_op.drop_column("muted_until")
