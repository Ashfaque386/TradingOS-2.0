"""Agent roster API routes (Build Spec §7.1-§7.2): the agents, their identity and settings, their
prompt versions, and what each did: heartbeat self-checks and its decisions in the
orchestrator's log (the agents work for the orchestrator; the older LangGraph strategy pipeline
went in December 2026).

Identity editing and prompt-version history are a thin HTTP front for
`src.gateway.service.set_identity` and `src.orchestration.prompt_versions`: a write here goes
through the same validate-write-apply pipeline (atomic file write, schema validation, DB sync,
audit row) `tradingos-cli` goes through, never a new mutation path.
"""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import structlog
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.agents.data_sources import agents_without_data
from src.agents.narration import DecisionFact, HeartbeatFact, NarrationFacts, narrate
from src.agents.roster import DAILY_TASKS, capabilities_for
from src.agents.skill_catalog import build_catalog
from src.agents.tools.registry import SKILLS
from src.api.gateway_http import api_source, config_version_from_if_match, gateway_edit_error
from src.api.routes.gateway import ApplyResultResponse
from src.api.schemas import (
    AgentActivityResponse,
    AgentDecisionEntryResponse,
    AgentHeartbeatEntryResponse,
    AgentNarrationResponse,
    AgentSummaryResponse,
    CreatePromptVersionRequest,
    NarrationLineResponse,
    PromptVersionResponse,
    SetAgentIdentityRequest,
    SkillCatalogEntryResponse,
    UpdateAgentSettingsRequest,
    UpdateAgentSettingsResponse,
)
from src.core.config import get_settings
from src.core.db import get_db
from src.core.rbac import Role, register_policy, require_role
from src.gateway.edits import AgentSettingsPatch, EditRefused
from src.gateway.loader import ConfigLoadError
from src.gateway.roster import ROSTER, ROSTER_BY_ID
from src.gateway.service import (
    ServiceError,
    StaleConfigError,
    set_identity,
    update_agent_settings,
)
from src.gateway.state import get_state
from src.models.heartbeat_log import HeartbeatLog
from src.models.orchestrator_decision import OrchestratorDecision
from src.models.prompt_version import PromptVersion
from src.models.user import User
from src.orchestration.prompt_versions import (
    NoSuchPromptVersionError,
    PromptVersionAlreadyActiveError,
    activate_prompt_version,
    create_prompt_version,
)

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/agents", tags=["agents"])

_WRITE_ROLES = [Role.SYSTEM_ADMINISTRATOR]

register_policy("GET", "/api/v1/agents", roles=list(Role))
register_policy("PUT", "/api/v1/agents/{agent_id}/identity", roles=_WRITE_ROLES)
register_policy("PATCH", "/api/v1/agents/{agent_id}", roles=_WRITE_ROLES)
register_policy("GET", "/api/v1/agents/skills", roles=list(Role))
register_policy("GET", "/api/v1/agents/{agent_id}/narration", roles=list(Role))
register_policy("GET", "/api/v1/agents/{agent_id}/activity", roles=list(Role))
register_policy("GET", "/api/v1/agents/{agent_id}/prompt-versions", roles=list(Role))
register_policy("POST", "/api/v1/agents/{agent_id}/prompt-versions", roles=_WRITE_ROLES)
register_policy(
    "POST", "/api/v1/agents/{agent_id}/prompt-versions/{version_id}/activate", roles=_WRITE_ROLES
)


def _config_path() -> Path:
    return Path(get_settings().agent_gateway_config_path)


def _require_roster_agent_or_404(agent_id: str) -> None:
    if agent_id not in ROSTER_BY_ID:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown agent id: {agent_id!r}")


def _prompt_version_response(row: PromptVersion) -> PromptVersionResponse:
    return PromptVersionResponse(
        id=row.id,
        agent_id=row.agent_id,
        version_number=row.version_number,
        content=row.content,
        status=row.status.value,
        diff_from_previous=row.diff_from_previous,
        created_by=row.created_by,
        created_at=row.created_at.isoformat(),
        activated_at=row.activated_at.isoformat() if row.activated_at else None,
    )


async def _worked_today(db: AsyncSession) -> dict[str, int]:
    """Each agent's lines in today's (IST) decision log, replays left out."""
    from datetime import datetime

    from sqlalchemy import func, select

    from src.engine.paper_trading.market_hours import IST
    from src.models.orchestrator_decision import OrchestratorDecision

    rows = await db.execute(
        select(OrchestratorDecision.agent, func.count())
        .where(
            OrchestratorDecision.day == datetime.now(IST).date(),
            OrchestratorDecision.mode != "replay",
            OrchestratorDecision.agent.is_not(None),
        )
        .group_by(OrchestratorDecision.agent)
    )
    return {str(agent): int(n) for agent, n in rows.all()}


