import uuid
from datetime import date as date_type
from datetime import datetime as datetime_type
from datetime import time as time_type
from typing import Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    field_validator,
    model_validator,
)

from src.core.roles import Role
from src.engine.backtest.signals import BuiltinStrategy as EngineBuiltinStrategy
from src.gateway.schema import LlmProvider
from src.models.organization_run import FailureClass, RunSource, RunStatus, RunType
from src.models.task import TaskStatus


class UserRegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    role: Role
    is_active: bool
    # Set while the account is locked after too many wrong passwords (src.core.login_lockout); the
    # administrator's user list shows it, and a lock that has run out is None-equivalent to the
    # reader.
    locked_until: datetime_type | None = None


class AdminCreateUserRequest(BaseModel):
    """Phase 21 (docs/phase20-old-vs-new-comparison.md item 10):
    SystemAdministrator-only, unlike `UserRegisterRequest` above -- the
    only way to create a user at any role other than the self-registration
    bootstrap-admin-or-ReadOnlyAuditor rule `POST /auth/register` enforces."""

    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    role: Role


class AdminChangeRoleRequest(BaseModel):
    role: Role


class AdminRevokeSessionsResponse(BaseModel):
    user_id: uuid.UUID
    revoked_count: int


class JwtSigningKeyRotateResponse(BaseModel):
    """Never echoes the new key itself -- same "secrets are write-only,
    never returned in a response" posture as every credential store in
    this codebase."""

    rotated_at: str
    rotated_by: str
    sessions_revoked: int


class JwtSigningKeyStatusResponse(BaseModel):
    """Where the signing key came from and whether it can be trusted -- never
    the key itself."""

    created_at: str
    created_by: str
    weak: bool
    weakness: str | None


class BackupEntryResponse(BaseModel):
    """One backup of either kind. `status` is `incomplete` for anything that is not a usable backup
    (a Postgres dump with no manifest, a lake backup whose manifest cannot be read): it is listed so
    it is seen, not so it is restored from."""

    backup_id: str
    status: Literal["ok", "incomplete"]
    created_at: datetime_type
    age_seconds: float
    size_bytes: int
    # The SHA-256 of the dump (Postgres) or of the manifest (lake: it holds each file's own).
    sha256: str | None = None
    note: str | None = None
    # Postgres only.
    alembic_revision: str | None = None
    audit_tip_sequence: int | None = None
    audit_tip_hash: str | None = None
    table_count: int | None = None
    # Lake only.
    files: int | None = None
    # Rows the backup holds: every table's for Postgres, every Parquet file's for the lake.
    total_rows: int | None = None


class BackupKindResponse(BaseModel):
    kind: Literal["postgres", "lake"]
    directory: str
    # Newest first, at most ten.
    backups: list[BackupEntryResponse]
    # Age of the newest usable backup; null when there is none.
    newest_ok_age_seconds: float | None
    # No usable backup, or the newest is older than `stale_after_hours`.
    stale: bool


class BaseBackupEntryResponse(BaseModel):
    backup_id: str
    status: str  # ok | incomplete
    finished_at: datetime_type | None
    size_bytes: int
    start_wal: str | None
    note: str | None


class WalArchiveResponse(BaseModel):
    """The WAL archive and the base backups it replays onto (src/data/wal_archive.py)."""

    # Why it is not keeping up (off, failing, changes waiting); null when it is.
    problem: str | None
    last_archived_wal: str | None
    last_archived_at: datetime_type | None
    segments: int
    size_bytes: int
    # The span a restore can reach: from the oldest base backup's end to the newest segment.
    restorable_from: datetime_type | None
    restorable_to: datetime_type | None
    base_backups: list[BaseBackupEntryResponse]


class BackupCopyResponse(BaseModel):
    """The off-machine copy (src/data/backup_copy.py)."""

    # The folder is mounted and copying is switched on in Settings.
    enabled: bool
    # The host folder is there (mounted into the backend).
    mounted: bool
    last_pass_at: datetime_type | None
    problems: list[str]


class EncryptionKeyStatusResponse(BaseModel):
    """SECRETS_ENCRYPTION_KEY, by fingerprint only: is one set, and has an administrator said it is
    stored somewhere other than this machine (src.security.key_custody)."""

    configured: bool
    fingerprint: str | None
    confirmed_by: str | None
    confirmed_at: datetime_type | None


class BackupsResponse(BaseModel):
    stale_after_hours: float
    keep_count: int
    retention_days: int
    schedule: str
    postgres: BackupKindResponse
    lake: BackupKindResponse
    # Null where WAL archiving is not configured (WAL_ARCHIVE_PATH empty).
    wal_archive: WalArchiveResponse | None = None
    # Null where no copy folder is mounted (BACKUP_COPY_PATH empty).
    off_machine_copy: BackupCopyResponse | None = None


class PostgresBackupRunResponse(BaseModel):
    backup: BackupEntryResponse
    # Ids of the older backups removed by retention in the same run.
    pruned: list[str]


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class AccessTokenResponse(BaseModel):
    """What a sign-in or a refresh returns in its body. The refresh token is not here: it is set
    as an HttpOnly cookie (src.core.web_session), so nothing the page can run reads it."""

    access_token: str
    token_type: str = "bearer"
    expires_in: int


class RegistrationStatusResponse(BaseModel):
    """Whether `POST /auth/register` will be accepted, so the sign-in page offers it only when it
    will."""

    open: bool
    # Why it is closed (or what registering does when it is open), in words for the person at the
    # screen.
    detail: str


class SignInPolicyResponse(BaseModel):
    """The numbers behind the sign-in lock, for Settings > Security."""

    max_failed_attempts: int
    failure_window_minutes: int
    lockout_minutes: int
    access_token_minutes: int
    session_days: int


class WsTicketResponse(BaseModel):
    ticket: str
    expires_in: int


class CreateRunRequest(BaseModel):
    objective: str = Field(min_length=1, max_length=4000)


class TaskSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    plan_key: str
    capability: str
    name: str
    status: TaskStatus
    failure_class: FailureClass | None
    last_error: str | None


class RunResponse(BaseModel):
    id: uuid.UUID
    objective: str
    source: RunSource
    run_type: RunType
    status: RunStatus
    failure_class: FailureClass | None
    source_run_id: uuid.UUID | None
    error: str | None
    created_at: datetime_type
    started_at: datetime_type | None
    completed_at: datetime_type | None
    tasks: list[TaskSummaryResponse] = []


class AgentSummaryResponse(BaseModel):
    """`identity_name`/`emoji`/`avatar`/`theme`/`voice` are the *effective*
    identity (`EffectiveAgentConfig`, src.gateway.loader) -- `identity_name`
    always falls back to the fixed roster's own `display_name` when no
    override exists, matching `display_name` exactly in that case; the
    other four are genuinely `None` until an operator sets one via `PUT
    /api/v1/agents/{agent_id}/identity`, never a fabricated default."""

    agent_id: str
    display_name: str
    department: str
    can_disable: bool
    enabled: bool
    capabilities: list[str]
    skills: list[str]
    heartbeat_enabled: bool
    identity_name: str
    emoji: str | None
    avatar: str | None
    theme: str | None
    voice: str | None
    # False only for an agent that reads fetched data (src.agents.roster.DATA_FED_AGENTS: the
    # fundamentals, valuation and macro agents) while none of that data is stored yet -- see
    # src.agents.data_sources. Every other agent is True, including ones with no pipeline node
    # at all, since this is about the agent's own subject having data, not about the pipeline.
    has_data_source: bool
    # The config version these settings are from: a console edit sends it back in If-Match,
    # and is refused if the config has moved on since.
    config_version_id: int | None = None


class RunPipelineRequest(BaseModel):
    objective: str = Field(min_length=1, max_length=4000)


class RunPipelineResponse(BaseModel):
    objective: str
    node_log: list[str]
    deployment_result: dict[str, Any] | None
    evaluation_verdict: dict[str, Any] | None
    rejection_count: int
    # Phase 19 Finding #1: the id this run's live step events were recorded
    # and published under -- feed it to GET /agents/pipeline/events or the
    # /ws/agent-pipeline-events `run_id` filter to follow or replay the run.
    run_id: str
    # True when the run was cancelled (at a step boundary or while a step was
    # running -- that step is abandoned): `node_log` and the other fields then
    # describe only the steps that finished before it stopped, and nothing was
    # recorded to agent memory for it.
    cancelled: bool = False


class CancelPipelineRunResponse(BaseModel):
    """Cancelling a pipeline run is a request the run notices within a moment
    (it abandons the step in progress), not an instant stop -- so the answer is
    'accepted', not 'done'.
    The run's own terminal event (`pipeline.cancelled`, or `pipeline.completed`
    if it finished first) says what actually happened."""

    run_id: str
    status: Literal["cancel_requested"] = "cancel_requested"


class AgentPipelineEventResponse(BaseModel):
    run_id: str
    sequence: int
    event_type: str
    node: str | None
    agent_id: str | None
    payload: dict[str, Any] | None
    created_at: str


class SetAgentIdentityRequest(BaseModel):
    """Every field optional -- only what's actually being changed needs to
    be sent, matching `src.gateway.service.set_identity`'s own
    only-overwrite-what's-given behavior (a field left out keeps its
    current value, it is never reset to `None`)."""

    name: str | None = Field(default=None, min_length=1)
    emoji: str | None = None
    avatar: str | None = None
    theme: str | None = None
    voice: str | None = None


class UpdateAgentSettingsRequest(BaseModel):
    """What to change about one agent; a field left out is left alone. Sent with the config
    version the editor read, in If-Match."""

    enabled: bool | None = None
    heartbeat_enabled: bool | None = None
    heartbeat_interval_minutes: int | None = Field(default=None, ge=1, le=1440)
    skills: list[str] | None = Field(default=None, max_length=32)


class UpdateAgentSettingsResponse(BaseModel):
    status: str
    version_id: int
    errors: list[str]
    # The settings that actually changed ("enabled", "skills", ...)
    changed: list[str]


class UpdateLlmProviderOrderRequest(BaseModel):
    order: list[str] = Field(min_length=1, max_length=16)


class SkillCatalogEntryResponse(BaseModel):
    skill_id: str
    summary: str
    effect: Literal["read", "action"]
    # False: a placeholder with the real interface that returns an empty result
    working: bool
    granted_to: list[str]


class NarrationLineResponse(BaseModel):
    kind: Literal["state", "heartbeat", "work", "gap"]
    text: str


class AgentNarrationResponse(BaseModel):
    agent_id: str
    as_of: str
    lines: list[NarrationLineResponse]


class PromptVersionResponse(BaseModel):
    id: uuid.UUID
    agent_id: str
    version_number: int
    content: str
    status: str
    diff_from_previous: str | None
    created_by: str | None
    created_at: str
    activated_at: str | None


class CreatePromptVersionRequest(BaseModel):
    content: str = Field(min_length=1)


