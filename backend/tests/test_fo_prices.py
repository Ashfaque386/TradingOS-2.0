"""NSE's end-of-day futures and options prices: reading the file, keeping the days, keeping up."""

import io
import zipfile
from datetime import date, datetime

import httpx
import pytest
from sqlalchemy import select

from src.core.config import get_settings
from src.data import fo_prices
from src.engine.paper_trading.market_hours import IST
from src.models.orchestrator_decision import OrchestratorDecision
from src.orchestration import fo_prices_job

FRIDAY, MONDAY = date(2026, 12, 11), date(2026, 12, 14)
HEAD = (
    "TradDt,BizDt,FinInstrmTp,TckrSymb,XpryDt,StrkPric,OptnTp,ClsPric,UndrlygPric,"
    "OpnIntrst,TtlTradgVol,NewBrdLotQty"
)


def line(
    kind="STO", symbol="UPCO", expiry="2026-12-29", strike="1000", side="CE", close="22.5",
    spot="1001.5", held="400", volume="250", lot="50", day=FRIDAY,
) -> str:  # fmt: skip
    return (
        f"{day},{day},{kind},{symbol},{expiry},{strike},{side},{close},{spot},{held},{volume},{lot}"
    )


ROWS = [
    line("STF", strike="", side="", close="1006"),
    line(),
    line(strike="1010", close="17", volume="0"),  # held, not traded: the close is an older day's
    line(strike="1020", close="12"),
    line(strike="1000", side="PE", close="19"),
    line(strike="1300", close="0.05", volume="0", held="0"),  # nobody has it
    line(strike="0"),  # not a strike
    line(expiry="2027-06-29"),  # too far away to matter
    line(expiry="2026-12-01"),  # already over
    line("IDF", "NIFTY", strike="", side="", close="26100", spot="26000", lot="65"),
    line("IDO", "NIFTY", "2026-12-15", "26000", close="90", spot="26000", lot="65"),
    line("XXX", "ODD"),
]


@pytest.fixture(autouse=True)
def small_files(monkeypatch):
    monkeypatch.setattr(fo_prices, "MIN_ROWS", 3)


def text(rows=None, head=HEAD) -> str:
    return "\n".join([head, *(ROWS if rows is None else rows)])


def zipped(content: str, name: str = "BhavCopy.csv") -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, content)
    return out.getvalue()


def frame(day: date = FRIDAY):
    return fo_prices.parse(text([line("STF", strike="", side="", day=day)] * 3, HEAD), day)


# ---------------------------------------------------------------- reading


def test_only_contracts_somebody_traded_or_holds_are_kept():
    got = fo_prices.parse(text(), FRIDAY)
    assert list(got["strike"]) == [0.0, 1000.0, 1010.0, 1020.0, 1000.0, 0.0, 26000.0]
    assert set(got["symbol"]) == {"UPCO", "NIFTY"}
    assert list(got[got["symbol"] == "NIFTY"]["is_index"]) == [True, True]


@pytest.mark.parametrize(
    ("content", "words"),
    [
        (text(head=HEAD.replace("ClsPric", "Close")), "no ClsPric column"),
        (text([line(day=MONDAY)] * 4), "is for 2026-12-14, not 2026-12-11"),
        (text([line()]), "only 1 contracts"),
        (text([line(close="n/a")] * 4), "could not be read"),
    ],
)
def test_a_file_that_is_not_the_days_prices_is_refused(content, words):
    with pytest.raises(fo_prices.FoPricesError, match=words):
        fo_prices.parse(content, FRIDAY)


def test_a_download_that_is_not_one_csv_in_a_zip_is_refused(monkeypatch):
    assert fo_prices.unzip(zipped("a,b")) == "a,b"
    for content in (b"<html>", zipped("x", "notes.txt")):
        with pytest.raises(fo_prices.FoPricesError):
            fo_prices.unzip(content)
    monkeypatch.setattr(fo_prices, "MAX_CSV_BYTES", 2)
    with pytest.raises(fo_prices.FoPricesError, match="far larger"):
        fo_prices.unzip(zipped("a,b"))


async def test_the_days_file_is_asked_for_by_its_date():
    asked = []

    def nse(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200, content=zipped(text()))

    got = await fo_prices.fetch(FRIDAY, httpx.MockTransport(nse))
    assert len(got) == 7 and "BhavCopy_NSE_FO_0_0_0_20261211_F_0000.csv.zip" in asked[0]
    with pytest.raises(fo_prices.NotPublished):
        await fo_prices.fetch(FRIDAY, httpx.MockTransport(lambda r: httpx.Response(404)))
    with pytest.raises(fo_prices.FoPricesError, match="answered 503"):
        await fo_prices.fetch(FRIDAY, httpx.MockTransport(lambda r: httpx.Response(503)))


# ---------------------------------------------------------------- the kept days


