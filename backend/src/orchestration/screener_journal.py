"""The Screener's trade journal: trades the operator writes down, each linked to where the stock
stood on the Screener's board when it was entered (src.models.screener_journal.JournalEntry).

Entered by a person, through the API; nothing here places, reads or changes an order, and the
trading layer never reads a journal entry. Every change is written to the audit log by the route.

- The board link is a copy of the newest snapshot of the entry's IST day at or before the entry
  time (`ScreenerStore.snapshot_at`): its time, whether it was the session's final board, and the
  stock's side, rank and score, or the reason it was on neither board. Without such a snapshot the
  link is empty and a note says why. It is worked out again when the symbol or the entry time
  changes, and kept as it was otherwise.
- The P&L is (exit - entry) x quantity for a long, (entry - exit) x quantity for a short: gross,
  before brokerage, taxes and other charges. An open entry has none.
- Charges (gap P1): estimated for a closed entry from the app's Indian cost model
  (src.engine.backtest.friction, with the `PAPER_FRICTION_OVERRIDES` the paper engine uses), from
  what was traded: the cash market (intraday when it was entered and exited on the same IST day,
  delivery otherwise), futures, or options (whose prices are the premium). Both legs, every line
  (brokerage, STT, exchange charges with the IPFT, SEBI fee, stamp duty, GST). Charges the
  operator enters from the contract note replace the estimate. The net P&L is the gross less the
  charges in use. Where no estimate can be made (a cash short held overnight, which the cash market
  does not allow, or an index, which has no cash market) a note says why and no figure is shown
  unless actual charges are entered: nothing is made up.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import get_settings
from src.engine.backtest.friction import (
    FrictionModel,
    LegCosts,
    compute_futures_leg_costs,
    compute_leg_costs,
    compute_option_leg_costs,
    friction_model_with,
)
from src.engine.screener.bar_builder import IST
from src.models.fo_underlying import FoUnderlying
from src.models.screener_journal import JournalEntry
from src.orchestration.screener_minute import ScreenerStore

MAX_TAGS = 10
MAX_TAG_LENGTH = 32
MAX_NOTES_LENGTH = 4000
INSTRUMENTS = ("equity", "futures", "options")
ChargeBasis = Literal["intraday", "delivery", "futures", "options"]
ChargeSource = Literal["actual", "estimated"]
# The lines of a contract note the estimate gives, both legs added.
CHARGE_LINES = ("brokerage", "stt", "exchange_txn_charges", "sebi_fee", "stamp_duty", "gst")
NO_CASH_INDEX = "An index has no cash market: choose futures or options."
NO_OVERNIGHT_CASH_SHORT = (
    "A short in the cash market cannot be held overnight, so no cash-market charges apply: choose"
    " futures or options, or enter the actual charges."
)
# A clock a little ahead of the server's is not a trade in the future.
FUTURE_TOLERANCE = timedelta(minutes=2)


class JournalRefused(Exception):
    """A change the journal does not take; `status_code` is the HTTP answer, the message why."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass
class EntryFields:
    """What the operator enters; every field already checked for shape by the request schema."""

    symbol: str
    side: str
    quantity: int
    entered_at: datetime
    entry_price: float
    exited_at: datetime | None
    exit_price: float | None
    tags: list[str]
    notes: str
    instrument: str = "equity"
    actual_charges: float | None = None


@dataclass(frozen=True)
class ChargeEstimate:
    """What the cost model says the broker and the exchange charged for both legs of a closed
    trade: `basis` is intraday or delivery (the cash market), futures or options; `lines` each
    charge in rupees, both legs added; `total` their sum."""

    basis: ChargeBasis
    lines: dict[str, float]
    total: float


# ---- pure ----


def gross_pnl(
    side: str, quantity: int, entry_price: float, exit_price: float | None
) -> float | None:
    """The price difference times the quantity, in rupees, before charges. None while open."""
    if exit_price is None:
        return None
    move = exit_price - entry_price if side == "long" else entry_price - exit_price
    return round(move * quantity, 2)


