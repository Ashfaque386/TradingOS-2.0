"""Agent Gateway config REST API (Build Spec §6, Phase 13 frontend
wiring): the Settings page's "Agent Gateway Config" section had no HTTP
surface at all before this phase -- only a CLI (`tradingos-cli`) and the
file-watcher hot-reload existed. This is a thin HTTP front for the exact
same `src.gateway.service`/`apply` functions the CLI already calls, not a
new mutation path: a PUT here goes through the identical
validate-write-apply pipeline (atomic file write, then
`apply_config_text`'s schema validation + DB sync + audit row) a hand
edit or `tradingos-cli config apply` already goes through, so it can
never bypass validation or skip the audit trail.

`riskThresholdRefs` (`infra.riskThresholdRefs`) is deliberately read-only
here, matching `TradingOSConfig`'s own module docstring: those two values
are pointers into the real dual-control risk-limits flow
(`src/api/routes/risk_limits.py`), not settable directly through this
config -- a `PUT` payload's `infra.riskThresholdRefs` is accepted (the
schema requires the field to be present) but changing it here has no
special effect beyond being part of the applied config text; the actual
enforced threshold always comes from `src.orchestration.risk_limits`.
"""

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.gateway_http import api_source, config_version_from_if_match, gateway_edit_error
from src.api.schemas import UpdateLlmProviderOrderRequest
from src.core.config import get_settings
from src.core.db import get_db
from src.core.rbac import Role, register_policy, require_role
from src.gateway.edits import EditRefused
from src.gateway.history import VersionInForce, VersionNotFound, delete_version, remove_repeats
from src.gateway.loader import ConfigLoadError, parse_config_text, validate_config_dict
from src.gateway.service import (
    ServiceError,
    StaleConfigError,
    put_config,
    rollback_config,
    update_provider_order,
)
from src.gateway.state import get_state
from src.models.agent_config_version import AgentConfigVersion
from src.models.user import User

router = APIRouter(prefix="/gateway", tags=["gateway"])

_WRITE_ROLES = [Role.SYSTEM_ADMINISTRATOR]

register_policy("GET", "/api/v1/gateway/config", roles=list(Role))
register_policy("PUT", "/api/v1/gateway/config", roles=_WRITE_ROLES)
register_policy("PUT", "/api/v1/gateway/llm-provider-order", roles=_WRITE_ROLES)
register_policy("POST", "/api/v1/gateway/config/validate", roles=_WRITE_ROLES)
register_policy("GET", "/api/v1/gateway/config/versions", roles=list(Role))
register_policy("POST", "/api/v1/gateway/config/versions/{version_id}/rollback", roles=_WRITE_ROLES)
register_policy("POST", "/api/v1/gateway/config/versions/remove-repeats", roles=_WRITE_ROLES)
register_policy("DELETE", "/api/v1/gateway/config/versions/{version_id}", roles=_WRITE_ROLES)


def _config_path() -> Path:
    return Path(get_settings().agent_gateway_config_path)


class GatewayConfigResponse(BaseModel):
    raw_text: str
    parsed: dict[str, Any]
    version_id: int | None


class WriteGatewayConfigRequest(BaseModel):
    raw_text: str


class ValidateGatewayConfigRequest(BaseModel):
    raw_text: str


class ValidateGatewayConfigResponse(BaseModel):
    ok: bool
    errors: list[str]


class ApplyResultResponse(BaseModel):
    status: str
    version_id: int
    errors: list[str]


class ConfigVersionSummaryResponse(BaseModel):
    id: int
    status: str
    source: str
    created_at: str
    validation_errors: list[Any] | None
    # The version this one repeats word for word (the first of its run), or None: a repeat can be
    # removed with no loss (POST .../remove-repeats).
    same_as: int | None = None


class RemovedVersionsResponse(BaseModel):
    removed: int


@router.get("/config")
async def get_gateway_config_endpoint(
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> GatewayConfigResponse:
    """Serves the last-known-good config from `GatewayState` (Build Spec
    §6.2) -- the same in-memory holder every agent-facing call site
    reads -- never by re-reading the file straight off disk. A hot-reload
    watcher or a hand-edit can leave the on-disk file transiently (or
    indefinitely, if nobody fixes it) invalid; this endpoint is exactly
    what an operator opens to confirm the app is still fine regardless,
    so it must reflect the truth `GatewayState` already guarantees, not
    fail alongside a broken file it was never running on in the first
    place.
    """
    version_id = get_state().get_version_id()
    config = get_state().get_config()
    if config is None or version_id is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="no Agent Gateway config has been applied yet",
        )
    version = await db.get(AgentConfigVersion, version_id)
    return GatewayConfigResponse(
        raw_text=version.raw_content if version is not None else "",
        parsed=config.model_dump(mode="json", by_alias=True),
        version_id=version_id,
    )


