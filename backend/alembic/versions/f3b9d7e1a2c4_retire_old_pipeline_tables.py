"""one pipeline, stage D: drop the older pipeline's tables

NOT additive -- the one exception to "migrations are additive", made at the operator's request
(2026-12-14: one trading pipeline, and what is retired is deleted, its tables included). Before it
ran on the live stack: a fresh base backup, a pg_dump of exactly these tables
(backups/retired-tables-<date>.sql) and a restore drill of that dump into a scratch database
(docs/CLAUDE.md, "Stage D").

Drops the older pipeline's tables -- strategies and their versions, suggestions, backtests and
optimizations; paper and live subscriptions, positions, fills, orders, trades, intents, batch
authorisations, daily signals and Shadow Mode runs; portfolio recommendations and post-trade
review findings; the agent organisation's runs, plans, tasks, dependencies, decisions, events,
artefacts, pipeline events and operator guidance -- and the enum types only they used. The two
kept tables that pointed at them keep their columns, without the foreign key:
approval_requests.run_id and engine_alert_events.subscription_id.

The downgrade recreates the tables empty, as they were (their definitions from the live schema at
e7a1c5d9f4b6); their rows are in the dump.

Revision ID: f3b9d7e1a2c4
Revises: e7a1c5d9f4b6
Create Date: 2026-12-15
"""

from collections.abc import Sequence

from alembic import op

revision: str = "f3b9d7e1a2c4"
down_revision: str | None = "e7a1c5d9f4b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RETIRED_TABLES = (
    "paper_trading_subscriptions",
    "paper_positions",
    "paper_fills",
    "live_trading_subscriptions",
    "live_positions",
    "live_order_intents",
    "live_batch_authorizations",
    "orders",
    "trades",
    "daily_signals",
    "shadow_mode_runs",
    "strategies",
    "strategy_versions",
    "strategy_suggestions",
    "backtest_runs",
    "optimization_runs",
    "portfolio_recommendations",
    "trade_review_findings",
    "tasks",
    "task_dependencies",
    "organization_runs",
    "organizational_decisions",
    "organizational_events",
    "organizational_plans",
    "agent_pipeline_events",
    "result_artefacts",
    "operator_guidance",
)
RETIRED_TYPES = (
    "failure_class",
    "plan_status",
    "portfolio_recommendation_status",
    "run_source",
    "run_status",
    "run_type",
    "task_status",
)


def upgrade() -> None:
    op.execute(
        "ALTER TABLE approval_requests DROP CONSTRAINT IF EXISTS approval_requests_run_id_fkey"
    )
    op.execute(
        "ALTER TABLE engine_alert_events "
        "DROP CONSTRAINT IF EXISTS engine_alert_events_subscription_id_fkey"
    )
    op.execute(f"DROP TABLE IF EXISTS {', '.join(RETIRED_TABLES)} CASCADE")
    for name in RETIRED_TYPES:
        op.execute(f"DROP TYPE IF EXISTS {name}")


def downgrade() -> None:
    op.execute(RETIRED_SCHEMA)
    op.execute(
        "ALTER TABLE approval_requests ADD CONSTRAINT approval_requests_run_id_fkey "
        "FOREIGN KEY (run_id) REFERENCES organization_runs(id)"
    )
    op.execute(
        "ALTER TABLE engine_alert_events ADD CONSTRAINT engine_alert_events_subscription_id_fkey "
        "FOREIGN KEY (subscription_id) REFERENCES paper_trading_subscriptions(id) "
        "ON DELETE SET NULL"
    )