class AgentHeartbeatEntryResponse(BaseModel):
    status: str
    details: dict[str, Any] | None
    checked_at: str


class AgentTaskEntryResponse(BaseModel):
    """A real orchestration Task (src.models.task.Task) whose `capability`
    is one this agent is registered for (src.agents.roster.capabilities_for)
    -- the only per-agent execution-outcome signal this codebase has for a
    pipeline-node agent, since Task itself carries no agent_id column."""

    id: uuid.UUID
    run_id: uuid.UUID
    name: str
    status: str
    last_error: str | None
    created_at: str
    completed_at: str | None


class AgentActivityResponse(BaseModel):
    """Phase 19 (docs/phase19-audit.md Part 2.2/3.2): the audit's own
    finding was that Agent Fleet had no per-agent activity/performance
    history anywhere. Both lists here are real rows scoped to this one
    agent, never fabricated -- `heartbeats` is empty for any agent whose
    heartbeat is disabled (see AgentSummaryResponse.heartbeat_enabled),
    and `tasks` is empty for any agent with no capability ever claimed by
    the task engine."""

    agent_id: str
    heartbeats: list[AgentHeartbeatEntryResponse]
    tasks: list[AgentTaskEntryResponse]


class AgentAnalyticsSummaryRow(BaseModel):
    """Phase 22 (docs/phase20-old-vs-new-comparison.md item 21): one row
    per roster agent, real counts over `Task` rows joined by capability
    (the same join Phase 19's `/activity` endpoint already established --
    `Task` has no `agent_id` column). `avg_duration_seconds` only counts
    terminal (succeeded/failed) tasks that actually have both a
    `created_at` and `completed_at` -- never averaged against a still-open
    task, which would understate every agent's real duration."""

    agent_id: str
    display_name: str
    tasks_total: int
    tasks_succeeded: int
    tasks_failed: int
    # None when this agent has claimed zero tasks -- an honest "no data",
    # never a fabricated 0% that would read as "always fails".
    success_rate: float | None
    avg_duration_seconds: float | None


class AgentAnalyticsTrendPoint(BaseModel):
    """One real day's real task outcomes, system-wide -- deliberately not
    split per-agent (a 30-line chart is unreadable); per-agent detail is
    what `/agents/{id}/activity` is for."""

    date: str
    tasks_succeeded: int
    tasks_failed: int


class CreateStrategyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    objective: str = Field(min_length=1, max_length=4000)
    instrument_class: str = "equity"


class StrategyVersionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    version_number: int
    code: str
    static_validation_passed: bool
    static_validation_errors: list[str] | None
    sandbox_passed: bool | None
    sandbox_result: dict[str, Any] | None
    options_legs: dict[str, Any] | None
    created_at: datetime_type


class StrategyResponse(BaseModel):
    id: uuid.UUID
    name: str
    objective: str
    instrument_class: str
    status: str
    versions: list[StrategyVersionResponse] = []


class StrategyVersionSummaryResponse(BaseModel):
    """A version without its code, validation errors, sandbox result or options legs: what a list
    of strategies needs (which versions there are and whether each passed its checks)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    version_number: int
    static_validation_passed: bool
    sandbox_passed: bool | None
    created_at: datetime_type


class StrategySummaryResponse(BaseModel):
    """A strategy as the list shows it. Every version's code used to travel with every strategy in
    the list, so the list grew with the code written, not with the number of strategies."""

    id: uuid.UUID
    name: str
    objective: str
    instrument_class: str
    status: str
    versions: list[StrategyVersionSummaryResponse] = []


class SubmitSuggestionRequest(BaseModel):
    base_version_id: uuid.UUID
    suggestion_text: str = Field(min_length=1, max_length=4000)


class SuggestionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    strategy_id: uuid.UUID
    base_version_id: uuid.UUID
    suggestion_text: str
    status: str
    ai_verdict: dict[str, Any] | None
    regenerated_version_id: uuid.UUID | None
    regeneration_diff: str | None
    # Who asked and when it was asked and reviewed: what a history of suggestions shows.
    requested_by: str | None = None
    created_at: datetime_type | None = None
    reviewed_at: datetime_type | None = None


class DecideApprovalRequest(BaseModel):
    approve: bool
    reason: str | None = None


class ApprovalRequestResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    subject_type: str
    subject_id: str
    transition_type: str
    status: str
    requested_by: str | None
    reason: str | None
    decided_by: str | None
    decided_at: datetime_type | None
    # What the decider wrote when they approved or rejected (`reason` is why it was asked for).
    decision_reason: str | None = None
    created_at: datetime_type
    # What the ids stand for, where known: the strategy's name, and the people by e-mail.
    subject_label: str | None = None
    requested_by_label: str | None = None
    decided_by_label: str | None = None


class PortfolioAllocationEntry(BaseModel):
    strategy_id: str
    strategy_name: str
    strategy_status: str
    action: str
    rationale: str
    sharpe: float | None
    max_drawdown: float | None


class PortfolioRecommendationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    summary: str
    allocations: list[PortfolioAllocationEntry]
    based_on: dict[str, Any]
    llm_source: str
    status: str
    reviewed_by: str | None
    reviewed_at: datetime_type | None
    reviewer_notes: str | None
    created_at: datetime_type


class DecidePortfolioRecommendationRequest(BaseModel):
    notes: str | None = None


class PortfolioSummaryResponse(BaseModel):
    """Today's book from the orchestrator's own trades (one pipeline), and the broker's margin."""

    as_of: str
    playbooks_on: bool
    mode: str
    paper_realized_pnl_today: float  # after costs
    paper_costs_today: float = 0.0
    paper_open_position_count: int
    live_realized_pnl_today: float = 0.0  # after costs, at the broker's fills
    live_position_count: int
    broker_configured: bool
    broker_name: str | None
    available_margin: float | None
    used_margin: float | None


class PortfolioExposureEntry(BaseModel):
    mode: str
    playbook: str
    symbol: str
    instrument: str
    exposure: float


class PortfolioRiskMetricsResponse(BaseModel):
    as_of: str
    open_position_count: int
    total_exposure: float
    exposure_by_position: list[PortfolioExposureEntry]
    largest_position_concentration_pct: float | None
    broker_configured: bool
    margin_utilization_pct: float | None


# --- Backtesting & Optimization (Build Spec §10) ---------------------------
#
# Strategy/signal logic accepted over HTTP is limited to a small fixed set
# of built-in generators (BuiltinStrategy) -- the API never accepts a
# callable or expression from the request body, the same "no arbitrary
# code over this surface" posture Phase 4's sandbox exists for elsewhere.
# The canonical type lives in src.engine.backtest.signals (shared with
# Phase 7's daily signal layer); re-exported here for the HTTP schemas.

BuiltinStrategy = EngineBuiltinStrategy


class OHLCVBar(BaseModel):
    date: date_type
    open: float
    high: float
    low: float
    close: float
    volume: float


class RunBacktestRequest(BaseModel):
    strategy_version_id: uuid.UUID
    symbol: str = Field(min_length=1, max_length=32)
    bars: list[OHLCVBar] = Field(min_length=2)
    strategy: BuiltinStrategy = "sma_crossover"
    sma_window: int = Field(default=15, gt=0)
    as_of: date_type
    is_delivery: bool = True
    initial_capital: float = Field(default=100_000.0, gt=0)


class RunBacktestFromLakeRequest(BaseModel):
    """A backtest on the daily prices the data lake already holds, between two dates. The caller
    names the strategy and the window; no prices travel with the request."""

    strategy_version_id: uuid.UUID
    symbol: str = Field(min_length=1, max_length=32)
    start_date: date_type
    end_date: date_type
    strategy: BuiltinStrategy = "sma_crossover"
    sma_window: int = Field(default=15, gt=0)
    is_delivery: bool = True
    initial_capital: float = Field(default=100_000.0, gt=0)

    @model_validator(mode="after")
    def _dates_in_order(self) -> "RunBacktestFromLakeRequest":
        if self.end_date < self.start_date:
            raise ValueError("end_date is before start_date")
        return self


class BacktestMetricsResponse(BaseModel):
    """A run's metrics, always with every field (src.engine.backtest.engine.BacktestMetrics): a
    stored dictionary that lacks one (a run kept before a field existed, or written by a seed or
    another path) reads as null for it, never as a missing key. None means not computed, never 0.
    Keys outside these are not served."""

    total_return: float | None = None
    cagr: float | None = None
    sharpe: float | None = None
    max_drawdown: float | None = None
    win_rate: float | None = None
    profit_factor: float | None = None
    num_trades: int | None = None


class BacktestRunResponse(BaseModel):
    id: uuid.UUID
    strategy_version_id: uuid.UUID
    symbol: str
    start_date: date_type
    end_date: date_type
    status: str
    refusal_reason: str | None
    metrics: BacktestMetricsResponse | None
    daily_returns: list[Any] | None
    trade_pnls: list[float] | None
    walk_forward_result: dict[str, Any] | None
    monte_carlo_result: dict[str, Any] | None
    # Where the bars came from (see src.models.data_source): a run posted by a caller is
    # `supplied` -- this system cannot say whether the bars were real.
    data_source: str = "unknown"
    # Each trade with its dates, prices, size, costs and net result; null for a run from before
    # they were kept.
    trades: list[dict[str, Any]] | None = None
    # How the signals were made: strategy, sma_window, is_delivery, initial_capital, source.
    signal_config: dict[str, Any] | None = None
    created_at: datetime_type


class WalkForwardRequest(BaseModel):
    # Omitted: the run's own symbol and dates are read from the data lake.
    bars: list[OHLCVBar] | None = Field(default=None, min_length=2)
    train_bars: int = Field(gt=0)
    test_bars: int = Field(gt=0)
    step_bars: int | None = Field(default=None, gt=0)
    # Omitted: what the run itself was made with (else the defaults, sma_crossover and 15).
    strategy: BuiltinStrategy | None = None
    sma_window: int | None = Field(default=None, gt=0)


class MonteCarloRequest(BaseModel):
    n_paths: int = Field(default=10_000, gt=0)
    seed: int | None = None


class CompareRunsRequest(BaseModel):
    run_ids: list[uuid.UUID] = Field(min_length=2)


class ComparisonResponse(BaseModel):
    run_ids: list[str]
    # Keyed "<run_id_a>|<run_id_b>" (sorted) -> correlation, or null when
    # fewer than 10 overlapping days (src.engine.backtest.comparison).
    correlations: dict[str, float | None]


