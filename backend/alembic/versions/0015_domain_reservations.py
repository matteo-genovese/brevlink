"""Exclusive domain-name reservations for open and paid domain purchases."""

import sqlalchemy as sa
from alembic import op

revision = "0015_domain_reservations"
down_revision = "0014_domain_purchases"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "domain_reservations",
        sa.Column("domain_name", sa.String(length=256), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("purchase_id", sa.Uuid(), sa.ForeignKey("domain_purchases.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_domain_reservations_user_id", "domain_reservations", ["user_id"])
    op.execute(sa.text("""
        INSERT INTO domain_reservations (domain_name, user_id, purchase_id, created_at)
        SELECT domain_name, user_id, id, created_at
        FROM (
            SELECT
                LOWER(TRIM(domain_name)) AS domain_name,
                user_id,
                id,
                COALESCE(paid_at, created_at) AS created_at,
                ROW_NUMBER() OVER (
                    PARTITION BY LOWER(TRIM(domain_name))
                    ORDER BY COALESCE(paid_at, created_at) ASC, created_at ASC, id ASC
                ) AS rn
            FROM domain_purchases
            WHERE status = 'paid' AND user_id IS NOT NULL
        ) ranked
        WHERE rn = 1
    """))


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM domain_reservations LIMIT 1")).first() is not None:
        raise RuntimeError("roll back by emptying STRIPE_DOMAIN_PRICE_ID; paid data present")
    op.drop_index("ix_domain_reservations_user_id", table_name="domain_reservations")
    op.drop_table("domain_reservations")
