"""add measurement_views: named choices of a batch type's measurements

Revision ID: d1f6a83b40e7
Revises: b4d2f8e61c09
Create Date: 2027-01-01 00:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'd1f6a83b40e7'
down_revision: Union[str, Sequence[str], None] = 'b4d2f8e61c09'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Two new tables and nothing else: no batch type has a view until an
# administrator makes one, so every batch page shows what it did before.

VIEWS = 'measurement_views'
ITEMS = 'measurement_view_items'
ONE_DEFAULT = 'ix_measurement_views_one_default'
ITEM_INDEXED = ('event_frame_attribute_template_id', 'measurement_view_id')


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        VIEWS,
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('event_frame_template_id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=45), nullable=False),
        sa.Column(
            'is_default',
            sa.Boolean(),
            server_default=sa.text('0'),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ['event_frame_template_id'],
            ['event_frame_templates.id'],
            name=op.f(
                'fk_measurement_views_event_frame_template_id'
                '_event_frame_templates'
            ),
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_measurement_views')),
        sa.UniqueConstraint(
            'event_frame_template_id',
            'name',
            name=op.f('uq_measurement_views_event_frame_template_id'),
        ),
    )
    op.create_index(
        op.f('ix_measurement_views_event_frame_template_id'),
        VIEWS,
        ['event_frame_template_id'],
        unique=False,
    )
    op.create_index(
        ONE_DEFAULT,
        VIEWS,
        ['event_frame_template_id'],
        unique=True,
        sqlite_where=sa.text('is_default'),
        postgresql_where=sa.text('is_default'),
    )
    op.create_table(
        ITEMS,
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('measurement_view_id', sa.Integer(), nullable=False),
        sa.Column(
            'event_frame_attribute_template_id', sa.Integer(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ['event_frame_attribute_template_id'],
            ['event_frame_attribute_templates.id'],
            name=op.f(
                'fk_measurement_view_items_event_frame_attribute_template_id'
                '_event_frame_attribute_templates'
            ),
        ),
        sa.ForeignKeyConstraint(
            ['measurement_view_id'],
            ['measurement_views.id'],
            name=op.f(
                'fk_measurement_view_items_measurement_view_id'
                '_measurement_views'
            ),
        ),
        sa.PrimaryKeyConstraint(
            'id', name=op.f('pk_measurement_view_items')
        ),
        sa.UniqueConstraint(
            'measurement_view_id',
            'event_frame_attribute_template_id',
            name=op.f('uq_measurement_view_items_measurement_view_id'),
        ),
    )
    for column in ITEM_INDEXED:
        op.create_index(
            op.f(f'ix_{ITEMS}_{column}'), ITEMS, [column], unique=False
        )


def downgrade() -> None:
    """Downgrade schema."""
    for column in ITEM_INDEXED:
        op.drop_index(op.f(f'ix_{ITEMS}_{column}'), table_name=ITEMS)
    op.drop_table(ITEMS)
    op.drop_index(ONE_DEFAULT, table_name=VIEWS)
    op.drop_index(
        op.f('ix_measurement_views_event_frame_template_id'),
        table_name=VIEWS,
    )
    op.drop_table(VIEWS)
