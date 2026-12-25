"""Stripe SDK object conversion."""

from __future__ import annotations


def as_dict(obj) -> dict:
    """stripe>=16 returns StripeObject, which is no longer a dict."""
    return obj if isinstance(obj, dict) else obj.to_dict()
