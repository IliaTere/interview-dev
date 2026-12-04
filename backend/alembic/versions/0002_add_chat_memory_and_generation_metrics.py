"""Add versioned chat memory and generation metrics"""

import sqlalchemy as sa

from alembic import op

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        'chats',
        sa.Column('memory_summary', sa.Text(), server_default='', nullable=False),
    )
    op.add_column(
        'chats',
        sa.Column('summary_revision', sa.Integer(), server_default='0', nullable=False),
    )
    op.add_column('chat_turns', sa.Column('generation', sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column('chat_turns', 'generation')
    op.drop_column('chats', 'summary_revision')
    op.drop_column('chats', 'memory_summary')
