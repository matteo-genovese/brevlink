# Custom domains with Cloudflare for SaaS

How a customer domain (`go.example.com`) ends up serving Brev links without
anyone touching nginx-proxy-manager or issuing a certificate by hand.

## Two deployment topologies, 2026-11-05

The leg between Cloudflare and this service can be built in two ways. Both keep
the customer onboarding identical: one CNAME to the fallback origin name, one
verification TXT record, nothing else.

**Direct origin (variant A).** Cloudflare connects to the published origin port.
This is what the sections below describe in detail: an Origin Rule rewrites the
origin port, the origin presents an on-demand certificate, and the published port
is reachable from the Internet.

**Through a tunnel (variant B, used by the reference deployment).** The fallback
origin name is a CNAME to the tunnel instead of an address record, and a
catch-all ingress rule forwards to the service's HTTP listener on loopback. TLS
ends at the Cloudflare edge, so the service sees plain HTTP and needs no
certificate of its own on that path. Nothing else changes: the customer CNAME
still points at the fallback origin name, the backend still resolves the tenant
from the `Host` header, and no customer record has to be touched.

Two things to know before choosing B:

- The per-custom-hostname origin override (`custom_origin_server`) takes
  precedence over the fallback origin. Changing the fallback alone has no effect
  while the hostname carries an override: the hostname keeps using the old
  origin, and DNS caching makes the change look successful for minutes.
- A tunnel ingress rule matches the request `Host`, and customer traffic carries
  the customer hostname, so it never matches a per-hostname rule. The catch-all
  is what serves this traffic; point it at the listener that routes by `Host`.

With B, the Origin Rule, the published origin port and the origin-side TLS
hardening below are all unused. Keep them only if a direct path is still needed
as a fallback.

## How a request travels (variant A, direct origin)

```
customer browser
  -> Cloudflare edge (terminates the customer TLS, certificate issued by Cloudflare)
     -> custom hostname rule for go.example.com, fallback origin proxy.brevl.ink
        -> Origin Rule: origin port 8443
           -> brev-caddy:443   SNI=proxy.brevl.ink, Host=go.example.com
              -> backend:8000 (resolves the tenant from the Host) -> 307
```

First-party traffic is untouched: `brevl.ink`, `proxy.brevl.ink` and every
service on the host keep going through nginx-proxy-manager on port 443.

## Why this shape and not nginx-proxy-manager in front

With Cloudflare for SaaS the origin connection carries **SNI = the fallback
origin** (`proxy.brevl.ink`) and **Host = the customer hostname**. They do not
match, and that is deliberate: the Host is how the backend knows which tenant a
request belongs to.

nginx treats the mismatch as an error. Measured against the live origin:

| request | result |
| --- | --- |
| `Host: go.example.com` over HTTP/2 | `421 Misdirected Request` |
| `Host: go.example.com` over HTTP/1.1 | connection dropped (`unexpected eof`) |

Caddy routes by Host and has no such check, so the SaaS leg terminates there.
The backend needs no change: it receives the original Host, exactly as it does
for a first-party domain.

Two other things ruled out alternatives:

- **Caddy cannot obtain a Let's Encrypt certificate for the fallback origin**
  while nginx-proxy-manager sits on port 80: nginx answers the ACME HTTP-01
  challenge path itself and returns 404 for tokens that are not its own, so the
  challenge never reaches Caddy. Hence the Origin CA certificate.
- **SNI rewrites** (which would let one origin certificate serve many customer
  hostnames) are an Enterprise-only entitlement.

## Pieces and where they live

