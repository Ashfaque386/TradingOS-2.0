"""Settings > Operating values: values the operator sets in the app instead of `.env`.

A saved value replaces the environment's (or the code's) for the field at once and from every
startup on; restoring it puts that default back. Each change is audited with what it was before.
"""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from src.core import operator_settings as ops
from src.core.config import Settings, get_settings
from src.core.roles import Role
from src.models.audit_log import AuditLog
from src.models.operator_setting import OperatorSetting
from src.models.user import User

ADMIN = "ops-admin@example.com"
PM = "ops-pm@example.com"
PASSWORD = "supersecret1"
BASE = "/api/v1/settings/operating-values"


async def _token(client: AsyncClient, email: str) -> dict[str, str]:
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture
async def admin(client: AsyncClient, make_user) -> dict[str, str]:
    await make_user(ADMIN, PASSWORD, Role.SYSTEM_ADMINISTRATOR)
    return await _token(client, ADMIN)


@pytest.fixture
async def pm(client: AsyncClient, make_user) -> dict[str, str]:
    await make_user(PM, PASSWORD, Role.PORTFOLIO_MANAGER)
    return await _token(client, PM)


async def _audit(db_session_factory, action: str) -> list[AuditLog]:
    async with db_session_factory() as db:
        rows = await db.execute(select(AuditLog).where(AuditLog.action == action))
        return list(rows.scalars().all())


async def _audit_count(db_session_factory) -> int:
    async with db_session_factory() as db:
        return len((await db.execute(select(AuditLog.sequence))).all())


# ---- the registry ----


def test_every_operating_value_is_a_real_settings_field_on_a_known_page():
    fields = Settings.model_fields
    for entry in ops.OPERATING_VALUES:
        assert entry.key in fields, entry.key
        assert entry.page in ops.SETTINGS_PAGES and entry.heading, entry.key
        assert entry.kind != "choice" or entry.choices
    assert len({entry.key for entry in ops.OPERATING_VALUES}) == len(ops.OPERATING_VALUES)


def test_every_value_is_said_in_plain_words():
    for entry in ops.OPERATING_VALUES:
        # One line of help, and a name for each choice that is not simply on or off.
        assert 0 < len(entry.help) <= 170, entry.key
        assert entry.help.endswith("."), entry.key
        if entry.kind == "choice" and set(entry.choices) != {"on", "off"}:
            assert len(entry.choice_labels) == len(entry.choices), entry.key
        else:
            assert entry.choice_labels == (), entry.key


def test_every_default_the_code_ships_is_a_value_its_own_entry_accepts():
    # Otherwise "Restore default" would put back a value Settings refuses to save.
    defaults = Settings.model_fields
    for entry in ops.OPERATING_VALUES:
        assert ops.validate(entry.key, defaults[entry.key].default) == defaults[entry.key].default


@pytest.mark.parametrize(
    ("key", "raw", "expected"),
    [
        ("live_starting_capital", 250000, 250000.0),
        ("live_starting_capital", None, None),
        ("live_starting_capital", "  ", None),
        ("paper_options_min_days_to_expiry", 5.0, 5),
        ("paper_options_min_days_to_expiry", "4", 4),
        ("orchestrator_instrument", "futures", "futures"),
        ("orchestrator_min_expected_r", None, None),
        ("orchestrator_min_expected_r", "0.1", 0.1),
        ("orchestrator_max_cost_r", 0.25, 0.25),
        ("orchestrator_index_instrument", "futures", "futures"),
        ("orchestrator_index_instrument", "fits", "fits"),
        ("orchestrator_index_min_expected_r", None, None),
        ("orchestrator_index_min_expected_r", 0, 0.0),
        ("risk_free_rate", 0.065, 0.065),
        ("paper_quote_max_exchange_age_seconds", 0, 0.0),
    ],
)
def test_validate_takes_the_values_each_setting_allows(key: str, raw: Any, expected: Any):
    value = ops.validate(key, raw)
    assert value == expected
    assert type(value) is type(expected)