class OptimizeRequest(BaseModel):
    strategy_version_id: uuid.UUID
    # Either the prices themselves, or a symbol and dates to read from the data lake.
    bars: list[OHLCVBar] | None = Field(default=None, min_length=2)
    symbol: str | None = Field(default=None, min_length=1, max_length=32)
    start_date: date_type | None = None
    end_date: date_type | None = None
    n_trials: int = Field(default=30, gt=0, le=200)
    objective_metric: Literal["sharpe", "total_return", "cagr"] = "sharpe"
    sma_window_min: int = Field(default=5, gt=0)
    sma_window_max: int = Field(default=50, gt=0)
    seed: int | None = None

    @model_validator(mode="after")
    def _prices_or_a_lake_window(self) -> "OptimizeRequest":
        if self.bars is None:
            if self.symbol is None or self.start_date is None or self.end_date is None:
                raise ValueError("give the bars, or a symbol with start_date and end_date")
            if self.end_date < self.start_date:
                raise ValueError("end_date is before start_date")
        if self.sma_window_max < self.sma_window_min:
            raise ValueError("sma_window_max is below sma_window_min")
        return self


class OptimizationRunResponse(BaseModel):
    id: uuid.UUID
    n_trials: int
    best_params: dict[str, Any] | None
    best_value: float | None
    param_importance: dict[str, Any] | None


KillSwitchMode = Literal["live", "paper"]


class KillSwitchStateResponse(BaseModel):
    mode: str
    tripped: bool
    trip_reason: str | None
    last_drawdown_pct: float | None
    threshold_pct: float
    tripped_at: str | None = None
    reset_at: str | None = None
    reset_reason: str | None = None


class CheckDrawdownRequest(BaseModel):
    current_equity: float = Field(gt=0)
    peak_equity: float = Field(gt=0)
    threshold_pct: float | None = Field(default=None, gt=0)


class ResetKillSwitchRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class StageRiskLimitChangeRequest(BaseModel):
    limit_name: str = Field(min_length=1, max_length=64)
    proposed_value: float
    reason: str | None = None


class RiskLimitChangeResponse(BaseModel):
    id: uuid.UUID
    limit_name: str
    proposed_value: float
    reason: str | None
    status: str
    staged_by: str
    staged_at: datetime_type
    confirmed_by: str | None
    confirmed_at: datetime_type | None
    applied_by: str | None
    applied_at: datetime_type | None
    rejected_by: str | None = None
    rejected_at: datetime_type | None = None
    rejection_reason: str | None = None
    # `staged_by` and the rest are user ids; these are the same people by e-mail, where known.
    staged_by_label: str | None = None
    confirmed_by_label: str | None = None
    applied_by_label: str | None = None
    rejected_by_label: str | None = None


class RiskLimitResponse(BaseModel):
    name: str
    value: float


class RejectRiskLimitChangeRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class RiskLimitCatalogEntry(BaseModel):
    name: str
    label: str
    description: str
    unit: str
    default: float
    minimum: float
    maximum: float
    enforced: bool
    # What is in force now: the applied value, or the default when none was ever applied.
    effective: float
    applied: bool


class EquitySnapshotResponse(BaseModel):
    taken_at: datetime_type
    equity: float | None
    capital_base: float | None
    realized_net: float | None
    unrealized: float | None
    open_positions: int
    unpriced_positions: int
    price_source: str
    peak_equity: float | None
    drawdown_pct: float | None
    note: str | None


class EquityHistoryResponse(BaseModel):
    mode: str
    # Oldest first. A reading that could not be measured has `equity: null` and a note.
    snapshots: list[EquitySnapshotResponse]
    threshold_pct: float


class EvaluateKillSwitchResponse(BaseModel):
    # ok | tripped | already_tripped | cannot_evaluate
    outcome: str
    snapshot: EquitySnapshotResponse
    kill_switch: KillSwitchStateResponse


class GoLiveReadinessRequest(BaseModel):
    num_trades: int = Field(ge=0)
    calendar_days_running: int = Field(ge=0)
    clean_shadow_mode_streak_days: int = Field(ge=0)
    live_win_rate: float | None = Field(default=None, ge=0, le=1)
    backtest_win_rate: float | None = Field(default=None, ge=0, le=1)
    min_trades: int = Field(default=30, gt=0)
    min_calendar_days: int = Field(default=21, gt=0)
    min_clean_shadow_days: int = Field(default=10, gt=0)
    max_win_rate_divergence_pp: float = Field(default=20.0, gt=0)


class GoLiveReadinessResponse(BaseModel):
    eligible: bool
    checks: dict[str, bool]
    reasons: list[str]


class GoLiveInputsResponse(BaseModel):
    num_trades: int
    calendar_days_running: int
    clean_shadow_mode_streak_days: int
    live_win_rate: float | None
    backtest_win_rate: float | None


class GoLiveThresholdsResponse(BaseModel):
    min_trades: int
    min_calendar_days: int
    min_clean_shadow_days: int
    max_win_rate_divergence_pp: float


class NotDerivedResponse(BaseModel):
    input: str
    reason: str


class GoLiveEvidenceResponse(BaseModel):
    """The Go-Live inputs as the system worked them out from its own records, judged by the gate,
    with what was counted, what was set aside and what could not be derived."""

    strategy_id: uuid.UUID
    as_of: str
    inputs: GoLiveInputsResponse
    thresholds: GoLiveThresholdsResponse
    eligible: bool
    checks: dict[str, bool]
    reasons: list[str]
    counted_closing_fills: int
    counted_fills: int
    excluded_unreal_fills: int
    excluded_administrative_fills: int
    first_counted_fill_at: str | None
    backtest_run_id: uuid.UUID | None
    backtest_data_source: str | None
    shadow_clean_days_real_sandbox: int
    shadow_runs_failed_recently: int
    not_derived: list[NotDerivedResponse]


class GoLiveOverride(BaseModel):
    """Numbers a person puts in place of the derived evidence. Allowed, but never silent: the
    reason is required, and the audit trail keeps what was supplied beside what the records said."""

    num_trades: int = Field(ge=0)
    calendar_days_running: int = Field(ge=0)
    clean_shadow_mode_streak_days: int = Field(ge=0)
    live_win_rate: float | None = Field(default=None, ge=0, le=1)
    backtest_win_rate: float | None = Field(default=None, ge=0, le=1)
    reason: str = Field(min_length=10, max_length=500)


class ApproveLiveEligibilityRequest(BaseModel):
    # Absent: the gate is judged on the derived evidence.
    override: GoLiveOverride | None = None


class DeprecateStrategyRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class OrderIntentRequest(BaseModel):
    mode: KillSwitchMode
    symbol: str = Field(min_length=1, max_length=32)
    side: Literal["buy", "sell"]
    quantity: int = Field(gt=0)
    proposed_price: float = Field(gt=0)
    reference_price: float = Field(gt=0)
    proposed_position_value: float = Field(gt=0)
    portfolio_value: float = Field(gt=0)


class OrderIntentResponse(BaseModel):
    mode: str
    symbol: str
    side: str
    quantity: int
    price: float
    created_at: str


# --- Paper Trading Engine (Build Spec §11) ----------------------------------


class EnrollPaperTradingRequest(BaseModel):
    strategy_version_id: uuid.UUID
    symbol: str = Field(min_length=1, max_length=32)
    builtin_strategy: EngineBuiltinStrategy = "sma_crossover"
    sma_window: int = Field(default=15, gt=0)
    initial_capital: float = Field(default=100_000.0, gt=0)
    # Unset: 3% for equity and futures, 50% of the premium for an option strategy (3% of a premium
    # is noise).
    stop_loss_pct: float | None = Field(default=None, gt=0)
    position_size_pct: float = Field(default=5.0, gt=0, le=100)
    # `future`: `symbol` is the underlying (NIFTY, RELIANCE); the monthly contract and its lot size
    # come from the connected broker's instrument master, and entries are `lots` whole lots
    # (position_size_pct does not apply to a future). `option`: `symbol` is the underlying, and
    # `option_strategy` chooses the legs (long_option: the at-the-money call on BUY, put on SELL;
    # vertical_spread: the same, hedged by a sold leg `spread_width` strikes further out).
    instrument_kind: Literal["equity", "future", "option"] = "equity"
    lots: int = Field(default=1, ge=1, le=1000)
    option_strategy: Literal["long_option", "vertical_spread"] = "long_option"
    spread_width: int = Field(default=2, ge=1, le=20)


class EnrolPaperPreviewRequest(EnrollPaperTradingRequest):
    """The same fields as an enrolment, so a preview is of exactly what would be sent; the strategy
    version is optional (given, it also checks for an active duplicate)."""

    strategy_version_id: uuid.UUID | None = None  # type: ignore[assignment]


class PaperSymbolHitResponse(BaseModel):
    symbol: str
    kind: Literal["equity", "index"]


class PaperSymbolSearchResponse(BaseModel):
    # False when there is nothing to search (no broker connected): the caller types a symbol.
    available: bool
    reason: str | None = None
    symbols: list[PaperSymbolHitResponse] = []


class PaperOptionLegPreview(BaseModel):
    symbol: str
    side: Literal["buy", "sell"]
    option_type: Literal["CE", "PE"]
    strike: float
    quantity: int
    price: float | None


class PaperOptionScenarioPreview(BaseModel):
    signal: Literal["BUY", "SELL"]
    view: str
    legs: list[PaperOptionLegPreview]
    max_loss: float | None
    fits: bool | None
    note: str | None = None


class PaperEnrolPreviewResponse(BaseModel):
    symbol: str
    instrument_kind: Literal["equity", "future", "option"]
    listing: Literal["listed", "not_listed", "unknown"]
    price: float | None = None
    price_symbol: str | None = None
    equity: dict[str, float | int | None] | None = None
    future: dict[str, float | int | str | bool | None] | None = None
    option: dict[str, float | int | str | None] | None = None
    scenarios: list[PaperOptionScenarioPreview] = []
    problems: list[str] = []
    warnings: list[str] = []


class PaperCloseLegPreview(BaseModel):
    symbol: str
    side: Literal["buy", "sell"]
    quantity: int
    avg_cost: float
    reference_price: float | None = None
    reference_age_seconds: float | None = None
    reference_source: str | None = None
    book_age_seconds: float | None = None
    book_source: str | None = None
    est_avg_price: float | None = None
    est_filled: int = 0
    est_remaining: int = 0
    est_costs: float | None = None
    est_gross_pnl: float | None = None
    problem: str | None = None


class PaperClosePreviewResponse(BaseModel):
    subscription_id: uuid.UUID
    symbol: str
    market_open: bool
    legs: list[PaperCloseLegPreview]
    blockers: list[str] = []
    notes: list[str] = []
    est_costs_total: float | None = None
    est_gross_pnl: float | None = None
    can_close: bool


class UpdatePaperSettingsRequest(BaseModel):
    """Only the fields sent are changed; a field left out (or null) is left alone. The bounds are
    the enrolment's own."""

    reason: str = Field(min_length=3, max_length=500)
    stop_loss_pct: float | None = Field(default=None, gt=0)
    position_size_pct: float | None = Field(default=None, gt=0, le=100)
    lots: int | None = Field(default=None, ge=1, le=1000)
    spread_width: int | None = Field(default=None, ge=1, le=20)
    sma_window: int | None = Field(default=None, gt=0)
    builtin_strategy: EngineBuiltinStrategy | None = None
    initial_capital: float | None = Field(default=None, gt=0)


