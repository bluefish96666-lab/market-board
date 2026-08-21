from datetime import datetime
from zoneinfo import ZoneInfo

from app.hours import cn_open, is_open, market_statuses, us_cash_open, us_equity_session

SH = ZoneInfo("Asia/Shanghai")


def test_weekday_1000_cst_cn_open():
    now = datetime(2026, 8, 21, 10, 0, tzinfo=SH)  # Friday
    assert cn_open(now) is True
    assert is_open("cn", now) is True
    labels = {m["name"]: m["status"] for m in market_statuses(now)}
    assert labels["沪深"] == "open"


def test_saturday_2200_cst_cn_closed():
    now = datetime(2026, 8, 22, 22, 0, tzinfo=SH)  # Saturday
    assert cn_open(now) is False
    assert is_open("cn", now) is False
    for m in market_statuses(now):
        assert m["status"] == "closed", m
        assert m["open"] is False


def test_premarket_2030_shanghai_weekday():
    now = datetime(2026, 8, 21, 20, 30, tzinfo=SH)  # Friday 20:30 CST = 08:30 EDT
    assert us_cash_open(now) is False
    assert us_equity_session(now) == "premarket"


def test_us_regular_open_is_not_premarket():
    now = datetime(2026, 8, 21, 22, 30, tzinfo=SH)  # 10:30 EDT
    assert us_cash_open(now) is True
    assert us_equity_session(now) == "open"


def test_us_afterhours_session():
    now = datetime(2026, 8, 22, 5, 0, tzinfo=SH)  # Saturday 05:00 CST = Friday 17:00 EDT
    assert us_equity_session(now) == "afterhours"


def test_weekend_us_equity_closed():
    now = datetime(2026, 8, 22, 20, 30, tzinfo=SH)  # Saturday
    assert us_equity_session(now) == "closed"
