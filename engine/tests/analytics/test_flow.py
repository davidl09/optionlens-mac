import numpy as np
import pytest

from optionlens.analytics import flow


def test_new_volume_is_split_by_where_the_last_trade_sits_in_the_quote():
    nan = np.nan
    buy, sell = flow.classify(
        prev_volume=[100, 100, 100, nan, 500, 100, 100],
        new_volume=[160, 140, 120, 30, 20, 150, 90],
        same_day=[True, True, True, False, False, True, True],
        last=[2.10, 2.00, 2.05, 1.0, 3.0, nan, 2.0],
        bid=[2.00, 2.00, 2.00, 0.9, 2.9, 2.0, 2.0],
        ask=[2.10, 2.10, 2.10, 1.1, 3.1, 2.1, 2.1])
    assert buy.tolist() == pytest.approx([60, 0, 10, 15, 10, 0, 0])      # at the ask, at the bid, mid, new day ...
    assert sell.tolist() == pytest.approx([0, 40, 10, 15, 10, 0, 0])     # ... no last price: unclassified; volume fell: 0


def test_dealers_take_the_other_side_of_one_sided_customer_flow_else_naive():
    side = flow.dealer_side(buy=[400, 10, 100, 60, np.nan], sell=[100, 300, 100, 0, np.nan],
                            is_call=[True, False, True, False, True])
    # bought calls: dealers short; puts customers sold: long; balanced: naive (+1 call); bought puts: short; none: naive
    assert side.tolist() == [-1.0, 1.0, 1.0, -1.0, 1.0]
    assert flow.attributed([400, 10, 100, 60], [100, 300, 100, 0]).tolist() == [True, True, False, True]
