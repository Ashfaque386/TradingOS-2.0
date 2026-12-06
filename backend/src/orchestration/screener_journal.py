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
  before brokerage, taxes and other charges, which the journal does not ask for. An open entry
  has none.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.engine.screener.bar_builder import IST
from src.models.fo_underlying import FoUnderlying
from src.models.screener_journal import JournalEntry
from src.orchestration.screener_minute import ScreenerStore

MAX_TAGS = 10
MAX_TAG_LENGTH = 32
MAX_NOTES_LENGTH = 4000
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


# ---- pure ----


def gross_pnl(
    side: str, quantity: int, entry_price: float, exit_price: float | None
) -> float | None:
    """The price difference times the quantity, in rupees, before charges. None while open."""
    if exit_price is None:
        return None
    move = exit_price - entry_price if side == "long" else entry_price - exit_price
    return round(move * quantity, 2)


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
        "quantity": entry.quantity,
        "entered_at": entry.entered_at.isoformat(),
        "entry_price": entry.entry_price,
        "exited_at": entry.exited_at.isoformat() if entry.exited_at else None,
        "exit_price": entry.exit_price,
        "tags": list(entry.tags),
        "notes_length": len(entry.notes),
    }


# ---- with the database ----


async def _check_symbol(db: AsyncSession, symbol: str) -> None:
    known = await db.scalar(select(FoUnderlying.symbol).where(FoUnderlying.symbol == symbol))
    if known is None:
        raise JournalRefused(422, f"{symbol} is not a stock or index in the F&O universe.")


async def create_entry(
    db: AsyncSession,
    store: ScreenerStore,
    fields: EntryFields,
    *,
    actor: str,
    now: datetime | None = None,
) -> JournalEntry:
    check_times(fields, now or datetime.now(UTC))
    await _check_symbol(db, fields.symbol)
    context, note = link_to_board(store, fields.symbol, fields.entered_at)
    entry = JournalEntry(
        symbol=fields.symbol,
        side=fields.side,
        quantity=fields.quantity,
        entered_at=fields.entered_at,
        entry_price=fields.entry_price,
        exited_at=fields.exited_at,
        exit_price=fields.exit_price,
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
    if fields.symbol != entry.symbol:
        await _check_symbol(db, fields.symbol)
    if fields.symbol != entry.symbol or fields.entered_at != entry.entered_at:
        entry.screener_context, entry.screener_context_note = link_to_board(
            store, fields.symbol, fields.entered_at
        )
    entry.symbol = fields.symbol
    entry.side = fields.side
    entry.quantity = fields.quantity
    entry.entered_at = fields.entered_at
    entry.entry_price = fields.entry_price
    entry.exited_at = fields.exited_at
    entry.exit_price = fields.exit_price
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
