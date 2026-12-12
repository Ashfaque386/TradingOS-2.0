"""The minute Screener is analytics only: it can read quotes and candles, and nothing it loads can
place, change or cancel an order, or touch the safety layer (kill switch, risk gate, risk limits).

- src.engine.screener (the pure detectors, score and ranking) loads no broker and no orchestration
  module at all.
- The service, its scheduler and its routes load none of the order, risk-gate, kill-switch or
  risk-limit modules, directly or through a dependency.
- The journal and the scanner alerts (phase (e)) are held to the same: they load none of those
  modules and never name an order method.
- The service's own source never names an order method, and the reader it holds has none.
- The validation harness (phase g4) is held to the same as the board.
- The streaming feed (phase g6) is a read-only market-data socket: its client and its codec
  load no other src module (no adapter, so no order method, and no safety module), and never
  name an order method.
- The hand-off to the strategy agents (phase (f)) and the scheduler that calls it load the strategy
  pipeline and the paper engine's pure option planner (phase g10: a bearish setup's real legs).
  The pipeline loads two pure gate evaluators (the go-live readiness gate and the correlation
  constraint: functions that can only say no). Nothing else under src.engine.risk, and none of the
  order or safety modules.
"""

import ast
import inspect
import json
import subprocess  # nosec B404 -- runs this interpreter on a fixed snippet, see _loaded_src_modules
import sys
from pathlib import Path

import pytest

from src.brokers import kite_stream, kite_ticker
from src.orchestration import (
    screener_alerts,
    screener_handoff,
    screener_journal,
    screener_minute,
    screener_minute_scheduler,
    screener_validation,
)
from src.orchestration.screener_handoff import OptionChainReader
from src.orchestration.screener_minute import QuoteReader, StreamTokenReader

BACKEND_DIR = Path(__file__).resolve().parents[1]
ENGINE_FORBIDDEN_PREFIXES = ("src.brokers", "src.orchestration")
# Where an order is placed or a live intent is built, and the deterministic safety layer.
SAFETY_AND_ORDER_MODULES = (
    "src.orchestration.live_trading",
    "src.orchestration.live_trading_scheduler",
    "src.orchestration.live_intent_expiry",
    "src.orchestration.paper_trading",
    "src.orchestration.paper_trading_scheduler",
    "src.orchestration.risk_gate",
    "src.orchestration.risk_limits",
    "src.orchestration.kill_switch",
    "src.engine.risk.kill_switch",
)
SAFETY_PREFIXES = ("src.engine.risk",)
# The broker-outage breaker (3 consecutive 5xx, then a cooldown): src.brokers.base imports it for
# every adapter, reads included. It refuses calls to a failing broker; it stops no order.
ALLOWED_UNDER_SAFETY_PREFIXES = {"src.engine.risk", "src.engine.risk.circuit_breaker"}
ORDER_METHODS = {"place_order", "modify_order", "cancel_order"}
# Loaded by the strategy pipeline (src.orchestration.strategies) for the hand-off: pure evaluators.
PIPELINE_GATE_EVALUATORS = {
    "src.engine.risk.go_live_gate",
    "src.engine.risk.correlation_constraint",
}
LOADS_THE_STRATEGY_PIPELINE = {
    "src.orchestration.screener_handoff",
    "src.orchestration.screener_minute_scheduler",
}


def _loaded_src_modules(*imports: str) -> set[str]:
    """The src.* modules a fresh interpreter has loaded after importing `imports` (this process
    has long since imported everything; only a clean one shows what these pull in)."""
    code = (
        "import json, sys; "
        + "; ".join(f"import {name}" for name in imports)
        + "; print(json.dumps(sorted(m for m in sys.modules if m.startswith('src.'))))"
    )
    result = subprocess.run(  # nosec B603 -- sys.executable and a snippet built from constants
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=BACKEND_DIR,
        timeout=120,
        check=True,
    )
    return set(json.loads(result.stdout.strip().splitlines()[-1]))


