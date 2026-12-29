"""What fits the money: which F&O names one share, one future or one option trade can be had of,
within the operator's limits (the most a trade may lose, and the largest position).

One lot is the least that can be traded, so a contract whose single lot is over a limit can never
be traded, however good the setup. This says so before the day starts instead of at each setup:

- the watch list leaves out a stock that what the desk trades cannot fit (`left_out`), so its place
  goes to one that can be traded;
- the page lists every name with what fits it and what does not (`survey`);
- a setup's own trade is judged again at its own price (src.orchestrator.instruments).

Everything is worked out from NSE's closing prices of the last session (src.data.fo_prices): real
strikes, lots and prices, and only contracts that somebody traded that day. With none kept nothing
is left out. Read when asked for, so a changed limit counts at once. Nothing here trades.

An index's bought option is held here to what it costs only: what it can lose is worked out at each
setup's own stop, which nobody knows before the setup is there.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path

from src.data import fo_prices
from src.engine.daytrade import derivatives as dv
from src.orchestrator import instruments as ins
from src.orchestrator.trading import Limits


@dataclass(frozen=True, slots=True)
class Way:
    """One way to trade a name: whether one lot (or one share) fits, in words."""

    fits: bool
    words: str
    loss: float | None = None  # the most one lot can lose, costs included (options)
    tied_up: float | None = None


@dataclass(frozen=True, slots=True)
class Fit:
    symbol: str
    is_index: bool
    price: float
    lot: int
    share: Way
    future: Way
    up: Way  # an option trade for a setup that points up, and one for down
    down: Way


def _share(u: fo_prices.Underlying, money: ins.Money) -> Way:
    if u.is_index:
        return Way(False, "An index cannot be bought as shares")
    if u.spot > money.position:
        return Way(
            False,
            f"One share costs {ins.rupees(u.spot)}, over the {ins.rupees(money.position)} a "
            "position may hold",
        )
    return Way(True, f"One share costs {ins.rupees(u.spot)}", tied_up=round(u.spot, 2))


def _future(u: fo_prices.Underlying, day: date, lim: Limits) -> Way:
    expiry = u.expiry_after(day, lim.min_days_to_expiry, options=False)
    if expiry is None:
        return Way(False, f"No future with {lim.min_days_to_expiry} days to run")
    price = u.futures[expiry].close
    worth = price * u.lot
    try:
        ins.future_fits(u.symbol, price, u.lot, lim.money)
    except ins.Unavailable as exc:
        return Way(False, _sentence(exc), tied_up=round(worth, 2))
    return Way(True, f"One lot of {u.lot} is worth {ins.rupees(worth)}", tied_up=round(worth, 2))


def _option(u: fo_prices.Underlying, day: date, lim: Limits, direction: dv.Direction) -> Way:
    expiry = u.expiry_after(day, lim.min_days_to_expiry, options=True)
    if expiry is None:
        return Way(False, f"No option with {lim.min_days_to_expiry} days to run")
    price, vol = ins.close_reader(u, day, expiry, lim.rate)
    try:
        choice = ins.choose_option(
            u.symbol, direction, u.spot, u.strikes(expiry), u.lot, price=price, vol=vol,
            structure=lim.option_structure, realised=None, max_iv=lim.max_iv, money=lim.money,
            gap_pct=lim.gap_for(u.symbol), at_stop=u.is_index,
        )  # fmt: skip
    except ins.Unavailable as exc:
        return Way(False, _sentence(exc))
    trade = f"{_sentence(ins.leg_words(choice.legs))}, {expiry:%d %b}"
    if u.is_index and choice.structure == "long":
        return Way(
            True,
            f"{trade}: one lot of {u.lot} costs about {ins.rupees(choice.tied_up)}. What it can "
            "lose is worked out at each setup's stop",
            tied_up=round(choice.tied_up, 2),
        )
    return Way(
        True,
        f"{trade}: one lot of {u.lot} can lose {ins.rupees(choice.loss)}",
        loss=round(choice.loss, 2),
        tied_up=round(choice.tied_up, 2),
    )


def _sentence(words: object) -> str:
    text = str(words)
    return text[:1].upper() + text[1:]


@lru_cache(maxsize=8)
def _survey(prices: _Kept, lim: Limits) -> tuple[Fit, ...]:
    board = prices.read()
    out = []
    for symbol in sorted(board.underlyings):
        u = board.underlyings[symbol]
        if u.is_index and symbol not in dv.INDICES:
            continue  # the desk watches NIFTY and BANKNIFTY only
        out.append(
            Fit(
                symbol, u.is_index, u.spot, u.lot, _share(u, lim.money),
                _future(u, board.day, lim), _option(u, board.day, lim, "up"),
                _option(u, board.day, lim, "down"),
            )
        )  # fmt: skip
    return tuple(out)


@dataclass(frozen=True, slots=True)
class _Kept:
    """A day's prices as a cache key: the file they came from and when it was written."""

    root: str
    day: date
    written: int

    def read(self) -> fo_prices.DayPrices:
        board = fo_prices.load(Path(self.root), self.day)
        assert board is not None
        return board


