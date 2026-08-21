from datetime import datetime
from zoneinfo import ZoneInfo

from app.hours import cn_open, is_open, market_statuses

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
