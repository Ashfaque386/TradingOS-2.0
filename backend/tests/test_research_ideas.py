"""What the evening research may try: the operator's ranges, the optimization agent's ideas inside
them, how an idea is judged, and a proposal that is a risk limit."""

import json
from datetime import timedelta

import pytest
from sqlalchemy import select

from src.core.config import get_settings
from src.core.roles import Role
from src.models.audit_log import AuditLog
from src.models.operator_setting import OperatorSetting
from src.models.research import ResearchProposal, ResearchStudy
from src.models.risk_limit import RiskLimit, RiskLimitChangeRequest
from src.orchestrator import agents, ideas, research, research_ranges
from src.orchestrator.research_ranges import Range, RangeRefused
from tests.test_orchestrator_research import _token, lenient, rec  # noqa: F401
from tests.test_orchestrator_trading import DAY

NOW = {
    "target_r": 2.0, "stop_buffer_atr": 0.1, "min_edge": 0.0, "min_expected_r": 0.1,
    "max_cost_r": None, "min_stop_pct": None, "max_position_pct": 10.0, "skip_playbook": "none",
    "allow_short": "on", "instrument": "cash", "index_instrument": "futures",
}  # fmt: skip


@pytest.fixture(autouse=True)
def ranges_put_back(monkeypatch):
    monkeypatch.setattr(get_settings(), "research_ranges", {})


# ---------------------------------------------------------------- the ranges


def test_the_ranges_start_wide_enough_and_never_reach_past_a_settings_own_limits(monkeypatch):
    now = research_ranges.current()
    assert (now["target_r"].low, now["target_r"].high) == (1.0, 4.0) and now["allow_short"].on
    assert now["max_position_pct"].high == 25.0
    monkeypatch.setattr(get_settings(), "orchestrator_position_ceiling_pct", 15.0)
    assert research_ranges.current()["max_position_pct"].high == 15.0  # the ceiling holds
    # the ceiling, the money limits and live trading are out of any study's reach
    names = {lever.setting for lever in research_ranges.LEVERS}
    assert not names & {
        "orchestrator_position_ceiling_pct", "orchestrator_capital", "orchestrator_mode",
        "orchestrator_max_loss_per_trade", "orchestrator_max_daily_loss", "second_person",
        "orchestrator_max_option_cost",
        "orchestrator_live_autonomy", "max_drawdown_pct",
    }  # fmt: skip


@pytest.mark.parametrize(
    ("raw", "words"),
    [
        ([], "setting by setting"),
        ({"orchestrator_capital": {"on": True}}, "Not a setting the research may change"),
        ({"target_r": {"low": 1, "high": 2}}, "Target: say whether it may be tried"),
        ({"target_r": {"on": True, "low": 1}}, "Target: the highest must be a number"),
        ({"target_r": {"on": True, "low": True, "high": 2}}, "the lowest must be a number"),
        ({"target_r": {"on": True, "low": 3, "high": 2}}, "the lowest must be under the highest"),
        ({"target_r": {"on": True, "low": 0.1, "high": 2}}, "must stay within 0.5 to 10"),
        (
            {"max_position_pct": {"on": True, "low": 5, "high": 40}},
            "Largest position: the range must stay within 1 to 25",
        ),
    ],
)
def test_a_range_that_cannot_be_is_refused_in_words(raw, words):
    with pytest.raises(RangeRefused, match=words):
        research_ranges.clean(raw)


def test_only_what_the_ranges_allow_is_allowed():
    mine = {"target_r": Range(True, 1.0, 3.0), "min_edge": Range(False, -5, 5)}
    mine["skip_playbook"] = Range(True)
    assert research_ranges.allows(mine, "target_r", 3.0)
    for key, value in (
        ("target_r", 3.1), ("target_r", True), ("target_r", "2"), ("min_edge", 0),
        ("skip_playbook", "all"), ("max_cost_r", 0.5), ("orchestrator_capital", 1),
    ):  # fmt: skip
        assert not research_ranges.allows(mine, key, value)


