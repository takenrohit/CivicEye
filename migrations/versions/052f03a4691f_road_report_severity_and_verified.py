"""road report severity and verified

Links reviewer-confirmed complaints to routing: a road report mirrored from a
complaint carries the reviewed risk (severity) and is marked verified.

Revision ID: 052f03a4691f
Revises: d4e5f6a7b8c9
Create Date: 2026-12-12 00:56:21.519433

"""
from alembic import op
import sqlalchemy as sa


revision = '052f03a4691f'
down_revision = 'd4e5f6a7b8c9'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('road_reports', schema=None) as batch_op:
        batch_op.add_column(sa.Column('severity', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('verified', sa.Boolean(), server_default=sa.text('0'), nullable=False))


def downgrade():
    with op.batch_alter_table('road_reports', schema=None) as batch_op:
        batch_op.drop_column('verified')
        batch_op.drop_column('severity')