| piece | value |
| --- | --- |
| Cloudflare zone | `brevl.ink` (`dffe68e396421355289724ed4736067d`) |
| Fallback origin | `proxy.brevl.ink` (proxied `A` record to the origin IP) |
| Custom hostname | `custom_origin_server: proxy.brevl.ink`, created and deleted by the backend (`app/services/cloudflare.py`) |
| Origin Rule | `http_request_origin` phase: `not http.host in {"brevl.ink" "www.brevl.ink" "proxy.brevl.ink"} -> origin.port 8443` |
| Published port | `${HTTPS_PORT:-8443}` in `docker-compose.yml` -> `brev-caddy:443` |
| Origin certificate | issued on demand by Caddy's internal CA, for any SNI - nothing to configure. A deployment that wants Full (strict) swaps the `tls` block for a certificate file pair valid for `proxy.brevl.ink` |
| Caddyfile | `:443` site without a host matcher, `import routing` shared with `:80` |

No certificate file is needed, and none is in the repository. The Caddyfile must
never hardcode a path either: a fresh clone has no such file and Caddy refuses to
start (`loading certificates: no such file or directory`), which would break
every self-hosted deployment.

## Customer onboarding

The dashboard shows the records to create:

1. `TXT _brev.<domain>` with the token returned by `POST /api/v1/domains` -
   proves the customer controls the domain, checked by `POST /domains/{id}/verify`.
2. `CNAME <domain> -> proxy.brevl.ink` - points the domain at Brev.

Both are needed. The CNAME is what makes Cloudflare issue the customer
certificate and start routing their traffic to the origin.

The hostname on Cloudflare is created **automatically**: adding a domain in the
dashboard calls `POST /zones/{zone}/custom_hostnames` with `custom_origin_server`
set to the CNAME target and HTTP validation, so the customer creates one CNAME
and nothing else. Removing the domain deletes the hostname again. No operator
action per customer domain - this was the last manual step in the flow.

The integration is optional and off by default. It switches on when the stack
environment carries `CLOUDFLARE_API_TOKEN` (permission `Zone → SSL and
Certificates → Edit`, scoped to this zone alone - never a DNS permission) and
`CLOUDFLARE_ZONE_ID`. A deployment that terminates customer TLS itself leaves
both empty: Brev then keeps only its own records and `cloudflare_status` stays
null.

Two behaviours worth knowing:

- If Cloudflare refuses the hostname, the request fails with `502` and **nothing
  is stored**: `get_db` rolls the session back. The dashboard can never show a
  domain whose Cloudflare side does not exist.
- Removing a domain deletes the hostname on a best-effort basis: a leftover would
  occupy one of the zone's custom hostnames, but a customer who is already
  leaving must not be blocked by a Cloudflare hiccup.

## Hardening: who may talk to the origin

By default this leg answers **any** client that reaches the origin port, not only
Cloudflare. Anyone who knows the origin address can open a TLS connection with an
arbitrary `Host` and bypass everything Cloudflare applies to a customer domain:
WAF, rate limiting, bot management. Two independent layers close it.

**1. Authenticated Origin Pulls (mTLS).** Enable Authenticated Origin Pulls for the
zone (SSL/TLS -> Origin Server -> Authenticated Origin Pulls -> Global -> On) and
require the client certificate at the origin:

```caddyfile
# /data/caddy/overrides/tls/aop.caddyfile
client_auth {
	mode require_and_verify
	trust_pool file /data/caddy/overrides/authenticated_origin_pull_ca.pem
}
```

**`strict_sni_host` must be turned off in the same deployment, or every customer
domain breaks.** Caddy switches strict SNI-Host enforcement on by itself as soon as
TLS client authentication is configured - the log says `enabling strict SNI-Host
enforcement because TLS client auth is configured` - and that answers `421
Misdirected Request` when the SNI (the fallback origin) differs from the Host (the
customer hostname): exactly the mismatch this leg exists to serve.

```caddyfile
# /data/caddy/overrides/global/strict_sni_host.caddyfile
servers {
	strict_sni_host insecure_off
}
```

`insecure_off` is named that way because it disables the domain-fronting
protection that matters when client authentication is configured **per name**. Here
the `:443` site is one catch-all policy that requires the certificate for every
name, so no unprotected hostname exists to front through. If a second site is ever
added on `:443`, revisit this.

