"""What an option trade costs (phase 5).

Rates are Zerodha's published equity-options schedule (read 2026-10-17): brokerage a flat Rs 20 per
executed order, STT 0.15% of the premium on the sell side, NSE charge 0.03553% of the premium, SEBI
Rs 10 per crore, stamp duty 0.003% on the buy side, GST 18% on brokerage + SEBI + exchange charges.
Everything but brokerage is on the PREMIUM traded (premium x quantity), not the strike value. Rates
move: the arithmetic is pinned here and `PAPER_FRICTION_OVERRIDES` is how a new rate goes in.
"""

import pytest

from src.engine.backtest.friction import FrictionModel, compute_option_leg_costs

# ---- the schedule, worked by hand on Rs 1 lakh of premium ----


def test_a_buy_leg_pays_the_flat_brokerage_exchange_charge_stamp_duty_and_no_stt():
    costs = compute_option_leg_costs(turnover=100_000, is_buy=True)

    assert costs.brokerage == 20.0
    assert costs.stt == 0.0
    assert costs.exchange_txn_charges == pytest.approx(35.5301)  # 0.03553% + IPFT Rs 0.01 a crore
    assert costs.sebi_fee == pytest.approx(0.1)  # Rs 10 a crore
    assert costs.stamp_duty == pytest.approx(3.0)  # 0.003%
    assert costs.gst == pytest.approx(0.18 * (20.0 + 0.1 + 35.5301))
    assert costs.total == pytest.approx(68.643518)


def test_a_sell_leg_pays_stt_and_no_stamp_duty():
    costs = compute_option_leg_costs(turnover=100_000, is_buy=False)

    assert costs.stt == pytest.approx(150.0)  # 0.15% of the premium
    assert costs.stamp_duty == 0.0
    assert costs.total == pytest.approx(215.643518)


def test_brokerage_is_flat_whatever_the_size_of_the_trade():
    small = compute_option_leg_costs(turnover=500, is_buy=True)
    large = compute_option_leg_costs(turnover=5_000_000, is_buy=True)

    assert small.brokerage == large.brokerage == 20.0


def test_everything_else_scales_with_the_premium():
    one = compute_option_leg_costs(turnover=100_000, is_buy=False)
    two = compute_option_leg_costs(turnover=200_000, is_buy=False)

    assert two.stt == pytest.approx(2 * one.stt)
    assert two.exchange_txn_charges == pytest.approx(2 * one.exchange_txn_charges)


def test_gst_includes_the_sebi_fee_and_the_flat_brokerage():
    costs = compute_option_leg_costs(turnover=1_000_000, is_buy=True)

    assert costs.gst == pytest.approx(
        0.18 * (costs.brokerage + costs.sebi_fee + costs.exchange_txn_charges)
    )


def test_a_rate_can_be_replaced_without_touching_code():
    model = FrictionModel(option_stt_sell_pct=0.001, option_brokerage_flat=0.0)

    costs = compute_option_leg_costs(turnover=100_000, is_buy=False, model=model)

    assert costs.stt == pytest.approx(100.0)
    assert costs.brokerage == 0.0
