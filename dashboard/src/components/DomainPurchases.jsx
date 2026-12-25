import {
  Alert,
  Button,
  DataList,
  DataRow,
  DataText,
  Eyebrow,
  Muted,
  Panel,
  PanelTitle,
  RowActions,
  StatusBadge,
} from './ui';
import { useEffect, useRef, useState } from 'react';
import {
  createDomain,
  createDomainCheckout,
  getBillingStatus,
  getDomainPurchases,
} from '../api/client';
import useResource from '../hooks/useResource';

const STATUS_TEXT = {
  paid: 'Paid',
  pending: 'Waiting for payment confirmation',
  unpaid: 'Payment processing',
  failed: 'Payment failed',
  expired: 'Checkout expired',
};

// One-time purchase of a single hosted domain. Only the server's purchase
// record counts as payment: the checkout return URL is not proof.
export default function DomainPurchases({ requestedDomain, onAdded }) {
  const billing = useResource(getBillingStatus);
  const purchases = useResource(getDomainPurchases);
  const [checkoutReturn] = useState(() =>
    new URLSearchParams(window.location.search).get('domain_checkout'),
  );
  const [waiting, setWaiting] = useState(checkoutReturn === 'success');
  const [pending, setPending] = useState('');
  const [error, setError] = useState('');
  const actionRef = useRef(false);
  const items = purchases.data || [];
  const awaiting = items.some((item) => ['pending', 'unpaid'].includes(item.status));
  const refreshPurchases = purchases.refresh;

  useEffect(() => {
    if (!['success', 'cancelled'].includes(checkoutReturn)) return;
    const url = new URL(window.location.href);
    url.searchParams.delete('domain_checkout');
    window.history.replaceState(window.history.state, '', url);
  }, [checkoutReturn]);

  useEffect(() => {
    if (!waiting || (purchases.status === 'ready' && !awaiting)) return;
    const timer = setInterval(
      () =>
        refreshPurchases().catch((err) =>
          setError(err.message || 'Could not refresh purchases.'),
        ),
      3000,
    );
    const deadline = setTimeout(() => setWaiting(false), 60000);
    return () => {
      clearInterval(timer);
      clearTimeout(deadline);
    };
  }, [waiting, awaiting, purchases.status, refreshPurchases]);

  async function perform(key, action) {
    if (actionRef.current) return;
    actionRef.current = true;
    setPending(key);
    setError('');
    try {
      await action();
    } catch (err) {
      setError(err.message || 'Please try again.');
    } finally {
      actionRef.current = false;
      setPending('');
    }
  }

  function buy(domain) {
    return perform(`buy:${domain}`, async () => {
      const session = await createDomainCheckout(domain);
      window.location.href = session.url;
    });
  }

  function add(domain) {
    return perform(`add:${domain}`, async () => {
      const created = await createDomain(domain);
      onAdded(created);
      await refreshPurchases();
    });
  }

  const available = billing.data?.domain_checkout_available;
  const alreadyBought = items.some(
    (item) => item.domain === requestedDomain && item.status === 'paid',
  );
  if (!available && items.length === 0) return null;

  return (
    <Panel>
      <div>
        <Eyebrow>Hosted domains</Eyebrow>
        <PanelTitle>One-time domain purchases.</PanelTitle>
      </div>
      <Muted>
        Each extra hosted domain is a single payment for that domain name on
        this account, with no subscription. You can remove and add it again
        without paying twice. DNS verification is still required.
      </Muted>
      {checkoutReturn === 'cancelled' && (
        <Muted role="status">
          You returned from checkout without completing it. Nothing was charged
          by Brev.
        </Muted>
      )}
      {checkoutReturn === 'success' && awaiting && (
        <Muted role="status">
          {waiting
            ? 'Checkout returned. Waiting for Stripe to confirm the payment…'
            : 'Payment confirmation is taking longer than expected. Refresh later or contact support. Do not pay again.'}
        </Muted>
      )}
      {available && requestedDomain && !alreadyBought && (
        <RowActions align="start">
          <DataText className="m-0">
            {requestedDomain} needs a one-time purchase before it can be added.
          </DataText>
          <Button
            type="button"
            variant="primary"
            disabled={Boolean(pending)}
            onClick={() => buy(requestedDomain)}
          >
            {pending === `buy:${requestedDomain}`
              ? 'Opening checkout'
              : `Buy ${requestedDomain}`}
          </Button>
        </RowActions>
      )}
      {error && <Alert role="alert">{error}</Alert>}
      {items.length > 0 && (
        <DataList>
          {items.map((item) => (
            <DataRow key={item.id}>
              <div className="min-w-0">
                <span className="block font-extrabold [overflow-wrap:anywhere]">
                  {item.domain}
                </span>
                <span className="text-[0.8rem] text-ink-muted">
                  {item.status === 'paid' && item.domain_added
                    ? 'Paid and added'
                    : STATUS_TEXT[item.status] || item.status}
                </span>
              </div>
              <RowActions>
                <StatusBadge tone={item.status === 'paid' ? 'success' : 'neutral'}>
                  {item.status === 'paid' ? 'Paid' : 'Not paid'}
                </StatusBadge>
                {item.status === 'paid' && !item.domain_added && (
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    disabled={Boolean(pending)}
                    onClick={() => add(item.domain)}
                  >
                    {pending === `add:${item.domain}` ? 'Adding' : 'Add domain'}
                  </Button>
                )}
              </RowActions>
            </DataRow>
          ))}
        </DataList>
      )}
    </Panel>
  );
}
