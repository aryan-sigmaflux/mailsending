"""warmup engine: warmup_emails table + mailboxes.warmup_last_error

Revision ID: d5f1a7c3e9b2
Revises: c4e8a2d6f1b9
Create Date: 2026-12-01 10:00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d5f1a7c3e9b2"
down_revision: Union[str, None] = "c4e8a2d6f1b9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "warmup_emails",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("sender_id", sa.UUID(), nullable=False),
        sa.Column("recipient_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=10), nullable=False, server_default="initial"),
        sa.Column("parent_id", sa.UUID(), nullable=True),
        sa.Column("message_id_header", sa.String(length=255), nullable=False),
        sa.Column("subject", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=10), nullable=False, server_default="sent"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("placement", sa.String(length=10), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reply_due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("replied_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["sender_id"], ["mailboxes.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["recipient_id"], ["mailboxes.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["parent_id"], ["warmup_emails.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_warmup_emails_sender_sent", "warmup_emails", ["sender_id", "sent_at"])
    op.create_index("ix_warmup_emails_recipient_placement", "warmup_emails", ["recipient_id", "placement"])
    op.create_index(op.f("ix_warmup_emails_reply_due_at"), "warmup_emails", ["reply_due_at"])
    op.add_column("mailboxes", sa.Column("warmup_last_error", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("mailboxes", "warmup_last_error")
    op.drop_index(op.f("ix_warmup_emails_reply_due_at"), table_name="warmup_emails")
    op.drop_index("ix_warmup_emails_recipient_placement", table_name="warmup_emails")
    op.drop_index("ix_warmup_emails_sender_sent", table_name="warmup_emails")
    op.drop_table("warmup_emails")
