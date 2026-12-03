"""contact tags + campaign audience by tags / individual contacts

Revision ID: e6a2b8d4f0c1
Revises: d5f1a7c3e9b2
Create Date: 2026-12-03 10:00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e6a2b8d4f0c1"
down_revision: Union[str, None] = "d5f1a7c3e9b2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("contacts", sa.Column("tags", postgresql.ARRAY(sa.String(length=50)), nullable=False, server_default="{}"))
    op.create_index("ix_contacts_tags", "contacts", ["tags"], postgresql_using="gin")
    op.add_column("campaigns", sa.Column("tags", postgresql.JSONB(), nullable=False, server_default="[]"))
    op.add_column("campaigns", sa.Column("contact_ids", postgresql.JSONB(), nullable=False, server_default="[]"))


def downgrade() -> None:
    op.drop_column("campaigns", "contact_ids")
    op.drop_column("campaigns", "tags")
    op.drop_index("ix_contacts_tags", table_name="contacts")
    op.drop_column("contacts", "tags")
