from functools import lru_cache
from typing import Any, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    env: str = "development"

    database_url: str = "postgresql+asyncpg://tradingos:tradingos@localhost:5432/tradingos"
    redis_url: str = "redis://localhost:6379/0"

    # General, blanket API rate limit (Phase 21, docs/phase20-old-vs-new-
    # comparison.md item 24) -- deliberately coarse and IP-keyed, not
    # per-user (the middleware runs before FastAPI resolves
    # Depends(get_current_user), so no authenticated identity is available
    # yet at the point a request must be let through or rejected). This is
    # a different, blunter layer than the existing identity-aware limits
    # already scoped to specific safety-critical surfaces (live trading,
    # inbound webhooks, notification senders) -- those are unchanged and
    # stay narrower/stricter than this one on purpose.
    api_rate_limit_per_minute: int = 300

    # See src/core/db.py's engine construction for why these are settings
    # rather than hardcoded: the default (20/20, sized for the WebSocket
    # fan-out load measured in the Build Spec §21-22 hardening pass) is
    # right for backend/Dockerfile's own container, which has nothing else
    # competing for memory in it. Dockerfile.allinone's single container
    # also runs Postgres, Redis, the frontend's Node server, and nginx, all
    # sharing one memory budget -- it overrides these much smaller via the
    # allinone-supervisord.conf api program's environment.
    db_pool_size: int = 20
    db_max_overflow: int = 20

    jwt_secret_key: str = "change-me-in-production"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 7
    # A refresh swaps the cookie for a new token and retires the old one. If the reply is lost (a
    # reload cancels the request after the server has answered) the browser presents the retired
    # token again. Within this many seconds, and while the token that replaced it has never been
    # used, that is answered with a fresh token instead of being taken for a stolen one; after it,
    # or once the replacement was used, a retired token is a replay and ends the session. 0 turns
    # it off.
    refresh_token_reuse_grace_seconds: int = 30

    # Whether a risk limit's change and the go-live sign-off need someone other than the person who
    # asked. On unless an administrator turns it off (Settings > Security): an operator on their own
    # has nobody else to ask. Off, the same person may take both steps; each is still recorded.
    second_person: Literal["on", "off"] = "on"

    # Sign-in (Phase 8). A wrong password is counted against the account, not only the address it
    # came from: `login_max_failed_attempts` failures within `login_failure_window_minutes` lock
    # that account for `login_lockout_minutes` (an administrator can unlock it sooner).
    # `login_rate_limit_per_minute` is the separate, per-address ceiling on sign-in attempts, which
    # is what slows one address trying many accounts.
    login_max_failed_attempts: int = 5
    login_failure_window_minutes: int = 15
    login_lockout_minutes: int = 15
    login_rate_limit_per_minute: int = 20

    # The refresh token travels in an HttpOnly cookie only (never in a response body or in storage
    # the page can read). "auto" marks it Secure when the request arrived over HTTPS (directly, or
    # via a trusted proxy that said so); "true"/"false" force it. SameSite "strict" suits a console
    # served from the same site as the API (localhost:3000 and :8000 are one site); a console on
    # another site needs "none", which browsers only accept together with Secure.
    refresh_cookie_secure: Literal["auto", "true", "false"] = "auto"
    refresh_cookie_samesite: Literal["strict", "lax", "none"] = "strict"

    # A WebSocket is opened with a one-time ticket bought with the access token (POST
    # /auth/ws-ticket), so the access token never sits in a URL, a proxy log or browser history. A
    # ticket is good for this many seconds and for one connection.
    ws_ticket_ttl_seconds: int = 30

    # Reverse proxies whose X-Forwarded-For / X-Forwarded-Proto are believed: a comma-separated list
    # of addresses or CIDR blocks. Empty (the default) believes none, so a client cannot choose the
    # address it is rate-limited under by sending that header itself.
    trusted_proxies: str = ""

    @property
    def trusted_proxies_list(self) -> list[str]:
        return [entry.strip() for entry in self.trusted_proxies.split(",") if entry.strip()]

    # FastAPI's /docs, /redoc and /openapi.json describe every route to anyone who can reach the
    # port. Off unless asked for.
    api_docs_enabled: bool = False

    # Adds Strict-Transport-Security to API responses. Only turn it on when the API is served over
    # HTTPS, because a browser then refuses plain HTTP to it for a year.
    hsts_enabled: bool = False

    # A plain (optionally comma-separated) string, not list[str]:
    # pydantic-settings JSON-decodes env values for collection-typed
    # fields before any validator sees them, which would make a plain
    # "http://localhost:3003" from docker-compose.yml a hard startup
    # error instead of a single origin. Docker Compose sets this from
    # FRONTEND_HOST_PORT so it tracks wherever the frontend's dynamic
    # port allocator (scripts/docker-up.js) actually landed, instead of
    # only ever accepting the frontend's default port. Use
    # cors_origins_list (below) to consume it.
    cors_origins: str = "http://localhost:3000"

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    # Relative to CWD by default, which is correct for the single container
    # (WORKDIR /app, config/ bind-mounted at /app/config — see
    # docker-compose.yml). Local dev running `uvicorn` from backend/ needs
    # this overridden in .env to "../config/tradingos.config.json".
    agent_gateway_config_path: str = "config/tradingos.config.json"

    # LLM router (src/agents/llm_router.py) provider credentials. All
    # optional: a provider with no key configured simply fails fast and the
    # router falls through to the next one in infra.llm_providers.order.
    anthropic_api_key: str | None = None
    openai_api_key: str | None = None
    gemini_api_key: str | None = None
    deepseek_api_key: str | None = None
    huggingface_api_key: str | None = None
    ollama_base_url: str = "http://localhost:11434"

    # Agent long-term vector memory (src/memory/). It needs a Qdrant server (`qdrant_url`,
    # docker-compose.yml sets it; empty disables memory) and a model that turns a note into
    # numbers. That model is the operator's choice saved in the UI (the `memory_settings`
    # table), else these two, else the built-in one. A chosen provider
    # (ollama|openai|gemini|custom) reuses its credentials from Settings, so there is no
    # second place to enter a key; when it does not answer, the built-in model takes over.
    qdrant_url: str = ""
    qdrant_api_key: str | None = None
    memory_embedding_provider: str = ""
    memory_embedding_model: str = ""
    # Where the image build puts the built-in model (scripts/fetch_memory_model.py).
    memory_builtin_model_dir: str = "/app/models/bge-small-en-v1.5"
    # How many prior lessons a pipeline run recalls into its prompts.
    memory_recall_limit: int = 3
    # The least cosine similarity a lesson needs to be recalled into a prompt at all. Without
    # a floor recall returns the nearest few lessons however unrelated, and the prompt says
    # "lessons from earlier similar runs" about things that are not similar. Measured with
    # nomic-embed-text: a lesson about the same kind of strategy scores 0.60-0.69, a loosely
    # related one 0.44-0.52, an unrelated one 0.31-0.49, so 0.5 keeps the first two and drops
    # the last. Other embedding models score on different scales (OpenAI's are lower across
    # the board): re-tune this when MEMORY_EMBEDDING_MODEL changes. -1 disables the floor.
    memory_recall_min_score: float = Field(default=0.5, ge=-1.0, le=1.0)
    # The same floor for the built-in model, whose scores sit higher. Measured on the desk's first
    # 11 daily lessons: questions about trading reach 0.61-0.76 (one 0.52), others 0.37-0.54.
    memory_builtin_recall_min_score: float = Field(default=0.55, ge=-1.0, le=1.0)

    # Strategy sandbox (src/engine/sandbox/, Build Spec §9) AND, as of
    # Phase 10, the real DuckDB + Parquet data lake root (src/data/lake.py)
    # -- the same directory, on purpose: a sandboxed strategy's read-only
    # data mount now genuinely sees real ingested market data instead of an
    # empty directory. Relative to CWD, same convention as
    # agent_gateway_config_path above.
    data_lake_path: str = "data_lake"
    # Phase 10: nightly backup destination (src/data/backup.py) -- must be a
    # different directory than data_lake_path so a backup is a real, separate
    # copy rather than a no-op self-copy.
    data_lake_backup_path: str = "data_lake_backups"
    # Phase 7: nightly Postgres backups (src/data/pg_backup.py), a dump and a manifest each,
    # readable by their owner only (a dump holds the JWT signing keys in plaintext). On a volume of
    # its own in Docker, apart from the database it protects. Relative to CWD, like the other data
    # folders.
    postgres_backup_path: str = "backups"
    # A backup is kept if it is one of the newest `keep_count` or younger than `retention_days`; the
    # newest complete one is always kept.
    postgres_backup_keep_count: int = 7
    postgres_backup_retention_days: int = 14
    # 22:45 IST: after the lake backup (22:15), every day, weekends included.
    postgres_backup_hour_ist: int = 22
    postgres_backup_minute_ist: int = 45
    postgres_backup_timeout_seconds: float = 1800.0
    # WAL archiving and base backups (src/data/wal_archive.py). Empty: off (tests, the all-in-one
    # image); docker-compose.yml sets the archive volume's path. Base backups go in `base/` under
    # postgres_backup_path. pg_basebackup connects as the postgres superuser over the local socket
    # (the cluster trusts local connections); bootstrap values, not operator ones.
    wal_archive_path: str = ""
    # Off-machine copies (src/data/backup_copy.py): a host folder bind-mounted here by
    # docker-compose.yml (by default the user's OneDriveTradingOS-backups). Empty: off. Whether to
    # copy and how many to keep are operating values (Settings > Backups).
    backup_copy_path: str = ""
    backup_copy_enabled: Literal["on", "off"] = "on"
    backup_copy_keep_count: int = 7
    # Whether the app fetches company results from NSE and macro figures from MOSPI and RBI
    # (gap G28, src/orchestration/fundamentals_jobs.py). An operating value; the test backends
    # (CI's browser suite) set it off, so they never call those sites.
    company_data_fetch: Literal["on", "off"] = "on"
    # Whether the app reads NSE's trading holidays every morning (src/data/nse_holiday_fetch.py).
    # An operating value; the test backends set it off. Off: an administrator adds the dates.
    nse_calendar_fetch: Literal["on", "off"] = "on"
    # Whether the app downloads the F&O universe from NSE (fo_mktlots.csv) and stock sectors from
    # NSE Indices (src/data/fo_universe.py), daily. Off: an administrator uploads both files in
    # Settings > F&O stocks. An operating value; CI's browser suite sets it off.
    fo_universe_fetch: Literal["on", "off"] = "on"
    # The minute Screener (src/orchestration/screener_minute.py): sweeps the F&O universe's quotes
    # every 5 s in session and builds the boards each minute. Off by default until the operator
    # turns it on in Settings > Screener (docs/orderblock-analysis.md, phase (c) rollback).
    # Analytics only: it never places an order.
    screener_minute: Literal["on", "off"] = "off"
    # How the minute Screener reads prices (phase g6): `polling` asks for quotes every 5 s;
    # `streaming` reads Kite's market-data WebSocket (Zerodha only) and polls whenever the stream
    # is not delivering. An operating value; its rollback is setting it back to polling.
    screener_feed: Literal["polling", "streaming"] = "polling"
    # The Trading Day Orchestrator (src/orchestrator): the loop that runs the trading day. Off until
    # the operator turns it on (Settings > Trading desk, or the Today screen). Its mode, paper
    # or live (Phase 7), is read when a session starts. How many stocks it watches: the most
    # traded of the F&O universe in the session's first 15 minutes.
    orchestrator: Literal["on", "off"] = "off"
    orchestrator_mode: Literal["paper", "dry_run", "live"] = "paper"
    # Phase 7: in live mode, an entry waits this long for a person's yes that names it, unless the
    # live autonomy switch is on (then the orchestrator sends what its checks passed by itself).
    orchestrator_live_autonomy: Literal["on", "off"] = "off"
    orchestrator_ticket_seconds: int = 120
    orchestrator_watch_count: int = 10
    # Phase 3: the equity playbooks trade on paper only while this is on (off: they are watched and
    # their signals logged, nothing is traded). The paper account they trade, and its day budget.
    orchestrator_playbooks: Literal["on", "off"] = "off"
    orchestrator_capital: float = 500_000.0
    orchestrator_max_loss_per_trade: float = 2_500.0
    orchestrator_max_daily_loss: float = 7_500.0
    orchestrator_max_trades_per_day: int = 5
    orchestrator_target_r: float = 2.0
    # How far the Time Machine's target-first share must sit above break-even, in percentage
    # points (0: at least break-even; negative lets a slightly stop-leaning trade through).
    orchestrator_min_edge: float = 0.0
    # Two cost guards, off (None) until a research study shows they help: the least average R
    # after costs the odds may show, and the most of a trade's risk its round-trip costs may take.
    orchestrator_min_expected_r: float | None = None
    # The same for a NIFTY or BANKNIFTY setup; None: the one above counts for them too.
    orchestrator_index_min_expected_r: float | None = None
    orchestrator_max_cost_r: float | None = None
    # Two levers the research tries, off until a study shows they help: the least distance a stop
    # may sit from the entry, in % of the price (a tight stop makes the costs a large share of R),
    # and one playbook left out.
    orchestrator_min_stop_pct: float | None = None
    orchestrator_skip_playbook: Literal["none", "orb", "ob_retest", "sweep_reversal"] = "none"
    orchestrator_allow_short: Literal["on", "off"] = "on"
    # Phase 4: what a setup is traded with, and the F&O rules. An index setup needs futures or
    # options (an index cannot be bought for cash).
    orchestrator_instrument: Literal["cash", "futures", "options"] = "cash"
    # With cash: NIFTY and BANKNIFTY setups skipped, or traded as their near-month future, as an
    # option trade, or as whatever fits the limits: the future, else an option (paper).
    orchestrator_index_instrument: Literal["skip", "fits", "futures", "options"] = "skip"
    # The most a bought index option may cost. Its loss is counted at the setup's stop, like a
    # share's, so this bounds what is lost if nobody watches that stop. A risk limit.
    orchestrator_max_option_cost: float = 20_000.0
    orchestrator_option_structure: Literal["auto", "long", "debit_spread", "credit_spread"] = "auto"
    orchestrator_max_iv: float = 60.0  # % a year: no bought option dearer than this
    # What crossing the gap between an option's bid and ask is taken to cost, in % of each leg's
    # price, each way. A paper fill at the last price is kinder than a real one. An assumption.
    orchestrator_option_slippage_pct: float = 1.0
    # The same for NIFTY's and BANKNIFTY's options, whose gap was 0.23% to 0.39% in all on 29 Dec
    # 2026. A real day pays the broker's own ask and takes its bid instead, when it quotes both.
    orchestrator_index_option_slippage_pct: float = 0.2
    orchestrator_max_position_pct: float = 10.0  # of the playbooks' capital, cash or margin
    # The highest the largest position may ever be set, by anyone or anything. A risk limit itself.
    orchestrator_position_ceiling_pct: float = 25.0
    orchestrator_futures_margin_pct: float = 15.0  # of a future's value, tied up as margin
    # Phase 5: an open trade's move from its entry that rings the `trade` alert (once each way).
    orchestrator_move_alert_pct: float = 1.0
    # Phase 6: how far beyond an order block its stop sits, in ATR (a sweep's adds what this has
    # over 0.1); the research's variants try others.
    orchestrator_stop_buffer_atr: float = 0.1
    # One pipeline, stage B: the correlation constraint in the risk gate. An entry whose stock's
    # last daily returns follow NIFTY's more closely than this is refused (an index trade is not
    # checked against itself).
    orchestrator_max_correlation: float = 0.85
    # Phase 6: the off-day research study runs on its own (a day without a session, or after 19:00).
    orchestrator_research: Literal["on", "off"] = "on"
    orchestrator_research_days: int = 60  # recorded days a study plays
    # How many changes the optimization agent may ask a study to try (0: none). Its ideas are played
    # by the same code as the fixed ones and judged only on days it was not shown.
    orchestrator_research_ideas: int = 4
    # Years of one-minute prices kept for testing new rules (src.data.minute_history); 0: none.
    minute_history_years: int = 5
    # What a study may try, and how far (src.core.research_ranges): only what differs from the
    # ranges the code starts with. Saved from Strategy > Research, not from the environment.
    research_ranges: dict[str, dict[str, Any]] = Field(default_factory=dict)
    # Screener alerts (src/orchestration/screener_alerts.py, the `scanner` alert level): a stock
    # entering a board's top N, and at most this many alerts in any hour. Operating values.
    screener_alert_top_n: int = 5
    screener_alert_hourly_cap: int = 12
    # Days of the minute Screener's per-minute snapshot files kept (src/orchestration/
    # screener_minute_scheduler.py prunes older ones nightly; kept sessions are never pruned and
    # are in the lake backup). An operating value.
    screener_snapshot_keep_days: int = 90
    # Nightly Qdrant snapshots (agent memory), kept beside the database backups.
    qdrant_snapshot_keep_count: int = 7
    postgres_replication_url: str = "postgresql://postgres@/postgres?host=/var/run/postgresql"
    # Settings warns when the newest backup of either kind is older than this.
    backup_stale_after_hours: float = 36.0
    # Phase 10 (src/data/nse_calendar.py): movable/lunisolar NSE holiday
    # reference file. A relative path is tried from CWD, then from backend/ and
    # the repository root (nse_calendar.resolve_calendar_file), so every process
    # finds the same file wherever it was started.
    nse_holidays_path: str = "config/nse_holidays.json"

    # Phase 8 (Build Spec §3, §13, §20): encrypted local broker-credentials
    # store -- Vault is intentionally dropped for 2.0's self-hosted,
    # single-operator scale (see the Build Spec's Technology Stack table).
    # secrets_encryption_key must be a urlsafe-base64 32-byte Fernet key
    # (cryptography.fernet.Fernet.generate_key()); left unset by default
    # so a missing key fails loudly the first time the store is actually
    # used (src.security.secrets_store.get_secrets_store), not silently
    # at import time. Relative to CWD, same convention as
    # agent_gateway_config_path/data_lake_path above.
    secrets_store_path: str = "secrets/broker_credentials.enc"
    secrets_encryption_key: str | None = None

    # Settings redesign (broker OAuth, src.api.routes.broker_oauth): the
    # public origin this app is actually reachable at, used to build the
    # broker OAuth redirect/callback URL an operator pastes into their
    # Zerodha/Upstox developer console. Left unset by default and derived
    # from the live request's own Host/X-Forwarded-* headers instead --
    # correct for the common case (direct exposure, or a reverse proxy
    # that forwards those headers, e.g. Dockerfile.allinone's bundled
    # nginx). Set this explicitly only when that derivation is wrong for a
    # given deployment (a proxy that doesn't forward the original
    # scheme/host), the same escape hatch NEXT_PUBLIC_API_URL/CORS_ORIGINS
    # already are for their own analogous problem.
    public_base_url: str | None = None

    # Where the browser lands after a broker OAuth login (the Settings
    # page). Unset = same origin as this backend, right for the
    # single-origin all-in-one image; docker-compose.yml sets it to the
    # frontend's published port, since this backend's own /settings 404s.
    frontend_base_url: str | None = None

    # Paper trading runs on REAL market data only. With this off (the default) a missing broker
    # or too little ingested history halts the affected subscription ("awaiting data") instead of
    # quietly trading on a random walk. On, it restores the old generated-data fallbacks -- for
    # demos and the automated tests, never for a session whose results are meant to be believed.
    paper_trading_synthetic: bool = False

    # What the live account started with, in rupees. Live equity is this plus what the ledger of
    # confirmed fills has realized (net of estimated costs) plus open positions at the broker's
    # quote. Unset, live equity is "cannot be measured" and the live kill switch is not judged.
    live_starting_capital: float | None = None

    @field_validator("live_starting_capital", mode="before")
    @classmethod
    def _blank_live_starting_capital_is_unset(cls, value: object) -> object:
        # docker-compose forwards an unset variable as an empty string.
        return None if isinstance(value, str) and not value.strip() else value

    # A quote carries the exchange's own stamp for its price. One stamped on an earlier IST date is
    # always refused (nothing traded today); this also refuses one older than that many seconds.
    # 0 (the default) switches the age limit off: a quiet instrument legitimately has an old stamp,
    # so the limit is set from the measured lag (the "exchange lag" panel) after a real session.
    paper_quote_max_exchange_age_seconds: float = 0.0

    # Options. An option is only chosen in a contract with more than this many days to expiry (a
    # near-dated option decays too fast to be worth buying).
    paper_options_min_days_to_expiry: int = 3
    # Any `src.engine.backtest.friction.FrictionModel` field, as JSON (e.g.
    # {"futures_stt_sell_pct": 0.0002}): the cost rates are published figures that change, so a
    # new rate is a setting, not a code change.
    paper_friction_overrides: dict[str, float] = Field(default_factory=dict)

    # LLM provider credentials (Settings redesign): a sibling encrypted
    # store to secrets_store_path above, same Fernet key, same
    # write-only/never-logged contract -- kept as its own file rather than
    # reusing the broker one so the two domains (broker vs. LLM provider
    # secrets) stay independently readable/rotatable, matching this
    # codebase's existing convention of one store per secret domain (see
    # notification_channel_store_path below).
    llm_provider_credentials_store_path: str = "secrets/llm_provider_credentials.enc"

    # Phase 11 (Build Spec §19): WORM-style local append-only audit
    # archive (src/audit/archive.py) -- see that module's docstring for
    # why this is a local file store rather than MinIO. Relative to CWD,
    # same convention as data_lake_path above.
    audit_archive_path: str = "audit_archive"
    # Order-dispatch latency budget (tick -> broker handoff), Build Spec
    # §16's "measured against a documented budget" -- the spec names the
    # requirement but not a number; 500ms is this build's own documented
    # choice (an HTTP round-trip to a broker API, not a co-located
    # exchange connection, so sub-100ms isn't realistic) and is what
    # src.observability.metrics compares every real dispatch against.
    order_dispatch_latency_budget_ms: float = 500.0

    # Risk-free rate assumption for src.engine.options_pricing's Black-
    # Scholes implied-volatility solver (Zerodha's live option chain --
    # Kite Connect has no options-greeks field of any kind, unlike
    # Upstox's real broker-reported IV). 7% roughly tracks India's own
    # short-term government-securities yield at the time this build was
    # written; every options-IV solver needs some rate assumption, and
    # this one is a documented, configurable modeling input, never
    # presented as a measured figure the way a real quote is.
    risk_free_rate: float = 0.07

    # Phase 12 (Build Spec §18): encrypted local store for notification
    # channel config (Telegram/Discord/Slack bot tokens, webhook URLs,
    # inbound signing secrets, verified-sender allowlists) -- same Fernet
    # pattern and same encryption key as Phase 8's broker-credentials
    # store, just a separate file so the two domains never share one
    # ciphertext blob. Relative to CWD, same convention as
    # secrets_store_path above.
    notification_channel_store_path: str = "secrets/notification_channels.enc"

    # Engine alerts (src.orchestration.engine_alerts). A condition the watcher sees is announced
    # only once it has lasted this long, so a price that is late for one poll does not message
    # anyone; a critical one (a position nobody is watching) is announced at once.
    engine_alert_confirm_seconds: float = 120.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
