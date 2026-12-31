"""One pipeline, stage B: the older pipeline's safety parts on the orchestrator. A dry run of the
live path that never sends; the go-live gate on the orchestrator's own record, with a second
person's sign-off before "Trade on" may be live; the orchestrator's live trades in the live kill
switch's equity; the correlation constraint in the risk gate; and the money limits under two-person
change."""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from src.core import operator_settings as ops
from src.core.config import get_settings
from src.core.roles import Role
from src.data.nse_calendar import is_nse_trading_day
from src.models.approval_request import ApprovalRequest, ApprovalStatus
from src.models.audit_log import AuditLog
from src.models.orchestrator_live_order import OrchestratorLiveOrder
from src.models.orchestrator_trade import OrchestratorTrade
from src.models.research import ResearchStudy
from src.orchestration import risk_limits
from src.orchestration.equity import measure_live_equity
from src.orchestration.risk_limit_catalog import highest_allowed, limit_spec
from src.orchestrator import go_live, live
from src.orchestrator.house_limit import regulatory_provider
from src.orchestrator.trading import Limits, Trader
from tests.test_orchestrator_live import FakeBroker, live_mode, the_ticket  # noqa: F401
from tests.test_orchestrator_trading import (
    DAY,
    PASSWORD,
    Source,
    a_signal,
    at,
    history,
    lenient,  # noqa: F401 - a fixture
    opened,
    today_bars,
    upco_source,
)

# ---------------------------------------------------------------- the dry run


async def test_a_dry_run_checks_everything_and_sends_nothing(
    db_session_factory,
    live_mode,  # noqa: F811 - a fixture
):
    get_settings().orchestrator_mode = "dry_run"
    broker = FakeBroker()
    trader = Trader(db_session_factory, mode="dry_run", run_id=None)
    trader.adapter_factory = lambda: broker
    source = upco_source([1001.0] * 10)
    out = await opened(trader, source, a_signal())
    assert (out[-1].step, out[-1].verdict) == ("order", "dry_run")
    assert "Dry run, not sent: every check before the broker passed" in out[-1].reason
    assert broker.placed == []
    ticket = await the_ticket(db_session_factory)
    assert (ticket.status, ticket.decided_by) == ("dry_run", live.DRY_RUN)
    assert ticket.quote_price == broker.price
    async with db_session_factory() as db:
        actions = list((await db.execute(select(AuditLog.action))).scalars())
        assert (await db.execute(select(OrchestratorTrade))).first() is None
    assert "orchestrator.live_order_dry_run" in actions
    said = await trader.manage(source, at(10, 1), state_at_(at(10, 1)))
    assert said == [] and broker.placed == []


async def test_a_dry_run_ticket_is_never_sent_whoever_asks(
    db_session_factory,
    live_mode,  # noqa: F811 - a fixture
):
    broker = FakeBroker()
    trader = Trader(db_session_factory, mode="dry_run", run_id=None)
    trader.adapter_factory = lambda: None  # no broker: it fails, approved stays nowhere
    await opened(trader, upco_source([1001.0] * 5), a_signal())
    ticket = await the_ticket(db_session_factory)
    async with db_session_factory() as db:  # put it back to approved, as a crash might leave it
        row = await db.get(OrchestratorLiveOrder, ticket.id)
        row.status, row.reason = "approved", None
        await db.commit()
    again = await live.submit(db_session_factory, ticket.id, broker)  # a live caller
    assert again.status == "dry_run" and broker.placed == []


def state_at_(now):
    from src.orchestrator.loop import regular_session
    from src.orchestrator.states import state_at

    return state_at(now, regular_session(DAY))


# ---------------------------------------------------------------- the go-live gate


