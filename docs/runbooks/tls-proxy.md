# Reaching the stack from another device: the HTTPS proxy

By default every port the stack publishes is bound to `127.0.0.1`: the console, the API, Grafana and Prometheus can
be reached from this machine only, so passwords and session cookies never cross a network in the clear. To use the
console from another device (a phone, a laptop on the same network), put the HTTPS proxy in front of it first. It is
off until you start it.

## What it is

`docker-compose.proxy.yml` adds a Caddy container (`TradingOS-2.0-Proxy`) that serves one HTTPS origin:

| Path | Goes to |
|---|---|
| `/api/*` (the API, its WebSockets, the alert webhook) | the backend |
| `/metrics` | nothing (404): Prometheus scrapes it inside the stack |
| everything else | the console |

The certificate comes from Caddy's own local authority (`deploy/caddy/Caddyfile`, `tls internal`): no public domain
and no certificate purchase. Each device that connects trusts Caddy's root once (below).

With the override:

- the console is built to call the API on its own origin (empty `NEXT_PUBLIC_API_URL`/`NEXT_PUBLIC_WS_URL`);
- the backend believes `X-Forwarded-For`/`X-Forwarded-Proto` from the proxy's fixed address only (`TRUSTED_PROXIES`
  is `172.31.250.2`, on a network of its own), sends `Strict-Transport-Security` (`HSTS_ENABLED`), and its session
  cookies are marked `Secure`, since the requests arrive over HTTPS.

## Starting it

In `.env` (these are deployment values, not operator ones):

```
BIND_HOST=192.168.1.20        # this machine's LAN address: the only change that exposes anything
PROXY_HOSTNAME=192.168.1.20   # the name or address devices will type
PROXY_HTTPS_PORT=8443
COMPOSE_PATH_SEPARATOR=,
COMPOSE_FILE=docker-compose.yml,docker-compose.proxy.yml
```

then rebuild (the console is built with different addresses): `node scripts/docker-up.js -d`. The console is then
`https://192.168.1.20:8443`.

`BIND_HOST` applies to every published port, so the backend (8001), console (3000), Grafana and Prometheus become
reachable on the LAN too, unencrypted. If only the proxy should be, leave `BIND_HOST` at `127.0.0.1` and put the LAN
address in the proxy's port mapping instead (`docker-compose.proxy.yml`, `ports:`).

## Trusting the certificate on a device

Caddy's root certificate is in its data volume. Copy it out:

```
docker cp TradingOS-2.0-Proxy:/data/caddy/pki/authorities/local/root.crt caddy-root.crt
```

and install `caddy-root.crt` as a trusted root on each device (Windows: double-click, "Install Certificate", Local
Machine, "Trusted Root Certification Authorities"; iOS/Android: install the profile, then enable full trust for it).
Until then the browser warns that the certificate is not trusted; do not click through that warning on a network you
do not control.

## What it does not do

- It is not a public deployment: there is no rate limiting at the edge beyond the API's own, and no login in front
  of Grafana and Prometheus (keep those on loopback).
- An XSS that runs in the console can still use the session while the page is open; the Content-Security-Policy
  (scripts and `<style>` elements need the page's nonce) is what keeps one from running.
