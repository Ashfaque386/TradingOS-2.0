"""Removing old Agent Gateway config versions (src.gateway.history): the repeats of the version
before them in one go, or one old version; never the one in force; each audited."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from src.api.routes import gateway as gateway_routes
from src.api.routes.agents import _config_path
from src.core.config import get_settings
from src.core.roles import Role
from src.gateway.apply import apply_config_text
from src.gateway.history import repeat_ids
from src.gateway.state import get_state
from src.main import app
from src.models.agent_config_version import AgentConfigVersion
from src.models.audit_log import AuditLog

URL = "/api/v1/gateway/config/versions"


@pytest.fixture
def config_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    path = tmp_path / "gateway.json"
    path.write_text(Path(get_settings().agent_gateway_config_path).read_text("utf-8"), "utf-8")
    app.dependency_overrides[_config_path] = lambda: path
    monkeypatch.setattr(gateway_routes, "_config_path", lambda: path)
    yield path
    app.dependency_overrides.pop(_config_path, None)


async def _token(client: AsyncClient, make_user, email: str, role: Role) -> dict[str, str]:
    await make_user(email, "supersecret1", role)
    resp = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "supersecret1"}
    )
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _texts(base: str) -> tuple[str, str]:
    """Two texts that both apply: the file's own, and the same with a blank line added."""
    return base, base.rstrip() + "\n\n"  # a different text, the same config


async def _history(db_session_factory, base: str) -> list[int]:
    """A, A, A, B, B, A applied in turn (the source 'hot-reload' writes a row each time)."""
    a, b = _texts(base)
    ids = []
    async with db_session_factory() as db:
        for text in (a, a, a, b, b, a):
            result = await apply_config_text(db, text, source="hot-reload")
            ids.append(result.version_id)
    return ids


def test_a_repeat_is_a_version_the_same_as_the_one_before_it_never_the_one_in_force():
    rows = [(1, "a"), (2, "a"), (3, "a"), (4, "b"), (5, "b"), (6, "a"), (7, "a")]
    assert repeat_ids(rows, keep=7) == [2, 3, 5]
    assert repeat_ids(rows, keep=None) == [2, 3, 5, 7]
    assert repeat_ids([(1, "a"), (2, "b")], keep=2) == []


async def test_the_list_says_what_each_repeat_repeats_and_removing_them_keeps_every_change(
    client, make_user, db_session_factory, config_path
):
    v = await _history(db_session_factory, config_path.read_text("utf-8"))
    headers = await _token(client, make_user, "hist-admin@example.com", Role.SYSTEM_ADMINISTRATOR)

    listed = (await client.get(URL, headers=headers)).json()
    assert [x["id"] for x in listed] == list(reversed(v))  # newest first
    same = {x["id"]: x["same_as"] for x in listed}
    assert [same[i] for i in v] == [None, v[0], v[0], None, v[3], None]

    resp = await client.post(f"{URL}/remove-repeats", headers=headers)
    assert resp.status_code == 200 and resp.json() == {"removed": 3}
    after = [x["id"] for x in (await client.get(URL, headers=headers)).json()]
    assert after == [v[5], v[3], v[0]]
    assert get_state().get_version_id() == v[5]

    again = await client.post(f"{URL}/remove-repeats", headers=headers)
    assert again.json() == {"removed": 0}
    async with db_session_factory() as db:
        audits = (
            (
                await db.execute(
                    select(AuditLog).where(
                        AuditLog.action == "agent_gateway.config_history_repeats_removed"
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(audits) == 1 and audits[0].details["removed"] == 3


async def test_the_version_in_force_stays_even_when_it_repeats_the_one_before(
    client, make_user, db_session_factory, config_path
):
    base = config_path.read_text("utf-8")
    async with db_session_factory() as db:
        first = (await apply_config_text(db, base, source="hot-reload")).version_id
        current = (await apply_config_text(db, base, source="hot-reload")).version_id
    headers = await _token(client, make_user, "hist-admin2@example.com", Role.SYSTEM_ADMINISTRATOR)
    resp = await client.post(f"{URL}/remove-repeats", headers=headers)
    assert resp.json() == {"removed": 0}
    async with db_session_factory() as db:
        assert await db.get(AgentConfigVersion, first) is not None
        assert await db.get(AgentConfigVersion, current) is not None


async def test_deleting_a_version_twice_is_a_404_the_second_time(
    client, make_user, db_session_factory, config_path
):
    v = await _history(db_session_factory, config_path.read_text("utf-8"))
    headers = await _token(client, make_user, "hist-admin3@example.com", Role.SYSTEM_ADMINISTRATOR)

    first = await client.delete(f"{URL}/{v[3]}", headers=headers)
    assert first.status_code == 200 and first.json() == {"removed": 1}
    second = await client.delete(f"{URL}/{v[3]}", headers=headers)
    assert second.status_code == 404
    in_force = await client.delete(f"{URL}/{v[5]}", headers=headers)
    assert in_force.status_code == 409 and "in force" in in_force.json()["detail"]
    async with db_session_factory() as db:
        deleted = (
            (
                await db.execute(
                    select(AuditLog).where(
                        AuditLog.action == "agent_gateway.config_version_deleted"
                    )
                )
            )
            .scalars()
            .all()
        )
    assert [a.entity_id for a in deleted] == [str(v[3])]

    rolled = await client.post(f"{URL}/{v[0]}/rollback", headers=headers)  # a kept one still works
    assert rolled.status_code == 200, rolled.text


async def test_only_an_administrator_may_remove_history(
    client, make_user, db_session_factory, config_path
):
    v = await _history(db_session_factory, config_path.read_text("utf-8"))
    headers = await _token(client, make_user, "hist-auditor@example.com", Role.READ_ONLY_AUDITOR)
    assert (await client.post(f"{URL}/remove-repeats", headers=headers)).status_code == 403
    assert (await client.delete(f"{URL}/{v[1]}", headers=headers)).status_code == 403
    assert (await client.get(URL, headers=headers)).status_code == 200
