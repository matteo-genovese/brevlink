"""Billing schemas."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class BillingStatus(BaseModel):
    status: str
    plan: str
    active: bool
    effective_access: bool
    checkout_available: bool
    purchase_recorded: bool
    current_period_end: datetime | None = None
    billing_type: str = "none"
    cloud_mode: bool
    included_custom_domains: int
    # True when this deployment sells single hosted domains through Stripe.
    domain_checkout_available: bool = False


class CheckoutSessionResponse(BaseModel):
    url: str


class DomainPurchaseOut(BaseModel):
    id: str
    domain: str
    status: str
    paid_at: datetime | None
    created_at: datetime
    domain_added: bool
