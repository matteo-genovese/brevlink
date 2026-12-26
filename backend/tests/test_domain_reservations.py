"""Exclusive domain-name reservations across checkout, webhooks, domains, and migrations."""

from __future__ import annotations

import importlib.util
import time
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
import stripe
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import delete, select

from test_domain_billing import (
    DOMAIN,
    PASSWORD,
    PRICE,
    _add,
    _checkout,
    _deliver,
    _purchases,
    _session_event,
    _stripe_session,
    _user,
    stripe_mock,  # noqa: F401
)


def _run_db(client, fn):
    from app.core.database import async_session

    async def execute():
        async with async_session() as db:
            result = await fn(db)
            await db.commit()
            return result

    return client.portal.call(execute)


def _grant_cloud(client, user_id: str) -> None:
    from app.models.billing import CloudEntitlement

    async def grant(db):
        db.add(CloudEntitlement(user_id=uuid.UUID(user_id), entitlement_key="cloud", status="active"))

    _run_db(client, grant)


def _admin_headers(client) -> dict[str, str]:
    login = client.post(
        "/api/v1/auth/login",
        json={"email": "billing-bootstrap@example.com", "password": PASSWORD},
    ).json()
    return {"Authorization": f"Bearer {login['access_token']}"}


def _load_migration(filename: str):
    path = Path(__file__).resolve().parents[1] / "alembic/versions" / filename
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_open_checkout_blocks_other_buyers_admins_and_cloud_until_expired(client, stripe_mock):
    alice, _ = _user(client, "res-alice@example.com")
    bob, _ = _user(client, "res-bob@example.com")
    carol, carol_id = _user(client, "res-carol@example.com")
    _grant_cloud(client, carol_id)

    assert _checkout(client, alice).status_code == 200
    sent_a = stripe_mock["created"][0]

    assert _checkout(client, bob).status_code == 409
    assert len(stripe_mock["created"]) == 1
    assert _add(client, _admin_headers(client)).status_code == 409
    assert _add(client, carol).status_code == 409

    expired = _session_event(sent_a, "cs_test_1", event_id="evt_res_exp", type_="checkout.session.expired",
                             payment_status="unpaid")
    assert _deliver(client, expired).status_code == 200
    assert _purchases(client, alice)[0]["status"] == "expired"

    assert _checkout(client, bob).status_code == 200
    assert len(stripe_mock["created"]) == 2
    sent_b = stripe_mock["created"][1]
    assert _deliver(client, _session_event(sent_b, "cs_test_2", event_id="evt_res_bob_paid")).status_code == 200
    assert _add(client, bob).status_code == 201


def test_lost_expired_webhook_heals_via_retrieve_and_fails_closed_on_stripe_error(client, stripe_mock, monkeypatch):
    from app.services import billing

    alice, _ = _user(client, "heal-alice@example.com")
    bob, _ = _user(client, "heal-bob@example.com")
    assert _checkout(client, alice).status_code == 200

    def fail_retrieve(_sid):
        raise stripe.APIConnectionError("stripe unavailable")

    monkeypatch.setattr(billing.stripe.checkout.Session, "retrieve", fail_retrieve)
    assert _checkout(client, bob).status_code == 409
    assert len(stripe_mock["created"]) == 1

    monkeypatch.setattr(
        billing.stripe.checkout.Session, "retrieve",
        lambda sid: _stripe_session(stripe_mock["sessions"][sid]),
    )
    stripe_mock["sessions"]["cs_test_1"]["status"] = "expired"
    assert _checkout(client, bob).status_code == 200
    assert _purchases(client, alice)[0]["status"] == "expired"
    assert _deliver(client, _session_event(stripe_mock["created"][1], "cs_test_2", event_id="evt_heal_paid")).status_code == 200
    assert _add(client, bob).status_code == 201