class PaperSettingChange(BaseModel):
    field: str
    before: float | int | str
    after: float | int | str


class UpdatePaperSettingsResponse(BaseModel):
    subscription: "PaperTradingSubscriptionResponse"
    changes: list[PaperSettingChange]


class PaperTradingSubscriptionResponse(BaseModel):
    id: uuid.UUID
    strategy_version_id: uuid.UUID
    symbol: str
    builtin_strategy: str
    sma_window: int
    initial_capital: float
    stop_loss_pct: float
    position_size_pct: float
    is_active: bool
    instrument_kind: Literal["equity", "future", "option"] = "equity"
    contract_symbol: str | None = None
    contract_expiry: str | None = None
    lot_size: int | None = None
    lots: int = 1
    option_strategy: str | None = None
    spread_width: int = 2


class PaperPositionResponse(BaseModel):
    subscription_id: uuid.UUID
    symbol: str
    quantity: int
    avg_cost: float
    # Gross of costs (the price difference only); `costs_total` is what every fill so far cost
    # (brokerage, STT, exchange charges, SEBI fee, stamp duty, GST) and `net_realized_pnl` the
    # difference.
    realized_pnl: float
    costs_total: float = 0.0
    net_realized_pnl: float = 0.0
    # Only on `GET .../positions`, and only for an open position: the last price published for
    # this contract, how old it is, and the unrealized P&L off it. `None` (not 0) when it has
    # never been priced -- an unpriced leg's value is unknown, not zero.
    mark_price: float | None = None
    mark_age_seconds: float | None = None
    unrealized_pnl: float | None = None


class PaperLastTick(BaseModel):
    price: float
    age_seconds: float
    source: str
    # When the exchange stamped this price and how old that stamp is now: null where the broker
    # sends none (a field missing or unreadable), which is "not known", not "fresh".
    exchange_time: datetime_type | None = None
    exchange_age_seconds: float | None = None
    # The exchange's circuit limits for the day from the same quote; null when it carried none.
    lower_circuit: float | None = None
    upper_circuit: float | None = None


class PaperQuoteRefusal(BaseModel):
    """The newest quote for this subscription was not acted on, and why (its exchange stamp was
    from a previous day, or older than PAPER_QUOTE_MAX_EXCHANGE_AGE_SECONDS). Present only while
    the refusals are continuing."""

    broker: str
    reason: str
    exchange_time: datetime_type | None = None
    at: datetime_type


class PaperSubscriptionDetailResponse(BaseModel):
    """One row of the subscription list: the subscription, what state it is in and why, and its
    position. `state` is derived: `inactive`; else `awaiting_history` (too little real price
    history to signal); else `halted_no_data` (no real price feed); else `active`.
    `managed` is false for an open position on an inactive subscription: nothing watches its
    stop-loss."""

    id: uuid.UUID
    strategy_version_id: uuid.UUID
    symbol: str
    builtin_strategy: str
    sma_window: int
    initial_capital: float
    stop_loss_pct: float
    position_size_pct: float
    is_active: bool
    instrument_kind: Literal["equity", "future", "option"] = "equity"
    contract_symbol: str | None = None
    contract_expiry: str | None = None
    lot_size: int | None = None
    lots: int = 1
    option_strategy: str | None = None
    spread_width: int = 2
    # Positions that are not flat: 0 or 1 for equity and futures, one per leg for an option
    # strategy (whose `quantity` and `avg_cost` are 0 across legs: see GET .../positions).
    open_legs: int = 0
    state: Literal["active", "awaiting_history", "halted_no_data", "inactive"]
    state_reason: str | None
    created_at: str
    created_by: str | None
    deactivated_at: str | None
    deactivated_by: str | None
    deactivation_reason: str | None
    quantity: int
    avg_cost: float
    realized_pnl: float
    costs_total: float = 0.0
    net_realized_pnl: float = 0.0
    managed: bool
    last_tick: PaperLastTick | None
    unrealized_pnl: float | None
    quote_refusal: PaperQuoteRefusal | None = None
    # The band, as a percentage of the previous close, the risk gate falls back to when a quote
    # carries no exchange circuit limits (the reference table's: not an exchange figure).
    circuit_fallback_band_pct: float | None = None


class PaperHistoryBackfillResponse(BaseModel):
    """The outcome of fetching a subscription's real price history: how much, from which broker,
    and -- when it failed -- why."""

    status: Literal["success", "failed"]
    symbol: str
    rows: int
    first_date: str | None
    last_date: str | None
    source: str | None
    unreal_rows_removed: int
    error: str | None


class DeactivatePaperSubscriptionRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)
    # Required when a position is open: 'close' closes it first (through the risk gate);
    # 'leave_unmanaged' accepts that nothing will watch its stop-loss afterwards.
    on_open_position: Literal["close", "leave_unmanaged"] | None = None
    close_price: float | None = Field(default=None, gt=0)


class ClosePaperPositionRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)
    # Close at this price (recorded as operator-supplied); omit to use a live tick no older
    # than two minutes.
    price: float | None = Field(default=None, gt=0)
    # SystemAdministrator only: skip the risk gate and fill the whole quantity at `price`.
    administrative: bool = False


class PaperPositionClosedResponse(BaseModel):
    fill: "PaperFillResponse"
    position: PaperPositionResponse
    closed: bool
    remaining_quantity: int
    price: float
    price_basis: str
    data_source: str
    administrative: bool
    # An option strategy closes every leg: `fill` and `position` are the first one's, and these
    # list every fill and say why a leg did not close.
    legs: list["PaperFillResponse"] = []
    failures: list[str] = []


class DeactivatePaperSubscriptionResponse(BaseModel):
    subscription: PaperTradingSubscriptionResponse
    closed: PaperPositionClosedResponse | None
    left_unmanaged_quantity: int


class PaperFillResponse(BaseModel):
    id: uuid.UUID
    subscription_id: uuid.UUID
    symbol: str
    side: str
    order_group_id: uuid.UUID
    leg_index: int
    requested_quantity: int
    filled_quantity: int
    avg_fill_price: float | None
    fully_filled: bool
    realized_pnl: float
    # What the fill cost, gross realized_pnl aside: the total and each line (brokerage, stt,
    # exchange_txn_charges, sebi_fee, stamp_duty, gst, plus the product and turnover they were
    # worked out for).
    costs_total: float = 0.0
    costs_breakdown: dict[str, float | str] | None = None
    # What the fill rested on (see src.models.data_source): `real` for a real tick walked through
    # the broker's real depth, `mixed` when the book was generated.
    data_source: str = "unknown"
    # A close done by hand without the risk gate: not a trade the strategy made.
    administrative: bool = False
    created_at: str


class TodaysPaperPnlResponse(BaseModel):
    as_of_date: str
    # Gross of costs; `net_realized_pnl` is after the fills' costs.
    realized_pnl: float
    costs_total: float = 0.0
    net_realized_pnl: float = 0.0
    fill_count: int


class UnrealizedPaperPnlResponse(BaseModel):
    """Mark-to-market P&L for currently-open paper positions -- not
    date-scoped, unlike `TodaysPaperPnlResponse`, since a position may
    have been opened on an earlier day and is still marked as of now.
    `price_source` is `"real"` only when a broker is actually configured
    and feeding real quotes into the tick stream, `"synthetic"` when
    `MockTickSource`'s random walk is the only source -- the two are
    never blended into one unlabeled number. `unrealized_pnl` is `0.0`
    when there are genuinely no open positions (a real, correct zero),
    but `None` when open positions exist yet none of them has a
    published tick to mark against (unknown, never fabricated as `0.0`).
    `positions_unpriced` says when the figure covers less than every open
    position."""

    as_of: str
    # "none": no broker is connected and synthetic mode is off, so nothing is feeding prices
    # (any last tick in the stream is stale, and old ones may be synthetic).
    price_source: Literal["real", "synthetic", "none"]
    unrealized_pnl: float | None
    positions_priced: int
    positions_unpriced: int
    # Open positions whose subscription is inactive: nothing is watching their stop-loss.
    unmanaged_positions: int = 0


class DailySignalResponse(BaseModel):
    id: uuid.UUID
    subscription_id: uuid.UUID
    symbol: str
    signal_type: str
    reference_price: float
    consumed: bool
    # When the signal was detected, and when (if ever) a position was entered or exited on it.
    generated_at: str
    consumed_at: str | None = None


class RunDailySignalRequest(BaseModel):
    as_of: date_type | None = None


class ProcessTickRequest(BaseModel):
    tick_price: float = Field(gt=0)


class WriteBrokerCredentialsRequest(BaseModel):
    """Write-only by design (Build Spec §20): there is no corresponding
    response schema that echoes any of these fields back -- see
    BrokerCredentialStatusResponse below, which only ever reports whether
    a broker is configured, never the values themselves."""

    api_key: str = Field(min_length=1)
    api_secret: str | None = None
    access_token: str | None = None
    # Optional custom OAuth callback URL, saved alongside the keys so an
    # operator can set it before any credential exists. Omitted keeps
    # whatever override was already stored.
    redirect_uri: str | None = None


class WriteBrokerRedirectUriRequest(BaseModel):
    """`null` resets to the default, request-derived callback URL."""

    redirect_uri: str | None = None


class BrokerCredentialStatusResponse(BaseModel):
    """token_status/token_expires_at/redirect_uri/token_duration are all
    OAuth metadata, never secrets -- safe to echo back, unlike
    api_key/api_secret/access_token, which this response never carries."""

    broker: str
    configured: bool
    token_status: str = "never-connected"  # "never-connected" | "valid" | "expired"
    token_expires_at: str | None = None
    # Always populated, even before any credential is saved: it has to be
    # registered in the broker's developer console *before* the broker
    # issues the API key. The custom override when set, else the default.
    redirect_uri: str | None = None
    default_redirect_uri: str | None = None
    redirect_uri_is_custom: bool = False
    token_duration: str | None = None
    # What the broker itself last said about these credentials, which the clock-derived
    # `token_status` cannot know: set while its quote feed is being refused (HTTP 401/403),
    # cleared when a call succeeds or the credentials are replaced. Null means "no
    # rejection known", not "accepted".
    feed_rejection_status: int | None = None
    feed_rejection_detail: str | None = None
    feed_rejected_at: str | None = None
    # Quotes this broker answered that were not acted on because the exchange's own stamp on them
    # was from a previous day (or too old), since the credentials last changed.
    quotes_refused_count: int = 0
    quotes_refused_last_symbol: str | None = None
    quotes_refused_last_reason: str | None = None
    quotes_refused_last_at: str | None = None


