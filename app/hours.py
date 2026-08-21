"""Market session helpers. Venue local time via zoneinfo (DST-aware)."""

from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo

SH = ZoneInfo("Asia/Shanghai")
ET = ZoneInfo("America/New_York")
KR = ZoneInfo("Asia/Seoul")
JP = ZoneInfo("Asia/Tokyo")
EU = ZoneInfo("Europe/Berlin")
LN = ZoneInfo("Europe/London")

# footer order
MARKET_ORDER = (
    ("cn", "沪深"),
    ("hk", "港股"),
    ("kr", "韩国"),
    ("jp", "日本"),
    ("eu", "欧洲"),
    ("us_cash", "美股现金"),
    ("us_fut", "美股期货"),
)


def _weekday(dt: datetime) -> bool:
    return dt.weekday() < 5


def _in_windows(dt: datetime, windows: list[tuple[time, time]]) -> bool:
    t = dt.time()
    for start, end in windows:
        if start <= t < end:
            return True
    return False


def cn_open(now: datetime) -> bool:
    local = now.astimezone(SH)
    if not _weekday(local):
        return False
    return _in_windows(local, [(time(9, 30), time(11, 30)), (time(13, 0), time(15, 0))])


def hk_open(now: datetime) -> bool:
    local = now.astimezone(SH)  # HKT == CST
    if not _weekday(local):
        return False
    return _in_windows(local, [(time(9, 30), time(12, 0)), (time(13, 0), time(16, 0))])


def kr_open(now: datetime) -> bool:
    local = now.astimezone(KR)  # KST = UTC+9
    if not _weekday(local):
        return False
    return _in_windows(local, [(time(9, 0), time(15, 30))])


def jp_open(now: datetime) -> bool:
    local = now.astimezone(JP)  # JST = UTC+9
    if not _weekday(local):
        return False
    return _in_windows(local, [(time(9, 0), time(11, 30)), (time(12, 30), time(15, 0))])


def eu_open(now: datetime) -> bool:
    dax = now.astimezone(EU)
    ftse = now.astimezone(LN)
    dax_on = _weekday(dax) and _in_windows(dax, [(time(9, 0), time(17, 30))])
    ftse_on = _weekday(ftse) and _in_windows(ftse, [(time(8, 0), time(16, 30))])
    return dax_on or ftse_on


def us_cash_open(now: datetime) -> bool:
    local = now.astimezone(ET)
    if not _weekday(local):
        return False
    return _in_windows(local, [(time(9, 30), time(16, 0))])


def us_premarket(now: datetime) -> bool:
    """US equity premarket: 04:00–09:30 ET weekdays."""
    local = now.astimezone(ET)
    if not _weekday(local):
        return False
    return _in_windows(local, [(time(4, 0), time(9, 30))])


def us_afterhours(now: datetime) -> bool:
    """US equity after-hours: 16:00–20:00 ET weekdays."""
    local = now.astimezone(ET)
    if not _weekday(local):
        return False
    return _in_windows(local, [(time(16, 0), time(20, 0))])


def us_equity_session(now: datetime) -> str:
    """open | premarket | afterhours | closed for US listed stocks."""
    if us_cash_open(now):
        return "open"
    if us_premarket(now):
        return "premarket"
    if us_afterhours(now):
        return "afterhours"
    return "closed"


def us_futures_open(now: datetime) -> bool:
    """CME ES/NQ: Sun 18:00 ET – Fri 17:00 ET, daily halt 17:00–18:00 ET."""
    local = now.astimezone(ET)
    wd = local.weekday()
    t = local.time()
    if time(17, 0) <= t < time(18, 0):
        return False
    if wd == 5:
        return False
    if wd == 6:
        return t >= time(18, 0)
    if wd == 4:
        return t < time(17, 0)
    return True


CHECKERS = {
    "cn": cn_open,
    "hk": hk_open,
    "kr": kr_open,
    "jp": jp_open,
    "eu": eu_open,
    "us_cash": us_cash_open,
    "us_fut": us_futures_open,
}


def is_open(market: str, now: datetime) -> bool:
    fn = CHECKERS.get(market)
    if fn is None:
        return False
    return fn(now)


def market_statuses(now: datetime) -> list[dict]:
    out = []
    for key, name in MARKET_ORDER:
        opened = is_open(key, now)
        out.append(
            {
                "id": key,
                "name": name,
                "status": "open" if opened else "closed",
                "open": opened,
                "label": "开市" if opened else "休市",
            }
        )
    return out