async def _record(
    db_session_factory, *, trades=30, won=15, first=DAY - timedelta(days=30), modelled=0,
    dry_days=10, study_won=16, study_trades=30, failed_day=None, before=DAY,
):  # fmt: skip
    async with db_session_factory() as db:
        for k in range(trades + modelled):
            day = first + timedelta(days=k % 20)
            db.add(OrchestratorTrade(
                id=uuid.uuid4(), day=day, mode="paper", playbook="orb", symbol=f"S{k}",
                side="buy", quantity=1, entry_at=datetime.combine(day, datetime.min.time(), UTC),
                entry_price=100.0, stop=99.0, target=102.0, flat_by="15:10", status="closed",
                costs=1.0, net_pnl=10.0 if k < won else -5.0, details={"max_loss": 2.0},
                instrument="equity", lot_size=1, modelled=k >= trades,
            ))  # fmt: skip
        if study_trades:
            db.add(ResearchStudy(
                requested_by="t", status="done", days=30, report="r",
                finished_at=datetime.now(UTC),
                results={"overall": {"current": {"trades": study_trades, "won": study_won}}},
            ))  # fmt: skip
        day, n = before, 0
        while n < dry_days:
            day -= timedelta(days=1)
            if not is_nse_trading_day(day):  # a holiday is no gap in the record
                continue
            n += 1
            db.add(_ticket(day, "dry_run"))
        if failed_day is not None:
            db.add(_ticket(failed_day, "failed", reason="no broker is connected"))
        await db.commit()


def _ticket(day: date, status: str, reason: str | None = None) -> OrchestratorLiveOrder:
    return OrchestratorLiveOrder(
        id=uuid.uuid4(), day=day, kind="entry", symbol="UPCO", side="buy", quantity=1,
        product="MIS", code="ABCD", phrase="BUY 1 UPCO ABCD", fingerprint="f" * 32,
        status=status, autonomous=True, words="w", plan={}, decided_by=live.DRY_RUN,
        reason=reason,
    )  # fmt: skip


async def test_the_gate_reads_the_orchestrators_own_record(db_session_factory):
    async with db_session_factory() as db:
        found, result = await go_live.readiness(db, today=DAY)
    assert not result.eligible and found.inputs.num_trades == 0
    assert any("No research study" in n for n in found.notes)
    await _record(db_session_factory, modelled=5)
    async with db_session_factory() as db:
        found, result = await go_live.readiness(db, today=DAY)
    assert (found.counted_trades, found.excluded_modelled) == (30, 5)
    assert found.inputs.calendar_days_running == 31
    assert found.inputs.live_win_rate == 0.5 and found.inputs.backtest_win_rate == 16 / 30
    assert found.inputs.clean_shadow_mode_streak_days == 10
    assert result.eligible, result.reasons


async def test_a_system_failure_breaks_the_dry_run_streak(db_session_factory):
    await _record(db_session_factory, failed_day=DAY - timedelta(days=1))  # a Sunday: not counted
    async with db_session_factory() as db:
        found, _ = await go_live.readiness(db, today=DAY)
    assert found.inputs.clean_shadow_mode_streak_days == 10
    async with db_session_factory() as db:
        db.add(_ticket(DAY - timedelta(days=3), "failed", reason="no broker is connected"))
        db.add(_ticket(DAY - timedelta(days=4), "failed", reason="the price 1,003.00 has moved"))
        await db.commit()
        found, result = await go_live.readiness(db, today=DAY)
    assert found.inputs.clean_shadow_mode_streak_days == 0  # Friday the 11th failed for the system
    assert not result.eligible
    assert go_live.system_failure("no broker is connected")
    assert not go_live.system_failure("the price 1,003.00 has moved more than half")


