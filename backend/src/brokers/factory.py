"""Builds a concrete `BrokerAdapter` by broker name (Build Spec §13) --
the one place that knows the mapping from a broker-name string (as stored
in the secrets store and passed over HTTP) to a concrete adapter class,
so every caller (the credential-status API, Shadow Mode checks, the
Phase 7 tick feed's broker-quote poller, Phase 9's LiveExecutionPipeline)
shares one definition of "which brokers exist" instead of hardcoding the
pair themselves.

`build_configured_adapter` wraps every adapter it builds in the *same*
per-broker `BrokerCircuitBreaker` (src.brokers.breaker_registry) rather
than a fresh one each call, so consecutive failures across different
callers (tick source, live-trading scheduler, one-off API-route
adapters) all count against one real, queryable breaker state instead
of each seeing an isolated, always-reset instance -- see
breaker_registry.py's own docstring for why this was a real gap
(Phase 16 wiring audit follow-up A).
"""

import structlog

from src.brokers.base import BrokerAdapter, BrokerCredentials
from src.brokers.breaker_registry import get_broker_circuit_breaker
from src.brokers.resilient import ResilientBrokerAdapter
from src.brokers.upstox import UpstoxAdapter
from src.brokers.zerodha import ZerodhaKiteAdapter
from src.security.secrets_store import SecretsStoreError, get_secrets_store

logger = structlog.get_logger(__name__)

KNOWN_BROKERS = ("zerodha", "upstox")


class UnknownBrokerError(ValueError):
    def __init__(self, broker: str):
        self.broker = broker
        super().__init__(f"unknown broker: {broker!r} (known: {', '.join(KNOWN_BROKERS)})")


def build_broker_adapter(
    broker: str, credentials: BrokerCredentials, *, sandbox: bool = False
) -> BrokerAdapter:
    """`sandbox` only affects Upstox (the only broker with one to point
    at) -- passing it for Zerodha is accepted but has no effect, since
    ZerodhaKiteAdapter always talks to the one production endpoint Kite
    Connect offers."""
    if broker == "zerodha":
        return ZerodhaKiteAdapter(credentials)
    if broker == "upstox":
        return UpstoxAdapter(credentials, sandbox=sandbox)
    raise UnknownBrokerError(broker)


def configured_broker_fingerprint() -> tuple[tuple[str, BrokerCredentials], ...] | None:
    """Every broker with stored credentials, in preference order, with the credentials
    themselves (frozen, structurally-`==`-able dataclasses) so re-saving the *same* broker's
    key/token, or connecting a second broker, is detected as a real change."""
    try:
        store = get_secrets_store()
    except SecretsStoreError:
        return None
    configured = tuple(
        (broker, credentials)
        for broker in KNOWN_BROKERS
        if (credentials := store.get_credentials(broker)) is not None
    )
    return configured or None


def build_configured_adapter(*, sandbox: bool = False) -> ResilientBrokerAdapter | None:
    """Looks up whichever broker has credentials configured in the
    secrets store (first match in `KNOWN_BROKERS` order) and returns a
    circuit-breaker-wrapped adapter for it (Phase 6's `BrokerCircuitBreaker`
    via `ResilientBrokerAdapter`, Phase 8) -- or `None` if no broker is
    configured at all. This is the one shared credential-lookup path behind
    the orchestrator's quotes and live orders (src.orchestrator.live); a
    caller placing real orders must always leave `sandbox=False` (the
    default).
    """
    try:
        store = get_secrets_store()
    except SecretsStoreError:
        return None

    for broker in KNOWN_BROKERS:
        credentials = store.get_credentials(broker)
        if credentials is None:
            continue
        adapter = build_broker_adapter(broker, credentials, sandbox=sandbox)
        logger.info("brokers.configured_adapter_selected", broker=broker, sandbox=sandbox)
        return ResilientBrokerAdapter(adapter, breaker=get_broker_circuit_breaker(broker))

    return None


class RefreshingConfiguredAdapter:
    """`build_configured_adapter()`, built again only when the stored credentials change.

    A scheduled job that needs "the broker that is configured right now" can ask on every firing
    without building (and logging) an adapter every few seconds, and without the stale-forever
    behaviour of resolving it once at startup: a broker connected, re-authenticated or removed in
    Settings takes effect on the job's next firing. The adapter it hands back shares the broker's
    circuit breaker (`breaker_registry`), so replacing it loses no breaker state."""

    def __init__(self, *, sandbox: bool = False) -> None:
        self._sandbox = sandbox
        self._fingerprint: tuple[tuple[str, BrokerCredentials], ...] | None = None
        self._adapter: ResilientBrokerAdapter | None = None
        self._built = False

    def __call__(self) -> ResilientBrokerAdapter | None:
        fingerprint = configured_broker_fingerprint()
        if not self._built or fingerprint != self._fingerprint:
            self._adapter = build_configured_adapter(sandbox=self._sandbox)
            self._fingerprint = fingerprint
            self._built = True
        return self._adapter


# What the live trading jobs use: production, never the sandbox.
get_live_adapter = RefreshingConfiguredAdapter(sandbox=False)


def is_broker_configured() -> bool:
    """Cheap, no-network check for read paths that label a figure "real" or not without building
    an adapter: the same credential lookup `build_configured_adapter` uses
    (`SecretsStore.list_configured_brokers`). An unusable store (`SECRETS_ENCRYPTION_KEY` unset) is
    "no broker configured", as `build_configured_adapter` treats it."""
    try:
        store = get_secrets_store()
    except SecretsStoreError:
        return False
    return bool(store.list_configured_brokers())