@pytest.mark.parametrize(
    ("key", "raw", "words"),
    [
        ("paper_quote_max_exchange_age_seconds", None, "needs a value"),
        ("paper_options_min_days_to_expiry", 2.5, "whole number"),
        ("paper_options_min_days_to_expiry", 61, "from 0 to 60 days"),
        ("live_starting_capital", 0, "from 1 to"),
        ("login_max_failed_attempts", True, "must be a number"),
        ("paper_quote_max_exchange_age_seconds", "soon", "must be a number"),
        ("paper_quote_max_exchange_age_seconds", float("nan"), "must be a number"),
        ("orchestrator_instrument", "nrml", "one of cash, futures, options"),
        ("orchestrator_max_cost_r", 0, "from 0.01 to"),
        ("orchestrator_index_instrument", "cash", "one of skip, fits, futures, options"),
    ],
)
def test_validate_refuses_other_values_in_words(key: str, raw: Any, words: str):
    with pytest.raises(ops.OperatingValueRefused, match=words):
        ops.validate(key, raw)


def test_validate_raises_key_error_for_a_field_that_is_not_an_operating_value():
    with pytest.raises(KeyError):
        ops.validate("database_url", "postgresql://elsewhere")


def test_stored_values_are_applied_and_one_no_longer_valid_is_skipped():
    settings = get_settings()
    default_roll = settings.paper_options_min_days_to_expiry

    applied = ops.apply_rows(
        {
            "orchestrator_instrument": "futures",
            "paper_options_min_days_to_expiry": 999,  # outside today's limits
            "a_key_since_removed": 1,
        }
    )

    assert applied == ["orchestrator_instrument"]
    assert settings.orchestrator_instrument == "futures"
    assert settings.paper_options_min_days_to_expiry == default_roll
    assert ops.default_of("orchestrator_instrument") == "cash"


# ---- the routes ----


async def test_every_role_reads_the_values_with_their_defaults(client, pm):
    resp = await client.get(BASE, headers=pm)

    assert resp.status_code == 200
    by_key = {v["key"]: v for v in resp.json()["values"]}
    assert set(by_key) == {entry.key for entry in ops.OPERATING_VALUES}
    capital = by_key["live_starting_capital"]
    assert capital["value"] is None and capital["overridden"] is False
    assert (capital["page"], capital["heading"]) == ("trading-desk", "Paper or live")
    assert capital["nullable"] is True and capital["advanced"] is False
    assert by_key["orchestrator_mode"]["choice_labels"] == ["Paper", "Dry run", "Live"]
    roll = by_key["paper_options_min_days_to_expiry"]
    assert roll["value"] == roll["default"] == get_settings().paper_options_min_days_to_expiry
    assert roll["unit"] == "days" and roll["minimum"] == 0 and roll["maximum"] == 60


async def test_saving_a_value_applies_it_at_once_keeps_it_and_audits_old_and_new(
    client, admin, db_session_factory
):
    resp = await client.put(f"{BASE}/live_starting_capital", json={"value": 500000}, headers=admin)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["value"] == 500000.0 and body["default"] is None
    assert body["overridden"] is True and body["updated_by"] == ADMIN
    assert get_settings().live_starting_capital == 500000.0
    async with db_session_factory() as db:
        row = await db.get(OperatorSetting, "live_starting_capital")
        assert row is not None and row.value == 500000.0
    [entry] = await _audit(db_session_factory, "operator_setting.changed")
    assert entry.actor == ADMIN and entry.entity_id == "live_starting_capital"
    assert entry.details == {"old": None, "new": 500000.0}


async def test_saving_again_replaces_the_stored_value(client, admin, db_session_factory):
    await client.put(
        f"{BASE}/paper_quote_max_exchange_age_seconds", json={"value": 90}, headers=admin
    )
    resp = await client.put(
        f"{BASE}/paper_quote_max_exchange_age_seconds", json={"value": 60}, headers=admin
    )

    assert resp.json()["value"] == 60.0
    assert get_settings().paper_quote_max_exchange_age_seconds == 60.0
    async with db_session_factory() as db:
        rows = (await db.execute(select(OperatorSetting))).scalars().all()
        assert [(r.key, r.value) for r in rows] == [("paper_quote_max_exchange_age_seconds", 60.0)]