def test_a_sign_off_must_be_approved_recent_and_by_someone_else(monkeypatch):
    now = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
    req = ApprovalRequest(status=ApprovalStatus.PENDING, requested_by="a")
    assert "waiting" in go_live.sign_off_problem(req, now)
    assert "nobody has asked" in go_live.sign_off_problem(None, now)
    req.status = ApprovalStatus.REJECTED
    assert "rejected" in go_live.sign_off_problem(req, now)
    req.status, req.decided_by, req.decided_at = ApprovalStatus.APPROVED, "a", now
    assert "the person who asked" in go_live.sign_off_problem(req, now)
    monkeypatch.setattr(get_settings(), "second_person", "off")  # an operator on their own
    assert go_live.sign_off_problem(req, now) is None
    assert "more than 7 days old" in go_live.sign_off_problem(req, now + timedelta(days=8))
    monkeypatch.setattr(get_settings(), "second_person", "on")  # it stops counting at once
    assert "the person who asked" in go_live.sign_off_problem(req, now)
    req.decided_by = "b"
    assert go_live.sign_off_problem(req, now) is None
    req.decided_at = now - timedelta(days=8)
    assert "more than 7 days old" in go_live.sign_off_problem(req, now)


async def _token(client, make_user, email: str, role: Role) -> tuple[dict[str, str], str]:
    user = await make_user(email, PASSWORD, role)
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}, str(user.id)


async def test_live_mode_needs_the_gate_and_another_persons_sign_off(
    client, make_user, db_session_factory, monkeypatch
):
    monkeypatch.setattr(get_settings(), "orchestrator_mode", "paper")
    admin, _ = await _token(client, make_user, "gl-admin@example.com", Role.SYSTEM_ADMINISTRATOR)
    risk, _ = await _token(client, make_user, "gl-risk@example.com", Role.RISK_MANAGER)
    put = "/api/v1/settings/operating-values/orchestrator_mode"
    refused = await client.put(put, json={"value": "live"}, headers=admin)
    assert refused.status_code == 409 and "Live is not allowed yet" in refused.json()["detail"]
    assert "nobody has asked for the go-live sign-off" in refused.json()["detail"]
    assert (await client.put(put, json={"value": "dry_run"}, headers=admin)).status_code == 200
    early = await client.post("/api/v1/orchestrator/go-live/sign-off", headers=admin)
    assert early.status_code == 409 and "does not pass yet" in early.json()["detail"]

    today = datetime.now(go_live.IST).date()
    await _record(db_session_factory, first=today - timedelta(days=30), before=today)
    monkeypatch.setattr(go_live, "datetime", _Clock)  # the record's "today"
    monkeypatch.setattr(get_settings(), "live_starting_capital", None)
    poor = await client.post("/api/v1/orchestrator/go-live/sign-off", headers=admin)
    assert poor.status_code == 409 and "live starting capital" in poor.json()["detail"]
    state = (await client.get("/api/v1/orchestrator/go-live", headers=risk)).json()
    assert state["eligible"] and state["capital_set"] is False
    monkeypatch.setattr(get_settings(), "live_starting_capital", 500_000.0)
    asked = await client.post("/api/v1/orchestrator/go-live/sign-off", headers=admin)
    assert asked.status_code == 201, asked.text
    assert (
        await client.post("/api/v1/orchestrator/go-live/sign-off", headers=admin)
    ).status_code == 409
    state = (await client.get("/api/v1/orchestrator/go-live", headers=risk)).json()
    assert state["eligible"] and state["sign_off"]["status"] == "pending" and state["capital_set"]
    assert not state["live_allowed"]
    still = await client.put(put, json={"value": "live"}, headers=admin)
    assert "waiting for an administrator or a risk manager" in still.json()["detail"]
    own = await client.post(
        f"/api/v1/approvals/{asked.json()['id']}/decide", json={"approve": True}, headers=admin
    )
    assert own.status_code == 200  # the queue lets it through; the gate does not
    selfish = await client.put(put, json={"value": "live"}, headers=admin)
    assert "approved by the person who asked" in selfish.json()["detail"]
    alone = "/api/v1/settings/operating-values/second_person"
    assert (await client.put(alone, json={"value": "off"}, headers=risk)).status_code == 403
    assert (await client.put(alone, json={"value": "off"}, headers=admin)).status_code == 200
    state = (await client.get("/api/v1/orchestrator/go-live", headers=risk)).json()
    assert state["live_allowed"] and state["second_person"] is False
    assert (await client.delete(alone, headers=admin)).status_code == 200  # back on: not any more
    state = (await client.get("/api/v1/orchestrator/go-live", headers=risk)).json()
    assert not state["live_allowed"] and state["second_person"] is True
    async with db_session_factory() as db:
        row = await db.get(ApprovalRequest, uuid.UUID(asked.json()["id"]))
        row.status, row.decided_by = ApprovalStatus.PENDING, None
        await db.commit()
    ok = await client.post(
        f"/api/v1/approvals/{asked.json()['id']}/decide", json={"approve": True}, headers=risk
    )
    assert ok.status_code == 200
    monkeypatch.setattr(get_settings(), "live_starting_capital", None)
    refused = await client.put(put, json={"value": "live"}, headers=admin)
    assert refused.status_code == 409 and "live starting capital" in refused.json()["detail"]
    monkeypatch.setattr(get_settings(), "live_starting_capital", 500_000.0)
    went = await client.put(put, json={"value": "live"}, headers=admin)
    assert went.status_code == 200 and get_settings().orchestrator_mode == "live"
    async with db_session_factory() as db:
        actions = list((await db.execute(select(AuditLog.action))).scalars())
        decided = (
            await db.execute(select(AuditLog).where(AuditLog.action == "approval.approved"))
        ).scalars()
    assert "orchestrator.go_live_sign_off_requested" in actions
    # the audit log says whether one person did both
    assert [a.details["same_person_asked"] for a in decided] == [True, False]
    ops.apply_value("orchestrator_mode", "paper")


