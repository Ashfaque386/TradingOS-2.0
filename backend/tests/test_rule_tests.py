"""The evening's rule tests (src.orchestrator.rule_tests): each runs once and is kept, the agent
picks only from the catalogue, and a pass changes nothing."""

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import get_settings
from src.core.rbac import Role
from src.data import minute_history as mh
from src.engine.paper_trading.market_hours import IST
from src.engine.rules import catalog
from src.engine.rules.judge import Verdict
from src.engine.rules.play import Played
from src.models.rule_test import RuleTest
from src.orchestration import minute_history_job as job
from src.orchestrator import agents, research, rule_ideas, rule_tests

from .test_rules_engine import frame

NIGHT = datetime(2026, 12, 31, 21, tzinfo=IST)
IDEA = {"rule": "gap", "on": "stocks", "why": "Larger gaps cost less of the trade.",
        "settings": {"way": "follow", "least": 2.5, "wait": 15, "stop_share": 0.5,
                     "target_r": None}}  # fmt: skip


Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
def session_factory(db_session_factory: Factory) -> Factory:
    return db_session_factory


@pytest_asyncio.fixture
async def ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_factory: Factory
) -> dict[str, Any]:
    """A night on which it may run, with a few names' prices, and an agent that answers `said`."""
    state: dict[str, Any] = {"said": None, "asked": []}
    settings = get_settings()
    monkeypatch.setattr(settings, "data_lake_path", str(tmp_path))
    monkeypatch.setattr(settings, "minute_history_years", 1)
    monkeypatch.setattr(rule_tests, "_asked_on", None)

    async def not_due(*_: Any) -> bool:
        return False

    async def names(_: Any) -> list[str]:
        return ["NIFTY", "BANKNIFTY", mh.VIX, "TCS", "SBIN"]

    async def ask(agent: str, words: str, **_: Any) -> str | None:
        assert agent == "optimization-agent"
        state["asked"].append(words)
        return state["said"]

    monkeypatch.setattr(research, "due", not_due)
    monkeypatch.setattr(job, "symbols", names)
    monkeypatch.setattr(agents, "ask", ask)
    last = date(2026, 12, 31)
    first = mh.first_wanted(last, 1)
    prices = {"NIFTY": 25_000.0, "BANKNIFTY": 55_000.0, mh.VIX: 14.0, "TCS": 3000.0, "SBIN": 800.0}
    index = {}
    for n, (name, start) in enumerate(prices.items()):
        f = frame(25, seed=n, start=start, every=14, gap=0.012)
        f["day"] += (first - mh.EPOCH).days - int(f["day"].iloc[0])
        mh.write(tmp_path, name, f, first, last)
        index[name] = {"from": first.isoformat(), "last": last.isoformat(), "days": 25}
    mh._write_index(tmp_path, index)
    return state


async def test_the_list_runs_once_and_every_result_is_kept(
    ready: dict[str, Any], session_factory: Factory
) -> None:
    done = await rule_tests.run(session_factory, now=NIGHT)
    assert len(done) == len(catalog.STANDARD)
    assert rule_tests.status() == {"testing": None, "note": None}
    row = next(r for r in done if r.rule == "opening_range" and r.universe == "stocks")
    assert (row.status, row.passed, row.source) == ("done", False, "standard")
    assert row.results["shown"]["trades"] >= 0 and row.results["hidden"] is None
    assert row.results["names"] == 2 and row.results["money"]["max_loss"] > 0
    assert len(ready["asked"]) == 1
    # nothing waits, and the agent was asked today: a second look does nothing
    assert await rule_tests.run(session_factory, now=NIGHT + timedelta(minutes=30)) == []
    assert len(ready["asked"]) == 1


async def test_the_agents_idea_is_tested_the_same_night(
    ready: dict[str, Any], session_factory: Factory
) -> None:
    ready["said"] = "Try these: " + json.dumps([IDEA, {**IDEA, "rule": "martingale"}])
    done = await rule_tests.run(session_factory, now=NIGHT)
    mine = [r for r in done if r.source == "agent"]
    assert len(mine) == 1 and len(done) == len(catalog.STANDARD) + 1
    assert mine[0].why == IDEA["why"] and mine[0].params["least"] == 2.5
    # the next night the same idea is not tested again
    assert await rule_tests.run(session_factory, now=NIGHT + timedelta(days=1)) == []


async def test_it_waits_for_the_prices(
    ready: dict[str, Any], tmp_path: Path, session_factory: Factory
) -> None:
    index = mh.read_index(tmp_path)
    index.pop(mh.VIX)
    mh._write_index(tmp_path, index)
    assert await rule_tests.run(session_factory, now=NIGHT) == []
    assert rule_tests.status()["note"] == "the prices are still being fetched"
    day = datetime(2026, 12, 31, 11, tzinfo=IST)
    assert await rule_tests.run(session_factory, now=day) == []
    assert rule_tests.status()["note"] == "trading days are kept for trading until 7 PM"


