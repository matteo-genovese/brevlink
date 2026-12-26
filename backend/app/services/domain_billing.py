"""One-time Stripe purchase of a single hosted custom domain (Brev Cloud only).

A purchase is bound to (account, domain name, configured Price). Only a signed
webhook marks it paid; the Checkout return URL proves nothing. Once paid, the
owner adds the domain through the normal flow, DNS TXT verification included.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import stripe
from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.billing import DomainPurchase, DomainReservation
from app.models.domain import Domain
from app.models.user import User
from app.schemas.billing import DomainPurchaseOut
from app.services import domain_reservations
from app.services.billing import _lock_checkout_guard as lock_checkout_guard  # shared per-account lock
from app.services.billing import has_cloud_entitlement
from app.services.stripe_objects import as_dict

PRODUCT = "custom_domain"
STALE_ATTEMPT = timedelta(hours=23)


def is_configured() -> bool:
    return bool(settings.cloud_mode and settings.stripe_secret_key and settings.stripe_domain_price_id)


def is_domain_session(session) -> bool:
    return (session.get("metadata") or {}).get("product") == PRODUCT


async def has_paid_purchase(db: AsyncSession, user_id: uuid.UUID, domain_name: str) -> bool:
    return bool(await db.scalar(select(DomainPurchase.id).where(
        DomainPurchase.user_id == user_id,
        DomainPurchase.domain_name == domain_name,
        DomainPurchase.status == "paid",
    ).limit(1)))


async def free_domains_in_use(db: AsyncSession, user_id: uuid.UUID) -> int:
    """Owned domains counted against the free quota: paid names do not use it."""
    paid = select(DomainPurchase.domain_name).where(
        DomainPurchase.user_id == user_id, DomainPurchase.status == "paid"
    )
    return await db.scalar(select(func.count(Domain.id)).where(
        Domain.user_id == user_id, Domain.domain.not_in(paid)
    )) or 0


async def list_purchases(db: AsyncSession, user: User) -> list[DomainPurchaseOut]:
    rows = (await db.scalars(
        select(DomainPurchase).where(DomainPurchase.user_id == user.id)
        .order_by(DomainPurchase.created_at.desc())
    )).all()
    added = set((await db.scalars(select(Domain.domain).where(
        Domain.user_id == user.id, Domain.domain.in_({r.domain_name for r in rows})
    ))).all()) if rows else set()
    return [DomainPurchaseOut(
        id=str(r.id), domain=r.domain_name, status=r.status, paid_at=r.paid_at,
        created_at=r.created_at, domain_added=r.domain_name in added,
    ) for r in rows]


async def create_checkout(db: AsyncSession, user: User, domain_name: str) -> str:
    domain_name = domain_name.lower().strip()
    if not settings.cloud_mode:
        raise HTTPException(status_code=409, detail="Domain checkout is only available in Cloud mode")
    if not is_configured():
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Domain checkout is not configured")
    # Lock order always: per-account guard first, then domain name.
    await lock_checkout_guard(db, user.id)
    await domain_reservations.lock_name(db, domain_name)
    await _ensure_purchasable(db, user, domain_name)
    stripe.api_key = settings.stripe_secret_key

    purchase = await db.scalar(select(DomainPurchase).where(
        DomainPurchase.user_id == user.id,
        DomainPurchase.domain_name == domain_name,
        # "unpaid": a delayed payment still processing must block a second one.
        DomainPurchase.status.in_(["pending", "unpaid"]),
    ).order_by(DomainPurchase.created_at.desc()).limit(1))
    if purchase is not None and purchase.stripe_checkout_session_id:
        url = _reusable_session_url(purchase)
        if url:
            return url
        if not await domain_reservations.release(db, purchase.id, "expired"):
            raise HTTPException(status_code=409, detail="Payment is awaiting confirmation. Refresh; do not pay again")
        purchase = None
    elif purchase is not None and domain_reservations.is_orphan_expired(purchase):
        if not await domain_reservations.release(db, purchase.id, "expired"):
            raise HTTPException(status_code=409, detail="Payment is awaiting confirmation. Refresh; do not pay again")
        purchase = None
    if purchase is None:
        await domain_reservations.ensure_not_held(db, user.id, domain_name)
        purchase = DomainPurchase(
            user_id=user.id, domain_name=domain_name,
            stripe_price_id=settings.stripe_domain_price_id, status="pending",
        )
        db.add(purchase)
        await db.flush()
        db.add(DomainReservation(domain_name=domain_name, user_id=user.id, purchase_id=purchase.id))
        # Persist the attempt and reservation together before calling Stripe: a
        # retry after a crash reuses the same idempotency key and keeps the hold.
        await db.commit()
        await lock_checkout_guard(db, user.id)
        purchase = await db.get(DomainPurchase, purchase.id, populate_existing=True)
    if purchase.stripe_checkout_session_id:
        return purchase.checkout_url or ""
    if purchase.created_at.replace(tzinfo=UTC) < datetime.now(UTC) - STALE_ATTEMPT:
        # Stripe may forget idempotency keys after 24 hours: fail closed.
        raise HTTPException(status_code=409, detail="An earlier checkout needs investigation. Contact support; do not pay again")

    try:
        session = as_dict(stripe.checkout.Session.create(
            idempotency_key=f"domain-checkout-{purchase.id}",
            mode="payment",
            line_items=[{"price": purchase.stripe_price_id, "quantity": 1}],
            success_url=settings.stripe_domain_success_url,
            cancel_url=settings.stripe_domain_cancel_url,
            customer_email=user.email,
            client_reference_id=str(user.id),
            metadata={
                "product": PRODUCT,
                "user_id": str(user.id),
                "purchase_id": str(purchase.id),
                "domain": domain_name,
                "price_id": purchase.stripe_price_id,
            },
        ))
    except stripe.StripeError:
        raise HTTPException(status_code=502, detail="Could not open checkout. Retry or contact support")
    if not session.get("id") or not session.get("url"):
        raise HTTPException(status_code=502, detail="Stripe returned an incomplete Checkout session")
    purchase.stripe_checkout_session_id = session["id"]
    purchase.checkout_url = session["url"]
    purchase.stripe_payment_intent_id = session.get("payment_intent")
    await db.flush()
    return session["url"]


async def _ensure_purchasable(db: AsyncSession, user: User, domain_name: str) -> None:
    if domain_name == settings.default_domain:
        raise HTTPException(status_code=422, detail="Cannot add the default domain")
    if await db.scalar(select(Domain.id).where(Domain.domain == domain_name)):
        raise HTTPException(status_code=409, detail="Domain already registered")
    if user.is_admin or await has_cloud_entitlement(db, user):
        raise HTTPException(status_code=409, detail="This account can already add custom domains without paying")
    if await has_paid_purchase(db, user.id, domain_name):
        raise HTTPException(status_code=409, detail="This domain is already paid for. Add it from your domains")
    if await free_domains_in_use(db, user.id) < settings.free_custom_domains:
        raise HTTPException(status_code=409, detail="This account still has an included custom domain. Add it for free")


def _reusable_session_url(purchase: DomainPurchase) -> str | None:
    try:
        existing = as_dict(stripe.checkout.Session.retrieve(purchase.stripe_checkout_session_id))
    except stripe.StripeError:
        raise HTTPException(status_code=502, detail="Could not confirm the previous checkout. Retry or contact support; do not pay again")
    if existing.get("payment_status") == "paid" or existing.get("status") == "complete":
        raise HTTPException(status_code=409, detail="Payment is awaiting confirmation. Refresh; do not pay again")
    if existing.get("status") == "expired":
        return None
    url = existing.get("url") or purchase.checkout_url
    if not url:
        raise HTTPException(status_code=409, detail="Checkout is awaiting confirmation. Contact support")
    return url


async def apply_paid_session(db: AsyncSession, session) -> tuple[str, str | None]:
    """Mark the purchase paid only if every identifier agrees with what we stored."""
    purchase, reason = await _matching_purchase(db, session)
    if reason:
        return "rejected", reason
    if session.get("payment_status") != "paid":
        purchase.stripe_checkout_session_id = session["id"]
        if purchase.status == "pending":
            purchase.status = "unpaid"
        await db.flush()
        return "ignored", "checkout session was not paid"
    reservation = await db.get(DomainReservation, purchase.domain_name, populate_existing=True)
    if reservation is None or reservation.purchase_id != purchase.id or reservation.user_id != purchase.user_id:
        return "rejected", "domain reservation does not match purchase"
    owner_id = await db.scalar(select(Domain.user_id).where(Domain.domain == purchase.domain_name))
    if owner_id is not None and owner_id != purchase.user_id:
        return "rejected", "domain is already registered by another account"
    purchase.stripe_checkout_session_id = session["id"]
    purchase.status = "paid"
    purchase.paid_at = purchase.paid_at or datetime.now(UTC)
    purchase.stripe_payment_intent_id = session.get("payment_intent") or purchase.stripe_payment_intent_id
    purchase.stripe_customer_id = session.get("customer") or purchase.stripe_customer_id
    await db.flush()
    return "processed", None


async def _matching_purchase(db: AsyncSession, session) -> tuple[DomainPurchase | None, str | None]:
    """Reconcile against the order we stored, including its Price.

    The Price is checked against the order, not the current configuration: a
    checkout issued before STRIPE_DOMAIN_PRICE_ID rotated is still honored at
    the Price it was opened with.
    """
    if session.get("mode") != "payment":
        return None, "Checkout session mode is not payment"
    metadata = session.get("metadata") or {}
    if not metadata.get("user_id") or metadata.get("user_id") != session.get("client_reference_id"):
        return None, "user_id metadata and client_reference_id do not match"
    try:
        user_id = uuid.UUID(str(metadata["user_id"]))
        purchase_id = uuid.UUID(str(metadata.get("purchase_id")))
    except (ValueError, TypeError):
        return None, "invalid purchase metadata"
    if not session.get("id"):
        return None, "missing checkout session id"
    purchase = await db.get(DomainPurchase, purchase_id)
    if purchase is None:
        return None, "purchase does not exist"
    if purchase.user_id != user_id:
        return None, "existing purchase identity does not match event"
    await lock_checkout_guard(db, user_id)
    purchase = await db.scalar(
        select(DomainPurchase)
        .where(DomainPurchase.id == purchase_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if purchase is None:
        return None, "purchase does not exist"
    if purchase.user_id != user_id or purchase.domain_name != metadata.get("domain"):
        return None, "existing purchase identity does not match event"
    if metadata.get("price_id") != purchase.stripe_price_id:
        return None, "price_id metadata does not match the order"
    line_items = session.get("line_items")
    if line_items is not None and [i.get("price", {}).get("id") for i in line_items.get("data", [])] != [purchase.stripe_price_id]:
        return None, "Checkout line item price does not match the order"
    if purchase.stripe_checkout_session_id not in (None, session["id"]):
        return None, "checkout session does not match purchase"
    return purchase, None


async def mark_non_payment(db: AsyncSession, event_type: str, obj, state: str) -> bool:
    """Record a failed or expired attempt. Returns False when it is not a domain purchase."""
    if event_type == "payment_intent.payment_failed":
        if is_domain_session(obj):
            return True
        pi_id = obj.get("payment_intent") or obj.get("id")
        return bool(pi_id and await db.scalar(
            select(DomainPurchase.id).where(DomainPurchase.stripe_payment_intent_id == pi_id)
        ))
    if event_type not in {"checkout.session.expired", "checkout.session.async_payment_failed"}:
        return False
    session_id = obj.get("id")
    if not session_id:
        return False
    purchase_id = await db.scalar(
        select(DomainPurchase.id).where(DomainPurchase.stripe_checkout_session_id == session_id)
    )
    if purchase_id is None:
        return False
    if obj.get("payment_status") != "paid":
        await domain_reservations.release(db, purchase_id, state)
    return True
