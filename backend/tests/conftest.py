import asyncio
import os
import time

# DATABASE_URL and REDIS_URL are settled in tests/__init__.py, which runs first: with their
# defaults, and a database of its own for each parallel worker.
from tests import XDIST_WORKER

os.environ.setdefault("JWT_SECRET_KEY", "test-secret-key-do-not-use-in-production")


from collections.abc import AsyncIterator, Callable, Coroutine

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import src.core.db as db_module
import src.core.security as security
from src.api.routes.audit import get_audit_archive_root
from src.core.config import get_settings
from src.core.roles import Role
from src.core.security import hash_password
from src.main import app
from src.models import Base
from src.models.user import User
from tests.ist_midnight import now_utc as ist_now_utc
from tests.ist_midnight import seconds_to_wait


def database_is_for_tests(url: str) -> bool:
    """The suite drops and recreates every table (db_session_factory): it runs only against a
    database whose name says it is for tests, never the dev or live one by mistake."""
    return "test" in (make_url(url).database or "")


def pytest_configure(config: pytest.Config) -> None:
    url = os.environ["DATABASE_URL"]
    if not database_is_for_tests(url):
        pytest.exit(
            "Refusing to run the backend tests: DATABASE_URL names the database "
            f"'{make_url(url).database}', and the tests drop every table in the database they "
            "use. Point DATABASE_URL at a test database (CI uses tradingos_test), or unset it to "
            "use that default.",
            returncode=4,
        )
    if XDIST_WORKER:
        asyncio.run(_ensure_database_exists(url))


async def _ensure_database_exists(url: str) -> None:
    """Creates a worker's test database on the same server if it is not there yet (the tables are
    made by each test, as in a plain run)."""
    import asyncpg

    target = make_url(url)
    name = target.database or ""
    connection = await asyncpg.connect(
        host=target.host,
        port=target.port or 5432,
        user=target.username,
        password=target.password,
        database="postgres",
    )
    try:
        exists = await connection.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name)
        if not exists:
            # A database name cannot be a bind parameter; this one is the configured test
            # database's name plus the xdist worker id, quoted as an identifier.
            quoted = '"' + name.replace('"', '""') + '"'
            await connection.execute(f"CREATE DATABASE {quoted}")  # nosec B608: identifier, quoted
    finally:
        await connection.close()


