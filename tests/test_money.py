from wow_market.money import format_copper, gold_to_copper, net_after_cut, roi


def test_gold_to_copper():
    assert gold_to_copper(20) == 200_000
    assert gold_to_copper(0.0101) == 101


def test_format_copper():
    assert format_copper(0) == "0c"
    assert format_copper(4250) == "42s 50c"
    assert format_copper(1_020_003) == "102g 3c"
    assert format_copper(-150) == "-1s 50c"


def test_ah_cut_rounds_up():
    assert net_after_cut(2000, 0.05) == 1900
    assert net_after_cut(9, 0.05) == 8  # cut of 0.45c is rounded up to 1c
    assert net_after_cut(0, 0.05) == 0
    assert net_after_cut(1000, 0.0) == 1000


def test_roi():
    assert roi(200, 1000) == 0.2
    assert roi(50, 0) == 0.0
