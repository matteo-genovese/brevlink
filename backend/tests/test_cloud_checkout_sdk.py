"""Cloud checkout against real Stripe SDK Session objects."""

from __future__ import annotations

import stripe

from test_billing import _configure_stripe, _register_and_login


def test_cloud_checkout_handles_real_stripe_session_objects(client, monkeypatch):
    billing = _configure_stripe(monkeypatch)
    token = _register_and_login(client)
    headers = {"Authorization": f"Bearer {token}"}
    created = []
    retrieved = []

    def create(**kwargs):
        created.append(kwargs)
        return stripe.checkout.Session.construct_from(
            {
                "id": "cs_sdk_1",
                "url": "https://checkout.stripe.test/cs_sdk_1",
                "payment_intent": "pi_sdk_1",
                "customer": "cus_sdk_1",
            },
            "sk_test_placeholder",
        )

    def retrieve_open(sid):
        retrieved.append(sid)
        return stripe.checkout.Session.construct_from(
            {
                "id": sid,
                "status": "open",
                "payment_status": "unpaid",
                "url": "https://checkout.stripe.test/cs_sdk_1",
            },
            "sk_test_placeholder",
        )

    def retrieve_complete(sid):
        retrieved.append(sid)
        return stripe.checkout.Session.construct_from(
            {
                "id": sid,
                "status": "complete",
                "payment_status": "paid",
            },
            "sk_test_placeholder",
        )

    monkeypatch.setattr(billing.stripe.checkout.Session, "create", create)
    monkeypatch.setattr(billing.stripe.checkout.Session, "retrieve", retrieve_open)

    first = client.post("/api/v1/billing/checkout", headers=headers)
    assert first.status_code == 200, first.text
    assert first.json() == {"url": "https://checkout.stripe.test/cs_sdk_1"}

    second = client.post("/api/v1/billing/checkout", headers=headers)
    assert second.status_code == 200, second.text
    assert second.json() == first.json()
    assert len(created) == 1
    assert retrieved == ["cs_sdk_1"]

    monkeypatch.setattr(billing.stripe.checkout.Session, "retrieve", retrieve_complete)
    third = client.post("/api/v1/billing/checkout", headers=headers)
    assert third.status_code == 409, third.text
    assert len(created) == 1
    assert retrieved == ["cs_sdk_1", "cs_sdk_1"]
