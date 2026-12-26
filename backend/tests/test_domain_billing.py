"""One-time purchase of a single hosted custom domain, end to end through the API.

Stripe's network calls are replaced, but webhook signatures are verified by the
real Stripe SDK against payloads signed here with a test secret.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time

import pytest

from test_billing import PASSWORD, _register_and_login

SECRET = "whsec_test_domain_placeholder"
PRICE = "price_test_domain"
DOMAIN = "go.paid-example.com"


@pytest.fixture()
def stripe_mock(client, monkeypatch):
    from app.services import billing

    for name, value in {
        "cloud_mode": True, "free_custom_domains": 0, "stripe_secret_key": "sk_test_placeholder",
        "stripe_webhook_secret": SECRET, "stripe_domain_price_id": PRICE,
    }.items():
        monkeypatch.setattr(billing.settings, name, value)
    state = {"created": [], "sessions": {}}

    def create(**kwargs):
        state["created"].append(kwargs)
        sid = f"cs_test_{len(state['created'])}"
        state["sessions"][sid] = {"status": "open", "payment_status": "unpaid", "url": f"https://checkout.stripe.test/{sid}"}
        return _stripe_session({"id": sid, "url": state["sessions"][sid]["url"], "payment_intent": None})

    monkeypatch.setattr(billing.stripe.checkout.Session, "create", create)
    monkeypatch.setattr(billing.stripe.checkout.Session, "retrieve", lambda sid: _stripe_session(state["sessions"][sid]))
    return state


def _stripe_session(values):
    """The SDK hands back StripeObject, not dict: the mocks do the same."""
    import stripe

    return stripe.checkout.Session.construct_from(dict(values), "sk_test_placeholder")


def _user(client, email):
    token = _register_and_login(client, email)
    headers = {"Authorization": f"Bearer {token}"}
    return headers, client.get("/api/v1/auth/me", headers=headers).json()["id"]


def _session_event(checkout_kwargs, session_id, *, event_id, type_="checkout.session.completed",
                   payment_status="paid", **overrides):
    obj = {
        "id": session_id, "object": "checkout.session", "mode": "payment",
        "payment_status": payment_status, "payment_intent": f"pi_{session_id}", "customer": "cus_test",
        "client_reference_id": checkout_kwargs["client_reference_id"],
        "metadata": dict(checkout_kwargs["metadata"]),
    }
    obj.update(overrides)
    return {"id": event_id, "object": "event", "type": type_, "created": int(time.time()), "data": {"object": obj}}


def _deliver(client, event, secret=SECRET):
    payload = json.dumps(event).encode()
    timestamp = int(time.time())
    signature = hmac.new(secret.encode(), f"{timestamp}.".encode() + payload, hashlib.sha256).hexdigest()
    return client.post("/api/v1/billing/webhook", content=payload,
                       headers={"Stripe-Signature": f"t={timestamp},v1={signature}"})


def _add(client, headers, domain=DOMAIN):
    return client.post("/api/v1/domains", headers=headers, json={"domain": domain})


def _checkout(client, headers, domain=DOMAIN):
    return client.post("/api/v1/billing/domain-checkout", headers=headers, json={"domain": domain})


def _purchases(client, headers):
    return client.get("/api/v1/billing/domain-purchases", headers=headers).json()


def test_paid_domain_is_added_verified_by_dns_and_redirects(client, stripe_mock, monkeypatch):
    from app.services import domains

    headers, user_id = _user(client, "buyer@example.com")
    assert client.get("/api/v1/billing/status", headers=headers).json()["domain_checkout_available"] is True
    assert _add(client, headers).status_code == 402

    first = _checkout(client, headers)
    assert first.status_code == 200, first.text
    # A second click reuses the open session instead of opening another payment.
    assert _checkout(client, headers).json() == first.json()
    assert len(stripe_mock["created"]) == 1
    sent = stripe_mock["created"][0]
    assert sent["mode"] == "payment"
    assert sent["line_items"] == [{"price": PRICE, "quantity": 1}]
    assert sent["metadata"]["domain"] == DOMAIN and sent["metadata"]["user_id"] == user_id
    assert sent["client_reference_id"] == user_id
    assert sent["idempotency_key"].endswith(sent["metadata"]["purchase_id"])

    # Coming back from Checkout proves nothing: still no domain until the webhook.
    assert _purchases(client, headers)[0]["status"] == "pending"
    assert _add(client, headers).status_code == 402

    assert _deliver(client, _session_event(sent, "cs_test_1", event_id="evt_paid")).json() == {"status": "ok"}
    assert _purchases(client, headers)[0] | {"id": None, "created_at": None, "paid_at": None} == {
        "id": None, "domain": DOMAIN, "status": "paid", "paid_at": None, "created_at": None, "domain_added": False}

    monkeypatch.setattr(domains, "_dns_txt_contains", lambda name, token: False)
    added = _add(client, headers)
    assert added.status_code == 201, added.text
    assert added.json()["is_verified"] is False
    assert _purchases(client, headers)[0]["domain_added"] is True
    # Payment never replaces DNS ownership proof.
    assert client.post(f"/api/v1/domains/{added.json()['id']}/verify", headers=headers).status_code == 422
    monkeypatch.setattr(domains, "_dns_txt_contains", lambda name, token: True)
    assert client.post(f"/api/v1/domains/{added.json()['id']}/verify", headers=headers).status_code == 200

    link = client.post("/api/v1/links", headers=headers,
                       json={"slug": "paid", "url": "https://example.com/x", "domain_id": added.json()["id"]})
    assert link.status_code == 201, link.text
    redirect = client.get("/paid", headers={"Host": DOMAIN}, follow_redirects=False)
    assert redirect.status_code in (301, 302, 307, 308)
    assert redirect.headers["location"] == "https://example.com/x"

    # Removing and re-adding the same name does not ask for a second payment.
    assert client.delete(f"/api/v1/domains/{added.json()['id']}", headers=headers).status_code == 204
    assert _add(client, headers).status_code == 201
    assert _checkout(client, headers).status_code == 409
    # A different name is a new purchase.
    assert _add(client, headers, "other.paid-example.com").status_code == 402


def test_pending_then_delayed_success_and_failure(client, stripe_mock):
    headers, _ = _user(client, "delayed@example.com")
    _checkout(client, headers)
    sent = stripe_mock["created"][0]

    completed_unpaid = _session_event(sent, "cs_test_1", event_id="evt_unpaid", payment_status="unpaid")
    assert _deliver(client, completed_unpaid).status_code == 200
    assert _purchases(client, headers)[0]["status"] == "unpaid"
    assert _add(client, headers).status_code == 402
    # While the delayed payment is processing, no second payable session opens.
    stripe_mock["sessions"]["cs_test_1"]["status"] = "complete"
    assert _checkout(client, headers).status_code == 409
    assert len(stripe_mock["created"]) == 1

    succeeded = _session_event(sent, "cs_test_1", event_id="evt_async_ok", type_="checkout.session.async_payment_succeeded")
    assert _deliver(client, succeeded).status_code == 200
    assert _purchases(client, headers)[0]["status"] == "paid"
    assert _add(client, headers).status_code == 201

    # A late failure for an already paid purchase does not take it back.
    failed = _session_event(sent, "cs_test_1", event_id="evt_async_fail", type_="checkout.session.async_payment_failed")
    assert _deliver(client, failed).status_code == 200
    assert _purchases(client, headers)[0]["status"] == "paid"


def test_failed_and_expired_checkout_grant_nothing_and_allow_a_new_attempt(client, stripe_mock):
    headers, _ = _user(client, "failed@example.com")
    _checkout(client, headers)
    sent = stripe_mock["created"][0]
    failed = _session_event(sent, "cs_test_1", event_id="evt_failed", type_="checkout.session.async_payment_failed",
                            payment_status="unpaid")
    assert _deliver(client, failed).status_code == 200
    assert _purchases(client, headers)[0]["status"] == "failed"
    assert _add(client, headers).status_code == 402

    second = _checkout(client, headers)
    assert second.status_code == 200
    stripe_mock["sessions"]["cs_test_2"]["status"] = "expired"
    third = _checkout(client, headers)
    assert third.status_code == 200
    keys = [c["idempotency_key"] for c in stripe_mock["created"]]
    assert len(keys) == 3 and len(set(keys)) == 3
    assert [p["status"] for p in _purchases(client, headers)] == ["pending", "expired", "failed"]


def test_replayed_and_forged_events_change_nothing(client, stripe_mock):
    headers, _ = _user(client, "replay@example.com")
    _checkout(client, headers)
    event = _session_event(stripe_mock["created"][0], "cs_test_1", event_id="evt_once")

    assert _deliver(client, event, secret="whsec_wrong").status_code == 400
    assert _purchases(client, headers)[0]["status"] == "pending"
    assert _deliver(client, event).json() == {"status": "ok"}
    paid_at = _purchases(client, headers)[0]["paid_at"]
    assert _deliver(client, event).json() == {"status": "duplicate"}
    assert _purchases(client, headers)[0]["paid_at"] == paid_at


def test_cross_account_and_mismatched_events_are_rejected(client, stripe_mock):
    from app.core.database import async_session
    from app.models.billing import StripeEvent
    from sqlalchemy import select

    alice, _ = _user(client, "alice@example.com")
    bob, bob_id = _user(client, "bob@example.com")
    _checkout(client, alice)
    sent = stripe_mock["created"][0]

    stolen = dict(sent, client_reference_id=bob_id, metadata={**sent["metadata"], "user_id": bob_id})
    tampered = [
        _session_event(stolen, "cs_test_1", event_id="evt_bob"),
        _session_event(sent, "cs_test_1", event_id="evt_other_domain", metadata={**sent["metadata"], "domain": "x.example.com"}),
        _session_event(sent, "cs_test_1", event_id="evt_other_price", metadata={**sent["metadata"], "price_id": "price_other"}),
        _session_event(sent, "cs_test_other", event_id="evt_other_session"),
        _session_event(sent, "cs_test_1", event_id="evt_other_line", line_items={"data": [{"price": {"id": "price_other"}}]}),
    ]
    for event in tampered:
        assert _deliver(client, event).status_code == 200
    assert _purchases(client, alice)[0]["status"] == "pending"
    assert _purchases(client, bob) == []
    assert _add(client, bob).status_code == 402

    async def outcomes():
        async with async_session() as db:
            return set((await db.scalars(select(StripeEvent.status))).all())

    assert client.portal.call(outcomes) == {"rejected"}

    # Once Alice owns the name nobody else can buy it.
    assert _deliver(client, _session_event(sent, "cs_test_1", event_id="evt_alice")).status_code == 200
    assert _add(client, alice).status_code == 201
    assert _checkout(client, bob).status_code == 409


def test_self_hosted_has_no_paywall_and_never_calls_stripe(client, stripe_mock, monkeypatch):
    from app.services import billing

    monkeypatch.setattr(billing.settings, "cloud_mode", False)
    headers, _ = _user(client, "selfhost@example.com")
    assert client.get("/api/v1/billing/status", headers=headers).json()["domain_checkout_available"] is False
    assert _add(client, headers).status_code == 201
    assert _add(client, headers, "second.example.com").status_code == 201
    assert _checkout(client, headers, "third.example.com").status_code == 409
    assert stripe_mock["created"] == []


def test_cloud_without_domain_price_keeps_the_previous_rules(client, stripe_mock, monkeypatch):
    from app.services import billing

    monkeypatch.setattr(billing.settings, "stripe_domain_price_id", None)
    monkeypatch.setattr(billing.settings, "free_custom_domains", 1)
    headers, _ = _user(client, "noprice@example.com")
    assert _add(client, headers, "free.example.com").status_code == 201
    blocked = _add(client, headers)
    assert blocked.status_code == 402 and "Brev Cloud entitlement" in blocked.text
    assert _checkout(client, headers).status_code == 503
    assert stripe_mock["created"] == []


def test_free_quota_and_cloud_access_still_avoid_paying(client, stripe_mock, monkeypatch):
    from app.services import billing

    monkeypatch.setattr(billing.settings, "free_custom_domains", 1)
    headers, _ = _user(client, "quota@example.com")
    # The included domain is free: no checkout for it.
    assert _checkout(client, headers).status_code == 409
    assert _add(client, headers, "free.example.com").status_code == 201
    assert _checkout(client, headers).status_code == 200
    _deliver(client, _session_event(stripe_mock["created"][0], "cs_test_1", event_id="evt_quota"))
    assert _add(client, headers).status_code == 201
    # The paid domain does not use up the included one.
    free_id = next(d["id"] for d in client.get("/api/v1/domains", headers=headers).json()["items"]
                   if d["domain"] == "free.example.com")
    assert client.delete(f"/api/v1/domains/{free_id}", headers=headers).status_code == 204
    assert _add(client, headers, "free2.example.com").status_code == 201

    admin = client.post("/api/v1/auth/login", json={"email": "billing-bootstrap@example.com", "password": PASSWORD}).json()
    admin_headers = {"Authorization": f"Bearer {admin['access_token']}"}
    assert _checkout(client, admin_headers, "admin.example.com").status_code == 409
    assert _add(client, admin_headers, "admin.example.com").status_code == 201
    assert len(stripe_mock["created"]) == 1


def test_account_deletion_anonymizes_domain_purchases(client, stripe_mock):
    from app.core.database import async_session
    from app.models.billing import CheckoutGuard, DomainPurchase, StripeEvent
    from sqlalchemy import select

    headers, _ = _user(client, "leaver@example.com")
    _checkout(client, headers)
    _deliver(client, _session_event(stripe_mock["created"][0], "cs_test_1", event_id="evt_leaver"))
    response = client.request("DELETE", "/api/v1/users/me", headers=headers,
                              json={"current_password": PASSWORD, "confirmation": "DELETE"})
    assert response.status_code == 200, response.text

    late = _deliver(client, _session_event(stripe_mock["created"][0], "cs_test_1", event_id="evt_leaver_late"))
    assert late.status_code == 200, late.text

    async def rows():
        async with async_session() as db:
            purchases = (await db.scalars(select(DomainPurchase))).all()
            guards = (await db.scalars(select(CheckoutGuard))).all()
            late_event = await db.scalar(select(StripeEvent).where(StripeEvent.stripe_event_id == "evt_leaver_late"))
            return purchases, guards, late_event

    [row], guards, late_event = client.portal.call(rows)
    assert row.user_id is None and row.stripe_customer_id is None and row.checkout_url is None
    assert row.stripe_checkout_session_id.startswith("anonymous_") and row.status == "paid"
    assert guards == []
    assert late_event is not None and late_event.status == "rejected"


def test_issued_checkout_keeps_its_price_after_rotation(client, stripe_mock, monkeypatch):
    from app.services import billing

    headers, _ = _user(client, "rotation@example.com")
    _checkout(client, headers)
    old = stripe_mock["created"][0]
    monkeypatch.setattr(billing.settings, "stripe_domain_price_id", "price_test_domain_v2")

    # The open session is reused at its own Price instead of opening a second payment.
    assert _checkout(client, headers).status_code == 200
    assert len(stripe_mock["created"]) == 1
    # An event claiming the new Price for the old order is not reconciled...
    relabeled = _session_event(old, "cs_test_1", event_id="evt_relabeled",
                               metadata={**old["metadata"], "price_id": "price_test_domain_v2"})
    assert _deliver(client, relabeled).status_code == 200
    assert _purchases(client, headers)[0]["status"] == "pending"
    # ...the order's stored Price is, even though configuration moved on.
    paid = _session_event(old, "cs_test_1", event_id="evt_rotated", line_items={"data": [{"price": {"id": PRICE}}]})
    assert _deliver(client, paid).status_code == 200
    assert _purchases(client, headers)[0]["status"] == "paid"
    assert _add(client, headers).status_code == 201
    # New orders use the new Price.
    assert _checkout(client, headers, "next.paid-example.com").status_code == 200
    assert stripe_mock["created"][1]["line_items"] == [{"price": "price_test_domain_v2", "quantity": 1}]
