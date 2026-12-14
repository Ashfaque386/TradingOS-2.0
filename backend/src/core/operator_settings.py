"""Operating values: the `Settings` fields an administrator sets in Settings > Operating values.

The operator configures this app in its own Settings page, not through `.env`. Until 2026-12-03
these values (the live account's starting capital, the paper trading limits, the sign-in lockout,
backup retention) could only be set as environment variables, so on the live stack every one of
them ran on its code default and "set LIVE_STARTING_CAPITAL" had no place to be done.

**How a value takes effect.** Every field listed here is read at call time through
`get_settings()`, one cached instance for the process. A saved value is written to the
`operator_settings` table and set on that instance, so it applies from the next read, with no
restart; at startup `apply_stored` sets every saved value before any scheduler starts. What the
environment (or the code) gives a field is remembered first, as its default: "Restore default"
deletes the row and puts that back. An environment value therefore still works, as the default.

**Not here, on purpose.** Values the app needs before it can reach its database (the database and
Redis URLs, the secrets key), and ones whose wrong value can lock everyone out or need a restart
(CORS, trusted proxies, HSTS, token lifetimes), stay deploy settings. The backup's time of day is
a job schedule, already edited in Mission Control.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

import structlog
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import get_settings
from src.models.operator_setting import OperatorSetting

logger = structlog.get_logger(__name__)

Kind = Literal["number", "integer", "choice"]


@dataclass(frozen=True, slots=True)
class OperatingValue:
    key: str  # the `Settings` field
    group: str
    label: str
    help: str
    kind: Kind
    unit: str | None = None
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple[str, ...] = ()
    # May be left unset (null). Only the live starting capital: unset means "not measured".
    nullable: bool = False


GROUP_LABELS: dict[str, str] = {
    "live": "Live account",
    "paper": "Paper trading",
    "sign_in": "Sign-in",
    "backups": "Backups",
    "engine": "Engine",
    "orchestrator": "Orchestrator",
}

OPERATING_VALUES: tuple[OperatingValue, ...] = (
    OperatingValue(
        "live_starting_capital",
        "live",
        "Live starting capital",
        "What the live broker account started with. Live equity is this plus what the confirmed "
        "fills have realized plus open positions at the broker's price. Unset, live equity cannot "
        "be measured and the live kill switch does not judge drawdown.",
        "number",
        unit="₹",
        minimum=1.0,
        maximum=1e12,
        nullable=True,
    ),
    OperatingValue(
        "paper_trading_product",
        "paper",
        "Paper fills charged as",
        "Delivery (CNC) for positions held overnight, intraday (MIS) for ones closed the same day. "
        "They differ in brokerage, STT and stamp duty.",
        "choice",
        choices=("cnc", "mis"),
    ),
    OperatingValue(
        "paper_tick_max_age_seconds",
        "paper",
        "Oldest tick acted on",
        "A tick older than this when the engine reaches it is skipped: no entry or stop-loss on "
        "a price that old.",
        "number",
        unit="s",
        minimum=1.0,
        maximum=600.0,
    ),
    OperatingValue(
        "paper_stale_price_seconds",
        "paper",
        "Price counts as stale after",
        "The Paper Desk's stale-price notice, the engine alert and a manual close all use this.",
        "number",
        unit="s",
        minimum=10.0,
        maximum=3600.0,
    ),
    OperatingValue(
        "paper_depth_max_age_seconds",
        "paper",
        "Oldest market depth filled against",
        "A fill walks the broker's order book; one older than this is refused until a fresh one "
        "arrives.",
        "number",
        unit="s",
        minimum=1.0,
        maximum=600.0,
    ),
    OperatingValue(
        "paper_quote_max_exchange_age_seconds",
        "paper",
        "Oldest exchange stamp on a quote",
        "A quote stamped on an earlier day is always refused; this also refuses one older than "
        "this many seconds. 0 switches the limit off (a quiet instrument has an old stamp).",
        "number",
        unit="s",
        minimum=0.0,
        maximum=86400.0,
    ),
    OperatingValue(
        "paper_futures_margin_pct",
        "paper",
        "Futures margin",
        "Margin as a share of notional. An approximation, not SPAN.",
        "number",
        unit="%",
        minimum=1.0,
        maximum=100.0,
    ),
    OperatingValue(
        "paper_futures_max_margin_utilisation_pct",
        "paper",
        "Most of the capital futures margin may use",
        "An entry that would commit more than this share of the subscription's capital is "
        "refused.",
        "number",
        unit="%",
        minimum=1.0,
        maximum=100.0,
    ),
    OperatingValue(
        "paper_futures_roll_days",
        "paper",
        "Roll futures before expiry",
        "A future is rolled into the next month this many calendar days before it expires.",
        "integer",
        unit="days",
        minimum=0,
        maximum=30,
    ),
    OperatingValue(
        "paper_options_min_days_to_expiry",
        "paper",
        "Least days to expiry for a new option",
        "A new option position is only opened in a contract with more days to expiry than this.",
        "integer",
        unit="days",
        minimum=0,
        maximum=60,
    ),
    OperatingValue(
        "paper_options_squareoff_days",
        "paper",
        "Square off options before expiry",
        "An option position is closed this many days before its expiry (1 = the day before).",
        "integer",
        unit="days",
        minimum=0,
        maximum=30,
    ),
    OperatingValue(
        "paper_options_plan_ttl_seconds",
        "paper",
        "Option legs chosen for at most",
        "The legs picked for an entry are quoted for this long; after that they are chosen "
        "again from the current spot.",
        "integer",
        unit="s",
        minimum=10,
        maximum=3600,
    ),
    OperatingValue(
        "login_max_failed_attempts",
        "sign_in",
        "Wrong passwords before a lock",
        "This many wrong passwords within the window below lock the account.",
        "integer",
        minimum=1,
        maximum=100,
    ),
    OperatingValue(
        "login_failure_window_minutes",
        "sign_in",
        "Counted within",
        "The window the wrong passwords are counted in.",
        "integer",
        unit="min",
        minimum=1,
        maximum=1440,
    ),
    OperatingValue(
        "login_lockout_minutes",
        "sign_in",
        "Account locked for",
        "An administrator can unlock it sooner in Users.",
        "integer",
        unit="min",
        minimum=1,
        maximum=1440,
    ),
    OperatingValue(
        "login_rate_limit_per_minute",
        "sign_in",
        "Sign-in attempts per address",
        "The most sign-in attempts one address may make in a minute, whatever the account.",
        "integer",
        unit="per min",
        minimum=1,
        maximum=1000,
    ),
    OperatingValue(
        "postgres_backup_keep_count",
        "backups",
        "Database backups kept",
        "The newest this many are always kept (and the newest complete one in any case).",
        "integer",
        minimum=1,
        maximum=365,
    ),
    OperatingValue(
        "postgres_backup_retention_days",
        "backups",
        "Also keep backups younger than",
        "A backup is kept if it is among the newest above or younger than this.",
        "integer",
        unit="days",
        minimum=1,
        maximum=3650,
    ),
    OperatingValue(
        "backup_stale_after_hours",
        "backups",
        "Warn when the newest backup is older than",
        "Settings and the PostgresBackupStale / LakeBackupStale alerts use this.",
        "number",
        unit="h",
        minimum=1.0,
        maximum=720.0,
    ),
    OperatingValue(
        "backup_copy_enabled",
        "backups",
        "Copy backups off this machine",
        "Each verified backup, the WAL archive, the agent-memory snapshots, the audit archive and "
        "the encrypted credential stores are copied to the folder mounted for it (by default "
        "the OneDrive folder TradingOS-backups), which syncs them elsewhere.",
        "choice",
        choices=("on", "off"),
    ),
    OperatingValue(
        "backup_copy_keep_count",
        "backups",
        "Backups kept in the copy folder",
        "Database dumps and base backups kept there, newest first. The WAL archive is mirrored as "
        "it is here.",
        "integer",
        unit="backups",
        minimum=1,
        maximum=60,
    ),
    OperatingValue(
        "engine_alert_confirm_seconds",
        "engine",
        "Announce a warning after it lasts",
        "A warning condition is announced once it has lasted this long, so one late price does "
        "not message anyone. Critical ones are announced at once.",
        "number",
        unit="s",
        minimum=0.0,
        maximum=3600.0,
    ),
    OperatingValue(
        "order_dispatch_latency_budget_ms",
        "engine",
        "Order dispatch budget",
        "An order handed to the broker slower than this counts against the latency budget "
        "(and its alert).",
        "number",
        unit="ms",
        minimum=50.0,
        maximum=10000.0,
    ),
    OperatingValue(
        "company_data_fetch",
        "engine",
        "Fetch company results and macro data",
        "Quarterly results from NSE (for subscribed shares, weekly) and CPI, IIP and RBI policy "
        "decisions from MOSPI and RBI (daily), for the fundamentals, valuation and macro agents.",
        "choice",
        choices=("on", "off"),
    ),
    OperatingValue(
        "fo_universe_fetch",
        "engine",
        "Download the F&O universe",
        "NSE's list of F&O underlyings and lot sizes (daily) and each stock's sector from NSE "
        "Indices (weekly), for the Screener. Off: upload both files in Settings > F&O universe.",
        "choice",
        choices=("on", "off"),
    ),
    OperatingValue(
        "screener_minute",
        "engine",
        "Run the minute Screener",
        "During the session, read the F&O universe's quotes every 5 seconds and rank its stocks "
        "each minute (Screener > Liquidity Board). Uses broker read calls only, within the "
        "broker's published limits; analytics, not advice, and never an order.",
        "choice",
        choices=("on", "off"),
    ),
    OperatingValue(
        "orchestrator",
        "orchestrator",
        "Run the trading day",
        "The orchestrator runs the trading day while the app is up: it watches the session's "
        "setups and writes every step, with its reason, to the decision log (the Today screen). "
        "Off, it only keeps the clock.",
        "choice",
        choices=("on", "off"),
    ),
    OperatingValue(
        "orchestrator_mode",
        "orchestrator",
        "Trade on",
        "Paper, or live through the broker. Live: stocks only (futures and options stay on "
        "paper), each entry waits for a yes that names it unless live autonomy is on. Read when a "
        "session starts: a change during one takes effect the next session.",
        "choice",
        choices=("paper", "live"),
    ),
    OperatingValue(
        "orchestrator_live_autonomy",
        "orchestrator",
        "Live autonomy",
        "Off: each live entry waits for a person to type its exact words. On: the orchestrator "
        "sends what its checks passed by itself. Exits always go with their entry's yes.",
        "choice",
        choices=("off", "on"),
    ),
    OperatingValue(
        "orchestrator_ticket_seconds",
        "orchestrator",
        "Live approval window",
        "How long a live entry waits for its yes before it expires.",
        "integer",
        unit="s",
        minimum=30,
        maximum=600,
    ),
    OperatingValue(
        "orchestrator_watch_count",
        "orchestrator",
        "Stocks watched",
        "How many stocks the orchestrator watches each session: the most traded of the F&O "
        "universe in the first 15 minutes.",
        "integer",
        minimum=1,
        maximum=50,
    ),
    OperatingValue(
        "orchestrator_playbooks",
        "orchestrator",
        "Trade the playbooks on paper",
        "On: when a playbook's setup fires and its odds, size and risk checks pass, the "
        "orchestrator opens a paper trade and manages it to its stop, target or 3:10 PM. Off: the "
        "setups are only noted.",
        "choice",
        choices=("on", "off"),
    ),
    OperatingValue(
        "orchestrator_capital",
        "orchestrator",
        "Playbooks' paper capital",
        "The paper account the playbooks trade. It joins the paper account the kill switch "
        "measures from the first trade on.",
        "number",
        unit="₹",
        minimum=10_000.0,
        maximum=1e10,
    ),
    OperatingValue(
        "orchestrator_max_loss_per_trade",
        "orchestrator",
        "Most a trade may lose",
        "The loss at the stop, costs included. A trade is sized so it cannot lose more.",
        "number",
        unit="₹",
        minimum=100.0,
        maximum=1e8,
    ),
    OperatingValue(
        "orchestrator_max_daily_loss",
        "orchestrator",
        "Most a day may lose",
        "The losses at the stops of the day's entries together. No new entry once it is used up; "
        "exits are never blocked by it.",
        "number",
        unit="₹",
        minimum=100.0,
        maximum=1e9,
    ),
    OperatingValue(
        "orchestrator_max_trades_per_day",
        "orchestrator",
        "Trades a day",
        "No new entry after this many in a day.",
        "integer",
        minimum=1,
        maximum=50,
    ),
    OperatingValue(
        "orchestrator_target_r",
        "orchestrator",
        "Target, in R",
        "The target as a multiple of the risk: 2 means twice the distance to the stop.",
        "number",
        minimum=0.5,
        maximum=10.0,
    ),
    OperatingValue(
        "orchestrator_min_edge",
        "orchestrator",
        "Minimum edge",
        "How far the Time Machine's target-first share must be above break-even, in percentage "
        "points. 0 takes any trade that is not leaning toward its stop.",
        "number",
        unit="points",
        minimum=-20.0,
        maximum=50.0,
    ),
    OperatingValue(
        "orchestrator_instrument",
        "orchestrator",
        "Trade the setups with",
        "Cash: the stock itself. Futures: the near-month future, in whole lots. Options: an "
        "option structure on the setup's direction, in whole lots. Every setup still plans its "
        "stop and target on the underlying; NIFTY and BANKNIFTY need futures or options.",
        "choice",
        choices=("cash", "futures", "options"),
    ),
    OperatingValue(
        "orchestrator_option_structure",
        "orchestrator",
        "Option structure",
        "Long: the at-the-money call or put. Debit spread: that, with the option two strikes "
        "further out sold. Credit spread: the at-the-money option on the other side sold, hedged "
        "two strikes out. Auto: long, or a debit spread when options are dear against the stock's "
        "own volatility.",
        "choice",
        choices=("auto", "long", "debit_spread", "credit_spread"),
    ),
    OperatingValue(
        "orchestrator_max_iv",
        "orchestrator",
        "Dearest option to buy",
        "No long option or debit spread when the options' volatility is above this.",
        "number",
        unit="% a year",
        minimum=5.0,
        maximum=300.0,
    ),
    OperatingValue(
        "orchestrator_max_position_pct",
        "orchestrator",
        "Largest position",
        "The most one trade may hold, as a share of the playbooks' capital: a stock or a future at "
        "its full value (a future's whole contract, not its margin), an option structure at what "
        "it can lose.",
        "number",
        unit="%",
        minimum=1.0,
        maximum=100.0,
    ),
    OperatingValue(
        "orchestrator_futures_margin_pct",
        "orchestrator",
        "Futures margin",
        "The share of a future's value a trade ties up as margin (an estimate: the exchange's own "
        "SPAN margin is not computed here).",
        "number",
        unit="%",
        minimum=5.0,
        maximum=50.0,
    ),
    OperatingValue(
        "orchestrator_move_alert_pct",
        "orchestrator",
        "Move alert",
        "An open paper trade that moves this far from its entry, either way, rings the trade alert "
        "once each way.",
        "number",
        unit="%",
        minimum=0.1,
        maximum=20.0,
    ),
    OperatingValue(
        "orchestrator_research",
        "orchestrator",
        "Off-day research",
        "On: once a day without a session, or after 7 PM on one, the playbooks are played again on "
        "the last 30 recorded days with the current settings and variants of them, and a change is "
        "proposed when the variant did better on days it never saw. Nothing changes until a person "
        "approves it.",
        "choice",
        choices=("on", "off"),
    ),
    OperatingValue(
        "orchestrator_stop_buffer_atr",
        "orchestrator",
        "Stop buffer",
        "How far beyond an order block the order-block retest puts its stop, in average true "
        "ranges of the minute bars (at least a tick). A sweep reversal's stop moves out by what "
        "this adds over 0.1.",
        "number",
        unit="ATR",
        minimum=0.0,
        maximum=3.0,
    ),
    OperatingValue(
        "orchestrator_allow_short",
        "orchestrator",
        "Intraday shorts",
        "On: a setup that points down is sold short in the cash market, squared off the same day.",
        "choice",
        choices=("on", "off"),
    ),
    OperatingValue(
        "screener_feed",
        "engine",
        "Minute Screener price feed",
        "polling: ask the broker for quotes every 5 seconds. streaming: read Zerodha's live "
        "market-data stream, so each minute's high and low come from each update Zerodha sends "
        "rather than twelve samples; whenever the stream is not delivering, quotes are read every "
        "5 seconds "
        "instead. Zerodha only; with Upstox it stays polling. Read-only market data.",
        "choice",
        choices=("polling", "streaming"),
    ),
    OperatingValue(
        "screener_alert_top_n",
        "engine",
        "Screener alert: top N",
        "A `scanner` alert when a stock enters the top this many of the bullish or bearish board "
        "(once a day per stock and board). Analytics, not advice.",
        "integer",
        unit="stocks",
        minimum=1,
        maximum=20,
    ),
    OperatingValue(
        "screener_alert_hourly_cap",
        "engine",
        "Screener alerts per hour, at most",
        "Screener alerts beyond this many in any 60 minutes are not sent (the boards still show "
        "them); the alert that reaches the cap says so.",
        "integer",
        unit="alerts",
        minimum=1,
        maximum=120,
    ),
    OperatingValue(
        "screener_handoff",
        "engine",
        "Hand Screener setups to the strategy agents",
        "After the day's final board, the top setups of each board become strategy objectives, "
        "once per stock a day. Each strategy is generated and sandbox-tested like any other, and "
        "needs the usual backtests, approvals and gates before paper or live trading. Nothing is "
        "traded by this. Needs an LLM provider (Settings > LLM Providers): without one nothing is "
        "handed off.",
        "choice",
        choices=("on", "off"),
    ),
    OperatingValue(
        "screener_handoff_top_n",
        "engine",
        "Screener hand-off: setups per board",
        "How many of each board's top stocks are handed off (a setup with a missing score input "
        "is skipped). Each one is a strategy-generation run.",
        "integer",
        unit="stocks",
        minimum=1,
        maximum=5,
    ),
    OperatingValue(
        "screener_snapshot_keep_days",
        "engine",
        "Screener boards kept",
        "Each minute's board is kept as a file for this many days, then removed nightly. The "
        "sessions the scores are built from are always kept, and journal entries keep their own "
        "copy of the board.",
        "integer",
        unit="days",
        minimum=7,
        maximum=3650,
    ),
    OperatingValue(
        "risk_free_rate",
        "engine",
        "Risk-free rate",
        "Used to work out implied volatility from Zerodha's option prices. Stored as a fraction: "
        "0.07 is 7%.",
        "number",
        unit="fraction",
        minimum=0.0,
        maximum=0.2,
    ),
)

_BY_KEY: dict[str, OperatingValue] = {entry.key: entry for entry in OPERATING_VALUES}

# What each field was before any saved value replaced it: the environment's or the code's.
_defaults: dict[str, Any] = {}


class OperatingValueRefused(ValueError):
    """The value is not one this setting takes; the message says why, in words."""


def entry_for(key: str) -> OperatingValue:
    """The registry entry; `KeyError` when `key` is not an operating value."""
    return _BY_KEY[key]


def _bounds_words(entry: OperatingValue) -> str:
    unit = f" {entry.unit}" if entry.unit and entry.unit not in ("₹", "fraction") else ""
    low = _plain(entry.minimum)
    high = _plain(entry.maximum)
    return f"from {low} to {high}{unit}"


def _plain(number: float | None) -> str:
    if number is None:
        return ""
    return str(int(number)) if float(number).is_integer() else str(number)


def validate(key: str, raw: Any) -> Any:
    """`raw` as the value `key` takes (an int, a float, a choice, or None where allowed).

    Raises `KeyError` for a key that is not an operating value, and `OperatingValueRefused` with
    a sentence for a value it does not take.
    """
    entry = entry_for(key)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        if entry.nullable:
            return None
        raise OperatingValueRefused(f"{entry.label}: needs a value.")
    if entry.kind == "choice":
        if not isinstance(raw, str) or raw not in entry.choices:
            choices = ", ".join(entry.choices)
            raise OperatingValueRefused(f"{entry.label}: must be one of {choices}.")
        return raw
    if isinstance(raw, bool):
        raise OperatingValueRefused(f"{entry.label}: must be a number.")
    try:
        number = float(raw)
    except (TypeError, ValueError):
        raise OperatingValueRefused(f"{entry.label}: must be a number.") from None
    if not math.isfinite(number):
        raise OperatingValueRefused(f"{entry.label}: must be a number.")
    if entry.kind == "integer" and not number.is_integer():
        raise OperatingValueRefused(f"{entry.label}: must be a whole number.")
    if (entry.minimum is not None and number < entry.minimum) or (
        entry.maximum is not None and number > entry.maximum
    ):
        raise OperatingValueRefused(f"{entry.label}: must be {_bounds_words(entry)}.")
    return int(number) if entry.kind == "integer" else number


def remember_defaults() -> None:
    """Records what each field has now, before any saved value: the default "Restore" puts back.
    A field already remembered keeps its first value, so calling this again is harmless."""
    settings = get_settings()
    for entry in OPERATING_VALUES:
        _defaults.setdefault(entry.key, getattr(settings, entry.key))


def default_of(key: str) -> Any:
    entry = entry_for(key)
    if entry.key in _defaults:
        return _defaults[entry.key]
    return getattr(get_settings(), entry.key)


def current_value(key: str) -> Any:
    return getattr(get_settings(), entry_for(key).key)


def apply_value(key: str, value: Any) -> None:
    """Sets `value` on the process's settings, where every reader of the field looks."""
    remember_defaults()
    setattr(get_settings(), entry_for(key).key, value)