def estimate_charges(
    *,
    instrument: str,
    side: str,
    quantity: int,
    entered_at: datetime,
    entry_price: float,
    exited_at: datetime | None,
    exit_price: float | None,
    kind: str | None,
    model: FrictionModel,
) -> tuple[ChargeEstimate | None, str | None]:
    """The estimated charges of a closed trade and, when there can be none, why. An open trade
    has neither: its charges are estimated once it is closed. A long buys at the entry and sells
    at the exit; a short sells first. `kind` is the underlying's (index or stock), when known."""
    if exited_at is None or exit_price is None:
        return None, None
    if instrument == "equity":
        if kind == "index":
            return None, NO_CASH_INDEX
        same_day = entered_at.astimezone(IST).date() == exited_at.astimezone(IST).date()
        if side == "short" and not same_day:
            return None, NO_OVERNIGHT_CASH_SHORT
        basis: ChargeBasis = "intraday" if same_day else "delivery"

        def leg(turnover: float, is_buy: bool) -> LegCosts:
            return compute_leg_costs(
                turnover=turnover, is_buy=is_buy, is_delivery=not same_day, model=model
            )

    elif instrument == "futures":
        basis = "futures"

        def leg(turnover: float, is_buy: bool) -> LegCosts:
            return compute_futures_leg_costs(turnover=turnover, is_buy=is_buy, model=model)

    elif instrument == "options":
        basis = "options"

        def leg(turnover: float, is_buy: bool) -> LegCosts:
            return compute_option_leg_costs(turnover=turnover, is_buy=is_buy, model=model)

    else:
        raise ValueError(f"no such instrument: {instrument}")
    entry_is_buy = side == "long"
    legs = (
        leg(entry_price * quantity, entry_is_buy),
        leg(exit_price * quantity, not entry_is_buy),
    )
    lines = {name: round(sum(getattr(x, name) for x in legs), 2) for name in CHARGE_LINES}
    return ChargeEstimate(basis, lines, round(sum(x.total for x in legs), 2)), None


def charges_in_use(
    actual: float | None, estimate: ChargeEstimate | None
) -> tuple[float | None, ChargeSource | None]:
    """The charges the net P&L takes off, and where they come from: the contract note's when
    entered, else the estimate's, else none."""
    if actual is not None:
        return round(actual, 2), "actual"
    if estimate is not None:
        return estimate.total, "estimated"
    return None, None


def net_pnl(gross: float | None, charges: float | None) -> float | None:
    """The gross less the charges; None while open or when there are no charges to take off."""
    if gross is None or charges is None:
        return None
    return round(gross - charges, 2)


def configured_cost_model() -> FrictionModel:
    return friction_model_with(get_settings().paper_friction_overrides)


def normalise_tags(tags: list[str]) -> list[str]:
    """Lower case, trimmed, inner spaces as hyphens, empty and repeated tags dropped, first
    spelling's order kept."""
    out: list[str] = []
    for tag in tags:
        clean = "-".join(tag.strip().lower().split())
        if clean and clean not in out:
            out.append(clean)
    if len(out) > MAX_TAGS:
        raise JournalRefused(422, f"At most {MAX_TAGS} tags.")
    if any(len(t) > MAX_TAG_LENGTH for t in out):
        raise JournalRefused(422, f"A tag is at most {MAX_TAG_LENGTH} characters.")
    return out


def _ist_time(moment: datetime) -> str:
    return moment.astimezone(IST).strftime("%H:%M IST on %d %b %Y")


def board_context(
    snapshot: dict[str, Any] | None, symbol: str, entered_at: datetime
) -> tuple[dict[str, Any] | None, str | None]:
    """Where `symbol` stood on `snapshot` (the board at the entry time), and a note when there is
    no board to link to or the stock was not screened on it."""
    if snapshot is None:
        return None, f"No Screener board was kept for {_ist_time(entered_at)} or earlier that day."
    context: dict[str, Any] = {
        "as_of": snapshot.get("as_of"),
        "day": snapshot.get("day"),
        "final": bool(snapshot.get("final", False)),
        "where": "absent",
        "rank": None,
        "score": None,
        "reason": None,
    }
    for side in ("bullish", "bearish"):
        for row in snapshot.get(side) or []:
            if row.get("symbol") == symbol:
                context.update(where=side, rank=row.get("rank"), score=row.get("score"))
                return context, None
    reason = (snapshot.get("off_board") or {}).get(symbol)
    if reason is not None:
        context.update(where="off", reason=reason)
        return context, None
    return context, f"{symbol} was not screened on that board."


def link_to_board(
    store: ScreenerStore, symbol: str, entered_at: datetime
) -> tuple[dict[str, Any] | None, str | None]:
    try:
        snapshot = store.snapshot_at(entered_at)
    except ValueError:  # a damaged line: say so rather than link to the wrong minute
        return None, "The Screener's snapshot file for that day could not be read."
    return board_context(snapshot, symbol, entered_at)


def check_times(fields: EntryFields, now: datetime) -> None:
    latest = now + FUTURE_TOLERANCE
    if fields.entered_at > latest:
        raise JournalRefused(422, "The entry time is in the future.")
    if (fields.exited_at is None) != (fields.exit_price is None):
        raise JournalRefused(422, "An exit needs both its time and its price.")
    if fields.exited_at is not None:
        if fields.exited_at > latest:
            raise JournalRefused(422, "The exit time is in the future.")
        if fields.exited_at < fields.entered_at:
            raise JournalRefused(422, "The exit is before the entry.")


def describe(entry: JournalEntry) -> dict[str, Any]:
    """What the audit log keeps of an entry."""
    return {
        "symbol": entry.symbol,
        "side": entry.side,
        "instrument": entry.instrument,
        "quantity": entry.quantity,
        "entered_at": entry.entered_at.isoformat(),
        "entry_price": entry.entry_price,
        "exited_at": entry.exited_at.isoformat() if entry.exited_at else None,
        "exit_price": entry.exit_price,
        "actual_charges": entry.actual_charges,
        "tags": list(entry.tags),
        "notes_length": len(entry.notes),
    }