async def test_the_ranges_are_an_administrators_kept_and_audited(
    client, make_user, db_session_factory
):
    pm = await _token(client, make_user, "rng-pm@example.com", Role.PORTFOLIO_MANAGER)
    admin = await _token(client, make_user, "rng-ad@example.com", Role.SYSTEM_ADMINISTRATOR)
    url = "/api/v1/research/ranges"
    rows = {r["key"]: r for r in (await client.get(url, headers=pm)).json()}
    assert rows["target_r"]["label"] == "Target" and rows["target_r"]["minimum"] == 0.5
    assert rows["max_position_pct"]["risk_limit"] and rows["max_position_pct"]["maximum"] == 25.0
    assert rows["index_instrument"]["choices"] == [
        "Leave out", "Whatever fits", "Futures", "Options"
    ]  # fmt: skip
    body = {"ranges": {"target_r": {"on": True, "low": 1.5, "high": 2.5}, "allow_short":
                       {"on": False}}}  # fmt: skip
    assert (await client.put(url, json=body, headers=pm)).status_code == 403
    saved = await client.put(url, json=body, headers=admin)
    rows = {r["key"]: r for r in saved.json()}
    assert (rows["target_r"]["low"], rows["allow_short"]["on"]) == (1.5, False)
    bad = {"ranges": {"target_r": {"on": True, "low": 5, "high": 2.5}}}
    refused = await client.put(url, json=bad, headers=admin)
    assert refused.status_code == 422 and "under the highest" in refused.json()["detail"]
    async with db_session_factory() as db:
        kept = (await db.execute(select(OperatorSetting))).scalar_one()
        entry = (
            await db.execute(select(AuditLog).where(AuditLog.action == "research.ranges_changed"))
        ).scalar_one()
    assert kept.key == "research_ranges" and kept.value["target_r"]["high"] == 2.5
    assert entry.details["old"] == {"target_r": None, "allow_short": None}
    # a restart reads them again; one that no longer makes sense is left out
    research_ranges.set_now({})
    assert await research_ranges.apply_stored(db_session_factory) is True
    assert research_ranges.current()["target_r"].high == 2.5
    async with db_session_factory() as db:
        (await db.get(OperatorSetting, kept.key)).value = {"target_r": 3}
        await db.commit()
    research_ranges.set_now({})
    assert await research_ranges.apply_stored(db_session_factory) is False
    assert research_ranges.current()["target_r"].high == 4.0


# ---------------------------------------------------------------- what the agent answers


def read(answer, most: int = 8) -> list[dict]:
    text = answer if isinstance(answer, str) else json.dumps(answer)
    tried = {v.name: v for v in research.variants(NOW)}
    return ideas.read(text, tried, NOW, research_ranges.current(), most)


def idea(setting, value, why="it may help") -> dict:
    return {"setting": setting, "value": value, "why": why}


def test_an_idea_inside_the_ranges_is_kept_under_its_name():
    got = read([idea("target_r", 1.756, "Most  exits\nmiss the target."), idea("min_edge", 3)])
    assert [(i["name"], i["value"], i["refused"]) for i in got] == [
        ("target 1.76R", 1.76, None), ("minimum edge +3", 3.0, None),
    ]  # fmt: skip
    assert got[0]["why"] == "Most exits miss the target."


@pytest.mark.parametrize(
    ("given", "why"),
    [
        (idea("orchestrator_capital", 1e9), "not a setting"),
        (idea("orchestrator_position_ceiling_pct", 90), "not a setting"),
        (idea("max_position_pct", 60), "outside the range"),
        (idea("target_r", 9), "outside the range"),
        (idea("target_r", "2; DROP TABLE"), "not a number"),
        (idea("target_r", float("nan")), "not a number"),
        (idea("target_r", True), "not a number"),
        (idea("target_r", 2), "already the setting"),
        (idea("target_r", 2.5), "already tried"),
        (idea("skip_playbook", "every one"), "not one of its choices"),
    ],
)
def test_an_idea_that_may_not_be_tried_is_refused_with_why(given, why):
    [got] = read([given])
    assert why in got["refused"]