async def stored_rows(db: AsyncSession) -> dict[str, OperatorSetting]:
    rows = (await db.execute(select(OperatorSetting))).scalars().all()
    return {row.key: row for row in rows}


async def save_value(db: AsyncSession, key: str, value: Any, *, updated_by: str) -> None:
    """Keeps `value` for `key`, replacing an earlier one. The caller commits, then `apply_value`."""
    values: dict[str, Any] = {"key": key, "value": value, "updated_by": updated_by[:64]}
    stmt = pg_insert(OperatorSetting).values(**values)
    await db.execute(
        stmt.on_conflict_do_update(
            index_elements=["key"],
            set_={"value": stmt.excluded.value, "updated_by": stmt.excluded.updated_by}
            | {"updated_at": func.now()},
        )
    )


async def delete_value(db: AsyncSession, key: str) -> bool:
    """Forgets the saved value; False when there was none. The caller commits."""
    result = await db.execute(delete(OperatorSetting).where(OperatorSetting.key == key))
    return bool(getattr(result, "rowcount", 0))


def apply_rows(rows: Mapping[str, Any]) -> list[str]:
    """Sets each saved value that is still a valid operating value; returns the keys applied. A
    row that no longer is one (a key removed from the registry, a value outside new limits) is
    skipped and logged: the field keeps its default, and the app still starts."""
    remember_defaults()
    applied: list[str] = []
    for key, raw in rows.items():
        try:
            value = validate(key, raw)
        except (KeyError, OperatingValueRefused) as exc:
            logger.warning("operator_settings.stored_value_skipped", key=key, reason=str(exc))
            continue
        apply_value(key, value)
        applied.append(key)
    return applied


async def apply_stored(session_factory: async_sessionmaker[AsyncSession]) -> list[str]:
    """At startup: every saved operating value onto the settings, before the schedulers start."""
    async with session_factory() as db:
        rows = await stored_rows(db)
    return apply_rows({key: row.value for key, row in rows.items()})


def forget_defaults() -> None:
    """Tests only: start again with no default remembered."""
    _defaults.clear()