@pytest_asyncio.fixture
async def db_session_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Fresh engine + fresh schema per test, wired into the app via a
    dependency override. A new engine (rather than reusing src.core.db's
    module-level singleton) keeps every test's connections on that test's
    own event loop.
    """
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[db_module.get_db] = override_get_db
    # Orchestration routes/task-engine dispatch need to open more than one
    # session themselves (concurrent task execution) — see
    # src/orchestration/task_engine.py's module docstring — so they depend
    # on get_session_factory rather than a single get_db session. Override
    # it the same way, to the same isolated per-test engine.
    app.dependency_overrides[db_module.get_session_factory] = lambda: session_factory
    # src.observability.audit_middleware.AuditLoggingMiddleware is pure
    # ASGI middleware, outside the dependency-injection graph entirely, so
    # dependency_overrides can't reach it — it reads app.state directly.
    previous_session_factory = app.state.db_session_factory
    app.state.db_session_factory = session_factory
    yield session_factory
    app.dependency_overrides.pop(db_module.get_db, None)
    app.dependency_overrides.pop(db_module.get_session_factory, None)
    app.state.db_session_factory = previous_session_factory
    await engine.dispose()


@pytest_asyncio.fixture
async def redis_client() -> AsyncIterator[Redis]:
    """A real Redis client (this sandbox/CI runs a real redis-server) for
    orchestration tests exercising the event bus's publish side directly.
    Pub/sub has no durable state to reset between tests, so no cleanup
    beyond closing the connection is needed.
    """
    settings = get_settings()
    client = Redis.from_url(settings.redis_url, decode_responses=True)
    yield client
    await client.aclose()


@pytest.fixture(autouse=True)
def _fresh_shared_redis_client():
    """`src.core.redis_client.get_redis` is a process-wide `lru_cache`d client, and a Redis client
    belongs to the event loop it was first used on. Each test has its own loop, so a client cached
    by an earlier test hangs or fails in a later one. Which test ran earlier depends on the order,
    and in a parallel run (`-n auto`) on which worker a file lands: `test_agents_pipeline_cancel`
    timed out that way. Every test starts with no client cached."""
    from src.core.redis_client import get_redis

    get_redis.cache_clear()
    yield
    get_redis.cache_clear()


@pytest.fixture(autouse=True)
def _no_order_dispatches_carried_over():
    """`src.observability.dispatch_latency` keeps the last hour of order dispatches in the process.
    A broker-adapter test's slow order would otherwise raise a "slow orders" alert in whichever
    engine-alert test ran next on that worker."""
    from src.observability import dispatch_latency

    dispatch_latency.reset()
    yield
    dispatch_latency.reset()


@pytest.fixture(autouse=True)
def _no_ci_job_summary(monkeypatch: pytest.MonkeyPatch):
    """The CI scripts (check_nse_formats, check_audit_exceptions, ci_plan) append to the file
    `GITHUB_STEP_SUMMARY` names. Their tests run them on made-up input, which then showed on the
    real CI run's page: "NSE file formats: changed" from a test of a changed layout. A test that
    reads the summary points the variable at its own file."""
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)


@pytest.fixture(autouse=True)
def _gateway_state_put_back():
    """The Agent Gateway's running config (`src.gateway.state`) lives in the process. A test that
    applies a config, or switches an agent off through the API, left it that way for every later
    test on the same worker: after `test_gateway_concurrency` turned market-analyst off, a pipeline
    run skipped that step and `test_agents_pipeline_cancel` waited for it until it timed out. Which
    file ran earlier depends on how a parallel run shares files out, so it failed in CI only.
    Every test ends with the state it started with."""
    from src.gateway.state import get_state

    state = get_state()
    saved = {name: value for name, value in vars(state).items() if name != "_lock"}
    yield
    with state._lock:
        for name, value in saved.items():
            setattr(state, name, value)


@pytest.fixture(autouse=True)
def _not_across_midnight_ist():
    """Waits out the last minute before midnight IST before a test starts (tests/ist_midnight.py):
    a test that reads "today in IST" and lets the code read it again must see one day, not two."""
    wait = seconds_to_wait(ist_now_utc())
    if wait:
        time.sleep(wait)


@pytest.fixture(autouse=True)
def _reset_jwt_signing_key_cache():
    """`get_current_signing_key`'s in-process cache (src.core.security) is
    a module-level global, deliberately -- production only ever has one
    live process to keep in sync. Each test gets a fresh, empty database
    (see `db_session_factory` above) but that global would otherwise carry
    a stale key across tests, so a test never actually exercises the
    real "no row yet, bootstrap from settings.jwt_secret_key" path except
    the first test in the whole run. Reset before every test instead.
    """
    security.invalidate_signing_key_cache()
    yield
    security.invalidate_signing_key_cache()


@pytest.fixture(autouse=True)
def _reset_portfolio_margin_cache():
    """The Portfolio routes keep the broker's margin for 30 s (5 min after a refused token) in a
    module-level cache; one test's broker must not answer for another's."""
    from src.api.routes.portfolio import reset_margin_cache

    reset_margin_cache()
    yield
    reset_margin_cache()


@pytest.fixture(autouse=True)
def _reset_broker_feed_health():
    """`src.brokers.feed_health` is a process-global registry of what a broker last
    said about its credentials; a rejection recorded by one test must not show up
    in another's `GET /broker-credentials`."""
    from src.brokers import feed_health

    feed_health.clear()
    yield
    feed_health.clear()


@pytest.fixture(autouse=True)
def _never_download_the_upstox_instrument_file(monkeypatch):
    """Resolving a bare symbol for Upstox downloads ~100 MB from assets.upstox.com
    (`src.brokers.upstox_instruments`). No test may do that by accident -- through a factory-built
    adapter, say -- so the shared directory is replaced with one that refuses loudly. A test that
    wants the real behaviour builds its own `UpstoxInstruments` with a mock transport."""
    from src.brokers import upstox_instruments

    class _Refuses:
        async def resolve(self, symbol: str) -> str:
            if "|" in symbol:
                return symbol
            raise AssertionError(
                f"a test tried to resolve {symbol!r} through the real Upstox instrument "
                "directory (a network download): pass `instruments=` to the adapter"
            )

    monkeypatch.setattr(upstox_instruments, "_default", _Refuses())
    yield