class BrokerCircuitBreakerStatusResponse(BaseModel):
    """Real, queryable state from the one persistent `BrokerCircuitBreaker`
    instance src.brokers.breaker_registry holds per broker -- `state`
    reflects genuine consecutive-5xx-failure history across every real
    caller (tick source, live-trading scheduler, API-route adapters),
    not a per-call snapshot that resets itself the instant the request
    handling it returns. `cooldown_remaining_seconds` is `None` whenever
    `state == "closed"` (there is nothing counting down)."""

    broker: str
    state: str  # "closed" | "open"
    consecutive_failures: int
    failure_threshold: int
    cooldown_remaining_seconds: float | None = None


class BrokerOAuthLoginUrlResponse(BaseModel):
    login_url: str
    redirect_uri: str


class ShadowModeCheckRequest(BaseModel):
    broker: str = Field(min_length=1)
    # The strategy whose Go-Live readiness this check counts toward.
    strategy_id: uuid.UUID | None = None
    symbol: str = Field(min_length=1, max_length=32)
    side: Literal["buy", "sell"]
    quantity: int = Field(gt=0)
    order_type: Literal["market", "limit"] = "market"
    price: float | None = Field(default=None, gt=0)
    product: str = "MIS"


class ShadowModeRunResponse(BaseModel):
    id: uuid.UUID
    broker_name: str
    has_sandbox: bool
    confidence: str
    symbol: str
    side: str
    quantity: int
    order_payload: dict[str, Any]
    broker_response: dict[str, Any] | None
    created_at: str
    strategy_id: uuid.UUID | None = None
    outcome: str = "ok"
    failure_reason: str | None = None


# --- Live Trading (Build Spec §12) ------------------------------------------


class EnrollLiveTradingRequest(BaseModel):
    strategy_id: uuid.UUID
    symbol: str = Field(min_length=1, max_length=32)
    broker_name: str = Field(min_length=1, max_length=32)
    builtin_strategy: EngineBuiltinStrategy = "sma_crossover"
    sma_window: int = Field(default=15, gt=0)
    initial_capital: float = Field(default=100_000.0, gt=0)
    stop_loss_pct: float = Field(default=3.0, gt=0)
    position_size_pct: float = Field(default=5.0, gt=0, le=100)
    intent_expiry_seconds: int = Field(default=90, gt=0, le=300)
    # Phase 18 Part 3's standing caps -- conservative defaults, editable
    # here at enrollment (or later via a direct update); never optional
    # once autonomy is enabled. Deliberately no `autonomous_trading_enabled`
    # field here -- see EnrollLiveTradingRequest's sibling
    # SetAutonomousTradingRequest below, the only way to actually enable it.
    max_intents_per_window: int = Field(default=5, gt=0)
    rate_limit_window_minutes: int = Field(default=60, gt=0)
    max_notional_per_intent: float = Field(default=50_000.0, gt=0)


class LiveTradingSubscriptionResponse(BaseModel):
    id: uuid.UUID
    strategy_id: uuid.UUID
    symbol: str
    broker_name: str
    builtin_strategy: str
    sma_window: int
    initial_capital: float
    stop_loss_pct: float
    position_size_pct: float
    intent_expiry_seconds: int
    is_active: bool
    autonomous_trading_enabled: bool
    autonomy_enabled_by: str | None
    autonomy_enabled_at: str | None
    max_intents_per_window: int
    rate_limit_window_minutes: int
    max_notional_per_intent: float


class UpdateLiveSubscriptionRequest(BaseModel):
    """Tighten a live subscription's standing limits, or switch it off. Never loosens a limit and
    never switches one back on: those are a fresh enrolment. A reason is required and audited."""

    max_intents_per_window: int | None = Field(default=None, gt=0)
    rate_limit_window_minutes: int | None = Field(default=None, gt=0)
    max_notional_per_intent: float | None = Field(default=None, gt=0)
    intent_expiry_seconds: int | None = Field(default=None, gt=0, le=300)
    deactivate: bool = False
    reason: str

    @field_validator("reason")
    @classmethod
    def _reason_says_something(cls, value: str) -> str:
        value = value.strip()
        if not 3 <= len(value) <= 500:
            raise ValueError("give a reason of 3 to 500 characters")
        return value

    @model_validator(mode="after")
    def _one_kind_of_change(self) -> "UpdateLiveSubscriptionRequest":
        limits = (
            self.max_intents_per_window,
            self.rate_limit_window_minutes,
            self.max_notional_per_intent,
            self.intent_expiry_seconds,
        )
        named = any(v is not None for v in limits)
        if self.deactivate and named:
            raise ValueError("switching a subscription off takes no other change")
        if not self.deactivate and not named:
            raise ValueError("name a limit to tighten, or switch the subscription off")
        return self


class LiveLimitChange(BaseModel):
    field: str
    before: float
    after: float


class UpdateLiveSubscriptionResponse(BaseModel):
    subscription: LiveTradingSubscriptionResponse
    changes: list[LiveLimitChange]


class SetAutonomousTradingRequest(BaseModel):
    """The master switch's only HTTP entry point (Non-Negotiable Rule
    #1) -- deliberately just one field, no partial-update ambiguity."""

    enabled: bool


class GenerateLiveOrderIntentRequest(BaseModel):
    tick_price: float = Field(gt=0)


class LiveOrderIntentResponse(BaseModel):
    id: uuid.UUID
    strategy_id: uuid.UUID
    symbol: str
    side: str
    quantity: int
    intent_type: str
    generated_at: str
    expires_at: str
    status: str
    approved_by: str | None
    approved_at: str | None
    resulting_order_id: uuid.UUID | None
    batch_authorization_id: uuid.UUID | None


class LivePositionResponse(BaseModel):
    strategy_id: uuid.UUID
    symbol: str
    quantity: int
    avg_cost: float
    realized_pnl: float


class OrderResponse(BaseModel):
    id: uuid.UUID
    live_order_intent_id: uuid.UUID
    strategy_id: uuid.UUID
    symbol: str
    side: str
    quantity: int
    broker_name: str
    broker_order_id: str | None
    status: str
    failure_reason: str | None
    submitted_at: str


class TradeResponse(BaseModel):
    id: uuid.UUID
    order_id: uuid.UUID
    symbol: str
    side: str
    quantity: int
    price: float
    status: str
    data_source: str = "unknown"
    executed_at: str


# --- Phase 10: Market Data & Data Lake (Build Spec §14) ---------------------


class MarketPulseResponse(BaseModel):
    as_of: str
    india_vix: float
    sector_indices_change_pct: dict[str, float]
    global_indices_change_pct: dict[str, float]


class MarketHoursResponse(BaseModel):
    is_open: bool
    as_of: str


class HolidayEntryResponse(BaseModel):
    date: str
    weekday: str
    name: str | None
    source: str
    on_weekend: bool


class SpecialSessionEntryResponse(BaseModel):
    date: str
    weekday: str
    opens: str  # HH:MM, IST
    closes: str  # HH:MM, IST
    name: str
    # The day is otherwise a holiday or a weekend (Muhurat trading on Diwali ...).
    on_closed_day: bool


class HolidaysResponse(BaseModel):
    year: int
    holidays: list[HolidayEntryResponse]
    # Sessions outside the regular hours, entered in Settings from NSE's circulars. Only the
    # Screener's session clock honours them; the trading layer's market hours do not.
    special_sessions: list[SpecialSessionEntryResponse] = []
    # False: the calendar file lists nothing for this year, so its movable holidays (Holi, Eid,
    # Diwali ...) are being treated as trading days. `warning` says so in words.
    calendar_file_covers_year: bool
    warning: str | None


class IndicatorSeriesResponse(BaseModel):
    symbol: str
    dates: list[str]
    close: list[float]
    sma: list[float | None]
    sma_window: int
    ema: list[float | None]
    ema_span: int
    rsi: list[float | None]
    rsi_period: int
    macd: list[float | None]
    macd_signal: list[float | None]
    macd_histogram: list[float | None]
    bollinger_upper: list[float | None]
    bollinger_middle: list[float | None]
    bollinger_lower: list[float | None]
    # What the series was computed with, so a chart's title says what is drawn (the SMA, EMA and RSI
    # carry theirs above).
    macd_fast: int
    macd_slow: int
    macd_signal_period: int
    bollinger_window: int
    bollinger_std: float
    lookback_days: int


class FreshnessRecordResponse(BaseModel):
    symbol: str
    data_type: str
    data_date: date_type
    row_count: int
    ingested_at: str


class LiveOptionChainEntryResponse(BaseModel):
    """Mirrors src.brokers.base.OptionChainEntry -- a real per-strike row
    from whichever broker is configured (Phase 16 audit follow-up D).
    Every optional field is genuinely `None`, never a fabricated `0.0`,
    when the broker's own response didn't carry it.

    `call_iv`/`put_iv` are only ever a real, broker-reported figure
    (Upstox). `call_iv_computed`/`put_iv_computed` are a *modeled*
    Black-Scholes estimate (`src.engine.options_pricing`), filled in by
    the route only when the broker itself reported no IV (Zerodha,
    whose API has no options-greeks field at all) and enough real data
    (LTP, spot, time to expiry) exists to solve for one -- the two are
    never merged into a single field, so a client can never mistake a
    modeled number for a broker-reported one."""

    strike: float
    call_symbol: str | None
    put_symbol: str | None
    call_ltp: float | None
    put_ltp: float | None
    call_oi: float | None
    put_oi: float | None
    call_iv: float | None
    put_iv: float | None
    call_iv_computed: float | None = None
    put_iv_computed: float | None = None


class LiveOptionChainResponse(BaseModel):
    """`underlying_ltp`/`atm_strike` are best-effort: a failed spot-quote
    lookup (e.g. the underlying's own instrument key doesn't resolve to a
    quotable symbol) leaves both `None` rather than failing the whole
    chain response, which already has real per-strike data worth
    returning on its own."""

    broker: str
    underlying: str
    expiry: str
    underlying_ltp: float | None = None
    atm_strike: float | None = None
    entries: list[LiveOptionChainEntryResponse]


class InstrumentResponse(BaseModel):
    symbol: str
    exchange: str
    instrument_type: str
    isin: str | None
    lot_size: int
    tick_size: float
    underlying_symbol: str | None
    expiry_date: date_type | None
    strike_price: float | None
    option_type: str | None
    is_active: bool
    last_synced_at: str


class MarketDataProvenanceResponse(BaseModel):
    id: uuid.UUID
    pipeline: str
    source: str
    status: str
    symbols_processed: int
    rows_ingested: int
    error_message: str | None
    details: dict[str, Any] | None
    started_at: str
    completed_at: str


class PipelineStatusEntry(BaseModel):
    pipeline: str
    last_run_status: str | None
    last_run_at: str | None
    last_run_source: str | None
    last_error: str | None
    last_success_at: str | None


