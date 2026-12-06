"""Screener alerts (the `scanner` level): what is new since the last board, once per stock, under an
hourly cap, always worded as analytics. The clock is a fake; the stocks and boards are test data.
That an alert goes out on the `scanner` level is in tests/test_outbound_alerts_wiring.py.
"""

from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from src.engine.screener.order_blocks import OrderBlock
from src.orchestration.screener_alerts import NOT_ADVICE, ScreenerAlerter

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 12, 4)


def _at(hh: int, mm: int, day: date = DAY) -> str:
    return datetime.combine(day, time(hh, mm), tzinfo=IST).isoformat()


def _board(minute: int, bullish: list[str], bearish: list[str] = (), **extra) -> dict:
    def rows(symbols):
        return [{"rank": i + 1, "symbol": s, "score": 90.0 - 5 * i} for i, s in enumerate(symbols)]

    return {
        "as_of": _at(10, minute),
        "day": extra.pop("day", DAY).isoformat(),
        "bullish": rows(bullish),
        "bearish": rows(list(bearish)),
        "off_board": {},
        **extra,
    }


def _block(tested: bool = False, mitigated: bool = False, bottom: float = 100.0) -> OrderBlock:
    return OrderBlock(
        direction=1,
        formed_at=20,
        candle_index=18,
        origin_index=17,
        bottom=bottom,
        top=bottom + 2,
        event_kind="bos",
        has_fvg=False,
        tested_at=30 if tested or mitigated else None,
        mitigated_at=31 if mitigated else None,
    )


def _analysis(*blocks: OrderBlock, price: float = 101.25):
    return SimpleNamespace(blocks=tuple(blocks), last_price=price)


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 4, 4, 40, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


FIVE = ["A", "B", "C", "D", "E"]


def test_the_first_board_of_the_day_only_primes():
    alerter = ScreenerAlerter()
    assert alerter.candidates(_board(1, FIVE), {}, [], top_n=5) == []


def test_a_stock_entering_the_top_n_alerts_once_a_day_per_board():
    alerter = ScreenerAlerter()
    alerter.candidates(_board(1, FIVE, ["P", "Q"]), {}, [], top_n=5)

    [alert] = alerter.candidates(_board(2, ["A", "F", "B", "C", "D", "E"], ["P", "Q"]), {}, [], 5)
    assert alert.kind == "top_n" and alert.symbol == "F"
    assert alert.title == "F entered the bullish top 5"
    assert alert.body == f"Rank 2, score 85 of 100 at 10:02 IST. {NOT_ADVICE}"
    assert alert.details == {"board": "bullish", "rank": 2, "score": 85.0}
    assert alerter.admit([alert], cap=10) == [alert]

    # Out, then back in the same day: the dedupe holds. Into the bearish top: a new alert.
    alerter.candidates(_board(3, FIVE), {}, [], 5)
    again = alerter.candidates(_board(4, ["F", *FIVE], ["F"]), {}, [], 5)
    assert [(a.symbol, a.details["board"]) for a in again] == [("F", "bullish"), ("F", "bearish")]
    assert [a.details["board"] for a in alerter.admit(again, cap=10)] == ["bearish"]

    # The next day starts primed again, with a clean dedupe.
    nextday = DAY + timedelta(days=1)
    assert alerter.candidates(_board(1, FIVE, day=nextday), {}, [], 5) == []
    [fresh] = alerter.candidates(_board(2, ["F", *FIVE], day=nextday), {}, [], 5)
    assert alerter.admit([fresh], cap=10) == [fresh]


def test_a_board_from_partial_data_sends_nothing_and_is_not_compared_with():
    alerter = ScreenerAlerter()
    alerter.candidates(_board(1, FIVE), {}, [], 5)
    assert alerter.candidates(_board(2, ["F", "G", "H"], partial_data=True), {}, [], 5) == []
    # Compared with the last full board, not the partial one: F is new, A-D still there.
    [alert] = alerter.candidates(_board(3, ["A", "B", "F", "C", "D"]), {}, [], 5)
    assert alert.symbol == "F"


def test_a_watched_stock_reaching_its_order_block_alerts_once():
    alerter = ScreenerAlerter()
    fresh = {"W": _analysis(_block()), "U": _analysis(_block())}
    assert alerter.candidates(_board(1, FIVE), fresh, ["W"], 5) == []

    tested = {"W": _analysis(_block(tested=True)), "U": _analysis(_block(tested=True))}
    [alert] = alerter.candidates(_board(2, FIVE), tested, ["W"], 5)  # U is not watched
    assert alert.kind == "block_reached"
    assert alert.title == "W reached its demand order block"
    assert alert.body == (
        "At 10:02 IST the price (101.25) came back into the demand block 100.00-102.00. "
        f"{NOT_ADVICE}"
    )
    assert alert.details == {"zone": "100.00-102.00", "status": "tested"}

    # The same block going through: already reached, no second alert. A new block that is
    # straight through says so.
    through = {"W": _analysis(_block(mitigated=True), _block(mitigated=True, bottom=95.0))}
    [second] = alerter.candidates(_board(3, FIVE), through, ["W"], 5)
    assert "went through the demand block 95.00-97.00" in second.body


def test_a_stock_added_to_the_watchlist_mid_session_is_primed_not_alerted():
    alerter = ScreenerAlerter()
    alerter.candidates(_board(1, FIVE), {}, [], 5)
    already = {"W": _analysis(_block(tested=True))}
    assert alerter.candidates(_board(2, FIVE), already, ["W"], 5) == []


def test_the_hourly_cap_with_a_fake_clock():
    clock = Clock()
    alerter = ScreenerAlerter(clock=clock)
    alerter.candidates(_board(1, ["A"]), {}, [], 3)
    found = alerter.candidates(_board(2, ["A", "B", "C"], ["X", "Y"]), {}, [], 3)
    assert [a.symbol for a in found] == ["B", "C", "X", "Y"]

    sent = alerter.admit(found, cap=2)
    assert [a.symbol for a in sent] == ["B", "C"]
    assert "Hourly cap of 2 Screener alerts reached" not in sent[0].body
    assert sent[1].body.endswith(
        "Hourly cap of 2 Screener alerts reached: more this hour are not sent "
        "(the boards still show them)."
    )
    assert alerter.suppressed == 2

    clock.now += timedelta(minutes=59)
    later = alerter.candidates(_board(3, ["A", "B", "C", "D"]), {}, [], 4)
    assert alerter.admit(later, cap=2) == []
    clock.now += timedelta(minutes=1)  # 60 minutes after the first two: room again
    later = alerter.candidates(_board(4, ["A", "B", "C", "D", "E"]), {}, [], 5)
    assert [a.symbol for a in alerter.admit(later, cap=2)] == ["E"]


async def test_the_minute_job_sends_alerts_after_the_board_and_survives_their_failure(
    monkeypatch, db_session_factory
):
    from src.orchestration import screener_minute_scheduler as jobs

    board = _board(2, FIVE)
    seen = []

    async def fake_run_minute(redis):
        return board

    async def fake_run_alerts(snapshot, analyses, session_factory):
        seen.append(snapshot)
        raise RuntimeError("channel store broke")

    monkeypatch.setattr(jobs, "run_minute", fake_run_minute)
    monkeypatch.setattr(jobs, "run_alerts", fake_run_alerts)
    await jobs.minute_job(object(), db_session_factory)  # does not raise
    assert seen == [board]
