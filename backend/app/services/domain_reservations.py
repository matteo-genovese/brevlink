"""Exclusive domain-name reservations for custom domain purchases.

Kept separate from domain_billing and domains so neither introduces import
cycles. On PostgreSQL, lock_name() serializes checkouts and POST /domains
requests touching the same hostname across different tables.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import stripe
from fastapi import HTTPException
from sqlalchemy import delete, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.billing import DomainPurchase, DomainReservation
from app.services.stripe_objects import as_dict

NO_SESSION_EXPIRY = timedelta(hours=25)


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def is_orphan_expired(purchase: DomainPurchase) -> bool:
    return not purchase.stripe_checkout_session_id and _utc(purchase.created_at) < datetime.now(UTC) - NO_SESSION_EXPIRY


def _is_dead(purchase: DomainPurchase) -> bool:
    if purchase.stripe_checkout_session_id:
        if not settings.stripe_secret_key:
            return False
        stripe.api_key = settings.stripe_secret_key
        try:
            existing = as_dict(stripe.checkout.Session.retrieve(purchase.stripe_checkout_session_id))
        except stripe.StripeError:
            return False
        return existing.get("status") == "expired" and existing.get("payment_status") != "paid"
    return is_orphan_expired(purchase)


async def lock_name(db: AsyncSession, name: str) -> None:
    name = name.lower().strip()
    if db.get_bind().dialect.name == "postgresql":
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"), {"name": name})


async def release(db: AsyncSession, purchase_id: uuid.UUID, state: str) -> bool:
    """Update the purchase first; drop its reservation only if it was not paid."""
    result = await db.execute(
        update(DomainPurchase)
        .where(DomainPurchase.id == purchase_id, DomainPurchase.status != "paid")
        .values(status=state, updated_at=datetime.now(UTC))
    )
    if result.rowcount != 1:
        return False
    await db.execute(delete(DomainReservation).where(DomainReservation.purchase_id == purchase_id))
    return True


async def ensure_not_held(db: AsyncSession, user_id: uuid.UUID, name: str) -> None:
    """Ensure name is free, healing dead unpaid holds when Stripe confirms expiry."""
    name = name.lower().strip()
    reservation = await db.get(DomainReservation, name, populate_existing=True)
    if reservation is None:
        return
    purchase = await db.get(DomainPurchase, reservation.purchase_id, populate_existing=True)
    if purchase is not None and purchase.status != "paid" and _is_dead(purchase):
        if await release(db, purchase.id, "expired"):
            return
        purchase = await db.get(DomainPurchase, purchase.id, populate_existing=True)
    if reservation.user_id != user_id:
        raise HTTPException(status_code=409, detail="This domain is reserved by another account")
    if purchase is not None and purchase.status == "paid":
        return
    raise HTTPException(
        status_code=409,
        detail="A checkout for this domain is still open. Complete it, or add the domain after it expires",
    )