class DatalakeStatusResponse(BaseModel):
    as_of: str
    pipelines: list[PipelineStatusEntry]
    symbols_with_daily_data: int
    symbols_with_intraday_data: int
    most_recent_daily_data_date: date_type | None
    most_recent_intraday_data_date: date_type | None
    # The day a backtest requires daily data for (the last trading day before today, IST), and how
    # many trading days the newest daily data is short of it: 0 is current, null when the lake holds
    # no daily data at all.
    required_daily_data_date: date_type
    daily_data_behind_trading_days: int | None


class RunDailyIngestionRequest(BaseModel):
    symbols: list[str] = Field(min_length=1)
    as_of: date_type | None = None


class RunIntradayIngestionRequest(BaseModel):
    symbols: list[str] = Field(min_length=1)
    day: date_type | None = None


class RunCorporateActionsIngestionRequest(BaseModel):
    symbols: list[str] = Field(min_length=1)
    since: date_type | None = None


class RunInstrumentMasterSyncRequest(BaseModel):
    symbols: list[str] = Field(min_length=1)


class RunBhavcopyFallbackRequest(BaseModel):
    symbols: list[str] = Field(min_length=1)
    day: date_type
    segment: Literal["equity", "fo"] = "equity"


# --- Phase 11: Audit & Observability (Build Spec §19) -----------------------


class AuditLogEntryResponse(BaseModel):
    id: uuid.UUID
    sequence: int
    previous_hash: str
    hash: str
    actor: str
    action: str
    entity_type: str | None
    entity_id: str | None
    details: dict[str, Any] | None
    correlation_id: str | None
    created_at: str


class AuditChainVerifyResponse(BaseModel):
    diverged: bool
    archive_internally_valid: bool
    live_db_matches_archive: bool
    first_diverged_sequence: int | None
    reason: str | None
    entries_checked_in_db_chain: int
    db_chain_valid: bool
    db_chain_reason: str | None


class AuditTradeTraceResponse(BaseModel):
    """Phase 21 (docs/phase20-old-vs-new-comparison.md item 26): every real
    audit_log row for one entity_id, in chronological order -- the same
    data GET /audit/entries?entity_id=... already returns, shaped as a
    purpose-built trace instead of a generic filtered list."""

    entity_id: str
    entry_count: int
    entries: list[AuditLogEntryResponse]


class AuditActorSummaryResponse(BaseModel):
    actor: str
    action_count: int
    first_seen: str | None
    last_seen: str | None
    # action -> count, most-frequent first.
    actions: dict[str, int]


class AuditFacetsResponse(BaseModel):
    """The values the audit filters can be set to. `truncated` is true when any list was cut at the
    server's limit, so the console can say the list is not complete."""

    actors: list[str]
    entity_types: list[str]
    actions: list[str]
    truncated: bool


# --- Phase 12: Notifications & Omni-Channel (Build Spec §18) ----------------


def _check_alert_levels(levels: list[str] | None) -> list[str] | None:
    """Only the fixed alert levels can be subscribed to: an unknown string used to be stored and
    never matched, so the channel silently received nothing."""
    from src.notifications.types import AlertLevel

    if levels is None:
        return levels
    known = {level.value for level in AlertLevel}
    unknown = sorted(set(levels) - known)
    if unknown:
        raise ValueError(f"unknown alert level(s) {unknown}; known: {sorted(known)}")
    return levels


class WriteNotificationChannelRequest(BaseModel):
    """Write-only by design (Build Spec §20), same posture as
    WriteBrokerCredentialsRequest above -- no response schema echoes
    bot_token/webhook_url/webhook_secret_token/public_key/signing_secret
    back. allowed_sender_ids/alert_levels/enabled are not secrets and do
    come back on NotificationChannelStatusResponse.

    A field that is **absent** from the request keeps the channel's stored value; a field sent
    as `null` (or `[]`) clears it. Before, an absent field was cleared, so saving only the alert
    levels erased the channel's token and chat id."""

    enabled: bool = True
    bot_token: str | None = None
    chat_id: str | None = None
    webhook_url: str | None = None
    webhook_secret_token: str | None = None
    public_key: str | None = None
    signing_secret: str | None = None
    allowed_sender_ids: list[str] = Field(default_factory=list)
    alert_levels: list[str] = Field(default_factory=list)

    @field_validator("alert_levels")
    @classmethod
    def _known_alert_levels(cls, levels: list[str]) -> list[str]:
        return _check_alert_levels(levels) or []


class UpdateNotificationChannelRequest(BaseModel):
    """Change a configured channel's non-secret settings. It cannot carry a secret, so a client
    that only toggles an alert level has no way to touch the token. At least one field is needed;
    `alert_levels: []` unsubscribes the channel from everything."""

    enabled: bool | None = None
    alert_levels: list[str] | None = None
    allowed_sender_ids: list[str] | None = None

    @field_validator("alert_levels")
    @classmethod
    def _known_alert_levels(cls, levels: list[str] | None) -> list[str] | None:
        return _check_alert_levels(levels)


class NotificationChannelStatusResponse(BaseModel):
    channel: str
    configured: bool
    enabled: bool
    allowed_sender_ids: list[str]
    alert_levels: list[str]


class EngineAlertResponse(BaseModel):
    id: uuid.UUID
    key: str
    source: Literal["watcher", "event", "alertmanager"]
    kind: str
    severity: Literal["critical", "warning", "info"]
    title: str
    detail: str
    subscription_id: uuid.UUID | None
    opened_at: datetime_type
    last_seen_at: datetime_type
    # None while it is still happening.
    resolved_at: datetime_type | None
    # When the opening notice went out to the channels; None if it cleared before it had lasted
    # long enough to be announced.
    notified_at: datetime_type | None


class EngineAlertListResponse(BaseModel):
    # Across all sources and independent of `limit`, so the top-bar count is the real number.
    open_count: int
    critical_open_count: int
    alerts: list[EngineAlertResponse]


class AlertmanagerStatusResponse(BaseModel):
    # False when the deployment has no Alertmanager (ALERTMANAGER_URL unset).
    configured: bool
    # None when it was not asked (not configured); otherwise whether /-/healthy answered.
    reachable: bool | None
    detail: str
    # The webhook token exists on its volume.
    token_ready: bool
    # Newest alert Prometheus has sent through it: the proof the whole path works.
    last_alert_received_at: datetime_type | None
    # The channels an alert about the backend being down reaches straight from Alertmanager.
    direct_channels: list[str] = []
    # Newest test alert (Settings > Notification channels) that came back and was sent on.
    last_test_delivered_at: datetime_type | None = None


class AlertmanagerTestResponse(BaseModel):
    sent_at: datetime_type
    # Alertmanager resolves it by itself then, and the channels are told it cleared.
    resolves_at: datetime_type
    direct_channels: list[str]


class DetectTelegramChatIdRequest(BaseModel):
    bot_token: str = Field(min_length=1)


class DetectTelegramChatIdResponse(BaseModel):
    ok: bool
    chat_id: str | None = None
    chat_label: str | None = None
    detail: str


class TestNotificationChannelRequest(BaseModel):
    """All fields optional and override-only: an empty body tests whatever
    is already saved for this channel; any field set here is used in place
    of the saved value for this one test call without persisting it --
    "test before you save" for a wizard step, per WriteNotificationChannelRequest's
    same fields."""

    bot_token: str | None = None
    chat_id: str | None = None
    webhook_url: str | None = None


class TestNotificationChannelResponse(BaseModel):
    channel: str
    ok: bool
    status_code: int | None = None
    error: str | None = None
    tested_at: str


# --- Settings redesign: LLM provider credentials + test/discovery ----------


class WriteLlmProviderCredentialsRequest(BaseModel):
    """Write-only by design, same posture as WriteBrokerCredentialsRequest
    above -- api_key is never echoed back. base_url is required for
    "custom" (no api_key needed there); optional for every hosted provider
    (only meaningful as an override, e.g. an OpenAI-compatible proxy)."""

    api_key: str | None = None
    base_url: str | None = None
    # What `model: "auto"` resolves to on this provider. Omitted keeps the
    # stored one, so re-entering a key doesn't lose the chosen model.
    default_model: str | None = None


class WriteLlmProviderDefaultModelRequest(BaseModel):
    """`null` clears it (falls back to the built-in default, if any)."""

    model: str | None = Field(default=None, max_length=200)


class LlmProviderStatusResponse(BaseModel):
    provider: str
    configured: bool
    base_url: str | None = None
    in_fallback_order: bool
    # Operator-chosen model for `auto`, and the built-in one used when
    # none is chosen (None for Ollama/Custom/Hugging Face, which need one).
    default_model: str | None = None
    builtin_default_model: str | None = None


class LlmProviderTestResult(BaseModel):
    provider: str
    ok: bool
    detail: str
    latency_ms: float | None = None


class LlmProviderModel(BaseModel):
    id: str
    label: str | None = None


class LlmProviderModelsResponse(BaseModel):
    provider: str
    models: list[LlmProviderModel]


# --- Phase 12: In-app chat (Build Spec §18) ---------------------------------


def _chat_title(value: str | None) -> str | None:
    """A title without the spaces around it, and not blank: a chat the list shows as an empty row
    cannot be found or opened."""
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        raise ValueError("A chat needs a title.")
    return stripped


class CreateChatSessionRequest(BaseModel):
    title: str = Field(default="New chat", max_length=200)
    # Which LLM provider answers, or none for the configured fallback order ("auto"). It used to
    # accept any text, and a session holding a name that is not a provider failed every message.
    model: LlmProvider | None = None

    _title = field_validator("title")(_chat_title)


class UpdateChatSessionRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    model: LlmProvider | None = None
    clear_model: bool = False
    pinned: bool | None = None

    _title = field_validator("title")(_chat_title)


class ChatSessionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    model: str | None
    pinned: bool
    created_by: str
    created_at: datetime_type
    updated_at: datetime_type


class ChatMessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    session_id: uuid.UUID
    role: str
    content: str
    provider: str | None
    aborted: bool
    created_at: datetime_type


class SendChatMessageRequest(BaseModel):
    content: str = Field(min_length=1)


class HostVitals(BaseModel):
    cpu_percent: float
    memory_percent: float
    memory_used_mb: float
    uptime_seconds: float


class LlmProviderHealthVitals(BaseModel):
    """One provider's real failure/success tracking from the live
    `LlmRouter` singleton (src.agents.llm_router.ProviderHealth) --
    `last_failure_at`/`last_success_at` are `None` until that provider has
    genuinely been called at least once this process's lifetime, never a
    fabricated timestamp."""

    provider: str
    last_failure_at: str | None
    last_success_at: str | None
    served_as_fallback: bool


class LlmVitals(BaseModel):
    """`token_usage_today` only ever contains a provider once it has
    genuinely been called today (Asia/Kolkata calendar day) -- a provider
    absent from the dict is honestly "no calls yet today", never a
    fabricated `0`. `provider_health` is in the router's live fallback
    order (first entry is the currently-active provider)."""

    active_provider: str | None
    token_usage_today: dict[str, int]
    provider_health: list[LlmProviderHealthVitals]


