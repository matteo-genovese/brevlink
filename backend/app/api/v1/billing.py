"""Billing router for Brev Cloud."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_feature_user
from app.core.database import db_session
from app.models.user import User
from app.schemas.billing import BillingStatus, CheckoutSessionResponse, DomainPurchaseOut
from app.schemas.domain import DomainCreate
from app.services import billing as billing_service
from app.services import domain_billing

router = APIRouter(prefix="/billing", tags=["billing"])


@router.get("/status", response_model=BillingStatus)
async def billing_status(
    db: AsyncSession = db_session,
    user: User = Depends(get_current_feature_user),
):
    result = await billing_service.get_billing_status(db, user)
    result.domain_checkout_available = domain_billing.is_configured()
    return result


@router.post("/checkout", response_model=CheckoutSessionResponse)
async def checkout(
    db: AsyncSession = db_session,
    user: User = Depends(get_current_feature_user),
):
    url = await billing_service.create_checkout_session(db, user)
    return CheckoutSessionResponse(url=url)


@router.post("/domain-checkout", response_model=CheckoutSessionResponse)
async def domain_checkout(
    body: DomainCreate,
    db: AsyncSession = db_session,
    user: User = Depends(get_current_feature_user),
):
    """One-time payment for one hosted custom domain, bound to this name."""
    url = await domain_billing.create_checkout(db, user, body.domain)
    return CheckoutSessionResponse(url=url)


@router.get("/domain-purchases", response_model=list[DomainPurchaseOut])
async def domain_purchases(
    db: AsyncSession = db_session,
    user: User = Depends(get_current_feature_user),
):
    return await domain_billing.list_purchases(db, user)


@router.post("/webhook")
async def stripe_webhook(
    request: Request,
    db: AsyncSession = db_session,
):
    return await billing_service.handle_stripe_webhook(db, request)
