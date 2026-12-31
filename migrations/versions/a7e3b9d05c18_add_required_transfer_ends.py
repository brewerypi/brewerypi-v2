"""add event_frame_templates required source and destination

Revision ID: a7e3b9d05c18
Revises: c8d4e6f1a352
Create Date: 2026-12-30 00:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a7e3b9d05c18'
down_revision: Union[str, Sequence[str], None] = 'c8d4e6f1a352'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = ('is_source_required', 'is_destination_required')


def upgrade() -> None:
    """Upgrade schema: both off, so nothing changes until one is set."""
    # Plain ADD/DROP COLUMN: no table rebuild, so nothing else is touched.
    for column in COLUMNS:
        op.add_column(
            'event_frame_templates',
            sa.Column(
                column,
                sa.Boolean(),
                server_default=sa.text('0'),
                nullable=False,
            ),
        )


def downgrade() -> None:
    """Downgrade schema."""
    for column in reversed(COLUMNS):
        op.drop_column('event_frame_templates', column)