@router.put("/config")
async def put_gateway_config_endpoint(
    body: WriteGatewayConfigRequest,
    current_user: User = Depends(require_role),
    version: int = Depends(config_version_from_if_match),
    db: AsyncSession = Depends(get_db),
) -> ApplyResultResponse:
    """Replaces the whole config. `If-Match` names the version the editor read: a config that has
    changed since is a 409 and nothing is written. Text that fails validation is recorded as a
    rejected version and the file is left as it was."""
    source, actor = api_source(current_user.email)
    try:
        result = await put_config(
            db,
            _config_path(),
            body.raw_text,
            source=source,
            actor=actor,
            expected_version=version,
        )
    except StaleConfigError as exc:
        raise gateway_edit_error(exc) from exc
    return ApplyResultResponse(
        status=result.status.value, version_id=result.version_id, errors=result.errors
    )


@router.put("/llm-provider-order")
async def put_llm_provider_order_endpoint(
    body: UpdateLlmProviderOrderRequest,
    current_user: User = Depends(require_role),
    version: int = Depends(config_version_from_if_match),
    db: AsyncSession = Depends(get_db),
) -> ApplyResultResponse:
    """Replaces the LLM fallback order (`infra.llmProviders.order`) and nothing else, on the version
    the editor read. The console used to read the whole config, change this list and write the whole
    config back."""
    source, actor = api_source(current_user.email)
    try:
        result = await update_provider_order(
            db,
            _config_path(),
            body.order,
            source=source,
            actor=actor,
            expected_version=version,
        )
    except (EditRefused, StaleConfigError, ConfigLoadError) as exc:
        raise gateway_edit_error(exc) from exc
    if result.status.value != "active":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "; ".join(result.errors))
    return ApplyResultResponse(
        status=result.status.value, version_id=result.version_id, errors=result.errors
    )


@router.post("/config/validate")
async def validate_gateway_config_endpoint(
    body: ValidateGatewayConfigRequest,
    _current_user: User = Depends(require_role),
) -> ValidateGatewayConfigResponse:
    try:
        data = parse_config_text(body.raw_text)
        validate_config_dict(data, raw_text=body.raw_text)
    except ConfigLoadError as exc:
        return ValidateGatewayConfigResponse(ok=False, errors=exc.errors)
    return ValidateGatewayConfigResponse(ok=True, errors=[])


# Enough for any history this app keeps: 215 versions after three months, most of them repeats.
VERSIONS_LISTED = 500


@router.get("/config/versions")
async def list_gateway_config_versions_endpoint(
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> list[ConfigVersionSummaryResponse]:
    """The versions, newest first, each with the version it repeats word for word, if any."""
    rows = (
        (await db.execute(select(AgentConfigVersion).order_by(AgentConfigVersion.id)))
        .scalars()
        .all()
    )
    out: list[ConfigVersionSummaryResponse] = []
    previous: str | None = None
    run_start: int | None = None
    for row in rows:
        same = row.raw_content == previous
        if not same:
            run_start = row.id
        previous = row.raw_content
        out.append(
            ConfigVersionSummaryResponse(
                id=row.id,
                status=row.status.value,
                source=row.source,
                created_at=row.created_at.isoformat(),
                validation_errors=row.validation_errors,
                same_as=run_start if same else None,
            )
        )
    return list(reversed(out))[:VERSIONS_LISTED]


@router.post("/config/versions/remove-repeats")
async def remove_repeated_versions_endpoint(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role),
) -> RemovedVersionsResponse:
    """Deletes every version that repeats the one before it word for word. The first of each run
    stays, and so does the version in force; the answer says how many went."""
    result = await remove_repeats(db, actor=current_user.email[:64])
    return RemovedVersionsResponse(removed=len(result.ids))


@router.delete("/config/versions/{version_id}")
async def delete_gateway_config_version_endpoint(
    version_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role),
) -> RemovedVersionsResponse:
    """Deletes one old version. The one in force is refused (409), one not there is a 404."""
    try:
        await delete_version(db, version_id, actor=current_user.email[:64])
    except VersionNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except VersionInForce as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return RemovedVersionsResponse(removed=1)


@router.post("/config/versions/{version_id}/rollback")
async def rollback_gateway_config_endpoint(
    version_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role),
) -> ApplyResultResponse:
    try:
        source, actor = api_source(current_user.email, kind="rollback")
        result = await rollback_config(db, _config_path(), version_id, source=source, actor=actor)
    except ServiceError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return ApplyResultResponse(
        status=result.status.value, version_id=result.version_id, errors=result.errors
    )
