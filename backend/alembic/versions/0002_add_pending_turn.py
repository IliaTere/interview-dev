"""Add pending turn lease to chats"""

import sqlalchemy as sa

from alembic import op

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('chats', sa.Column('pending_turn_id', sa.Uuid(), nullable=True))
    op.add_column('chats', sa.Column('pending_until', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('chats', 'pending_until')
    op.drop_column('chats', 'pending_turn_id')