def test_the_probe_sees_a_forbidden_module():
    """The positive control: without it the tests below would pass on a probe that sees nothing."""
    assert "src.orchestration.live_trading" in _loaded_src_modules("src.orchestration.live_trading")


@pytest.mark.parametrize("module", SAFETY_AND_ORDER_MODULES)
def test_every_module_on_the_list_exists(module):
    """A renamed module would otherwise drop off the list unnoticed and the checks below pass."""
    path = BACKEND_DIR / Path(*module.split("."))
    assert path.with_suffix(".py").is_file() or (path / "__init__.py").is_file()


def test_the_pure_screener_engine_loads_no_broker_and_no_orchestration():
    modules = [
        f"src.engine.screener.{p.stem}"
        for p in (BACKEND_DIR / "src" / "engine" / "screener").glob("*.py")
        if p.stem != "__init__"
    ]
    loaded = _loaded_src_modules(*modules)
    assert not {m for m in loaded if m.startswith(ENGINE_FORBIDDEN_PREFIXES)}


@pytest.mark.parametrize(
    "module",
    [
        "src.orchestration.screener_minute",
        "src.orchestration.screener_minute_scheduler",
        "src.orchestration.screener_alerts",
        "src.orchestration.screener_journal",
        "src.orchestration.screener_handoff",
        "src.orchestration.screener_validation",
        "src.api.routes.screener",
        "src.api.routes.screener_journal",
    ],
)
def test_the_minute_screener_loads_no_order_or_safety_module(module):
    loaded = _loaded_src_modules(module)
    assert not loaded & set(SAFETY_AND_ORDER_MODULES)
    risk = {m for m in loaded if m.startswith(SAFETY_PREFIXES)}
    allowed = set(ALLOWED_UNDER_SAFETY_PREFIXES)
    if module in LOADS_THE_STRATEGY_PIPELINE:
        allowed |= PIPELINE_GATE_EVALUATORS
    assert risk <= allowed


def test_only_the_handoff_and_its_scheduler_load_the_strategy_pipeline():
    """The allowance above is for them alone: the board, alerts, journal and routes stay without
    it."""
    for module in (
        "src.orchestration.screener_minute",
        "src.orchestration.screener_alerts",
        "src.orchestration.screener_journal",
        "src.orchestration.screener_validation",
        "src.api.routes.screener",
        "src.api.routes.screener_journal",
    ):
        assert "src.orchestration.strategies" not in _loaded_src_modules(module), module


@pytest.mark.parametrize(
    "module",
    [
        screener_minute,
        screener_minute_scheduler,
        screener_alerts,
        screener_journal,
        screener_handoff,
        screener_validation,
        kite_stream,
        kite_ticker,
    ],
)
def test_the_service_never_names_an_order_method(module):
    tree = ast.parse(inspect.getsource(module))
    names = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    names |= {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert not names & ORDER_METHODS


def test_the_reader_the_service_holds_has_no_order_method():
    methods = {name for name, _ in inspect.getmembers(QuoteReader) if not name.startswith("_")}
    assert methods == {"get_quotes", "get_historical_candles", "get_futures_contracts"}


def test_the_reader_the_handoff_holds_has_only_the_two_option_chain_reads():
    """A bearish setup's real legs (phase g10) are read from the instrument master and the chain:
    the hand-off holds the broker as these two reads, with no order method."""
    methods = {
        name for name, _ in inspect.getmembers(OptionChainReader) if not name.startswith("_")
    }
    assert methods == {"get_option_contracts", "get_option_chain"}


def test_the_stream_client_and_codec_load_no_other_src_module():
    """The WebSocket client holds an API key and a token, not an adapter: nothing it loads can
    place an order or reach the safety layer."""
    loaded = _loaded_src_modules("src.brokers.kite_stream", "src.brokers.kite_ticker")
    assert loaded == {"src.brokers", "src.brokers.kite_stream", "src.brokers.kite_ticker"}


def test_the_stream_token_reader_has_one_read_method():
    methods = {
        name for name, _ in inspect.getmembers(StreamTokenReader) if not name.startswith("_")
    }
    assert methods == {"stream_tokens"}
