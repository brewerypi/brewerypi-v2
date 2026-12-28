"""add event_frame_template_flows: batch types allowed at a transfer's ends

Revision ID: c8d4e6f1a352
Revises: f3a9c1e7b254
Create Date: 2026-12-28 00:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c8d4e6f1a352'
down_revision: Union[str, Sequence[str], None] = 'f3a9c1e7b254'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# From here on an end with no batch types listed can't be linked, so an empty
# table would stop every existing site from linking batches. Each pair of
# batch types already linked is therefore allowed, except at the end a
# template's parent_flow fills in, which is not a choice. Types that were
# never linked have to be added by an administrator.

FLOWS = 'event_frame_template_flows'
INDEXED = ('allowed_template_id', 'event_frame_template_id')


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        FLOWS,
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('event_frame_template_id', sa.Integer(), nullable=False),
        sa.Column('role', sa.String(length=11), nullable=False),
        sa.Column('allowed_template_id', sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "role IN ('source', 'destination')",
            name=op.f('ck_event_frame_template_flows_role_known'),
        ),
        sa.ForeignKeyConstraint(
            ['allowed_template_id'],
            ['event_frame_templates.id'],
            name=op.f(
                'fk_event_frame_template_flows_allowed_template_id'
                '_event_frame_templates'
            ),
        ),
        sa.ForeignKeyConstraint(
            ['event_frame_template_id'],
            ['event_frame_templates.id'],
            name=op.f(
                'fk_event_frame_template_flows_event_frame_template_id'
                '_event_frame_templates'
            ),
        ),
        sa.PrimaryKeyConstraint(
            'id', name=op.f('pk_event_frame_template_flows')
        ),
        sa.UniqueConstraint(
            'event_frame_template_id',
            'role',
            'allowed_template_id',
            name=op.f('uq_event_frame_template_flows_event_frame_template_id'),
        ),
    )
    for column in INDEXED:
        op.create_index(
            op.f(f'ix_{FLOWS}_{column}'), FLOWS, [column], unique=False
        )
    for role in ('source', 'destination'):
        op.execute(
            f"INSERT INTO {FLOWS}"
            " (event_frame_template_id, role, allowed_template_id)"
            f" SELECT DISTINCT f.event_frame_template_id, '{role}',"
            " e.event_frame_template_id"
            " FROM event_frames f"
            f" JOIN event_frames e ON e.id = f.{role}_event_frame_id"
            " JOIN event_frame_templates t"
            " ON t.id = f.event_frame_template_id"
            f" WHERE t.parent_flow IS NULL OR t.parent_flow <> '{role}'"
        )


def downgrade() -> None:
    """Downgrade schema."""
    for column in INDEXED:
        op.drop_index(op.f(f'ix_{FLOWS}_{column}'), table_name=FLOWS)
    op.drop_table(FLOWS)