def survey(root: Path, before: date, lim: Limits) -> tuple[date, tuple[Fit, ...]] | None:
    """Every F&O name against the money, at the closes of the last session before `before`; None
    when no recent prices are kept."""
    day = fo_prices.day_before(root, before)
    if day is None:
        return None
    return day, _survey(_Kept(str(root), day, fo_prices.written(root, day)), lim)


def _traded_as(fit: Fit, lim: Limits) -> str:
    if fit.is_index and lim.instrument == "cash" and lim.index_instrument != "skip":
        return lim.index_instrument
    return lim.instrument


def ways_for(fit: Fit, lim: Limits) -> list[Way]:
    """What a setup in the name would be traded with, as the desk is set."""
    instrument = _traded_as(fit, lim)
    if instrument == "futures":
        return [fit.future]
    if instrument == "fits":
        return [fit.future, fit.up, fit.down]
    return [fit.up, fit.down] if instrument == "options" else [fit.share]


def left_out(root: Path, day: date, lim: Limits) -> dict[str, str]:
    """The names nothing the desk trades fits, with why; empty with no recent prices kept."""
    found = survey(root, day, lim)
    if found is None:
        return {}
    out = {}
    for fit in found[1]:
        ways = ways_for(fit, lim)
        if not any(w.fits for w in ways):
            option_too = _traded_as(fit, lim) == "fits"
            out[fit.symbol] = f"{ways[0].words}; {_later(ways[1])}" if option_too else ways[0].words
    return out


def index_plans(root: Path, day: date, lim: Limits) -> dict[str, str]:
    """For the day's plan, with whatever fits: the indices whose future is too big and what their
    setups are traded with instead, in words."""
    found = survey(root, day, lim)
    out = {}
    for fit in found[1] if found else ():
        fitting = [w for w in (fit.up, fit.down) if w.fits]
        if not fit.is_index or _traded_as(fit, lim) != "fits" or fit.future.fits or not fitting:
            continue
        worth = fit.future.tied_up
        big = (
            f"one future is worth {ins.rupees(worth)}, too big for your limit"
            if worth
            else _later(fit.future)
        )
        costs = sorted(w.tied_up for w in fitting if w.tied_up)
        cost = " to ".join(dict.fromkeys(ins.rupees(c) for c in costs))
        bought = "one option" if fitting[0].loss is None else "an option spread"
        words = f"{fit.symbol}: {big}, so its setups buy {bought} instead (about {cost} a lot)."
        if len(fitting) == 1:
            way, other = ("up", fit.down) if fit.up.fits else ("down", fit.up)
            words += f" Only setups that point {way} can: {_later(other)}."
        out[fit.symbol] = words
    return out


def _later(way: Way) -> str:
    return way.words[:1].lower() + way.words[1:]


def counts(fits: tuple[Fit, ...]) -> dict[str, int]:
    return {
        "names": len(fits),
        "shares": sum(f.share.fits for f in fits),
        "futures": sum(f.future.fits for f in fits),
        "options": sum(f.up.fits or f.down.fits for f in fits),
    }


def said(day: date, fits: tuple[Fit, ...], lim: Limits) -> str:
    """The day's check in a sentence, for the agent's log."""
    n = counts(fits)
    return (
        f"Checked what fits {ins.rupees(lim.max_loss_per_trade)} a trade and "
        f"{ins.rupees(lim.money.position)} a position at NSE's closes of {day:%d %B}: of "
        f"{n['names']} F&O names, shares fit {n['shares']}, a future {n['futures']}, an option "
        f"trade {n['options']}."
    )