def test_payment_intent_failed_and_delayed_unpaid_keep_hold_until_async_failed(client, stripe_mock):
    from app.models.billing import DomainPurchase

    alice, _ = _user(client, "pi-alice@example.com")
    bob, _ = _user(client, "pi-bob@example.com")
    first = _checkout(client, alice)
    assert first.status_code == 200
    sent = stripe_mock["created"][0]

    async def attach_pi(db):
        purchase = await db.scalar(select(DomainPurchase).where(DomainPurchase.stripe_checkout_session_id == "cs_test_1"))
        purchase.stripe_payment_intent_id = "pi_declined_1"

    _run_db(client, attach_pi)
    declined = {
        "id": "evt_pi_declined", "object": "event", "type": "payment_intent.payment_failed",
        "created": int(time.time()), "data": {"object": {"id": "pi_declined_1", "object": "payment_intent"}},
    }
    assert _deliver(client, declined).status_code == 200
    assert _purchases(client, alice)[0]["status"] == "pending"
    assert _checkout(client, bob).status_code == 409
    assert _checkout(client, alice).json() == first.json()
    assert len(stripe_mock["created"]) == 1

    unpaid = _session_event(sent, "cs_test_1", event_id="evt_pi_unpaid", payment_status="unpaid")
    assert _deliver(client, unpaid).status_code == 200
    stripe_mock["sessions"]["cs_test_1"]["status"] = "complete"
    assert _purchases(client, alice)[0]["status"] == "unpaid"
    assert _checkout(client, bob).status_code == 409

    async_fail = _session_event(sent, "cs_test_1", event_id="evt_pi_async_fail",
                                type_="checkout.session.async_payment_failed", payment_status="unpaid")
    assert _deliver(client, async_fail).status_code == 200
    assert _purchases(client, alice)[0]["status"] == "failed"
    assert _checkout(client, bob).status_code == 200


def test_paid_reservation_persists_after_removal_and_empty_price_until_account_deletion(client, stripe_mock, monkeypatch):
    from app.services import billing

    alice, _ = _user(client, "paid-alice@example.com")
    bob, _ = _user(client, "paid-bob@example.com")
    carol, carol_id = _user(client, "paid-carol@example.com")
    _grant_cloud(client, carol_id)

    assert _checkout(client, alice).status_code == 200
    assert _deliver(client, _session_event(stripe_mock["created"][0], "cs_test_1", event_id="evt_paid_keep")).status_code == 200
    added = _add(client, alice)
    assert added.status_code == 201
    assert client.delete(f"/api/v1/domains/{added.json()['id']}", headers=alice).status_code == 204

    assert _checkout(client, bob).status_code == 409
    assert _add(client, carol).status_code == 409

    monkeypatch.setattr(billing.settings, "stripe_domain_price_id", None)
    assert _add(client, carol).status_code == 409
    readded = _add(client, alice)
    assert readded.status_code == 201
    assert client.delete(f"/api/v1/domains/{readded.json()['id']}", headers=alice).status_code == 204

    deleted = client.request("DELETE", "/api/v1/users/me", headers=alice,
                             json={"current_password": PASSWORD, "confirmation": "DELETE"})
    assert deleted.status_code == 200
    monkeypatch.setattr(billing.settings, "stripe_domain_price_id", PRICE)
    assert _checkout(client, bob).status_code == 200
    assert _deliver(client, _session_event(stripe_mock["created"][1], "cs_test_2", event_id="evt_paid_bob_after")).status_code == 200
    assert _add(client, bob).status_code == 201