def test_an_answer_is_found_in_the_text_around_it_and_cut_to_the_number_asked_for():
    around = f"Here [as asked]:\n```json\n{json.dumps([idea('target_r', 3)])}\n```"
    assert [i["name"] for i in read(around)] == ["target 3R"]
    assert read("I would not change anything.") == [] and read('{"setting": "x"}') == []
    many = [idea("target_r", 1.1 + i / 10) for i in range(6)]
    assert len(read(many, most=3)) == 3
    twice = read([idea("target_r", 3), idea("target_r", 3), "target_r"])
    assert [i["refused"] for i in twice] == [None, "already tried in this study"]


# ---------------------------------------------------------------- what it is shown, and judged on


def days(n: int = 8) -> list:
    return [DAY + timedelta(days=i) for i in range(n)]


def test_the_agent_is_shown_the_older_days_only():
    ds = days(4)
    old = {**rec(100), "side": "buy", "entered": "10:05", "exit_reason": "target"}
    new = {**rec(-100, playbook="sweep_reversal"), "side": "sell", "entered": "13:05"}
    results = {"current": {d: [old] * 5 if d in ds[:2] else [new] * 5 for d in ds}}
    results["target 2.5R"] = results["current"]
    words = ideas.task(results, ds[:2], NOW, research_ranges.current(), ["target 1.8R"], 4)
    assert "10 trades, 10 won, +1.00R a trade" in words and "-1.00R" not in words
    assert "By hour of entry: 10 +1.00R over 10." in words and "- target 2.5R: +1.00R" in words
    assert "target 1.8R" in words and "Suggest at most 4 changes" in words
    assert '"max_position_pct"' in words and "from 5 to 25" in words
    off = research_ranges.current() | {"max_position_pct": Range(False, 5, 25)}
    assert '"max_position_pct"' not in ideas.task(results, ds[:2], NOW, off, [], 4)