@router.get("")
async def list_agents_endpoint(
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> list[AgentSummaryResponse]:
    without_data = await agents_without_data(db)
    worked = await _worked_today(db)
    effective_by_id = get_state().get_all_effective_agents()
    version_id = get_state().get_version_id()
    result = []
    for agent in ROSTER:
        effective = effective_by_id.get(agent.agent_id)
        result.append(
            AgentSummaryResponse(
                agent_id=agent.agent_id,
                display_name=agent.display_name,
                department=agent.department.value,
                can_disable=agent.can_disable,
                enabled=effective.enabled if effective else True,
                capabilities=sorted(capabilities_for(agent.agent_id)),
                skills=sorted(effective.skills) if effective else [],
                heartbeat_enabled=effective.heartbeat_enabled if effective else False,
                identity_name=effective.identity_name if effective else agent.display_name,
                emoji=effective.emoji if effective else None,
                avatar=effective.avatar if effective else None,
                theme=effective.theme if effective else None,
                voice=effective.voice if effective else None,
                has_data_source=agent.agent_id not in without_data,
                daily_task=DAILY_TASKS.get(agent.agent_id),
                worked_today=worked.get(agent.agent_id, 0),
                config_version_id=version_id,
            )
        )
    return result


@router.get("/skills")
async def skill_catalog_endpoint(
    _current_user: User = Depends(require_role),
) -> list[SkillCatalogEntryResponse]:
    """The skills the app ships with, whether each does anything yet, and which agents hold it. The
    fixed set an agent can be granted: there is no way to add one, so a grant is a choice from this
    list, not a typed id."""
    return [
        SkillCatalogEntryResponse(
            skill_id=entry.info.skill_id,
            summary=entry.info.summary,
            effect=entry.info.effect,
            working=entry.info.working,
            granted_to=list(entry.granted_to),
        )
        for entry in build_catalog(get_state().get_all_effective_agents())
    ]


@router.put("/{agent_id}/identity")
async def set_agent_identity_endpoint(
    agent_id: str,
    body: SetAgentIdentityRequest,
    current_user: User = Depends(require_role),
    version: int = Depends(config_version_from_if_match),
    db: AsyncSession = Depends(get_db),
    config_path: Path = Depends(_config_path),
) -> ApplyResultResponse:
    """Saves an agent's identity on the config version the editor read (a config that has moved on
    is a 409). The audit trail names the person, `api:<email>`; it used to say `cli`."""
    source, actor = api_source(current_user.email)
    try:
        result = await set_identity(
            db,
            config_path,
            agent_id,
            name=body.name,
            emoji=body.emoji,
            avatar=body.avatar,
            theme=body.theme,
            voice=body.voice,
            source=source,
            actor=actor,
            expected_version=version,
        )
    except (ServiceError, StaleConfigError, ConfigLoadError) as exc:
        raise gateway_edit_error(exc) from exc
    return ApplyResultResponse(
        status=result.status.value, version_id=result.version_id, errors=result.errors
    )


@router.patch("/{agent_id}")
async def update_agent_settings_endpoint(
    agent_id: str,
    body: UpdateAgentSettingsRequest,
    current_user: User = Depends(require_role),
    version: int = Depends(config_version_from_if_match),
    db: AsyncSession = Depends(get_db),
    config_path: Path = Depends(_config_path),
) -> UpdateAgentSettingsResponse:
    """Changes one agent's settings (switched on or off, heartbeat, skills) and nothing else in the
    config. The edit is made on the server, on the config version the editor read: the console used
    to fetch the whole config, change a piece and write the whole config back, so two editors
    overwrote each other. A skill must be one the app ships with; a request that changes nothing is
    refused, so it does not write a version and an audit row for something that did not happen."""
    patch = AgentSettingsPatch(
        enabled=body.enabled,
        heartbeat_enabled=body.heartbeat_enabled,
        heartbeat_interval_minutes=body.heartbeat_interval_minutes,
        skills=tuple(body.skills) if body.skills is not None else None,
    )
    source, actor = api_source(current_user.email)
    try:
        result, changed = await update_agent_settings(
            db,
            config_path,
            agent_id,
            patch,
            known_skills=SKILLS.keys(),
            source=source,
            actor=actor,
            expected_version=version,
        )
    except (EditRefused, StaleConfigError, ConfigLoadError) as exc:
        raise gateway_edit_error(exc) from exc
    if result.status.value != "active":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "; ".join(result.errors))
    return UpdateAgentSettingsResponse(
        status=result.status.value,
        version_id=result.version_id,
        errors=result.errors,
        changed=changed,
    )


