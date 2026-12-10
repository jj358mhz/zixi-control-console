"""live state on sources: online, bitrate, up since

Revision ID: f4b8d2c6e013
Revises: e1a7c3f5b902
Create Date: 2026-12-09 23:30:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f4b8d2c6e013"
down_revision: Union[str, None] = "e1a7c3f5b902"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("zen_objects") as batch:
        batch.add_column(sa.Column("live_online", sa.Boolean(), nullable=True))
        batch.add_column(sa.Column("live_bitrate", sa.Float(), nullable=True))
        batch.add_column(sa.Column("live_up_since", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("zen_objects") as batch:
        batch.drop_column("live_up_since")
        batch.drop_column("live_bitrate")
        batch.drop_column("live_online")