async def test_the_morning_ends_it_and_nothing_is_lost(
    ready: dict[str, Any], monkeypatch: pytest.MonkeyPatch, session_factory: Factory
) -> None:
    real, calls = job.desk_hours, []

    def until(now: datetime) -> str | None:
        calls.append(now)
        return real(now) if len(calls) < 3 else "it is morning"

    monkeypatch.setattr(job, "desk_hours", until)
    assert await rule_tests.run(session_factory, now=NIGHT) == []
    assert rule_tests.status()["note"] == "it is morning" and not research.busy()
    monkeypatch.setattr(job, "desk_hours", real)
    assert len(await rule_tests.run(session_factory, now=NIGHT)) == len(catalog.STANDARD)


async def test_a_pass_is_told_once_and_changes_no_setting(
    ready: dict[str, Any], monkeypatch: pytest.MonkeyPatch, session_factory: Factory
) -> None:
    from src.notifications import dispatch

    told: list[str] = []

    async def notify(level: Any, *, title: str, body: str, **_: Any) -> list[Any]:
        told.append(f"{title}: {body}")
        return []

    shown = {"trades": 500, "won": 300, "net": 9.0, "avg_r": 0.2, "gross_r": 0.3, "t": 4.0}

    def won(tests: Any, *_: Any, **__: Any) -> list[Played]:
        good = Verdict(True, "it made money", shown, [{**shown, "to": 20_000}] * 4, shown)
        return [Played(t, good, 0, 2, 19_000, 20_365) for t in tests]

    monkeypatch.setattr(dispatch, "notify", notify)
    monkeypatch.setattr(rule_tests, "play", won)
    monkeypatch.setattr(catalog, "STANDARD", catalog.STANDARD[:1])
    before = get_settings().model_dump()
    done = await rule_tests.run(session_factory, now=NIGHT)
    assert [r.passed for r in done] == [True]
    assert len(told) == 1 and "Opening-range break" in told[0]
    assert "Nothing changes by itself" in told[0]
    assert get_settings().model_dump() == before


# ---------------------------------------------------------------- the agent


def _row(test: catalog.Test, **over: Any) -> RuleTest:
    score = {"trades": 400, "avg_r": -0.1, "gross_r": 0.05, "t": -2.0, "net": -100.0}
    results = {"shown": score, "years": [{"net": 1.0}, {"net": -1.0}, {"net": -1.0}, {"net": -1.0}],
               "hidden": None, "why": "it loses money after costs"}  # fmt: skip
    return RuleTest(
        key=test.key, rule=test.rule, universe=test.universe, params=dict(test.params),
        status="done", results={**results, **over},
    )  # fmt: skip


def test_the_agent_is_never_told_about_a_hidden_year() -> None:
    hidden = {"trades": 77, "avg_r": -0.4321, "net": -999.0}
    why = "it lost money in the hidden year"
    rows = [_row(catalog.STANDARD[0], hidden=hidden, why=why), _row(catalog.STANDARD[1])]
    words = rule_ideas.task(rows, 4)
    assert "-0.100R a trade after costs (+0.050R before) over 400 trades, 1 of 4 years up" in words
    assert "4321" not in words and "hidden" not in words and "77" not in words
    for rule in catalog.RULES:
        assert f'"{rule}"' in words


def test_only_new_tests_inside_the_ranges_are_read() -> None:
    tried = [_row(catalog.STANDARD[4])]
    same = {"rule": "gap", "on": "stocks", "settings": dict(catalog.STANDARD[4].params)}
    outside = {**IDEA, "settings": {**IDEA["settings"], "least": 50}}  # type: ignore[dict-item]
    said = json.dumps([same, outside, "x", {"rule": "gap"}, IDEA, IDEA])
    found = rule_ideas.read(said, tried, 9)
    assert [(t.rule, w) for t, w in found] == [("gap", IDEA["why"])]
    assert rule_ideas.read(json.dumps([IDEA]), tried, 0) == []
    assert rule_ideas.read("I would rather not.", tried, 4) == []


async def test_the_page_lists_every_test(
    ready: dict[str, Any], client: Any, make_user: Any, session_factory: Factory
) -> None:
    async with session_factory() as db:
        db.add(
            RuleTest(
                key="k", version=rule_tests.VERSION, rule="dip", universe="shares", source="agent",
                params={"trend": 100, "falls": 3, "days": 5, "stop_atr": 2.0}, why="w",
                status="done", passed=False, results={"why": "it loses money after costs"},
            )
        )  # fmt: skip
        await db.commit()
    await make_user("reader@example.com", "a-Long-pass-1", Role.READ_ONLY_AUDITOR)
    signed_in = await client.post(
        "/api/v1/auth/login", json={"email": "reader@example.com", "password": "a-Long-pass-1"}
    )
    headers = {"Authorization": f"Bearer {signed_in.json()['access_token']}"}
    body = (await client.get("/api/v1/research/rules", headers=headers)).json()
    assert (body["history"]["wanted"], body["history"]["years"]) == (5, 1)
    (test,) = body["tests"]
    assert test["name"] == "Dip in a rising trend" and test["passed"] is False
    assert test["settings"]["days in a row it fell"] == 3
    assert (await client.get("/api/v1/research/rules")).status_code == 401
