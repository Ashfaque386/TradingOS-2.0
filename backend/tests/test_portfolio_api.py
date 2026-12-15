"""Portfolio API tests: the summary and risk metrics, from the orchestrator's trades, are readable
by every role and need a sign-in (their figures are tested in tests/test_orchestrator_stage_c.py).
"""

from httpx import AsyncClient

from src.core.roles import Role


async def _login(client: AsyncClient, email: str, password: str) -> str:
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return resp.json()["access_token"]


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def test_portfolio_summary_readable_by_every_role(client: AsyncClient, make_user):
    for i, role in enumerate(
        [
            Role.SYSTEM_ADMINISTRATOR,
            Role.PORTFOLIO_MANAGER,
            Role.RISK_MANAGER,
            Role.READ_ONLY_AUDITOR,
        ]
    ):
        email = f"pf-summary-role-{i}@example.com"
        await make_user(email, "supersecret1", role)
        token = await _login(client, email, "supersecret1")
        resp = await client.get("/api/v1/portfolio/summary", headers=_auth(token))
        assert resp.status_code == 200, f"role {role} was denied summary access"


async def test_risk_metrics_readable_by_every_role(client: AsyncClient, make_user):
    for i, role in enumerate(
        [
            Role.SYSTEM_ADMINISTRATOR,
            Role.PORTFOLIO_MANAGER,
            Role.RISK_MANAGER,
            Role.READ_ONLY_AUDITOR,
        ]
    ):
        email = f"pf-risk-role-{i}@example.com"
        await make_user(email, "supersecret1", role)
        token = await _login(client, email, "supersecret1")
        resp = await client.get("/api/v1/portfolio/risk-metrics", headers=_auth(token))
        assert resp.status_code == 200, f"role {role} was denied risk-metrics access"


async def test_risk_metrics_requires_authentication(client: AsyncClient):
    resp = await client.get("/api/v1/portfolio/risk-metrics")
    assert resp.status_code in (401, 403)
