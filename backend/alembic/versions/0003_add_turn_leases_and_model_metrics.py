"""Add turn leases, production metrics and response ratings"""

import sqlalchemy as sa

from alembic import op

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        'chats',
        sa.Column('summary_retry_revision', sa.Integer(), server_default='0', nullable=False),
    )
    op.add_column('chats', sa.Column('pending_turn_id', sa.Uuid(), nullable=True))
    op.add_column('chats', sa.Column('pending_until', sa.DateTime(timezone=True), nullable=True))
    op.add_column('chat_turns', sa.Column('created_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('chat_turns', sa.Column('answer_model', sa.String(length=100), nullable=True))
    op.add_column('chat_turns', sa.Column('route_reason', sa.String(length=32), nullable=True))
    op.add_column('chat_turns', sa.Column('is_fallback', sa.Boolean(), nullable=True))
    op.add_column('chat_turns', sa.Column('experiment_group', sa.String(length=16), nullable=True))
    op.add_column('chat_turns', sa.Column('rating', sa.SmallInteger(), nullable=True))
    op.create_check_constraint('ck_chat_turn_rating', 'chat_turns', 'rating IN (1, -1)')
    op.create_table(
        'model_calls',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('chat_id', sa.Uuid(), nullable=False),
        sa.Column('turn_id', sa.Uuid(), nullable=False),
        sa.Column('attempt_id', sa.Uuid(), nullable=False),
        sa.Column('experiment_group', sa.String(length=16), nullable=True),
        sa.Column('purpose', sa.String(length=16), nullable=False),
        sa.Column('model', sa.String(length=100), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('prompt_tokens', sa.Integer(), nullable=True),
        sa.Column('cached_tokens', sa.Integer(), nullable=True),
        sa.Column('completion_tokens', sa.Integer(), nullable=True),
        sa.Column('cost_rub', sa.Numeric(12, 6), nullable=True),
        sa.Column('latency_ms', sa.Integer(), nullable=False),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(['chat_id'], ['chats.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_model_calls_chat_id', 'model_calls', ['chat_id'], unique=False)
    op.create_index('ix_model_calls_created_at', 'model_calls', ['created_at'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_model_calls_created_at', table_name='model_calls')
    op.drop_index('ix_model_calls_chat_id', table_name='model_calls')
    op.drop_table('model_calls')
    op.drop_constraint('ck_chat_turn_rating', 'chat_turns', type_='check')
    for column in (
        'rating',
        'experiment_group',
        'is_fallback',
        'route_reason',
        'answer_model',
        'created_at',
    ):
        op.drop_column('chat_turns', column)
    for column in ('pending_until', 'pending_turn_id', 'summary_retry_revision'):
        op.drop_column('chats', column)