# The retired tables as pg_dump --schema-only printed them from the live database at e7a1c5d9f4b6,
# with the enum types first.
RETIRED_SCHEMA = """
CREATE TYPE failure_class AS ENUM ('transient', 'permanent');
CREATE TYPE plan_status AS ENUM ('accepted', 'rejected');
CREATE TYPE portfolio_recommendation_status AS ENUM ('pending', 'accepted', 'rejected');
CREATE TYPE run_source AS ENUM ('ui', 'schedule', 'chat', 'webhook');
CREATE TYPE run_status AS ENUM ('pending', 'planning', 'cannot_plan', 'running', 'paused', 'completed', 'failed', 'cancelled');
CREATE TYPE run_type AS ENUM ('standard', 'rerun');
CREATE TYPE task_status AS ENUM ('pending', 'ready', 'claimed', 'running', 'succeeded', 'failed', 'unsatisfiable', 'cancelled');

CREATE TABLE public.agent_pipeline_events (
    id uuid NOT NULL,
    run_id uuid NOT NULL,
    sequence bigint NOT NULL,
    event_type character varying(64) NOT NULL,
    node character varying(64),
    agent_id character varying(64),
    payload json,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE public.backtest_runs (
    id uuid NOT NULL,
    strategy_version_id uuid NOT NULL,
    symbol character varying(32) NOT NULL,
    start_date date NOT NULL,
    end_date date NOT NULL,
    status character varying(32) NOT NULL,
    refusal_reason text,
    friction_config json,
    metrics json,
    daily_returns json,
    trade_pnls json,
    walk_forward_result json,
    monte_carlo_result json,
    created_by character varying(128),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    data_source character varying(16) DEFAULT 'unknown'::character varying NOT NULL,
    trades json,
    signal_config json,
    CONSTRAINT ck_backtest_runs_data_source CHECK (((data_source)::text = ANY ((ARRAY['real'::character varying, 'synthetic'::character varying, 'supplied'::character varying, 'mixed'::character varying, 'unknown'::character varying])::text[]))),
    CONSTRAINT ck_backtest_runs_status CHECK (((status)::text = ANY ((ARRAY['pending'::character varying, 'completed'::character varying, 'refused_stale_data'::character varying, 'failed'::character varying])::text[])))
);

CREATE TABLE public.daily_signals (
    id uuid NOT NULL,
    subscription_id uuid NOT NULL,
    symbol character varying(32) NOT NULL,
    signal_type character varying(8) NOT NULL,
    reference_price double precision NOT NULL,
    consumed boolean NOT NULL,
    consumed_at timestamp with time zone,
    generated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_daily_signals_signal_type CHECK (((signal_type)::text = ANY ((ARRAY['BUY'::character varying, 'SELL'::character varying])::text[])))
);

CREATE TABLE public.live_batch_authorizations (
    id uuid NOT NULL,
    strategy_id uuid NOT NULL,
    authorized_by character varying(128) NOT NULL,
    max_intents integer NOT NULL,
    max_notional_per_intent double precision NOT NULL,
    intents_used integer NOT NULL,
    window_start timestamp with time zone NOT NULL,
    window_end timestamp with time zone NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_live_batch_authorizations_intents_used CHECK (((intents_used >= 0) AND (intents_used <= max_intents))),
    CONSTRAINT ck_live_batch_authorizations_max_intents CHECK ((max_intents > 0)),
    CONSTRAINT ck_live_batch_authorizations_max_notional CHECK ((max_notional_per_intent > (0)::double precision)),
    CONSTRAINT ck_live_batch_authorizations_window_order CHECK ((window_end > window_start))
);

CREATE TABLE public.live_order_intents (
    id uuid NOT NULL,
    strategy_id uuid NOT NULL,
    symbol character varying(32) NOT NULL,
    side character varying(8) NOT NULL,
    quantity integer NOT NULL,
    intent_type character varying(8) NOT NULL,
    generated_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    status character varying(24) NOT NULL,
    approved_by character varying(128),
    approved_at timestamp with time zone,
    resulting_order_id uuid,
    batch_authorization_id uuid,
    CONSTRAINT ck_live_order_intents_intent_type CHECK (((intent_type)::text = ANY ((ARRAY['entry'::character varying, 'exit'::character varying, 'stop'::character varying])::text[]))),
    CONSTRAINT ck_live_order_intents_side CHECK (((side)::text = ANY ((ARRAY['buy'::character varying, 'sell'::character varying])::text[]))),
    CONSTRAINT ck_live_order_intents_status CHECK (((status)::text = ANY ((ARRAY['pending_approval'::character varying, 'approved'::character varying, 'rejected'::character varying, 'expired'::character varying, 'submitted'::character varying, 'failed'::character varying, 'generated'::character varying, 'capped'::character varying])::text[])))
);

CREATE TABLE public.live_positions (
    id uuid NOT NULL,
    strategy_id uuid NOT NULL,
    symbol character varying(32) NOT NULL,
    quantity integer NOT NULL,
    avg_cost double precision NOT NULL,
    realized_pnl double precision NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    costs_total double precision DEFAULT '0'::double precision NOT NULL
);

CREATE TABLE public.live_trading_subscriptions (
    id uuid NOT NULL,
    strategy_id uuid NOT NULL,
    symbol character varying(32) NOT NULL,
    broker_name character varying(32) NOT NULL,
    builtin_strategy character varying(32) NOT NULL,
    sma_window integer NOT NULL,
    initial_capital double precision NOT NULL,
    stop_loss_pct double precision NOT NULL,
    position_size_pct double precision NOT NULL,
    intent_expiry_seconds integer NOT NULL,
    is_active boolean NOT NULL,
    last_signal_type character varying(8),
    last_signal_reference_price double precision,
    last_signal_generated_at timestamp with time zone,
    tick_cursor character varying(64) NOT NULL,
    created_by character varying(128),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    autonomous_trading_enabled boolean DEFAULT false NOT NULL,
    autonomy_enabled_by character varying(128),
    autonomy_enabled_at timestamp with time zone,
    max_intents_per_window integer DEFAULT 5 NOT NULL,
    rate_limit_window_minutes integer DEFAULT 60 NOT NULL,
    max_notional_per_intent double precision DEFAULT '50000'::double precision NOT NULL,
    CONSTRAINT ck_live_trading_subscriptions_builtin_strategy CHECK (((builtin_strategy)::text = ANY ((ARRAY['always_long'::character varying, 'sma_crossover'::character varying])::text[]))),
    CONSTRAINT ck_live_trading_subscriptions_intent_expiry_seconds CHECK (((intent_expiry_seconds > 0) AND (intent_expiry_seconds <= 300))),
    CONSTRAINT ck_live_trading_subscriptions_last_signal_type CHECK (((last_signal_type IS NULL) OR ((last_signal_type)::text = ANY ((ARRAY['BUY'::character varying, 'SELL'::character varying])::text[])))),
    CONSTRAINT ck_live_trading_subscriptions_max_intents_per_window CHECK ((max_intents_per_window > 0)),
    CONSTRAINT ck_live_trading_subscriptions_max_notional_per_intent CHECK ((max_notional_per_intent > (0)::double precision)),
    CONSTRAINT ck_live_trading_subscriptions_rate_limit_window_minutes CHECK ((rate_limit_window_minutes > 0))
);

CREATE TABLE public.operator_guidance (
    id uuid NOT NULL,
    message text NOT NULL,
    created_by character varying(255) NOT NULL,
    is_active boolean NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    deactivated_at timestamp with time zone
);

CREATE TABLE public.optimization_runs (
    id uuid NOT NULL,
    strategy_version_id uuid NOT NULL,
    objective_metric character varying(32) NOT NULL,
    n_trials integer NOT NULL,
    best_params json,
    best_value double precision,
    param_importance json,
    created_by character varying(128),
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE public.orders (
    id uuid NOT NULL,
    live_order_intent_id uuid NOT NULL,
    strategy_id uuid NOT NULL,
    symbol character varying(32) NOT NULL,
    side character varying(8) NOT NULL,
    quantity integer NOT NULL,
    broker_name character varying(32) NOT NULL,
    broker_order_id character varying(128),
    status character varying(16) NOT NULL,
    failure_reason character varying(512),
    submitted_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_orders_side CHECK (((side)::text = ANY ((ARRAY['buy'::character varying, 'sell'::character varying])::text[]))),
    CONSTRAINT ck_orders_status CHECK (((status)::text = ANY ((ARRAY['submitted'::character varying, 'failed'::character varying])::text[])))
);

CREATE TABLE public.organization_runs (
    id uuid NOT NULL,
    objective text NOT NULL,
    source public.run_source NOT NULL,
    run_type public.run_type NOT NULL,
    status public.run_status NOT NULL,
    source_run_id uuid,
    failure_class public.failure_class,
    error text,
    started_at timestamp with time zone,
    completed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE public.organizational_decisions (
    id uuid NOT NULL,
    run_id uuid NOT NULL,
    task_id uuid,
    decision_type character varying(128) NOT NULL,
    subject_artefact_id uuid,
    verdict character varying(128) NOT NULL,
    rationale text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE public.organizational_events (
    id uuid NOT NULL,
    run_id uuid NOT NULL,
    sequence bigint NOT NULL,
    event_type character varying(128) NOT NULL,
    payload json,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE public.organizational_plans (
    id uuid NOT NULL,
    run_id uuid NOT NULL,
    attempt_number integer NOT NULL,
    status public.plan_status NOT NULL,
    objective text NOT NULL,
    planner_output json,
    validation_errors json,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE public.paper_fills (
    id uuid NOT NULL,
    subscription_id uuid NOT NULL,
    symbol character varying(48) NOT NULL,
    side character varying(8) NOT NULL,
    order_group_id uuid NOT NULL,
    leg_index integer NOT NULL,
    requested_quantity integer NOT NULL,
    filled_quantity integer NOT NULL,
    avg_fill_price double precision,
    fully_filled boolean NOT NULL,
    realized_pnl double precision NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    data_source character varying(16) DEFAULT 'unknown'::character varying NOT NULL,
    costs_total double precision DEFAULT '0'::double precision NOT NULL,
    costs_breakdown json,
    administrative boolean DEFAULT false NOT NULL,
    CONSTRAINT ck_paper_fills_data_source CHECK (((data_source)::text = ANY ((ARRAY['real'::character varying, 'synthetic'::character varying, 'supplied'::character varying, 'mixed'::character varying, 'unknown'::character varying])::text[]))),
    CONSTRAINT ck_paper_fills_side CHECK (((side)::text = ANY ((ARRAY['buy'::character varying, 'sell'::character varying])::text[])))
);

CREATE TABLE public.paper_positions (
    id uuid NOT NULL,
    subscription_id uuid NOT NULL,
    symbol character varying(48) NOT NULL,
    quantity integer NOT NULL,
    avg_cost double precision NOT NULL,
    realized_pnl double precision NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    costs_total double precision DEFAULT '0'::double precision NOT NULL
);

CREATE TABLE public.paper_trading_subscriptions (
    id uuid NOT NULL,
    strategy_version_id uuid NOT NULL,
    symbol character varying(32) NOT NULL,
    builtin_strategy character varying(32) NOT NULL,
    sma_window integer NOT NULL,
    initial_capital double precision NOT NULL,
    stop_loss_pct double precision NOT NULL,
    position_size_pct double precision NOT NULL,
    is_active boolean NOT NULL,
    tick_cursor character varying(64) NOT NULL,
    created_by character varying(128),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    deactivated_at timestamp with time zone,
    deactivated_by character varying(128),
    deactivation_reason text,
    instrument_kind character varying(16) DEFAULT 'equity'::character varying NOT NULL,
    contract_symbol character varying(48),
    contract_expiry date,
    lot_size integer,
    lots integer DEFAULT 1 NOT NULL,
    option_strategy character varying(32),
    spread_width integer DEFAULT 2 NOT NULL,
    CONSTRAINT ck_paper_trading_subscriptions_builtin_strategy CHECK (((builtin_strategy)::text = ANY ((ARRAY['always_long'::character varying, 'sma_crossover'::character varying])::text[]))),
    CONSTRAINT ck_paper_trading_subscriptions_future_has_contract CHECK ((((instrument_kind)::text <> 'future'::text) OR ((contract_symbol IS NOT NULL) AND (contract_expiry IS NOT NULL) AND (lot_size IS NOT NULL)))),
    CONSTRAINT ck_paper_trading_subscriptions_instrument_kind CHECK (((instrument_kind)::text = ANY ((ARRAY['equity'::character varying, 'future'::character varying, 'option'::character varying])::text[]))),
    CONSTRAINT ck_paper_trading_subscriptions_option_has_strategy CHECK ((((instrument_kind)::text <> 'option'::text) OR ((option_strategy)::text = ANY ((ARRAY['long_option'::character varying, 'vertical_spread'::character varying])::text[]))))
);

CREATE TABLE public.portfolio_recommendations (
    id uuid NOT NULL,
    summary text NOT NULL,
    allocations json NOT NULL,
    based_on json NOT NULL,
    llm_source character varying(16) NOT NULL,
    status public.portfolio_recommendation_status NOT NULL,
    reviewed_by character varying(255),
    reviewed_at timestamp with time zone,
    reviewer_notes text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE public.result_artefacts (
    id uuid NOT NULL,
    run_id uuid NOT NULL,
    task_id uuid NOT NULL,
    artefact_type character varying(128) NOT NULL,
    payload json NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE public.shadow_mode_runs (
    id uuid NOT NULL,
    broker_name character varying(32) NOT NULL,
    has_sandbox boolean NOT NULL,
    confidence character varying(32) NOT NULL,
    symbol character varying(32) NOT NULL,
    side character varying(8) NOT NULL,
    quantity integer NOT NULL,
    order_payload json NOT NULL,
    broker_response json,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    strategy_id uuid,
    outcome character varying(16) DEFAULT 'ok'::character varying NOT NULL,
    failure_reason text,
    CONSTRAINT ck_shadow_mode_runs_confidence CHECK (((confidence)::text = ANY ((ARRAY['real_sandbox_dry_run'::character varying, 'local_payload_only'::character varying])::text[]))),
    CONSTRAINT ck_shadow_mode_runs_outcome CHECK (((outcome)::text = ANY ((ARRAY['ok'::character varying, 'failed'::character varying])::text[]))),
    CONSTRAINT ck_shadow_mode_runs_side CHECK (((side)::text = ANY ((ARRAY['buy'::character varying, 'sell'::character varying])::text[])))
);

CREATE TABLE public.strategies (
    id uuid NOT NULL,
    name character varying(255) NOT NULL,
    objective text NOT NULL,
    instrument_class character varying(16) NOT NULL,
    status character varying(32) NOT NULL,
    created_by character varying(128),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_strategies_instrument_class CHECK (((instrument_class)::text = ANY ((ARRAY['equity'::character varying, 'options'::character varying])::text[]))),
    CONSTRAINT ck_strategies_status CHECK (((status)::text = ANY ((ARRAY['Ideation'::character varying, 'Coding'::character varying, 'Backtesting'::character varying, 'PaperTrading'::character varying, 'LiveEligible'::character varying, 'Live'::character varying, 'Deprecated'::character varying])::text[])))
);

CREATE TABLE public.strategy_suggestions (
    id uuid NOT NULL,
    strategy_id uuid NOT NULL,
    base_version_id uuid NOT NULL,
    suggestion_text text NOT NULL,
    requested_by character varying(128),
    ai_verdict json,
    regenerated_version_id uuid,
    regeneration_diff text,
    status character varying(32) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    reviewed_at timestamp with time zone,
    CONSTRAINT ck_strategy_suggestions_status CHECK (((status)::text = ANY ((ARRAY['pending'::character varying, 'reviewed'::character varying, 'regenerated'::character varying, 'dismissed'::character varying])::text[])))
);

CREATE TABLE public.strategy_versions (
    id uuid NOT NULL,
    strategy_id uuid NOT NULL,
    version_number integer NOT NULL,
    code text NOT NULL,
    static_validation_passed boolean NOT NULL,
    static_validation_errors json,
    sandbox_passed boolean,
    sandbox_result json,
    options_legs json,
    created_by character varying(128),
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE public.task_dependencies (
    id uuid NOT NULL,
    task_id uuid NOT NULL,
    depends_on_task_id uuid NOT NULL,
    artefact_type character varying(128),
    satisfied boolean NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE public.tasks (
    id uuid NOT NULL,
    run_id uuid NOT NULL,
    plan_id uuid NOT NULL,
    plan_key character varying(128) NOT NULL,
    capability character varying(128) NOT NULL,
    name character varying(255) NOT NULL,
    params json NOT NULL,
    produces_artefact_type character varying(128),
    status public.task_status NOT NULL,
    claimed_by character varying(128),
    claimed_at timestamp with time zone,
    started_at timestamp with time zone,
    completed_at timestamp with time zone,
    timeout_seconds integer NOT NULL,
    attempt_count integer NOT NULL,
    last_error text,
    failure_class public.failure_class,
    stalled_flagged_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE public.trade_review_findings (
    id uuid NOT NULL,
    strategy_id uuid NOT NULL,
    review_date date NOT NULL,
    mode character varying(8) NOT NULL,
    trades_reviewed integer NOT NULL,
    winning_trades integer,
    losing_trades integer,
    win_rate double precision,
    realized_pnl double precision,
    pnl_scope character varying(24) NOT NULL,
    commentary text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    data_source character varying(16) DEFAULT 'unknown'::character varying NOT NULL,
    CONSTRAINT ck_trade_review_findings_data_source CHECK (((data_source)::text = ANY ((ARRAY['real'::character varying, 'synthetic'::character varying, 'supplied'::character varying, 'mixed'::character varying, 'unknown'::character varying])::text[]))),
    CONSTRAINT ck_trade_review_findings_mode CHECK (((mode)::text = ANY ((ARRAY['paper'::character varying, 'live'::character varying])::text[]))),
    CONSTRAINT ck_trade_review_findings_pnl_scope CHECK (((pnl_scope)::text = ANY ((ARRAY['today'::character varying, 'cumulative_to_date'::character varying])::text[])))
);

CREATE TABLE public.trades (
    id uuid NOT NULL,
    order_id uuid NOT NULL,
    symbol character varying(32) NOT NULL,
    side character varying(8) NOT NULL,
    quantity integer NOT NULL,
    price double precision NOT NULL,
    status character varying(24) NOT NULL,
    executed_at timestamp with time zone DEFAULT now() NOT NULL,
    fill_price double precision,
    confirmed_at timestamp with time zone,
    data_source character varying(16) DEFAULT 'unknown'::character varying NOT NULL,
    costs_total double precision DEFAULT '0'::double precision NOT NULL,
    CONSTRAINT ck_trades_data_source CHECK (((data_source)::text = ANY ((ARRAY['real'::character varying, 'synthetic'::character varying, 'supplied'::character varying, 'mixed'::character varying, 'unknown'::character varying])::text[]))),
    CONSTRAINT ck_trades_side CHECK (((side)::text = ANY ((ARRAY['buy'::character varying, 'sell'::character varying])::text[]))),
    CONSTRAINT ck_trades_status CHECK (((status)::text = ANY ((ARRAY['pending_confirmation'::character varying, 'filled'::character varying, 'rejected'::character varying, 'cancelled'::character varying, 'failed'::character varying])::text[])))
);

ALTER TABLE ONLY public.agent_pipeline_events
    ADD CONSTRAINT agent_pipeline_events_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.agent_pipeline_events
    ADD CONSTRAINT agent_pipeline_events_run_id_sequence_key UNIQUE (run_id, sequence);

ALTER TABLE ONLY public.backtest_runs
    ADD CONSTRAINT backtest_runs_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.daily_signals
    ADD CONSTRAINT daily_signals_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.live_batch_authorizations
    ADD CONSTRAINT live_batch_authorizations_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.live_order_intents
    ADD CONSTRAINT live_order_intents_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.live_positions
    ADD CONSTRAINT live_positions_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.live_trading_subscriptions
    ADD CONSTRAINT live_trading_subscriptions_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.operator_guidance
    ADD CONSTRAINT operator_guidance_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.optimization_runs
    ADD CONSTRAINT optimization_runs_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.orders
    ADD CONSTRAINT orders_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.organization_runs
    ADD CONSTRAINT organization_runs_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.organizational_decisions
    ADD CONSTRAINT organizational_decisions_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.organizational_events
    ADD CONSTRAINT organizational_events_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.organizational_events
    ADD CONSTRAINT organizational_events_run_id_sequence_key UNIQUE (run_id, sequence);

ALTER TABLE ONLY public.organizational_plans
    ADD CONSTRAINT organizational_plans_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.paper_fills
    ADD CONSTRAINT paper_fills_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.paper_positions
    ADD CONSTRAINT paper_positions_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.paper_trading_subscriptions
    ADD CONSTRAINT paper_trading_subscriptions_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.portfolio_recommendations
    ADD CONSTRAINT portfolio_recommendations_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.result_artefacts
    ADD CONSTRAINT result_artefacts_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.shadow_mode_runs
    ADD CONSTRAINT shadow_mode_runs_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.strategies
    ADD CONSTRAINT strategies_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.strategy_suggestions
    ADD CONSTRAINT strategy_suggestions_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.strategy_versions
    ADD CONSTRAINT strategy_versions_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.task_dependencies
    ADD CONSTRAINT task_dependencies_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.task_dependencies
    ADD CONSTRAINT task_dependencies_task_id_depends_on_task_id_key UNIQUE (task_id, depends_on_task_id);

ALTER TABLE ONLY public.tasks
    ADD CONSTRAINT tasks_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.trade_review_findings
    ADD CONSTRAINT trade_review_findings_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.trades
    ADD CONSTRAINT trades_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.live_positions
    ADD CONSTRAINT uq_live_positions_strategy_symbol UNIQUE (strategy_id, symbol);

ALTER TABLE ONLY public.live_trading_subscriptions
    ADD CONSTRAINT uq_live_trading_subscriptions_strategy_symbol UNIQUE (strategy_id, symbol);

ALTER TABLE ONLY public.paper_positions
    ADD CONSTRAINT uq_paper_positions_subscription_symbol UNIQUE (subscription_id, symbol);

ALTER TABLE ONLY public.strategy_versions
    ADD CONSTRAINT uq_strategy_version_number UNIQUE (strategy_id, version_number);

CREATE INDEX ix_agent_pipeline_events_created_at ON public.agent_pipeline_events USING btree (created_at);

CREATE INDEX ix_agent_pipeline_events_run_id ON public.agent_pipeline_events USING btree (run_id);

CREATE INDEX ix_backtest_runs_strategy_version_id ON public.backtest_runs USING btree (strategy_version_id);

CREATE INDEX ix_daily_signals_subscription_id ON public.daily_signals USING btree (subscription_id);

CREATE INDEX ix_live_batch_authorizations_strategy_id ON public.live_batch_authorizations USING btree (strategy_id);

CREATE INDEX ix_live_order_intents_batch_authorization_id ON public.live_order_intents USING btree (batch_authorization_id);

CREATE INDEX ix_live_order_intents_strategy_id ON public.live_order_intents USING btree (strategy_id);

CREATE INDEX ix_live_positions_strategy_id ON public.live_positions USING btree (strategy_id);

CREATE INDEX ix_live_trading_subscriptions_strategy_id ON public.live_trading_subscriptions USING btree (strategy_id);

CREATE INDEX ix_optimization_runs_strategy_version_id ON public.optimization_runs USING btree (strategy_version_id);

CREATE INDEX ix_orders_live_order_intent_id ON public.orders USING btree (live_order_intent_id);

CREATE INDEX ix_orders_strategy_id ON public.orders USING btree (strategy_id);

CREATE INDEX ix_organizational_decisions_run_id ON public.organizational_decisions USING btree (run_id);

CREATE INDEX ix_organizational_decisions_subject_artefact_id ON public.organizational_decisions USING btree (subject_artefact_id);

CREATE INDEX ix_organizational_events_run_id ON public.organizational_events USING btree (run_id);

CREATE INDEX ix_organizational_plans_run_id ON public.organizational_plans USING btree (run_id);

CREATE INDEX ix_paper_fills_order_group_id ON public.paper_fills USING btree (order_group_id);

CREATE INDEX ix_paper_fills_subscription_id ON public.paper_fills USING btree (subscription_id);

CREATE INDEX ix_paper_positions_subscription_id ON public.paper_positions USING btree (subscription_id);

CREATE INDEX ix_paper_trading_subscriptions_strategy_version_id ON public.paper_trading_subscriptions USING btree (strategy_version_id);

CREATE INDEX ix_result_artefacts_run_id ON public.result_artefacts USING btree (run_id);

CREATE INDEX ix_result_artefacts_task_id ON public.result_artefacts USING btree (task_id);

CREATE INDEX ix_shadow_mode_runs_broker_name ON public.shadow_mode_runs USING btree (broker_name);

CREATE INDEX ix_shadow_mode_runs_strategy_id ON public.shadow_mode_runs USING btree (strategy_id);

CREATE INDEX ix_strategy_suggestions_strategy_id ON public.strategy_suggestions USING btree (strategy_id);

CREATE INDEX ix_strategy_versions_strategy_id ON public.strategy_versions USING btree (strategy_id);

CREATE INDEX ix_task_dependencies_depends_on_task_id ON public.task_dependencies USING btree (depends_on_task_id);

CREATE INDEX ix_task_dependencies_task_id ON public.task_dependencies USING btree (task_id);

CREATE INDEX ix_tasks_run_id ON public.tasks USING btree (run_id);

CREATE INDEX ix_trade_review_findings_review_date ON public.trade_review_findings USING btree (review_date);

CREATE INDEX ix_trade_review_findings_strategy_id ON public.trade_review_findings USING btree (strategy_id);

CREATE INDEX ix_trades_order_id ON public.trades USING btree (order_id);

ALTER TABLE ONLY public.backtest_runs
    ADD CONSTRAINT backtest_runs_strategy_version_id_fkey FOREIGN KEY (strategy_version_id) REFERENCES public.strategy_versions(id);

ALTER TABLE ONLY public.daily_signals
    ADD CONSTRAINT daily_signals_subscription_id_fkey FOREIGN KEY (subscription_id) REFERENCES public.paper_trading_subscriptions(id);

ALTER TABLE ONLY public.live_order_intents
    ADD CONSTRAINT fk_live_order_intents_resulting_order_id_orders FOREIGN KEY (resulting_order_id) REFERENCES public.orders(id);

ALTER TABLE ONLY public.live_batch_authorizations
    ADD CONSTRAINT live_batch_authorizations_strategy_id_fkey FOREIGN KEY (strategy_id) REFERENCES public.strategies(id);

ALTER TABLE ONLY public.live_order_intents
    ADD CONSTRAINT live_order_intents_batch_authorization_id_fkey FOREIGN KEY (batch_authorization_id) REFERENCES public.live_batch_authorizations(id);

ALTER TABLE ONLY public.live_order_intents
    ADD CONSTRAINT live_order_intents_strategy_id_fkey FOREIGN KEY (strategy_id) REFERENCES public.strategies(id);

ALTER TABLE ONLY public.live_positions
    ADD CONSTRAINT live_positions_strategy_id_fkey FOREIGN KEY (strategy_id) REFERENCES public.strategies(id);

ALTER TABLE ONLY public.live_trading_subscriptions
    ADD CONSTRAINT live_trading_subscriptions_strategy_id_fkey FOREIGN KEY (strategy_id) REFERENCES public.strategies(id);

ALTER TABLE ONLY public.optimization_runs
    ADD CONSTRAINT optimization_runs_strategy_version_id_fkey FOREIGN KEY (strategy_version_id) REFERENCES public.strategy_versions(id);

ALTER TABLE ONLY public.orders
    ADD CONSTRAINT orders_live_order_intent_id_fkey FOREIGN KEY (live_order_intent_id) REFERENCES public.live_order_intents(id);

ALTER TABLE ONLY public.orders
    ADD CONSTRAINT orders_strategy_id_fkey FOREIGN KEY (strategy_id) REFERENCES public.strategies(id);

ALTER TABLE ONLY public.organization_runs
    ADD CONSTRAINT organization_runs_source_run_id_fkey FOREIGN KEY (source_run_id) REFERENCES public.organization_runs(id);

ALTER TABLE ONLY public.organizational_decisions
    ADD CONSTRAINT organizational_decisions_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.organization_runs(id);

ALTER TABLE ONLY public.organizational_decisions
    ADD CONSTRAINT organizational_decisions_subject_artefact_id_fkey FOREIGN KEY (subject_artefact_id) REFERENCES public.result_artefacts(id);

ALTER TABLE ONLY public.organizational_decisions
    ADD CONSTRAINT organizational_decisions_task_id_fkey FOREIGN KEY (task_id) REFERENCES public.tasks(id);

ALTER TABLE ONLY public.organizational_events
    ADD CONSTRAINT organizational_events_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.organization_runs(id);

ALTER TABLE ONLY public.organizational_plans
    ADD CONSTRAINT organizational_plans_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.organization_runs(id);

ALTER TABLE ONLY public.paper_fills
    ADD CONSTRAINT paper_fills_subscription_id_fkey FOREIGN KEY (subscription_id) REFERENCES public.paper_trading_subscriptions(id);

ALTER TABLE ONLY public.paper_positions
    ADD CONSTRAINT paper_positions_subscription_id_fkey FOREIGN KEY (subscription_id) REFERENCES public.paper_trading_subscriptions(id);

ALTER TABLE ONLY public.paper_trading_subscriptions
    ADD CONSTRAINT paper_trading_subscriptions_strategy_version_id_fkey FOREIGN KEY (strategy_version_id) REFERENCES public.strategy_versions(id);

ALTER TABLE ONLY public.result_artefacts
    ADD CONSTRAINT result_artefacts_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.organization_runs(id);

ALTER TABLE ONLY public.result_artefacts
    ADD CONSTRAINT result_artefacts_task_id_fkey FOREIGN KEY (task_id) REFERENCES public.tasks(id);

ALTER TABLE ONLY public.shadow_mode_runs
    ADD CONSTRAINT shadow_mode_runs_strategy_id_fkey FOREIGN KEY (strategy_id) REFERENCES public.strategies(id);

ALTER TABLE ONLY public.strategy_suggestions
    ADD CONSTRAINT strategy_suggestions_base_version_id_fkey FOREIGN KEY (base_version_id) REFERENCES public.strategy_versions(id);

ALTER TABLE ONLY public.strategy_suggestions
    ADD CONSTRAINT strategy_suggestions_regenerated_version_id_fkey FOREIGN KEY (regenerated_version_id) REFERENCES public.strategy_versions(id);

ALTER TABLE ONLY public.strategy_suggestions
    ADD CONSTRAINT strategy_suggestions_strategy_id_fkey FOREIGN KEY (strategy_id) REFERENCES public.strategies(id);

ALTER TABLE ONLY public.strategy_versions
    ADD CONSTRAINT strategy_versions_strategy_id_fkey FOREIGN KEY (strategy_id) REFERENCES public.strategies(id);

ALTER TABLE ONLY public.task_dependencies
    ADD CONSTRAINT task_dependencies_depends_on_task_id_fkey FOREIGN KEY (depends_on_task_id) REFERENCES public.tasks(id);

ALTER TABLE ONLY public.task_dependencies
    ADD CONSTRAINT task_dependencies_task_id_fkey FOREIGN KEY (task_id) REFERENCES public.tasks(id);

ALTER TABLE ONLY public.tasks
    ADD CONSTRAINT tasks_plan_id_fkey FOREIGN KEY (plan_id) REFERENCES public.organizational_plans(id);

ALTER TABLE ONLY public.tasks
    ADD CONSTRAINT tasks_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.organization_runs(id);

ALTER TABLE ONLY public.trade_review_findings
    ADD CONSTRAINT trade_review_findings_strategy_id_fkey FOREIGN KEY (strategy_id) REFERENCES public.strategies(id);

ALTER TABLE ONLY public.trades
    ADD CONSTRAINT trades_order_id_fkey FOREIGN KEY (order_id) REFERENCES public.orders(id);
"""