def test_a_kept_day_reads_back_by_underlying(tmp_path):
    fo_prices.store(tmp_path, FRIDAY, fo_prices.parse(text(), FRIDAY))
    (tmp_path / fo_prices.SUBDIR / "notes.parquet").write_text("not a day")
    assert fo_prices.kept_days(tmp_path) == [FRIDAY]
    board = fo_prices.load(tmp_path, FRIDAY)
    upco, nifty = board.underlyings["UPCO"], board.underlyings["NIFTY"]
    last = date(2026, 12, 29)
    assert (upco.spot, upco.lot, upco.is_index, nifty.is_index) == (1001.5, 50, False, True)
    assert upco.futures[last].close == 1006.0 and upco.strikes(last) == [1000.0, 1010.0, 1020.0]
    assert upco.options[last][("PE", 1000.0)] == fo_prices.Quote(19.0, 250)
    # an expiry with enough days to run, and never the day itself
    assert nifty.expiry_after(FRIDAY, 3, options=True) == date(2026, 12, 15)
    assert nifty.expiry_after(date(2026, 12, 15), 0, options=True) is None
    assert nifty.expiry_after(FRIDAY, 3, options=False) == last
    assert fo_prices.load(tmp_path, MONDAY) is None


def test_a_day_sees_only_the_session_before_it_and_not_a_stale_one(tmp_path):
    assert fo_prices.before(tmp_path, MONDAY) is None
    for day in (FRIDAY, MONDAY):
        fo_prices.store(tmp_path, day, frame(day))
    assert fo_prices.before(tmp_path, MONDAY).day == FRIDAY  # never its own close
    assert fo_prices.before(tmp_path, date(2026, 12, 15)).day == MONDAY
    assert fo_prices.before(tmp_path, date(2026, 12, 30)) is None
    assert fo_prices.before(tmp_path, FRIDAY) is None


async def test_missing_days_are_fetched_newest_first_and_a_refusal_ends_the_run(tmp_path):
    asked: list[date] = []

    async def fetch_day(day: date):
        asked.append(day)
        if day == date(2026, 12, 10):
            raise fo_prices.NotPublished("a holiday")
        if day == date(2026, 12, 8):
            raise fo_prices.FoPricesError("NSE answered 503")
        return frame(day)

    wanted = [date(2026, 12, d) for d in (7, 8, 9, 10, 11)]
    added, problem = await fo_prices.keep_up(tmp_path, wanted, fetch_day=fetch_day, pause=0)
    assert added == [FRIDAY, date(2026, 12, 9)] and problem == "NSE answered 503"
    assert asked == [date(2026, 12, d) for d in (11, 10, 9, 8)]
    asked.clear()
    await fo_prices.keep_up(tmp_path, wanted, fetch_day=fetch_day, pause=0, most=1)
    assert asked == [date(2026, 12, 10)]  # the kept ones are not asked for again


# ---------------------------------------------------------------- the job


def test_the_days_wanted_are_the_last_session_and_those_before_each_recorded_day():
    recorded = [date(2026, 12, 9), MONDAY]
    before_out = datetime(2026, 12, 14, 18, 0, tzinfo=IST)
    assert fo_prices_job.wanted_days(before_out, recorded) == [date(2026, 12, 8), FRIDAY]
    out = datetime(2026, 12, 14, 19, 30, tzinfo=IST)
    assert fo_prices_job.wanted_days(out, recorded)[-1] == MONDAY
    sunday = datetime(2026, 12, 13, 19, 30, tzinfo=IST)
    assert fo_prices_job.wanted_days(sunday, []) == [FRIDAY]


async def test_the_job_keeps_the_day_and_says_so_and_what_fits(
    db_session_factory, monkeypatch, tmp_path
):
    s = get_settings()
    monkeypatch.setattr(s, "data_lake_path", str(tmp_path))
    monkeypatch.setattr(s, "fo_universe_fetch", "off")
    now = datetime(2026, 12, 14, 19, 30, tzinfo=IST)

    async def fetch_day(day: date):
        return fo_prices.parse(text([r.replace(str(FRIDAY), str(day)) for r in ROWS]), day)

    async def run():
        return await fo_prices_job.run_fo_prices_job(
            db_session_factory, fetch_day=fetch_day, now=now, pause=0
        )

    assert await run() is None  # NSE downloads are off
    monkeypatch.setattr(s, "fo_universe_fetch", "on")
    assert await run() == [MONDAY, FRIDAY]
    assert await run() == []  # nothing new: nothing said
    async with db_session_factory() as db:
        rows = (await db.execute(select(OrchestratorDecision))).scalars().all()
    said = {r.agent: r.reason for r in rows}
    assert len(rows) == 2
    assert "for 14 December 2026, and 1 earlier day." in said["data-ingestion-agent"]
    assert "of 2 F&O names, shares fit 1" in said["options-strategy-agent"]


async def test_the_job_never_raises(monkeypatch, tmp_path):
    s = get_settings()
    monkeypatch.setattr(s, "fo_universe_fetch", "on")
    monkeypatch.setattr(s, "data_lake_path", str(tmp_path))

    async def broken(day: date):
        raise RuntimeError("no")

    assert await fo_prices_job.run_fo_prices_job(None, fetch_day=broken, pause=0) == []