async def test_restoring_puts_the_default_back_and_forgets_the_saved_value(
    client, admin, db_session_factory
):
    default = get_settings().backup_stale_after_hours
    await client.put(f"{BASE}/backup_stale_after_hours", json={"value": 12}, headers=admin)
    assert get_settings().backup_stale_after_hours == 12.0

    resp = await client.delete(f"{BASE}/backup_stale_after_hours", headers=admin)

    assert resp.status_code == 200
    assert resp.json()["value"] == default and resp.json()["overridden"] is False
    assert get_settings().backup_stale_after_hours == default
    async with db_session_factory() as db:
        assert await db.get(OperatorSetting, "backup_stale_after_hours") is None
    [entry] = await _audit(db_session_factory, "operator_setting.restored")
    assert entry.details == {"old": 12.0, "new": default}


async def test_restoring_a_value_that_was_never_changed_is_a_409_and_not_audited(
    client, admin, db_session_factory
):
    before = await _audit_count(db_session_factory)

    resp = await client.delete(f"{BASE}/paper_options_min_days_to_expiry", headers=admin)

    assert resp.status_code == 409
    assert "already on its default" in resp.json()["detail"]
    assert await _audit_count(db_session_factory) == before


async def test_a_value_outside_its_limits_is_refused_in_words_and_changes_nothing(
    client, admin, db_session_factory
):
    before = get_settings().login_lockout_minutes

    resp = await client.put(f"{BASE}/login_lockout_minutes", json={"value": 0}, headers=admin)

    assert resp.status_code == 422
    assert resp.json()["detail"] == "Account locked for: must be from 1 to 1440 minutes."
    assert get_settings().login_lockout_minutes == before
    assert await _audit(db_session_factory, "operator_setting.changed") == []


async def test_a_setting_that_is_not_an_operating_value_is_a_404(client, admin):
    resp = await client.put(f"{BASE}/database_url", json={"value": "x"}, headers=admin)

    assert resp.status_code == 404
    assert get_settings().database_url != "x"


async def test_only_a_system_administrator_changes_a_value(client, pm):
    put = await client.put(
        f"{BASE}/paper_options_min_days_to_expiry", json={"value": 2}, headers=pm
    )
    delete = await client.delete(f"{BASE}/paper_options_min_days_to_expiry", headers=pm)

    assert put.status_code == 403 and delete.status_code == 403
    assert get_settings().paper_options_min_days_to_expiry == 3


async def test_a_lowered_lockout_limit_locks_an_account_sooner_through_the_real_sign_in(
    client, admin, make_user, db_session_factory
):
    await make_user("lock-me@example.com", PASSWORD, Role.PORTFOLIO_MANAGER)
    resp = await client.put(f"{BASE}/login_max_failed_attempts", json={"value": 2}, headers=admin)
    assert resp.status_code == 200

    for _ in range(2):
        await client.post(
            "/api/v1/auth/login", json={"email": "lock-me@example.com", "password": "wrong-one"}
        )

    async with db_session_factory() as db:
        user = (
            await db.execute(select(User).where(User.email == "lock-me@example.com"))
        ).scalar_one()
        assert user.locked_until is not None


async def test_values_saved_before_a_restart_are_applied_at_startup(
    client, admin, db_session_factory
):
    await client.put(f"{BASE}/orchestrator_instrument", json={"value": "futures"}, headers=admin)
    # A restart: the process starts again on the default, then applies what is stored.
    get_settings().orchestrator_instrument = "cash"

    applied = await ops.apply_stored(db_session_factory)

    assert applied == ["orchestrator_instrument"]
    assert get_settings().orchestrator_instrument == "futures"