**2. Cloudflare address ranges at the origin** (optional, independent): allow
`cloudflare.com/ips-v4` and `cloudflare.com/ips-v6` on the origin port. It does not
touch TLS, it needs maintenance when Cloudflare adds ranges, and it does not stop
another Cloudflare customer, whose traffic also arrives from Cloudflare addresses.

### Failure mode and rollback

This layer is **fail-closed**: switching Authenticated Origin Pulls off in the
dashboard, or a certificate rotation, stops **every customer domain**. Rollback is
deleting one file and restarting the container:

```bash
docker exec brev-caddy-1 rm /data/caddy/overrides/tls/aop.caddyfile
docker restart brev-caddy-1
```

The certificate is downloaded from
<https://developers.cloudflare.com/ssl/static/authenticated_origin_pull_ca.pem>.
Both overrides live in deployment-local files, never in the image, so a clone with
no override files behaves exactly as before and self-hosted deployments that do not
use Cloudflare are unaffected.

### Verifying by hand once this is on

The direct `curl --resolve proxy.<zone>:8443` check no longer answers without a
client certificate - that is the point of it. To reuse it, remove the `tls`
override, restart, run the check, and put the file back. The positive direction is
verified through Cloudflare, on a real custom hostname.

## Pitfalls

- **`tls internal` alone is not enough for this site.** It covers only hostnames
  the site declares, and the SaaS site declares none on purpose: Cloudflare then
  gets no certificate for the fallback origin and the handshake dies with a 525
  on every customer domain. The site needs `on_demand`, so Caddy issues a
  certificate for whatever name arrives. Measured on 7 October 2026: plain
  `tls internal` → 525; `tls { on_demand; issuer internal }` → 307.
- **The Caddyfile must not hardcode a certificate path.** A clone has no
  `/data/certs`, and a missing file makes Caddy refuse to start, breaking every
  self-hosted install.
- **The zone SSL mode must stay `full`, not `strict`.** With `strict`,
  Cloudflare verifies the origin certificate: for the apex `brevl.ink` the
  request returns `526` because nginx-proxy-manager serves a `*.brevl.ink`
  certificate and a wildcard does not cover the apex. Enable `strict` only after
  nginx-proxy-manager serves a certificate whose SANs include `brevl.ink`
  itself.
- **A new first-party subdomain must be added to the Origin Rule exclusion
  list** (variant A only), otherwise its traffic is sent to Caddy on the origin
  port instead of nginx-proxy-manager. The rule excludes the zone's own names;
  under variant B the rule does not exist and every request arrives through the
  tunnel.
- **Cloudflare's Free plan includes 100 custom hostnames per zone.** The risk is
  not cost, it is exhaustion: a bot creating accounts could consume the whole
  allowance and lock real customers out. The defence is the per-account cap -
  `FREE_CUSTOM_DOMAINS` plus the Brev Cloud entitlement or a one-time
  per-domain purchase beyond it - and rate
  limiting on `POST /api/v1/domains`.
- The Origin CA certificate has no renewal to schedule and no OCSP responder
  (Caddy logs a harmless "no OCSP stapling" warning at startup).

## Verifying the chain by hand (variant A)

```bash
# straight to Caddy, bypassing Cloudflare: expect 307 to the link target
curl -sk -o /dev/null -w '%{http_code}\n' \
  --resolve proxy.brevl.ink:8443:<origin-ip> \
  -H 'Host: go.example.com' https://proxy.brevl.ink:8443/<slug>

# through Cloudflare: expect 307 to the link target
curl -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' https://go.example.com/<slug>
```

Under variant B the first command has no equivalent: the origin port is not
published, so the only check is the second one, plus confirming the customer
hostname still answers with that port closed.

If the first returns `000`, Caddy has no certificate loaded. If it returns `307`
but the second fails, the problem is on the Cloudflare side: custom hostname
status, fallback origin status or the Origin Rule.
