"""CC addresses on hand-composed emails; who sent each reply and who else was on it

Revision ID: f7b3c9e5a1d2
Revises: e6a2b8d4f0c1
Create Date: 2026-12-18 10:00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f7b3c9e5a1d2"
down_revision: Union[str, None] = "e6a2b8d4f0c1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("cc_emails", postgresql.ARRAY(sa.String(length=320)), nullable=False, server_default="{}"))
    op.add_column("messages", sa.Column("reply_from", sa.String(length=320), nullable=True))
    op.add_column("messages", sa.Column("reply_cc", postgresql.ARRAY(sa.String(length=320)), nullable=False, server_default="{}"))


def downgrade() -> None:
    op.drop_column("messages", "reply_cc")
    op.drop_column("messages", "reply_from")
    op.drop_column("messages", "cc_emails")