class _Clock(datetime):
    """go_live's "now": the record's dates are relative to the real today."""

    @classmethod
    def now(cls, tz=None):
        return datetime.now(tz)


# ---------------------------------------------------------------- the live kill switch's equity


async def test_the_live_equity_counts_the_orchestrators_live_trades(db_session_factory):
    async with db_session_factory() as db:
        for symbol, status, net in (("A", "closed", -400.0), ("B", "open", None)):
            db.add(OrchestratorTrade(
                id=uuid.uuid4(), day=DAY, mode="live", playbook="orb", symbol=symbol, side="buy",
                quantity=10, entry_at=datetime.now(UTC), entry_price=100.0, stop=99.0,
                target=102.0, flat_by="15:10", status=status, costs=20.0, net_pnl=net,
                details={}, instrument="equity", lot_size=1,
            ))  # fmt: skip
        db.add(OrchestratorTrade(
            id=uuid.uuid4(), day=DAY, mode="paper", playbook="orb", symbol="C", side="buy",
            quantity=10, entry_at=datetime.now(UTC), entry_price=100.0, stop=99.0, target=102.0,
            flat_by="15:10", status="closed", costs=1.0, net_pnl=9_999.0, details={},
            instrument="equity", lot_size=1,
        ))  # fmt: skip
        await db.commit()

        async def quote(symbol):
            return {"B": 103.0}.get(symbol)

        sample = await measure_live_equity(db, starting_capital=100_000.0, quote=quote)
        assert sample.equity == pytest.approx(100_000.0 - 400.0 + (103.0 - 100.0) * 10 - 20.0)
        assert sample.open_positions == 1

        async def none(symbol):
            return None

        blind = await measure_live_equity(db, starting_capital=100_000.0, quote=none)
        assert blind.equity is None and blind.unpriced_positions == 1


# ---------------------------------------------------------------- correlation in the risk gate


async def test_a_stock_moving_with_nifty_is_refused_by_the_gate(
    db_session_factory,
    lenient,  # noqa: F811 - a fixture
):
    past = history(1000.0)
    source = Source({"UPCO": today_bars([1000.0] * 45 + [1001.0] * 10)},
                    {"UPCO": past, "NIFTY": past})  # fmt: skip
    trader = Trader(db_session_factory, mode="paper", run_id=None)
    out = await opened(trader, source, a_signal())
    assert (out[-1].step, out[-1].verdict) == ("risk", "blocked")
    assert "correlation" in out[-1].reason and "exceeds constraint 0.8500" in out[-1].reason
    lenient.orchestrator_max_correlation = 1.0
    other = Trader(db_session_factory, mode="paper", run_id=None)
    out = await opened(other, source, a_signal(when=at(10, 1)))
    assert (out[-1].step, out[-1].verdict) == ("order", "filled")
    lenient.orchestrator_max_correlation = 0.85