class LatencyVitals(BaseModel):
    """A real trailing-`window` percentile queried from Prometheus at
    request time (src.observability.vitals), not a since-start average --
    `None` when Prometheus is unreachable or the window has no samples yet,
    never a fabricated `0.0`."""

    order_dispatch_p50_ms: float | None
    order_dispatch_p95_ms: float | None
    window: str
    budget_ms: float


class MarketVitals(BaseModel):
    is_open: bool
    next_event_at: str


class SystemVitalsResponse(BaseModel):
    """See src.observability.vitals's module docstring for why each of
    these three groups is read a genuinely different way rather than all
    forced through one shared "since process start" shape."""

    host: HostVitals
    llm: LlmVitals
    latency: LatencyVitals
    market: MarketVitals
    as_of: str


class OperatingValueResponse(BaseModel):
    """One value in Settings > Operating values (src.core.operator_settings)."""

    key: str
    group: str
    group_label: str
    label: str
    help: str
    kind: Literal["number", "integer", "choice"]
    unit: str | None
    minimum: float | None
    maximum: float | None
    choices: list[str]
    nullable: bool
    value: float | int | str | None
    default: float | int | str | None
    # True while a value saved in Settings replaces the default.
    overridden: bool
    updated_by: str | None
    updated_at: str | None


class OperatingValuesResponse(BaseModel):
    values: list[OperatingValueResponse]


class SetOperatingValueRequest(BaseModel):
    # A number, a choice, or null (only where the value may be unset).
    value: float | int | str | None


class AddNseHolidayRequest(BaseModel):
    date: date_type
    name: str = Field(max_length=200)


class NseHolidayChangeResponse(BaseModel):
    date: str
    name: str


class FoUnderlyingResponse(BaseModel):
    symbol: str
    kind: str  # index | stock
    name: str
    lot_size: int | None
    lot_month: str | None  # the contract month the lot size is for, e.g. "DEC-26"
    sector: str | None  # None: unclassified (the sector file does not list it), or an index
    sector_source: str | None
    sector_as_of: str | None
    first_seen: str
    last_seen: str


class FoCrossCheckResponse(BaseModel):
    source: str
    agrees: bool
    missing_there: list[str]
    only_there: list[str]


class FoUniverseResponse(BaseModel):
    loaded: bool
    # Said when nothing is loaded, or what is loaded is not current: in words, never a guess.
    notice: str | None
    fetch: str  # on | off: whether the app downloads the files itself
    list_source: str | None
    list_as_of: str | None
    list_error: str | None  # the newest run failed after the last good one: why
    sectors_source: str | None
    sectors_as_of: str | None
    sectors_error: str | None
    indices: int
    stocks: int
    unclassified: list[str]
    cross_check: FoCrossCheckResponse | None
    underlyings: list[FoUnderlyingResponse]


class FoUniverseFileRequest(BaseModel):
    # The file's text: NSE's fo_mktlots.csv, or NSE Indices' constituents CSV.
    content: str = Field(max_length=2 * 1024 * 1024)


class FoUniverseChangeResponse(BaseModel):
    indices: int
    stocks: int
    added: list[str]
    dropped: list[str]
    unclassified: list[str]
    problems: list[str]


class AddNseSpecialSessionRequest(BaseModel):
    date: date_type
    opens: time_type
    closes: time_type
    name: str = Field(max_length=200)


class NseSpecialSessionChangeResponse(BaseModel):
    date: str
    opens: str
    closes: str
    name: str


class BrokerRecordingResponse(BaseModel):
    name: str
    session: str  # open | closed
    captured_at: datetime_type
    size_bytes: int


class BrokerRecordingsResponse(BaseModel):
    """Upstox's quote answers the app recorded (gap G17), newest first."""

    recordings: list[BrokerRecordingResponse]
    # The kinds still to be recorded (open, closed); empty once there is one of each.
    still_needed: list[str]


class RatioStepResponse(BaseModel):
    day: date_type
    ratio_before: float
    ratio_after: float


class DayDifferenceResponse(BaseModel):
    day: date_type
    zerodha_close: float
    upstox_close: float
    # (zerodha / upstox - 1) in percent
    difference_pct: float


class BrokerComparisonResponse(BaseModel):
    symbol: str
    start: date_type
    end: date_type
    days_compared: int
    days_differing: int
    max_difference_pct: float | None
    only_zerodha: int
    only_upstox: int
    # Each day the ratio between the two brokers' closes moves: where an adjustment differs.
    steps: list[RatioStepResponse]
    largest: list[DayDifferenceResponse]


class ReadinessCheckResponse(BaseModel):
    key: str
    label: str
    ok: bool
    detail: str
    # Where to put it right.
    where: str


class FirstSessionReadinessResponse(BaseModel):
    """What the app can check before the first live session (src/orchestration/readiness.py)."""

    ready: bool
    checks: list[ReadinessCheckResponse]


# ---- company results, valuation and the macro calendar (gap G28) ----


class FetchStatusResponse(BaseModel):
    """The newest run of one fetch (market_data_provenance)."""

    pipeline: str
    status: str | None
    completed_at: str | None
    failed: list[str]
    error: str | None


class QuarterResponse(BaseModel):
    period_start: str
    period_end: str
    consolidated: bool
    revenue: str | None
    revenue_basis: str
    net_profit: str | None
    eps_basic: str | None
    audited: bool | None
    filed_at: str | None
    filing_url: str


class ValuationResponse(BaseModel):
    close: str | None
    close_date: str | None
    trailing_eps: str | None
    eps_quarters: list[str]
    pe: str | None
    earnings_yield_pct: str | None
    gap: str | None
    # How the trailing EPS was worked out when not a plain sum (a split or bonus restated).
    note: str | None = None


class CompanyFundamentalsResponse(BaseModel):
    symbol: str
    quarters: list[QuarterResponse]
    valuation: ValuationResponse


class FundamentalsCoverageEntry(BaseModel):
    symbol: str
    quarters: int
    newest_quarter: str | None


class FundamentalsCoverageResponse(BaseModel):
    """Which subscribed shares have results held, and how the last fetch went."""

    symbols: list[FundamentalsCoverageEntry]
    fetch: FetchStatusResponse


class MacroEventResponse(BaseModel):
    id: uuid.UUID
    day: str
    kind: str
    title: str
    source: str
    source_url: str | None
    added_by: str | None
    upcoming: bool


class MacroIndicatorResponse(BaseModel):
    indicator: str
    month: str
    value_pct: str
    base_year: str
    stale: bool


class MacroCalendarResponse(BaseModel):
    events: list[MacroEventResponse]
    indicators: list[MacroIndicatorResponse]
    fetch: FetchStatusResponse


class AddMacroEventRequest(BaseModel):
    day: date_type
    kind: Literal["rbi_policy", "cpi", "iip", "gdp", "other"]
    title: str = Field(min_length=3, max_length=160)


# ---- the minute Screener (src.orchestration.screener_minute; analytics, not advice) ----


class ScreenerStatusResponse(BaseModel):
    # off | no_broker | token_expired | closed | starting | preparing | running | idle
    state: str
    detail: str  # in words, for the page: why nothing is computed, or what is being done
    broker: str | None
    session: str | None  # "regular", or a special session's name, while one is in progress
    universe: int  # F&O stocks screened today
    last_sweep_at: str | None
    last_minute_at: str | None
    baselines_ready: bool  # daily ATR and reference levels loaded for today
    stale: int  # stocks whose quote stopped updating, left off the boards
    partial_data: bool  # more than 20% of the universe stale
    # How prices are read now: "polling" (quotes every 5 s) or "streaming" (Kite's WebSocket);
    # `feed_detail` says why it is polling when streaming was chosen ("" otherwise).
    feed: str = "polling"
    feed_detail: str = ""
    last_tick_at: str | None = None
    disclaimer: str


class ScreenerBarCheckResponse(BaseModel):
    """How one session's in-session bars compared with the official candles that replaced them
    (`agreement`, src/engine/screener/bar_builder.py). Shares and gaps are None when no minute was
    compared (a session recovered after a restart has no in-session bars)."""

    samples: dict[str, int]  # samples fed to the bar builders, by feed: polling, streaming
    minutes: int
    high_exact_share: float | None
    low_exact_share: float | None
    high_gap_pct_mean: float | None
    low_gap_pct_mean: float | None
    high_gap_pct_max: float | None
    low_gap_pct_max: float | None


class ScreenerFeedCheckResponse(BaseModel):
    day: str
    recovered: bool
    backfilled: bool  # downloaded official candles: never had in-session bars, so no check
    stocks: int
    bar_check: ScreenerBarCheckResponse | None  # None: backfilled, or kept before phase g6


class ScreenerFeedQualityResponse(BaseModel):
    sessions: list[ScreenerFeedCheckResponse]  # newest first, the last 25 kept sessions at most
    disclaimer: str


class ScreenerBoardRowResponse(BaseModel):
    rank: int
    previous_rank: int | None  # None: not on this board a minute before
    symbol: str
    sector: str | None  # None: unclassified (never guessed)
    score: int
    last_price: float
    components: dict[str, float | None]
    missing: list[str]  # components that could not be computed, by name
    efficiency_ratio: float | None
    rvol: float | None


class ScreenerSessionResponse(BaseModel):
    kind: str
    name: str | None
    closes: str


class ScreenerBoardResponse(BaseModel):
    status: ScreenerStatusResponse
    # False: nothing was ever screened (empty boards), or the board is a past session's.
    live: bool
    as_of: str | None
    day: str | None
    session: ScreenerSessionResponse | None
    final: bool  # the session's last board, rebuilt from the official candles after the close
    universe: int
    stale: int
    partial_data: bool
    baselines_ready: bool
    bullish: list[ScreenerBoardRowResponse]
    bearish: list[ScreenerBoardRowResponse]
    off_board: dict[str, str]  # symbol -> why it is on neither board
    disclaimer: str


class ScreenerOverviewPointResponse(BaseModel):
    symbol: str
    sector: str | None
    x: float | None  # the day's move in daily ATRs
    y: int | None  # direction times score
    rvol: float | None
    change: int


class ScreenerBreadthResponse(BaseModel):
    advancers: int
    decliners: int
    unchanged: int


class ScreenerSectorRowResponse(BaseModel):
    sector: str
    members: int
    median_move: float | None  # None: fewer than 3 members with data
    advancers_share: float | None
    mean_strength: float | None


class ScreenerOverviewResponse(BaseModel):
    status: ScreenerStatusResponse
    live: bool
    as_of: str | None
    day: str | None
    points: list[ScreenerOverviewPointResponse]
    breadth: ScreenerBreadthResponse
    sectors: list[ScreenerSectorRowResponse]
    leading: list[str]
    lagging: list[str]
    disclaimer: str


