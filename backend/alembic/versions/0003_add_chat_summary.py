"""Add summary of early turns to chats"""

import sqlalchemy as sa

from alembic import op

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('chats', sa.Column('summary', sa.Text(), nullable=True))
    op.add_column(
        'chats',
        sa.Column('summary_until_position', sa.Integer(), server_default='0', nullable=False),
    )


def downgrade() -> None:
    op.drop_column('chats', 'summary_until_position')
    op.drop_column('chats', 'summary')