# ---------------------------------------------------------------- the money limits, two people


async def test_the_money_limits_change_under_two_people_and_reach_the_engine(
    db_session_factory, monkeypatch
):
    s = get_settings()
    monkeypatch.setattr(s, "orchestrator_max_loss_per_trade", 2_500.0)
    keys = {e.key for e in ops.OPERATING_VALUES}
    for name in ("orchestrator_capital", "orchestrator_max_loss_per_trade",
                 "orchestrator_max_daily_loss", "orchestrator_max_position_pct"):  # fmt: skip
        assert name not in keys
        assert limit_spec(name).setting == name
    async with db_session_factory() as db:
        change = await risk_limits.stage_risk_limit_change(
            db, limit_name="orchestrator_max_loss_per_trade", proposed_value=1_500.0,
            staged_by="a@x", reason="smaller trades",
        )  # fmt: skip
        with pytest.raises(risk_limits.SelfConfirmationNotAllowedError):
            await risk_limits.confirm_risk_limit_change(db, change.id, confirmed_by="a@x")
        await risk_limits.confirm_risk_limit_change(db, change.id, confirmed_by="b@x")
        assert s.orchestrator_max_loss_per_trade == 2_500.0  # not before it is applied
        await risk_limits.apply_risk_limit_change(db, change.id, applied_by="b@x")
    assert s.orchestrator_max_loss_per_trade == 1_500.0
    s.orchestrator_max_loss_per_trade = 2_500.0
    async with db_session_factory() as db:
        assert await risk_limits.apply_stored_limits(db) == ["orchestrator_max_loss_per_trade"]
    assert s.orchestrator_max_loss_per_trade == 1_500.0
    assert risk_limits.set_engine_value("max_drawdown_pct", 20.0) is False


# ---------------------------------------------------------------- the position limit, its ceiling


def test_the_risk_gate_holds_to_the_approved_largest_position_and_never_past_the_ceiling(
    monkeypatch,
):
    s = get_settings()
    for approved, held in ((10.0, 10.0), (20.0, 20.0), (25.0, 25.0), (40.0, 25.0)):
        monkeypatch.setattr(s, "orchestrator_max_position_pct", approved)
        assert regulatory_provider().position_limit_pct("UPCO") == held
        assert Limits.resolve().max_position_pct == held  # the size step holds to the same one
    spec = limit_spec("orchestrator_max_position_pct")
    assert highest_allowed(spec) == 25.0
    monkeypatch.setattr(s, "orchestrator_position_ceiling_pct", 15.0)
    assert highest_allowed(spec) == 15.0
    assert regulatory_provider().position_limit_pct("UPCO") == 15.0
    assert highest_allowed(limit_spec("max_drawdown_pct")) == 100.0


async def test_a_trade_sized_to_an_approved_larger_position_passes_the_risk_gate(
    db_session_factory,
    lenient,  # noqa: F811 - the fixture above
    monkeypatch,
):
    """Found on 2026-12-25, before anyone had raised it: the gate kept its own fixed 10%, so a
    larger approved position would have had every trade sized to it refused."""
    monkeypatch.setattr(lenient, "orchestrator_max_position_pct", 20.0)
    trader = Trader(db_session_factory, mode="paper", run_id=None)  # the real risk gate
    out = await opened(trader, upco_source([1001.0] * 30), a_signal())
    size = next(d for d in out if d.step == "size")
    assert (size.details["quantity"], size.details["bound_by"]) == (100, "position cap")
    assert (out[-1].step, out[-1].verdict) == ("order", "filled")
