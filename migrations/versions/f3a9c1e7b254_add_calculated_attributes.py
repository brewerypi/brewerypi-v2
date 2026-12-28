"""add calculated attributes: two template columns and calculation_inputs

Revision ID: f3a9c1e7b254
Revises: e5b8a1c40f27
Create Date: 2026-12-27 00:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from brewerypi.database import NAMING_CONVENTION

# revision identifiers, used by Alembic.
revision: str = 'f3a9c1e7b254'
down_revision: Union[str, Sequence[str], None] = 'e5b8a1c40f27'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The new checks need batch mode's rebuild of event_frame_attribute_templates,
# and since e5b8a1c40f27 that table HAS checks, which SQLAlchemy's SQLite
# dialect does not reflect: a reflected rebuild would silently drop
# required_needs_property and property_no_end_default (the trap d52f7c1a9e04
# spells out). So the table is spelled out here and passed as copy_from, and
# its indexes, which the rebuild takes with the old table, are re-created.
# Existing rows become not calculated.

TEMPLATES = 'event_frame_attribute_templates'
INPUTS = 'calculation_inputs'
TEMPLATE_INDEXED = (
    'default_end_lookup_value_id',
    'default_start_lookup_value_id',
    'event_frame_template_id',
    'lookup_id',
    'measurement_unit_id',
)
INPUT_INDEXED = ('event_frame_attribute_template_id', 'input_template_id')

CALCULATION_MATCHES_FLAG = (
    '(is_calculated AND calculation IS NOT NULL)'
    ' OR (NOT is_calculated AND calculation IS NULL)'
)
CALCULATED_IS_NUMERIC_WITHOUT_ENTRY = (
    'NOT is_calculated OR (NOT is_required AND lookup_id IS NULL'
    ' AND default_start_value IS NULL AND default_end_value IS NULL'
    ' AND default_start_lookup_value_id IS NULL'
    ' AND default_end_lookup_value_id IS NULL)'
)


def _templates(with_calculation: bool) -> sa.Table:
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
    ]
    if with_calculation:
        columns.extend(_calculation_columns())
        checks.extend(
            [
                sa.CheckConstraint(
                    CALCULATION_MATCHES_FLAG,
                    name='calculation_matches_flag',
                ),
                sa.CheckConstraint(
                    CALCULATED_IS_NUMERIC_WITHOUT_ENTRY,
                    name='calculated_is_numeric_without_entry',
                ),
            ]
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


def _calculation_columns() -> list[sa.Column]:
    return [
        sa.Column(
            'is_calculated',
            sa.Boolean(),
            server_default=sa.text('0'),
            nullable=False,
        ),
        sa.Column('calculation', sa.String(length=500), nullable=True),
    ]


def _create_template_indexes() -> None:
    for column in TEMPLATE_INDEXED:
        op.create_index(
            op.f(f'ix_{TEMPLATES}_{column}'), TEMPLATES, [column], unique=False
        )


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table(
        TEMPLATES, copy_from=_templates(with_calculation=False)
    ) as batch_op:
        for column in _calculation_columns():
            batch_op.add_column(column)
        batch_op.create_check_constraint(
            op.f(f'ck_{TEMPLATES}_calculation_matches_flag'),
            CALCULATION_MATCHES_FLAG,
        )
        batch_op.create_check_constraint(
            op.f(f'ck_{TEMPLATES}_calculated_is_numeric_without_entry'),
            CALCULATED_IS_NUMERIC_WITHOUT_ENTRY,
        )
    _create_template_indexes()

    op.create_table(
        INPUTS,
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column(
            'event_frame_attribute_template_id', sa.Integer(), nullable=False
        ),
        sa.Column('variable', sa.String(length=45), nullable=False),
        sa.Column('input_template_id', sa.Integer(), nullable=False),
        sa.CheckConstraint(
            'input_template_id != event_frame_attribute_template_id',
            name=op.f('ck_calculation_inputs_not_itself'),
        ),
        sa.ForeignKeyConstraint(
            ['event_frame_attribute_template_id'],
            [f'{TEMPLATES}.id'],
            name=op.f(
                'fk_calculation_inputs_event_frame_attribute_template_id'
                '_event_frame_attribute_templates'
            ),
        ),
        sa.ForeignKeyConstraint(
            ['input_template_id'],
            [f'{TEMPLATES}.id'],
            name=op.f(
                'fk_calculation_inputs_input_template_id'
                '_event_frame_attribute_templates'
            ),
            ondelete='RESTRICT',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_calculation_inputs')),
        sa.UniqueConstraint(
            'event_frame_attribute_template_id',
            'variable',
            name=op.f('uq_calculation_inputs_event_frame_attribute_template_id'),
        ),
    )
    for column in INPUT_INDEXED:
        op.create_index(
            op.f(f'ix_{INPUTS}_{column}'), INPUTS, [column], unique=False
        )


def downgrade() -> None:
    """Downgrade schema."""
    for column in INPUT_INDEXED:
        op.drop_index(op.f(f'ix_{INPUTS}_{column}'), table_name=INPUTS)
    op.drop_table(INPUTS)
    with op.batch_alter_table(
        TEMPLATES, copy_from=_templates(with_calculation=True)
    ) as batch_op:
        batch_op.drop_constraint(
            op.f(f'ck_{TEMPLATES}_calculated_is_numeric_without_entry'),
            type_='check',
        )
        batch_op.drop_constraint(
            op.f(f'ck_{TEMPLATES}_calculation_matches_flag'), type_='check'
        )
        batch_op.drop_column('calculation')
        batch_op.drop_column('is_calculated')
    _create_template_indexes()
