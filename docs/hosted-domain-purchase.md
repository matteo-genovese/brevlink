# One-time purchase of a hosted custom domain

Brev Cloud only. A self-hosted deployment (`CLOUD_MODE=false`) never shows this
flow and never calls Stripe: custom domains stay free there.

## What existed before, and what this adds

- **Before:** `FREE_CUSTOM_DOMAINS` included domains per account, then one
  one-time Checkout (`STRIPE_PRICE_ID`) granting the account-wide Cloud
  entitlement, which unlocks unlimited additional domains.
- **Added:** a second, independent one-time Checkout (`STRIPE_DOMAIN_PRICE_ID`)
  that pays for **one domain name on one account**. No subscription, no renewal.

The account-wide entitlement keeps working unchanged: an account that has it (or
an admin) is never offered the per-domain purchase. That a per-domain payment is
the right product is an assumption to confirm before merging.

## Setup (test mode first)

1. In the Stripe Dashboard create a **one-time** (not recurring) Price for the
   hosted domain product. The amount lives only in Stripe. The code has no
   price, and the repository creates no product or Price.
2. Set, in the deployment environment only:
   - `CLOUD_MODE=true`
   - `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` (shared with the Cloud checkout)
   - `STRIPE_DOMAIN_PRICE_ID=price_...`
   - optionally `STRIPE_DOMAIN_SUCCESS_URL` / `STRIPE_DOMAIN_CANCEL_URL`
     (default: the dashboard domains page with `?domain_checkout=success|cancelled`)
3. Have the existing webhook endpoint `POST /api/v1/billing/webhook` receive
   `checkout.session.completed`, `checkout.session.async_payment_succeeded`,
   `checkout.session.async_payment_failed` and `checkout.session.expired`.

If `STRIPE_DOMAIN_PRICE_ID` is empty, the flow is off and the earlier behavior is
unchanged (HTTP 402 asking for the Cloud entitlement).

## Flow

1. Adding a domain past the included quota returns 402. The dashboard offers
   "Buy `<domain>`" (`POST /api/v1/billing/domain-checkout`).
2. The server checks the name (valid, not the default domain, not registered by
   anyone), that the account actually needs to pay, and stores a `pending`
   order bound to (account, domain name, Price) **before** calling Stripe. The
   order id is the Stripe idempotency key. Another click reuses the open session.
3. Only a webhook verified by the Stripe SDK marks the order `paid`, and only if
   the user id, `client_reference_id`, order id, domain name, session id and
   Price all match the stored order. The return URL proves nothing; the
   dashboard polls `GET /api/v1/billing/domain-purchases` instead.
4. The owner then adds the domain through the normal flow. DNS TXT ownership
   verification and the certificate check stay exactly as before; a paid but
   unverified domain cannot publish links.

## Reservations

`domain_reservations` holds at most one row per hostname (the name is the
primary key), tied to an account and an order. It is written in the same commit
as the `pending` order, before Stripe is called.

- **While reserved,** other accounts get 409 on checkout and on `POST /domains`,
  including admins and accounts with the Cloud entitlement. The same account
  gets its open session back. It cannot add the name for free while that session
  can still be paid.
- **Kept** while the session is open, after a declined card
  (`payment_intent.payment_failed`: the session can still be paid), while a
  delayed payment is processing, and permanently once paid.
- **Released** only when the order can no longer be paid:
  `checkout.session.expired`, `checkout.session.async_payment_failed`, account
  deletion, or an order older than 25 hours for which no session was ever saved
  (a session lives 24 hours).
- **Lost webhook:** when a reservation blocks someone, Stripe is asked for the
  session. Only an `expired` answer releases it. If Stripe cannot be reached,
  the name stays reserved.
- A paid event is accepted only if its reservation still matches and no other
  account has registered the name. Otherwise it is recorded as `rejected` and
  needs a manual decision.

## Turning the feature off

Empty `STRIPE_DOMAIN_PRICE_ID`. Do not downgrade the database. New checkouts
stop, while paid names can still be re-added, reservations still hold, and
sessions already open are still reconciled. Migrations `0014` and `0015` refuse
to downgrade while their tables contain rows.

Repeated events are deduplicated by event id (`stripe_events`). A late failure
event never downgrades a paid order.

## Decisions

- **Price:** not decided. Configure it in Stripe only.
- **Price rotation:** orders keep the Price they were opened with. An open
  session issued before a change of `STRIPE_DOMAIN_PRICE_ID` is still reused
  and, once paid, reconciled against the stored Price. New orders use the new
  Price.
- **Repurchase:** a paid name stays paid for that account. Removing the domain
  and adding the same name again costs nothing. A different name is a new
  purchase. A paid domain does not use up an included free slot.
- **Transfer:** none. The purchase belongs to the account that paid. Sharing a
  domain with members needs no purchase. Moving it to another account means the
  owner removes it and the other account buys it. Support can handle exceptions.
- **Refunds:** manual, from the Stripe Dashboard. Brev does not process refund
  or dispute events, and a refund does not remove the domain on its own: if
  needed, an operator removes it.
- **Name conflicts:** a hostname is reserved for one account before Checkout
  opens, so two accounts cannot pay for the same name (see "Reservations").
- **Account deletion:** orders stay for accounting, anonymized like Cloud
  purchases (no user, customer, payment intent or checkout link). The domain
  name and Price are kept.

## Known limits

- An order whose session was never created (a crash between saving the order and
  Stripe's answer) is retried with the same idempotency key for 23 hours, then
  fails closed. After 25 hours it expires and a new checkout can start.
- An unpaid checkout can block a hostname for up to 24 hours, and a paid order
  holds it even if DNS ownership is never proven.
- Refunds and disputes have no automatic effect (see above).
- A payment that completes after the account was deleted is recorded as a
  `rejected` event and grants nothing. Refund it manually.
