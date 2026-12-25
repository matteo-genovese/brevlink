import { useState } from 'react';
import { getDomains } from '../api/client';
import DomainPanel from '../components/DomainPanel';
import DomainPurchases from '../components/DomainPurchases';
import RequestState from '../components/RequestState';
import { PageHeader } from '../components/ui';
import useResource from '../hooks/useResource';

export default function DomainsPage() {
  const domains = useResource(getDomains);
  const [requestedDomain, setRequestedDomain] = useState('');
  const items = domains.data?.items || [];
  return (
    <>
      <PageHeader
        title="Custom domains."
        description="Manage domains, DNS records and the people who use them."
      />
      <DomainPurchases
        requestedDomain={requestedDomain}
        onAdded={(created) => {
          setRequestedDomain('');
          domains.update({ items: [created, ...items] });
        }}
      />
      <RequestState resource={domains} label="Domains">
        <DomainPanel
          domains={items}
          onChange={(next) => domains.update({ items: next })}
          onPaymentRequired={setRequestedDomain}
        />
      </RequestState>
    </>
  );
}
