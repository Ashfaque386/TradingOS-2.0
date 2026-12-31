"""Operating values: the `Settings` fields an administrator sets in the app's Settings pages.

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
a job schedule, already edited in System.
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
    page: str  # the Settings page it is on (SETTINGS_PAGES)
    heading: str  # what it sits under there
    label: str
    help: str  # one or two short sentences: what it does, not how
    kind: Kind
    unit: str | None = None
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple[str, ...] = ()
    # What each choice is called on the page, in the order of `choices`. An on/off value needs none.
    choice_labels: tuple[str, ...] = ()
    # May be left unset (null): the live starting capital (unset: "not measured"), and the
    # orchestrator's cost guards (unset: not checked).
    nullable: bool = False
    # Rarely changed: under "Advanced" at the end of its page.
    advanced: bool = False


# Every page of Settings, by the id in its address. The names are what a message may send a person
# to ("Settings > Backups"): tests/test_settings_pages.py checks both sides against this.
SETTINGS_PAGES: dict[str, str] = {
    "trading-desk": "Trading desk",
    "risk-limits": "Risk limits",
    "nse-calendar": "NSE calendar",
    "economic-calendar": "Economic calendar",
    "fo-stocks": "F&O stocks",
    "screener": "Screener",
    "brokers": "Brokers",
    "ai-models": "AI models",
    "alerts": "Alerts",
    "users": "Users",
    "security": "Security",
    "backups": "Backups",
}

ON_OFF = ("on", "off")

OPERATING_VALUES: tuple[OperatingValue, ...] = (
    # ---- Trading desk ----
    OperatingValue(
        "orchestrator",
        "trading-desk",
        "The trading day",
        "Run the trading day",
        "Watches the session's setups and writes every step, with its reason, on Today. Off, only "
        "the clock runs.",
        "choice",
        choices=ON_OFF,
    ),
    OperatingValue(
        "orchestrator_playbooks",
        "trading-desk",
        "The trading day",
        "Trade the playbooks",
        "Takes a setup that passes its odds, size and risk checks, and closes it at its stop, "
        "target or 3:10 PM. Off, setups are only noted.",
        "choice",
        choices=ON_OFF,
    ),
    OperatingValue(
        "orchestrator_max_trades_per_day",
        "trading-desk",
        "The trading day",
        "Most trades a day",
        "No new trade is opened after this many.",
        "integer",
        unit="trades",
        minimum=1,
        maximum=50,
    ),
    OperatingValue(
        "orchestrator_watch_count",
        "trading-desk",
        "The trading day",
        "Stocks to watch",
        "The most traded F&O stocks of the first 15 minutes.",
        "integer",
        unit="stocks",
        minimum=1,
        maximum=50,
    ),
    OperatingValue(
        "orchestrator_research",
        "trading-desk",
        "The trading day",
        "Evening research",
        "Replays the recorded days with small changes and proposes one that did better. Nothing "
        "changes until you approve it.",
        "choice",
        choices=ON_OFF,
    ),
    OperatingValue(
        "orchestrator_research_ideas",
        "trading-desk",
        "The trading day",
        "Changes the AI may try each evening",
        "The optimization agent suggests this many, inside the ranges on Strategy > Research. "
        "Each is tested on days it was not shown. 0: none.",
        "integer",
        unit="changes",
        minimum=0,
        maximum=8,
    ),
    OperatingValue(
        "orchestrator_research_days",
        "trading-desk",
        "The trading day",
        "Days the research replays",
        "The last recorded days. More days say more, and take longer.",
        "integer",
        unit="days",
        minimum=20,
        maximum=120,
        advanced=True,
    ),
    OperatingValue(
        "minute_history_years",
        "trading-desk",
        "The trading day",
        "Years of past prices for testing new rules",
        "One-minute prices of the F&O stocks, NIFTY and BANKNIFTY, fetched from the broker in the "
        "evening. Five years take about 2 GB. 0: none.",
        "integer",
        unit="years",
        minimum=0,
        maximum=5,
        advanced=True,
    ),
    OperatingValue(
        "orchestrator_mode",
        "trading-desk",
        "Paper or live",
        "Trade on",
        "A dry run checks each order with the broker and sends none. Live needs the go-live "
        "checks signed off, and trades stocks only. A change starts next session.",
        "choice",
        choices=("paper", "dry_run", "live"),
        choice_labels=("Paper", "Dry run", "Live"),
    ),
    OperatingValue(
        "orchestrator_live_autonomy",
        "trading-desk",
        "Paper or live",
        "Send live trades without asking",
        "Off, a person types each live trade's exact words before it is sent. Exits never wait.",
        "choice",
        choices=("off", "on"),
    ),
    OperatingValue(
        "orchestrator_ticket_seconds",
        "trading-desk",
        "Paper or live",
        "Time to approve a live trade",
        "The trade is dropped if nobody says yes by then.",
        "integer",
        unit="seconds",
        minimum=30,
        maximum=600,
    ),
    OperatingValue(
        "live_starting_capital",
        "trading-desk",
        "Paper or live",
        "Live starting capital",
        "What the live account started with. Without it, live profit and the live loss stop cannot "
        "be measured.",
        "number",
        unit="₹",
        minimum=1.0,
        maximum=1e12,
        nullable=True,
    ),
    OperatingValue(
        "orchestrator_instrument",
        "trading-desk",
        "What it trades",
        "Trade the setups with",
        "The stock itself, its near-month future, or an option on it. Stops and targets are always "
        "set on the stock's own price.",
        "choice",
        choices=("cash", "futures", "options"),
        choice_labels=("Shares", "Futures", "Options"),
    ),
    OperatingValue(
        "orchestrator_index_instrument",
        "trading-desk",
        "What it trades",
        "NIFTY and BANKNIFTY setups",
        "What index setups are traded with while stocks trade as shares, on paper only. Whatever "
        "fits takes one future, or one option when a future is too big for your limits.",
        "choice",
        choices=("skip", "fits", "futures", "options"),
        choice_labels=("Leave out", "Whatever fits", "Futures", "Options"),
    ),
    OperatingValue(
        "orchestrator_allow_short",
        "trading-desk",
        "What it trades",
        "Sell short during the day",
        "A setup that points down is sold first and bought back the same day.",
        "choice",
        choices=ON_OFF,
    ),
    OperatingValue(
        "orchestrator_skip_playbook",
        "trading-desk",
        "What it trades",
        "Playbook to leave out",
        "Its setups are noted and not traded.",
        "choice",
        choices=("none", "orb", "ob_retest", "sweep_reversal"),
        choice_labels=("None", "Opening range", "Order-block retest", "Sweep reversal"),
    ),
    OperatingValue(
        "orchestrator_min_expected_r",
        "trading-desk",
        "Which setups it takes",
        "Least expected result",
        "In R, the amount a trade risks, after costs. A setup whose odds average less is skipped. "
        "Empty: not checked.",
        "number",
        unit="R",
        minimum=-2.0,
        maximum=2.0,
        nullable=True,
    ),
    OperatingValue(
        "orchestrator_index_min_expected_r",
        "trading-desk",
        "Which setups it takes",
        "Least expected result, NIFTY and BANKNIFTY",
        "The same for index setups. Empty: the least expected result above counts for them too.",
        "number",
        unit="R",
        minimum=-2.0,
        maximum=2.0,
        nullable=True,
    ),
    OperatingValue(
        "orchestrator_min_edge",
        "trading-desk",
        "Which setups it takes",
        "Least edge over break-even",
        "How much more often the target must come before the stop than break-even needs.",
        "number",
        unit="points",
        minimum=-20.0,
        maximum=50.0,
    ),
    OperatingValue(
        "orchestrator_max_cost_r",
        "trading-desk",
        "Which setups it takes",
        "Most a trade may cost",
        "As a share of what it risks: 0.25 is a quarter. Empty: not checked.",
        "number",
        unit="R",
        minimum=0.01,
        maximum=5.0,
        nullable=True,
    ),
    OperatingValue(
        "orchestrator_target_r",
        "trading-desk",
        "Stops and targets",
        "Target",
        "In R: 2 means the target is twice as far away as the stop.",
        "number",
        unit="R",
        minimum=0.5,
        maximum=10.0,
    ),
    OperatingValue(
        "orchestrator_min_stop_pct",
        "trading-desk",
        "Stops and targets",
        "Closest a stop may be",
        "A nearer stop is moved out to this share of the price, and the target with it. Empty: the "
        "playbook's own stop.",
        "number",
        unit="%",
        minimum=0.05,
        maximum=3.0,
        nullable=True,
    ),
    OperatingValue(
        "orchestrator_move_alert_pct",
        "trading-desk",
        "Stops and targets",
        "Tell me when a trade moves",
        "One message each way when an open trade is this far from its entry.",
        "number",
        unit="%",
        minimum=0.1,
        maximum=20.0,
    ),
    OperatingValue(
        "orchestrator_stop_buffer_atr",
        "trading-desk",
        "Stops and targets",
        "Room beyond the order block",
        "How far past the block a retest puts its stop, in average minute ranges.",
        "number",
        unit="ATR",
        minimum=0.0,
        maximum=3.0,
        advanced=True,
    ),
    OperatingValue(
        "orchestrator_max_correlation",
        "trading-desk",
        "Which setups it takes",
        "Most a stock may follow NIFTY",
        "1 is in lock-step. A stock that follows more closely is refused; index trades are not "
        "checked.",
        "number",
        minimum=0.5,
        maximum=1.0,
        advanced=True,
    ),
    OperatingValue(
        "orchestrator_option_structure",
        "trading-desk",
        "What it trades",
        "Option trades",
        "Automatic buys one option, or a debit spread when options are dear or one is too big. "
        "For NIFTY and BANKNIFTY it buys the first option that fits.",
        "choice",
        choices=("auto", "long", "debit_spread", "credit_spread"),
        choice_labels=("Automatic", "Buy one option", "Debit spread", "Credit spread"),
        advanced=True,
    ),
    OperatingValue(
        "orchestrator_max_iv",
        "trading-desk",
        "What it trades",
        "Dearest option to buy",
        "No option is bought when its implied volatility is above this.",
        "number",
        unit="% a year",
        minimum=5.0,
        maximum=300.0,
        advanced=True,
    ),
    OperatingValue(
        "orchestrator_option_slippage_pct",
        "trading-desk",
        "What it trades",
        "Lost to an option's bid and ask",
        "Added to an option trade's costs, on the way in and out, as a share of each option's "
        "price. Paper fills are kinder than real ones without it.",
        "number",
        unit="%",
        minimum=0.0,
        maximum=10.0,
        advanced=True,
    ),
    OperatingValue(
        "orchestrator_index_option_slippage_pct",
        "trading-desk",
        "What it trades",
        "Lost to an index option's bid and ask",
        "The same for NIFTY's and BANKNIFTY's options, when a past day is replayed or the broker "
        "gives no bid and ask. Otherwise the broker's own are used.",
        "number",
        unit="%",
        minimum=0.0,
        maximum=10.0,
        advanced=True,
    ),
    OperatingValue(
        "paper_options_min_days_to_expiry",
        "trading-desk",
        "What it trades",
        "Fewest days to an option's expiry",
        "A new option trade needs a contract with more days left than this.",
        "integer",
        unit="days",
        minimum=0,
        maximum=60,
        advanced=True,
    ),
    OperatingValue(
        "orchestrator_futures_margin_pct",
        "trading-desk",
        "What it trades",
        "Margin for a future",
        "The share of a future's value a trade ties up. An estimate: the exchange sets the real "
        "one.",
        "number",
        unit="%",
        minimum=5.0,
        maximum=50.0,
        advanced=True,
    ),
    OperatingValue(
        "risk_free_rate",
        "trading-desk",
        "What it trades",
        "Interest rate for option prices",
        "Used to work out implied volatility from Zerodha's prices.",
        "number",
        unit="fraction",
        minimum=0.0,
        maximum=0.2,
        advanced=True,
    ),
    OperatingValue(
        "paper_quote_max_exchange_age_seconds",
        "trading-desk",
        "Prices and orders",
        "Oldest price a paper trade uses",
        "0 switches this off. A price from an earlier day is always refused.",
        "number",
        unit="seconds",
        minimum=0.0,
        maximum=86400.0,
        advanced=True,
    ),
    OperatingValue(
        "order_dispatch_latency_budget_ms",
        "trading-desk",
        "Prices and orders",
        "Slowest an order may go out",
        "A slower one counts against the order speed on Health.",
        "number",
        unit="ms",
        minimum=50.0,
        maximum=10000.0,
        advanced=True,
    ),
    # ---- Market data ----
    OperatingValue(
        "nse_calendar_fetch",
        "nse-calendar",
        "Keeping it up to date",
        "Check NSE's holiday list every day",
        "Every morning at 7:50. Off, you add the dates yourself.",
        "choice",
        choices=ON_OFF,
    ),
    OperatingValue(
        "company_data_fetch",
        "economic-calendar",
        "Keeping it up to date",
        "Fetch economic dates and company results",
        "RBI's meetings, CPI, IIP and GDP dates and figures every day, and the results of the "
        "shares you trade every week.",
        "choice",
        choices=ON_OFF,
    ),
    OperatingValue(
        "fo_universe_fetch",
        "fo-stocks",
        "Keeping it up to date",
        "Download the list every day",
        "NSE's F&O stocks and lot sizes every morning, and each stock's sector every week. Off, "
        "you upload both files.",
        "choice",
        choices=ON_OFF,
    ),
    OperatingValue(
        "screener_minute",
        "screener",
        "The boards",
        "Rank the F&O stocks every minute",
        "Reads prices during the session for Markets. It only looks; it never places an order.",
        "choice",
        choices=ON_OFF,
    ),
    OperatingValue(
        "screener_feed",
        "screener",
        "The boards",
        "How prices are read",
        "Live stream follows every update, with Zerodha only; when the stream stops, prices are "
        "asked for every 5 seconds.",
        "choice",
        choices=("polling", "streaming"),
        choice_labels=("Every 5 seconds", "Live stream"),
    ),
    OperatingValue(
        "screener_snapshot_keep_days",
        "screener",
        "The boards",
        "Keep each minute's board for",
        "Older ones are removed at night. Journal entries keep their own copy.",
        "integer",
        unit="days",
        minimum=7,
        maximum=3650,
    ),
    OperatingValue(
        "screener_alert_top_n",
        "screener",
        "Its alerts",
        "Tell me when a stock enters the top",
        "Once a day for each stock and board.",
        "integer",
        unit="stocks",
        minimum=1,
        maximum=20,
    ),
    OperatingValue(
        "screener_alert_hourly_cap",
        "screener",
        "Its alerts",
        "Most Screener alerts an hour",
        "The one that reaches the limit says so.",
        "integer",
        unit="alerts",
        minimum=1,
        maximum=120,
    ),
    # ---- Connections ----
    OperatingValue(
        "engine_alert_confirm_seconds",
        "alerts",
        "When you are told",
        "Wait before sending a warning",
        "So one late price does not message anyone. Critical alerts never wait.",
        "number",
        unit="seconds",
        minimum=0.0,
        maximum=3600.0,
    ),
    # ---- Safety ----
    OperatingValue(
        "second_person",
        "security",
        "Approvals",
        "Ask a second person",
        "Changing a risk limit, and going live, then needs someone other than the person who "
        "asked. Turn it off if you run the app alone.",
        "choice",
        choices=ON_OFF,
    ),
    OperatingValue(
        "login_max_failed_attempts",
        "security",
        "Sign-in",
        "Wrong passwords before a lock",
        "The account is locked after this many.",
        "integer",
        unit="tries",
        minimum=1,
        maximum=100,
    ),
    OperatingValue(
        "login_failure_window_minutes",
        "security",
        "Sign-in",
        "Counted within",
        "Older wrong passwords are forgotten.",
        "integer",
        unit="minutes",
        minimum=1,
        maximum=1440,
    ),
    OperatingValue(
        "login_lockout_minutes",
        "security",
        "Sign-in",
        "Account locked for",
        "An administrator can unlock it sooner in Users.",
        "integer",
        unit="minutes",
        minimum=1,
        maximum=1440,
    ),
    OperatingValue(
        "login_rate_limit_per_minute",
        "security",
        "Sign-in",
        "Tries a minute from one address",
        "Whichever account they are for.",
        "integer",
        unit="a minute",
        minimum=1,
        maximum=1000,
    ),
    OperatingValue(
        "postgres_backup_keep_count",
        "backups",
        "What is kept",
        "Database backups to keep",
        "The newest this many are always kept.",
        "integer",
        unit="backups",
        minimum=3,
        maximum=365,
    ),
    OperatingValue(
        "postgres_backup_retention_days",
        "backups",
        "What is kept",
        "Also keep those younger than",
        "Older ones beyond the number above are removed each night.",
        "integer",
        unit="days",
        minimum=1,
        maximum=3650,
    ),
    OperatingValue(
        "backup_copy_enabled",
        "backups",
        "What is kept",
        "Copy backups to OneDrive",
        "Each checked backup goes to the TradingOS-backups folder, so one is safe if this computer "
        "is lost.",
        "choice",
        choices=ON_OFF,
    ),
    OperatingValue(
        "backup_copy_keep_count",
        "backups",
        "What is kept",
        "Copies to keep there",
        "The newest this many. Deleting a backup here does not delete its copy.",
        "integer",
        unit="backups",
        minimum=1,
        maximum=60,
    ),
    OperatingValue(
        "backup_stale_after_hours",
        "backups",
        "What is kept",
        "Warn when the newest is older than",
        "An alert opens until a backup succeeds.",
        "number",
        unit="hours",
        minimum=1.0,
        maximum=720.0,
    ),
)

# Kept in the same table and read by their own module at startup, not as a value on a page.
KEPT_ELSEWHERE = frozenset({"research_ranges"})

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
        if key in KEPT_ELSEWHERE:
            continue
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
