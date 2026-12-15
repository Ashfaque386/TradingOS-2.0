"""What a futures trade costs, and how a new rate goes in (phase 4).

Rates are Zerodha's published equity-futures schedule (read 2026-10-17): brokerage 0.03% or Rs 20,
STT 0.05% on the sell side, NSE charge 0.00183%, SEBI Rs 10 per crore, stamp duty 0.002% on the buy
side, GST 18% on brokerage + SEBI + exchange charges. Figures change: the tests pin the arithmetic,
and `PAPER_FRICTION_OVERRIDES` is how a new rate goes in.
"""

import pytest

from src.core.config import get_settings
from src.engine.backtest.friction import (
    FrictionModel,
    compute_futures_leg_costs,
    friction_model_with,
)

# ---- the cost schedule, worked by hand on a Rs 10 lakh leg ----


def test_a_buy_leg_pays_stamp_duty_and_no_stt():
    costs = compute_futures_leg_costs(turnover=1_000_000, is_buy=True)

    assert costs.brokerage == 20.0  # 0.03% would be Rs 300: the Rs 20 cap applies
    assert costs.stt == 0.0
    assert costs.exchange_txn_charges == pytest.approx(18.301)  # 0.00183% + IPFT Rs 0.01 a crore
    assert costs.sebi_fee == pytest.approx(1.0)  # Rs 10 a crore
    assert costs.stamp_duty == pytest.approx(20.0)  # 0.002%
    assert costs.gst == pytest.approx(0.18 * (20.0 + 1.0 + 18.301))  # brokerage + SEBI + exchange
    assert costs.total == pytest.approx(66.37518)


def test_a_sell_leg_pays_stt_and_no_stamp_duty():
    costs = compute_futures_leg_costs(turnover=1_000_000, is_buy=False)

    assert costs.stt == pytest.approx(500.0)  # 0.05%
    assert costs.stamp_duty == 0.0
    assert costs.total == pytest.approx(546.37518)


def test_brokerage_is_a_percentage_below_the_cap():
    costs = compute_futures_leg_costs(turnover=10_000, is_buy=True)

    assert costs.brokerage == pytest.approx(3.0)  # 0.03% of Rs 10,000


def test_gst_is_charged_on_the_sebi_fee_for_futures_unlike_the_cash_schedule():
    futures = compute_futures_leg_costs(turnover=1_000_000, is_buy=True)

    assert futures.gst == pytest.approx(
        0.18 * (futures.brokerage + futures.sebi_fee + futures.exchange_txn_charges)
    )
    assert futures.gst > 0.18 * (futures.brokerage + futures.exchange_txn_charges)


def test_a_rate_can_be_replaced_without_touching_code():
    model = FrictionModel(futures_stt_sell_pct=0.0002, futures_brokerage_cap=0.0)

    costs = compute_futures_leg_costs(turnover=1_000_000, is_buy=False, model=model)

    assert costs.stt == pytest.approx(200.0)
    assert costs.brokerage == pytest.approx(300.0)  # no cap: the full 0.03%


# ---- configured overrides ----


@pytest.fixture
def settings_reset():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_overrides_from_the_environment_reach_the_model(monkeypatch, settings_reset):
    monkeypatch.setenv("PAPER_FRICTION_OVERRIDES", '{"futures_stt_sell_pct": 0.0002}')
    get_settings.cache_clear()

    assert (
        friction_model_with(get_settings().paper_friction_overrides).futures_stt_sell_pct == 0.0002
    )
    assert (
        friction_model_with(get_settings().paper_friction_overrides).futures_exchange_txn_pct
        == FrictionModel().futures_exchange_txn_pct
    )


def test_no_overrides_means_the_published_defaults(monkeypatch, settings_reset):
    monkeypatch.delenv("PAPER_FRICTION_OVERRIDES", raising=False)
    get_settings.cache_clear()

    assert friction_model_with(get_settings().paper_friction_overrides) == FrictionModel()


def test_an_override_naming_no_such_rate_is_an_error_not_ignored(monkeypatch, settings_reset):
    monkeypatch.setenv("PAPER_FRICTION_OVERRIDES", '{"futures_stt_sel_pct": 0.0002}')  # a typo
    get_settings.cache_clear()

    with pytest.raises(ValueError, match="futures_stt_sel_pct"):
        friction_model_with(get_settings().paper_friction_overrides)