@pytest.fixture(autouse=True)
def _disable_ambient_rate_limit():
    """`RateLimitMiddleware` (src.observability.rate_limit_middleware) is
    IP-keyed, and every test in this suite shares one fixed client IP via
    `httpx.ASGITransport` -- a production-sized limit would eventually
    trip partway through some unrelated test purely from this suite's own
    aggregate request volume. Set high (in effect off) for the ambient
    suite; that middleware's own dedicated tests override this fixture's
    value back down to exercise the real 429 path.
    """
    app.state.rate_limit_per_minute = 10**9
    # The same for the per-address ceiling on sign-in attempts (src.api.routes.auth), which the
    # suite's many logins from that one address would otherwise reach.
    app.state.login_rate_limit_per_minute = 10**9
    yield
    del app.state.rate_limit_per_minute
    del app.state.login_rate_limit_per_minute


@pytest.fixture(autouse=True)
def _forget_job_default_schedules():
    """The schedule each scheduled job was registered with is remembered process-wide (so a
    restore has something to restore). Tests register their own jobs under the same ids with
    different triggers, so each starts with none remembered."""
    from src.orchestration.job_schedule import forget_defaults

    forget_defaults()
    yield
    forget_defaults()


@pytest.fixture(autouse=True)
def _forget_cached_channel_store():
    """The notification channel store is built once per process from the settings (lru_cache). A
    test that sets an encryption key or a store path must not leave a store built from them for the
    next test, which would then read or write the wrong file with the wrong key."""
    from src.notifications.channel_store import get_notification_channel_store

    get_notification_channel_store.cache_clear()
    yield
    get_notification_channel_store.cache_clear()


@pytest.fixture(autouse=True)
def _no_broker_rate_limiting():
    """Mocked brokers answer at once, so the shared limiter (src/brokers/rate_limit.py) would only
    make the suite wait; its own tests turn it on with a fake clock."""
    from src.brokers.rate_limit import set_rate_limiting

    set_rate_limiting(False)
    yield
    set_rate_limiting(False)


@pytest.fixture(autouse=True)
def _restore_operator_settings():
    """A value saved in Settings > Operating values is set on the one shared settings instance, and
    a holiday entered in Settings sits in the calendar's process-wide overlay: put both back after
    each test so neither leaks into the next."""
    from src.core.operator_settings import OPERATING_VALUES, forget_defaults
    from src.data.nse_calendar import set_settings_holidays, set_special_sessions

    settings = get_settings()
    saved = {entry.key: getattr(settings, entry.key) for entry in OPERATING_VALUES}
    forget_defaults()
    set_settings_holidays({})
    set_special_sessions([])
    yield
    for key, value in saved.items():
        setattr(settings, key, value)
    forget_defaults()
    set_settings_holidays({})
    set_special_sessions([])


@pytest_asyncio.fixture
async def client(
    db_session_factory: async_sessionmaker[AsyncSession],
    tmp_path,
) -> AsyncIterator[AsyncClient]:
    # The audit archive's default path (settings.audit_archive_path) is a
    # relative "audit_archive" dir resolved off the process cwd -- the same
    # cwd a manually-run dev server uses. Without this override, any real
    # traffic sent to that dev server (e.g. a WS load smoke test's login
    # calls) lands in the exact same WORM ndjson file this suite's own
    # POST /api/v1/audit/verify tests diff the DB chain against, producing
    # a false "diverged" reading that has nothing to do with this test run.
    # A fresh per-test tmp_path keeps the archive isolated the same way
    # db_session_factory already isolates the database.
    app.dependency_overrides[get_audit_archive_root] = lambda: tmp_path / "audit_archive"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.pop(get_audit_archive_root, None)


@pytest.fixture
def make_user(
    db_session_factory: async_sessionmaker[AsyncSession],
) -> Callable[[str, str, Role], Coroutine[None, None, User]]:
    """Insert a user directly, bypassing the public /auth/register endpoint —
    needed for RBAC tests, since registration can only ever produce the
    bootstrap SystemAdministrator or a ReadOnlyAuditor (see auth.register).
    """

    async def _make(email: str, password: str, role: Role) -> User:
        async with db_session_factory() as session:
            user = User(email=email, hashed_password=hash_password(password), role=role)
            session.add(user)
            await session.commit()
            await session.refresh(user)
            return user

    return _make
