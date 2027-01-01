"""add decimal_places to event_frame_attribute_templates

Revision ID: b4d2f8e61c09
Revises: a7e3b9d05c18
Create Date: 2026-12-30 00:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from brewerypi.database import NAMING_CONVENTION

# revision identifiers, used by Alembic.
revision: str = 'b4d2f8e61c09'
down_revision: Union[str, Sequence[str], None] = 'a7e3b9d05c18'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The new check needs batch mode's rebuild of event_frame_attribute_templates,
# whose four checks SQLAlchemy's SQLite dialect does not reflect: a reflected
# rebuild would silently drop them (the trap d52f7c1a9e04 spells out). So the
# table is spelled out here as it stands and passed as copy_from, and its
# indexes, which the rebuild takes with the old table, are re-created.
# Existing rows get no decimal places, so every value shows as before.

TEMPLATES = 'event_frame_attribute_templates'
TEMPLATE_INDEXED = (
    'default_end_lookup_value_id',
    'default_start_lookup_value_id',
    'event_frame_template_id',
    'lookup_id',
    'measurement_unit_id',
)
DECIMAL_PLACES_FOR_CALCULATED = (
    'decimal_places IS NULL OR (is_calculated'
    ' AND decimal_places BETWEEN 0 AND 6)'
)


def _templates(with_decimal_places: bool) -> sa.Table:
    """The table as it stands before the operation, for copy_from.

    Indexes are omitted: the rebuild drops them with the table, so each is
    re-created explicitly afterwards.
    """
    columns = [
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('event_frame_template_id', sa.Integer(), nullable=False),
        sa.Column('lookup_id', sa.Integer(), nullable=True),
        sa.Column('measurement_unit_id', sa.Integer(), nullable=True),
        sa.Column('name', sa.String(length=45), nullable=False),
        sa.Column('description', sa.String(length=255), nullable=True),
        sa.Column('default_start_value', sa.Float(), nullable=True),
        sa.Column('default_end_value', sa.Float(), nullable=True),
        sa.Column(
            'default_start_lookup_value_id', sa.Integer(), nullable=True
        ),
        sa.Column('default_end_lookup_value_id', sa.Integer(), nullable=True),
        sa.Column(
            'is_property',
            sa.Boolean(),
            server_default=sa.text('0'),
            nullable=False,
        ),
        sa.Column(
            'is_required',
            sa.Boolean(),
            server_default=sa.text('0'),
            nullable=False,
        ),
        sa.Column(
            'is_calculated',
            sa.Boolean(),
            server_default=sa.text('0'),
            nullable=False,
        ),
        sa.Column('calculation', sa.String(length=500), nullable=True),
    ]
    checks = [
        sa.CheckConstraint(
            'is_property OR NOT is_required',
            name='required_needs_property',
        ),
        sa.CheckConstraint(
            'NOT is_property OR (default_end_value IS NULL'
            ' AND default_end_lookup_value_id IS NULL)',
            name='property_no_end_default',
        ),
        sa.CheckConstraint(
            '(is_calculated AND calculation IS NOT NULL)'
            ' OR (NOT is_calculated AND calculation IS NULL)',
            name='calculation_matches_flag',
        ),
        sa.CheckConstraint(
            'NOT is_calculated OR (NOT is_required AND lookup_id IS NULL'
            ' AND default_start_value IS NULL AND default_end_value IS NULL'
            ' AND default_start_lookup_value_id IS NULL'
            ' AND default_end_lookup_value_id IS NULL)',
            name='calculated_is_numeric_without_entry',
        ),
    ]
    if with_decimal_places:
        columns.append(_decimal_places_column())
        checks.append(
            sa.CheckConstraint(
                DECIMAL_PLACES_FOR_CALCULATED,
                name='decimal_places_for_calculated',
            )
        )
    return sa.Table(
        TEMPLATES,
        sa.MetaData(naming_convention=NAMING_CONVENTION),
        *columns,
        *checks,
        sa.ForeignKeyConstraint(
            ['default_end_lookup_value_id'], ['lookup_values.id']
        ),
        sa.ForeignKeyConstraint(
            ['default_start_lookup_value_id'], ['lookup_values.id']
        ),
        sa.ForeignKeyConstraint(
            ['event_frame_template_id'], ['event_frame_templates.id']
        ),
        sa.ForeignKeyConstraint(['lookup_id'], ['lookups.id']),
        sa.ForeignKeyConstraint(
            ['measurement_unit_id'], ['measurement_units.id']
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('event_frame_template_id', 'name'),
    )


def _decimal_places_column() -> sa.Column:
    return sa.Column('decimal_places', sa.Integer(), nullable=True)


def _create_template_indexes() -> None:
    for column in TEMPLATE_INDEXED:
        op.create_index(
            op.f(f'ix_{TEMPLATES}_{column}'), TEMPLATES, [column], unique=False
        )


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table(
        TEMPLATES, copy_from=_templates(with_decimal_places=False)
    ) as batch_op:
        batch_op.add_column(_decimal_places_column())
        batch_op.create_check_constraint(
            op.f(f'ck_{TEMPLATES}_decimal_places_for_calculated'),
            DECIMAL_PLACES_FOR_CALCULATED,
        )
    _create_template_indexes()


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table(
        TEMPLATES, copy_from=_templates(with_decimal_places=True)
    ) as batch_op:
        batch_op.drop_constraint(
            op.f(f'ck_{TEMPLATES}_decimal_places_for_calculated'),
            type_='check',
        )
        batch_op.drop_column('decimal_places')
    _create_template_indexes()