def test_paid_webhook_rejected_without_reservation_or_when_owned_by_other(client, stripe_mock):
    from app.models.billing import DomainReservation, StripeEvent
    from app.models.domain import Domain

    alice, _ = _user(client, "rej-alice@example.com")
    _, bob_id = _user(client, "rej-bob@example.com")
    second_domain = "taken.paid-example.com"

    assert _checkout(client, alice).status_code == 200
    sent_missing = stripe_mock["created"][0]

    async def drop_reservation(db):
        await db.execute(delete(DomainReservation).where(DomainReservation.domain_name == DOMAIN))

    _run_db(client, drop_reservation)
    assert _deliver(client, _session_event(sent_missing, "cs_test_1", event_id="evt_no_res")).status_code == 200

    assert _checkout(client, alice, second_domain).status_code == 200
    sent_taken = stripe_mock["created"][1]

    async def insert_other_owner(db):
        db.add(Domain(
            user_id=uuid.UUID(bob_id), domain=second_domain,
            verification_token="tok", verification_dns_name=f"_brev.{second_domain}",
        ))

    _run_db(client, insert_other_owner)
    assert _deliver(client, _session_event(sent_taken, "cs_test_2", event_id="evt_other_owner")).status_code == 200

    assert {p["status"] for p in _purchases(client, alice)} == {"pending"}

    async def check_events(db):
        rows = (await db.scalars(
            select(StripeEvent).where(StripeEvent.stripe_event_id.in_(["evt_no_res", "evt_other_owner"]))
        )).all()
        return {r.stripe_event_id: (r.status, r.failure_reason) for r in rows}

    events = _run_db(client, check_events)
    assert events["evt_no_res"][0] == "rejected"
    assert events["evt_other_owner"][0] == "rejected"


def test_migrations_0014_and_0015_backfill_and_downgrade_guard():
    m0014 = _load_migration("0014_domain_purchases.py")
    m0015 = _load_migration("0015_domain_reservations.py")
    u1, u2 = uuid.uuid4().hex, uuid.uuid4().hex
    p_early, p_late, p_anon, p_pend = (uuid.uuid4().hex for _ in range(4))

    engine = sa.create_engine("sqlite:///:memory:")
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.exec_driver_sql("CREATE TABLE users (id CHAR(32) PRIMARY KEY)")
        conn.execute(sa.text("INSERT INTO users (id) VALUES (:u1), (:u2)"), {"u1": u1, "u2": u2})
        with Operations.context(MigrationContext.configure(conn)):
            m0014.upgrade()
            conn.execute(
                sa.text(
                    "INSERT INTO domain_purchases "
                    "(id, user_id, domain_name, stripe_price_id, status, paid_at, created_at, updated_at) "
                    "VALUES (:id, :uid, :name, 'price_x', :status, :paid_at, :created_at, :created_at)"
                ),
                [
                    {"id": p_early, "uid": u1, "name": "  Go.Example.COM ", "status": "paid",
                     "paid_at": "2026-01-01T10:00:00+00:00", "created_at": "2026-01-01T09:00:00+00:00"},
                    {"id": p_late, "uid": u2, "name": "go.example.com", "status": "paid",
                     "paid_at": "2026-01-02T10:00:00+00:00", "created_at": "2026-01-02T09:00:00+00:00"},
                    {"id": p_anon, "uid": None, "name": "anon.example.com", "status": "paid",
                     "paid_at": "2026-01-01T10:00:00+00:00", "created_at": "2026-01-01T09:00:00+00:00"},
                    {"id": p_pend, "uid": u2, "name": "pend.example.com", "status": "pending",
                     "paid_at": None, "created_at": "2026-01-01T09:00:00+00:00"},
                ],
            )
            m0015.upgrade()
            rows = conn.exec_driver_sql("SELECT domain_name, user_id, purchase_id FROM domain_reservations").all()
            assert rows == [("go.example.com", u1, p_early)]

            with pytest.raises(RuntimeError, match="STRIPE_DOMAIN_PRICE_ID"):
                m0015.downgrade()
            conn.exec_driver_sql("DELETE FROM domain_reservations")
            m0015.downgrade()
            assert not sa.inspect(conn).has_table("domain_reservations")

            with pytest.raises(RuntimeError, match="STRIPE_DOMAIN_PRICE_ID"):
                m0014.downgrade()
            conn.exec_driver_sql("DELETE FROM domain_purchases")
            m0014.downgrade()
            assert not sa.inspect(conn).has_table("domain_purchases")