def played(better: dict[str, list[float]], current: float = 0.1, n: int = 12) -> dict:
    """Four parts of two days: each variant's R in each part, `n` trades a day."""
    ds = days()
    out = {"current": {d: [rec(current * 100)] * n for d in ds}}
    for name, rs in better.items():
        out[name] = {d: [rec(rs[i // 2] * 100)] * n for i, d in enumerate(ds)}
    return out


IDEA = research.named("target_r", 1.8)


def verdict(results, variant=IDEA, idea_names=(IDEA.name,)):
    wf = research.walk_forward(results, days(), ideas=idea_names)
    return wf, research.proposal(wf, {variant.name: variant}, idea_names)


def test_an_idea_is_judged_only_on_days_the_agent_was_not_shown():
    wf, got = verdict(played({IDEA.name: [0.5, 0.5, 0.5, 0.5]}))
    assert [s["picked"] for s in wf["steps"]] == ["current", IDEA.name, IDEA.name]
    assert got == IDEA
    # good on the days it was shown, no better after them: nothing
    assert verdict(played({IDEA.name: [0.9, 0.9, 0.1, 0.1]}))[1] is None


def test_an_idea_needs_twice_the_edge_of_a_fixed_step_and_every_part():
    small = played({IDEA.name: [0.18, 0.18, 0.18, 0.18]})  # 0.08R better
    assert verdict(small)[1] is None
    assert verdict(small, idea_names=())[1] == IDEA
    one_good_part = played({IDEA.name: [0.5, 0.5, 0.9, 0.05]})
    assert verdict(one_good_part)[1] is None and verdict(one_good_part, idea_names=())[1] is None


def test_more_money_in_a_trade_must_be_earned():
    bigger = research.named("max_position_pct", 20.0)
    # loses less than the current settings, but still loses: no larger position
    losing = played({bigger.name: [-0.1] * 4}, current=-0.4)
    assert verdict(losing, bigger, ())[1] is None
    smaller_loss = research.named("target_r", 1.8)
    assert verdict(losing | {smaller_loss.name: losing[bigger.name]}, bigger, ())[1] is None
    assert verdict(played({IDEA.name: [-0.1] * 4}, current=-0.4), IDEA, ())[1] == IDEA
    assert verdict(played({bigger.name: [0.4] * 4}), bigger, ())[1] == bigger
    # better on average, with a losing run far deeper
    ds = days()
    wild = [rec(-100)] * 8 + [rec(250)] * 8
    results = {"current": {d: [rec(10)] * 12 for d in ds}, bigger.name: dict.fromkeys(ds, wild)}
    assert verdict(results, bigger, ())[1] is None


# ---------------------------------------------------------------- a study with ideas


@pytest.fixture
def study(db_session_factory, monkeypatch, lenient):  # noqa: F811
    monkeypatch.setattr(research, "study_days", lambda today, n: [(d, object()) for d in days()])
    asked: list[tuple[str, str]] = []

    async def collect(sf, source, day, watch_count):
        return research.DaySetups(day, ["A"], [])

    async def simulate(sf, source, setups, variant, lots, odds_seen=None):
        r = 0.5 if variant.name == IDEA.name else 0.1 if variant.name == "current" else -0.2
        return [rec(r * 100) for _ in range(12)]

    monkeypatch.setattr(research, "collect", collect)
    monkeypatch.setattr(research, "simulate", simulate)

    async def run(answer):
        async def ask(agent_id, task, *, timeout, each):
            assert each >= 300  # a model that thinks took 258 s over this question
            asked.append((agent_id, task))
            return answer

        monkeypatch.setattr(agents, "ask", ask)
        row = await research.run_study(db_session_factory, requested_by="t", today=DAY)
        return row, asked

    return run


async def test_an_idea_that_only_did_well_later_is_not_proposed_and_the_report_says_the_rule(
    db_session_factory, monkeypatch, study
):
    """Seen 26 Dec 2026: an idea 0.3R better on the later days, under "no variant beat the
    current settings". It had not done best on the earlier days, which is what decides."""
    later = set(days()[4:])

    async def simulate(sf, source, setups, variant, lots, odds_seen=None):
        good = variant.name == IDEA.name and setups.day in later
        return [rec(50 if good else 10 if variant.name == "current" else -20) for _ in range(12)]

    monkeypatch.setattr(research, "simulate", simulate)
    row, _ = await study(json.dumps([idea("target_r", 1.8, "Exits miss the target.")]))
    assert row.results["ideas"][0]["unseen"]["avg_r"] == 0.5
    assert "a change must do best on the earlier days in at least two checks" in row.report
    assert "no variant beat" not in row.report


async def test_a_studys_ideas_are_played_judged_and_proposed(study, db_session_factory):
    answer = json.dumps([idea("target_r", 1.8, "Exits miss the target."), idea("target_r", 9)])
    row, asked = await study(answer)
    assert row.status == "done" and asked[0][0] == "optimization-agent"
    kept, refused = row.results["ideas"]
    assert kept["unseen"]["avg_r"] == 0.5 and kept["current_unseen"]["avg_r"] == 0.1
    assert refused["refused"] == "outside the range set for it"
    assert "Proposed: the target from 2 to 1.8" in row.report
    assert "1 of its ideas were tested in the last 30 days" in row.report
    assert "target 1.8R: +0.50R over 48 trades on the days it was not shown" in row.report
    async with db_session_factory() as db:
        p = (await db.execute(select(ResearchProposal))).scalar_one()
    assert (p.key, p.proposed, p.evidence["from_agent"]) == ("orchestrator_target_r", 1.8, True)
    _, asked = await study(answer)
    assert "Your ideas from the last studies: target 1.8R." in asked[-1][1]
    assert "+0.50R" not in asked[-1][1].split("Your ideas")[1]  # not how they did


async def test_a_study_goes_on_without_ideas(study, monkeypatch):
    row, _ = await study(None)
    assert row.status == "done" and row.results["ideas"] == []
    assert "gave no answer" in row.results["ideas_note"] and "gave no answer" in row.report
    row, _ = await study("Nothing to suggest.")
    assert "nothing that could be read" in row.results["ideas_note"]
    monkeypatch.setattr(ideas, "task", lambda *a: 1 / 0)
    assert "could not be asked" in (await study("[]"))[0].results["ideas_note"]
    monkeypatch.setattr(get_settings(), "orchestrator_research_ideas", 0)
    row, asked = await study("[]")
    assert "asked for no changes" in row.results["ideas_note"]


# ---------------------------------------------------------------- a proposal that is a risk limit


async def limit_proposal(db_session_factory, proposed: float = 20.0) -> str:
    async with db_session_factory() as db:
        s = ResearchStudy(requested_by="t", status="done", days=8, report="r")
        db.add(s)
        await db.flush()
        p = ResearchProposal(
            study_id=s.id, key="orchestrator_max_position_pct", current=10.0, proposed=proposed,
            reason="Proposed: the position cap from 10% to 20%.",
        )  # fmt: skip
        db.add(p)
        await db.commit()
        return f"/api/v1/research/proposals/{p.id}"


async def test_a_larger_position_is_asked_for_and_waits_for_a_second_person(
    client, make_user, db_session_factory, monkeypatch
):
    s = get_settings()
    monkeypatch.setattr(s, "orchestrator_max_position_pct", 10.0)
    monkeypatch.setattr(s, "second_person", "on")
    url = await limit_proposal(db_session_factory)
    pm = await _token(client, make_user, "lim-pm@example.com", Role.PORTFOLIO_MANAGER)
    risk = await _token(client, make_user, "lim-rm@example.com", Role.RISK_MANAGER)
    no = await client.post(f"{url}/approve", headers=pm)
    assert no.status_code == 403 and "a risk manager decides" in no.json()["detail"]
    ok = (await client.post(f"{url}/approve", headers=risk)).json()
    assert (ok["status"], ok["risk_limit"], ok["needs_second_person"]) == ("approved", True, True)
    async with db_session_factory() as db:
        change = (await db.execute(select(RiskLimitChangeRequest))).scalar_one()
    assert (change.status, change.proposed_value) == ("staged", 20.0)
    assert "research study" in change.reason and s.orchestrator_max_position_pct == 10.0


async def test_an_administrator_on_their_own_puts_it_in_force_with_every_step_audited(
    client, make_user, db_session_factory, monkeypatch
):
    s = get_settings()
    monkeypatch.setattr(s, "orchestrator_max_position_pct", 10.0)
    monkeypatch.setattr(s, "second_person", "off")
    url = await limit_proposal(db_session_factory)
    admin = await _token(client, make_user, "lim-ad@example.com", Role.SYSTEM_ADMINISTRATOR)
    ok = (await client.post(f"{url}/approve", headers=admin)).json()
    assert ok["needs_second_person"] is False and s.orchestrator_max_position_pct == 20.0
    async with db_session_factory() as db:
        assert (await db.execute(select(RiskLimit.value))).scalar_one() == 20.0
        actions = set((await db.execute(select(AuditLog.action))).scalars())
    assert {
        "research.proposal_approved", "risk_limit.change_asked", "risk_limit.change_agreed",
        "risk_limit.change_applied",
    } <= actions  # fmt: skip


async def test_a_proposal_over_the_ceiling_changes_nothing(
    client, make_user, db_session_factory, monkeypatch
):
    monkeypatch.setattr(get_settings(), "orchestrator_max_position_pct", 10.0)
    monkeypatch.setattr(get_settings(), "orchestrator_position_ceiling_pct", 15.0)
    url = await limit_proposal(db_session_factory)
    admin = await _token(client, make_user, "lim-ce@example.com", Role.SYSTEM_ADMINISTRATOR)
    refused = await client.post(f"{url}/approve", headers=admin)
    assert refused.status_code == 422 and "between 1 and 15" in refused.json()["detail"]
    async with db_session_factory() as db:
        assert (await db.execute(select(ResearchProposal.status))).scalar_one() == "pending"
        assert (await db.execute(select(RiskLimitChangeRequest))).first() is None