class ScreenerScoreResponse(BaseModel):
    state: str
    score: int | None
    direction: int
    reason: str
    components: dict[str, float | None]
    missing: list[str]
    efficiency_ratio: float | None
    rvol: float | None


class ScreenerOrderBlockResponse(BaseModel):
    direction: int
    status: str  # fresh | tested | mitigated
    top: float
    bottom: float
    event_kind: str
    has_fvg: bool
    prior_session: bool
    formed_at: str | None
    candle_at: str | None
    tested_at: str | None
    mitigated_at: str | None


class ScreenerStructureResponse(BaseModel):
    kind: str
    direction: int
    at: str | None
    level: float


class ScreenerLiquidityResponse(BaseModel):
    kind: str
    side: str
    level: float
    bottom: float
    top: float
    status: str
    known_at: str | None
    event_at: str | None


class ScreenerPriceLevelResponse(BaseModel):
    price: float
    reasons: list[str]


class ScreenerSymbolResponse(BaseModel):
    status: ScreenerStatusResponse
    source: str  # "live", or the stored session's day
    symbol: str
    as_of: str | None
    last_price: float
    vwap: float | None
    atr_1m: float | None
    score: ScreenerScoreResponse
    # [time, open, high, low, close, volume, oi]: today's minute bars (official candles where the
    # broker has them, sampled quotes otherwise)
    bars: list[list[Any]]
    order_blocks: list[ScreenerOrderBlockResponse]
    structure: list[ScreenerStructureResponse]
    liquidity: list[ScreenerLiquidityResponse]
    support: list[ScreenerPriceLevelResponse]
    resistance: list[ScreenerPriceLevelResponse]
    disclaimer: str


class JournalEntryRequest(BaseModel):
    """A trade written down in Screener > Journal. Times carry their offset (an IST time is
    sent as +05:30); an exit is both its time and its price, or neither while the trade is open.
    `instrument` is what was traded (for options the prices are the premium); `actual_charges`,
    from the contract note, replaces the estimated charges. Used to add an entry and to replace
    one."""

    symbol: str = Field(min_length=1, max_length=32)
    side: Literal["long", "short"]
    instrument: Literal["equity", "futures", "options"] = "equity"
    quantity: int = Field(gt=0, le=10_000_000)
    entered_at: AwareDatetime
    entry_price: float = Field(gt=0, le=10_000_000)
    exited_at: AwareDatetime | None = None
    exit_price: float | None = Field(default=None, gt=0, le=10_000_000)
    actual_charges: float | None = Field(default=None, ge=0, le=10_000_000)
    tags: list[str] = Field(default_factory=list, max_length=20)
    notes: str = Field(default="", max_length=4000)

    @field_validator("symbol")
    @classmethod
    def _upper_symbol(cls, symbol: str) -> str:
        return symbol.strip().upper()


class JournalBoardContextResponse(BaseModel):
    """Where the stock stood on the Screener's board at the entry time: a copy, kept with the
    entry. `where` is bullish, bearish, off (on neither board, `reason` says why) or absent (not
    screened on that board)."""

    as_of: str | None
    day: str | None
    final: bool
    where: Literal["bullish", "bearish", "off", "absent"]
    rank: int | None
    score: float | None
    reason: str | None


class JournalChargeEstimateResponse(BaseModel):
    """The cost model's charges for both legs of a closed trade: `basis` is intraday or delivery
    (the cash market), futures or options; each line in rupees; `total` their sum."""

    basis: Literal["intraday", "delivery", "futures", "options"]
    brokerage: float
    stt: float
    exchange_txn_charges: float
    sebi_fee: float
    stamp_duty: float
    gst: float
    total: float


class JournalEntryResponse(BaseModel):
    id: uuid.UUID
    symbol: str
    side: str
    instrument: str
    quantity: int
    entered_at: datetime_type
    entry_price: float
    exited_at: datetime_type | None
    exit_price: float | None
    # (exit - entry) x quantity, signed for the side; gross of charges. None while open.
    gross_pnl: float | None
    # Entered from the contract note; replaces the estimate.
    actual_charges: float | None
    # None while open, or when none can be made (`charges_estimate_note` says why).
    charges_estimate: JournalChargeEstimateResponse | None
    charges_estimate_note: str | None
    # The charges the net takes off, and where they come from ("actual" or "estimated").
    charges: float | None
    charges_source: Literal["actual", "estimated"] | None
    # gross_pnl less charges; None while open or with no charges to take off.
    net_pnl: float | None
    tags: list[str]
    notes: str
    screener_context: JournalBoardContextResponse | None
    screener_context_note: str | None
    created_by: str
    updated_by: str
    created_at: datetime_type
    updated_at: datetime_type


class ScreenerWatchResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    symbol: str
    added_by: str
    added_at: datetime_type


class AddScreenerWatchRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=32)

    @field_validator("symbol")
    @classmethod
    def _upper_symbol(cls, symbol: str) -> str:
        return symbol.strip().upper()


# ---- the Trading Day Orchestrator (src/orchestrator) ----------------------------------------


class OrchestratorStatusResponse(BaseModel):
    enabled: bool
    mode: str
    now: str
    day: str
    state: str
    label: str
    since: str | None
    until: str | None
    next_state: str | None
    session: dict[str, Any] | None
    source: str
    watching: list[str]
    triggered: dict[str, Any]
    playbooks: bool = False
    trading: dict[str, Any] | None = None


class OrchestratorTradeResponse(BaseModel):
    id: str
    day: str
    mode: str
    run_id: str | None
    playbook: str
    symbol: str
    side: str
    quantity: int
    entry_at: str
    entry_price: float
    stop: float
    target: float
    flat_by: str
    status: str
    exit_at: str | None
    exit_price: float | None
    exit_reason: str | None
    gross_pnl: float | None
    costs: float
    net_pnl: float | None
    mark_price: float | None
    odds: dict[str, Any]
    details: dict[str, Any]
    instrument: str = "equity"
    contract: str | None = None
    lot_size: int = 1
    legs: list[dict[str, Any]] = Field(default_factory=list)
    entry_value: float | None = None
    exit_value: float | None = None
    mark_value: float | None = None
    price_source: str | None = None
    modelled: bool = False


class PlaybookBacktestRequest(BaseModel):
    """A backtest of the playbooks: recorded days from `first_day` to `last_day` (at most 60 are
    played), the playbooks to play, and settings to change for it."""

    first_day: date_type
    last_day: date_type
    playbooks: list[Literal["orb", "ob_retest", "sweep_reversal"]] = Field(default_factory=list)
    settings: dict[str, float | str] = Field(default_factory=dict)
    watch_count: int = Field(default=10, ge=1, le=30)


class PlaybookBacktestResponse(BaseModel):
    id: str
    status: str
    requested_by: str
    started_at: str
    finished_at: str | None
    first_day: str | None
    last_day: str | None
    days: int
    params: dict[str, Any]
    results: dict[str, Any]
    error: str | None


class ResearchStudyRequest(BaseModel):
    days: int = Field(default=30, ge=4, le=120)
    watch_count: int = Field(default=10, ge=1, le=30)


class ResearchProposalResponse(BaseModel):
    id: str
    study_id: str
    key: str
    current: Any
    proposed: Any
    reason: str
    evidence: dict[str, Any]
    status: str
    decided_by: str | None
    decided_at: str | None
    created_at: str


class ResearchStudyResponse(BaseModel):
    id: str
    status: str
    requested_by: str
    started_at: str
    finished_at: str | None
    first_day: str | None
    last_day: str | None
    days: int
    params: dict[str, Any]
    results: dict[str, Any]
    report: str
    error: str | None
    proposals: list[ResearchProposalResponse]


class OrchestratorPnlResponse(BaseModel):
    """Today's money in one of the orchestrator's modes (from its own trades)."""

    mode: str
    day: str
    closed: int
    open: int
    realized_gross: float
    realized_costs: float
    realized_net: float
    open_net: float  # the open trades at their last mark, less the costs paid to open them
    marked_at: str | None


class LiveOrderResponse(BaseModel):
    """One of the orchestrator's live order tickets (src.orchestrator.live, Phase 7)."""

    id: str
    day: str
    kind: str
    trade_id: str | None
    symbol: str
    side: str
    quantity: int
    product: str
    phrase: str
    status: str
    autonomous: bool
    words: str
    plan: dict[str, Any]
    created_at: str
    expires_at: str | None
    decided_by: str | None
    decided_at: str | None
    broker_name: str | None
    broker_order_id: str | None
    quote_price: float | None
    fill_price: float | None
    reason: str | None


class LiveOrderDecisionRequest(BaseModel):
    """A yes names the order: its exact words, such as "BUY 44 SBIN K7Q2"."""

    words: str = Field(default="", max_length=128)


class OrchestratorReportResponse(BaseModel):
    id: str
    kind: str
    mode: str
    period_start: str
    period_end: str
    title: str
    body: str
    numbers: dict[str, Any]
    created_at: str


class OrchestratorDecisionResponse(BaseModel):
    id: str
    at: str
    day: str
    mode: str
    run_id: str | None
    state: str
    step: str
    verdict: str
    agent: str | None
    symbol: str | None
    playbook: str | None
    reason: str
    details: dict[str, Any]


class OrchestratorControlRequest(BaseModel):
    orchestrator: Literal["on", "off"]


class OrchestratorReplayRequest(BaseModel):
    day: date_type
    watch_count: int = Field(default=10, ge=1, le=50)
    # What-if values for this replay only (Phase 4); unset, the operating values apply.
    instrument: Literal["cash", "futures", "options"] | None = None
    option_structure: Literal["auto", "long", "debit_spread", "credit_spread"] | None = None
    capital: float | None = Field(default=None, ge=10_000, le=1e10)
    max_loss_per_trade: float | None = Field(default=None, ge=100, le=1e8)
    max_daily_loss: float | None = Field(default=None, ge=100, le=1e9)
    max_position_pct: float | None = Field(default=None, ge=1, le=100)

    def overrides(self) -> dict[str, Any]:
        keys = ("instrument", "option_structure", "capital", "max_loss_per_trade",
                "max_daily_loss", "max_position_pct")  # fmt: skip
        return {k: getattr(self, k) for k in keys if getattr(self, k) is not None}


class OrchestratorReplayResponse(BaseModel):
    run_id: str
    day: str
    source: str
    decisions: int
    watching: list[str]
    triggered: dict[str, Any]
    trading: dict[str, Any] | None = None
    overrides: dict[str, Any] = Field(default_factory=dict)


class RecordedDayResponse(BaseModel):
    day: str
    source: str


class LaneResponse(BaseModel):
    symbol: str
    opening_range: list[float] | None  # [low, high], once its 15 minutes are complete
    bars: list[list[Any]]  # [start "HH:MM", open, high, low, close], 5-minute bars, oldest first


class LanesResponse(BaseModel):
    day: str
    source: str
    lanes: list[LaneResponse]
