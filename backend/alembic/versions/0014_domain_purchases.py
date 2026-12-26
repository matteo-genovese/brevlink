"""One-time purchases of a single hosted custom domain.

New table only: existing domains, links and Cloud purchases are untouched.
"""
import sqlalchemy as sa
from alembic import op

revision = "0014_domain_purchases"
down_revision = "0013_reliable_open_status"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "domain_purchases",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("domain_name", sa.String(length=256), nullable=False),
        sa.Column("stripe_price_id", sa.String(length=255), nullable=False),
        sa.Column("stripe_checkout_session_id", sa.String(length=255), nullable=True, unique=True),
        sa.Column("stripe_payment_intent_id", sa.String(length=255), nullable=True, unique=True),
        sa.Column("stripe_customer_id", sa.String(length=255), nullable=True),
        sa.Column("checkout_url", sa.String(length=2048), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_domain_purchases_user_domain", "domain_purchases", ["user_id", "domain_name"])
    op.create_index("ix_domain_purchases_status", "domain_purchases", ["status"])


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM domain_purchases LIMIT 1")).first() is not None:
        raise RuntimeError("roll back by emptying STRIPE_DOMAIN_PRICE_ID; paid data present")
    op.drop_index("ix_domain_purchases_status", table_name="domain_purchases")
    op.drop_index("ix_domain_purchases_user_domain", table_name="domain_purchases")
    op.drop_table("domain_purchases")