async def _recent_activity(
    db: AsyncSession, agent_id: str
) -> tuple[list[HeartbeatLog], list[OrchestratorDecision]]:
    """The agent's last 20 heartbeat self-checks and its last 20 decisions in the orchestrator's
    log over the past week (replays left out), newest first: what the activity tab lists and what
    the narration is told."""
    heartbeat_rows = list(
        (
            await db.execute(
                select(HeartbeatLog)
                .where(HeartbeatLog.agent_id == agent_id)
                .order_by(HeartbeatLog.checked_at.desc())
                .limit(20)
            )
        )
        .scalars()
        .all()
    )
    decision_rows = list(
        (
            await db.execute(
                select(OrchestratorDecision)
                .where(
                    OrchestratorDecision.agent == agent_id,
                    OrchestratorDecision.mode != "replay",
                    OrchestratorDecision.at >= datetime.now(UTC) - timedelta(days=7),
                )
                .order_by(OrchestratorDecision.at.desc())
                .limit(20)
            )
        )
        .scalars()
        .all()
    )
    return heartbeat_rows, decision_rows


@router.get("/{agent_id}/narration")
async def agent_narration_endpoint(
    agent_id: str,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> AgentNarrationResponse:
    """What this agent is doing, in plain sentences, from its settings, heartbeat self-checks and
    decisions, with what is missing said as plainly as what is there (src.agents.narration)."""
    _require_roster_agent_or_404(agent_id)
    roster_agent = ROSTER_BY_ID[agent_id]
    effective = get_state().get_effective_agent(agent_id)
    heartbeat_rows, decision_rows = await _recent_activity(db, agent_id)
    now = datetime.now(UTC)
    lines = narrate(
        NarrationFacts(
            display_name=effective.identity_name if effective else roster_agent.display_name,
            enabled=effective.enabled if effective else True,
            can_disable=roster_agent.can_disable,
            heartbeat_enabled=effective.heartbeat_enabled if effective else False,
            skills=tuple(sorted(effective.skills)) if effective else (),
            has_data_source=agent_id not in await agents_without_data(db),
            heartbeats=[HeartbeatFact(row.status.value, row.checked_at) for row in heartbeat_rows],
            decisions=[
                DecisionFact(row.step, row.verdict, row.reason, row.at) for row in decision_rows
            ],
            now=now,
        )
    )
    return AgentNarrationResponse(
        agent_id=agent_id,
        as_of=now.isoformat(),
        lines=[NarrationLineResponse(kind=line.kind, text=line.text) for line in lines],
    )


@router.get("/{agent_id}/activity")
async def agent_activity_endpoint(
    agent_id: str,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> AgentActivityResponse:
    """The agent's heartbeat self-checks (src.agents.heartbeat, empty when its heartbeat is off) and
    its latest decisions in the orchestrator's log, the one record of what each agent decided."""
    _require_roster_agent_or_404(agent_id)
    heartbeat_rows, decision_rows = await _recent_activity(db, agent_id)

    return AgentActivityResponse(
        agent_id=agent_id,
        heartbeats=[
            AgentHeartbeatEntryResponse(
                status=row.status.value,
                details=row.details,
                checked_at=row.checked_at.isoformat(),
            )
            for row in heartbeat_rows
        ],
        decisions=[
            AgentDecisionEntryResponse(
                step=row.step,
                verdict=row.verdict,
                symbol=row.symbol,
                reason=row.reason,
                mode=row.mode,
                at=row.at.isoformat(),
            )
            for row in decision_rows
        ],
    )


@router.get("/{agent_id}/prompt-versions")
async def list_prompt_versions_endpoint(
    agent_id: str,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> list[PromptVersionResponse]:
    _require_roster_agent_or_404(agent_id)
    result = await db.execute(
        select(PromptVersion)
        .where(PromptVersion.agent_id == agent_id)
        .order_by(PromptVersion.version_number.desc())
    )
    return [_prompt_version_response(row) for row in result.scalars().all()]


@router.post("/{agent_id}/prompt-versions", status_code=status.HTTP_201_CREATED)
async def create_prompt_version_endpoint(
    agent_id: str,
    body: CreatePromptVersionRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role),
) -> PromptVersionResponse:
    _require_roster_agent_or_404(agent_id)
    version = await create_prompt_version(
        db, agent_id=agent_id, content=body.content, created_by=current_user.email
    )
    return _prompt_version_response(version)


@router.post("/{agent_id}/prompt-versions/{version_id}/activate")
async def activate_prompt_version_endpoint(
    agent_id: str,
    version_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role),
) -> PromptVersionResponse:
    _require_roster_agent_or_404(agent_id)
    try:
        version = await activate_prompt_version(
            db, agent_id=agent_id, version_id=version_id, actor=current_user.email
        )
    except NoSuchPromptVersionError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except PromptVersionAlreadyActiveError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return _prompt_version_response(version)