# ---- with the database ----


async def _check_symbol(db: AsyncSession, symbol: str, instrument: str) -> None:
    kind = await db.scalar(select(FoUnderlying.kind).where(FoUnderlying.symbol == symbol))
    if kind is None:
        raise JournalRefused(422, f"{symbol} is not a stock or index in the F&O universe.")
    if kind == "index" and instrument == "equity":
        raise JournalRefused(422, f"{symbol} is an index. {NO_CASH_INDEX}")


async def kinds_of(db: AsyncSession, symbols: set[str]) -> dict[str, str]:
    """Index or stock, for each symbol the F&O universe knows."""
    if not symbols:
        return {}
    rows = await db.execute(
        select(FoUnderlying.symbol, FoUnderlying.kind).where(FoUnderlying.symbol.in_(symbols))
    )
    return {symbol: kind for symbol, kind in rows.all()}


async def create_entry(
    db: AsyncSession,
    store: ScreenerStore,
    fields: EntryFields,
    *,
    actor: str,
    now: datetime | None = None,
) -> JournalEntry:
    check_times(fields, now or datetime.now(UTC))
    await _check_symbol(db, fields.symbol, fields.instrument)
    context, note = link_to_board(store, fields.symbol, fields.entered_at)
    entry = JournalEntry(
        symbol=fields.symbol,
        side=fields.side,
        instrument=fields.instrument,
        quantity=fields.quantity,
        entered_at=fields.entered_at,
        entry_price=fields.entry_price,
        exited_at=fields.exited_at,
        exit_price=fields.exit_price,
        actual_charges=fields.actual_charges,
        tags=normalise_tags(fields.tags),
        notes=fields.notes,
        screener_context=context,
        screener_context_note=note,
        created_by=actor,
        updated_by=actor,
    )
    db.add(entry)
    await db.flush()
    return entry


async def get_entry(db: AsyncSession, entry_id: uuid.UUID) -> JournalEntry:
    entry = await db.get(JournalEntry, entry_id)
    if entry is None:
        raise JournalRefused(404, "No journal entry with that id.")
    return entry


async def update_entry(
    db: AsyncSession,
    store: ScreenerStore,
    entry_id: uuid.UUID,
    fields: EntryFields,
    *,
    actor: str,
    now: datetime | None = None,
) -> tuple[JournalEntry, dict[str, Any]]:
    """Replaces the entry's fields; returns it and what it was before (for the audit log)."""
    entry = await get_entry(db, entry_id)
    before = describe(entry)
    check_times(fields, now or datetime.now(UTC))
    if fields.symbol != entry.symbol or fields.instrument != entry.instrument:
        await _check_symbol(db, fields.symbol, fields.instrument)
    if fields.symbol != entry.symbol or fields.entered_at != entry.entered_at:
        entry.screener_context, entry.screener_context_note = link_to_board(
            store, fields.symbol, fields.entered_at
        )
    entry.symbol = fields.symbol
    entry.side = fields.side
    entry.instrument = fields.instrument
    entry.quantity = fields.quantity
    entry.entered_at = fields.entered_at
    entry.entry_price = fields.entry_price
    entry.exited_at = fields.exited_at
    entry.exit_price = fields.exit_price
    entry.actual_charges = fields.actual_charges
    entry.tags = normalise_tags(fields.tags)
    entry.notes = fields.notes
    entry.updated_by = actor
    entry.updated_at = datetime.now(UTC)
    await db.flush()
    return entry, before


async def delete_entry(db: AsyncSession, entry_id: uuid.UUID) -> dict[str, Any]:
    entry = await get_entry(db, entry_id)
    before = describe(entry)
    await db.delete(entry)
    await db.flush()
    return before


async def list_entries(
    db: AsyncSession,
    *,
    symbol: str | None = None,
    tag: str | None = None,
    entered_from: datetime | None = None,
    entered_to: datetime | None = None,
    exited_from: datetime | None = None,
    exited_to: datetime | None = None,
    limit: int = 200,
    offset: int = 0,
) -> tuple[list[JournalEntry], int]:
    """Newest entry first, with the number of entries the filters match."""
    query = select(JournalEntry)
    if symbol:
        query = query.where(JournalEntry.symbol == symbol)
    if tag:
        query = query.where(JournalEntry.tags.contains([tag]))
    if entered_from is not None:
        query = query.where(JournalEntry.entered_at >= entered_from)
    if entered_to is not None:
        query = query.where(JournalEntry.entered_at < entered_to)
    if exited_from is not None:
        query = query.where(JournalEntry.exited_at >= exited_from)
    if exited_to is not None:
        query = query.where(JournalEntry.exited_at < exited_to)
    total = await db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = await db.scalars(
        query.order_by(JournalEntry.entered_at.desc(), JournalEntry.id).limit(limit).offset(offset)
    )
    return list(rows), int(total)
