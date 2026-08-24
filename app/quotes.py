"""Public-quote fetchers. Never invent prices. Per-symbol failures stay isolated."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from app.hours import ET, SH, is_open, market_statuses, us_equity_session

TIMEOUT = 8.0
CACHE_TTL = 20.0
ERROR_TEXT = "未取到"

EM_URLS = [
    "https://push2delay.eastmoney.com/api/qt/ulist.np/get",
    "https://push2.eastmoney.com/api/qt/ulist.np/get",
]
EM_CLIST_URLS = [
    "https://push2delay.eastmoney.com/api/qt/clist/get",
    "https://push2.eastmoney.com/api/qt/clist/get",
]
SINA_URL = "https://hq.sinajs.cn/list="
SINA_ZHIBO_URL = "https://zhibo.sina.com.cn/api/zhibo/feed"
FUT_LIST_URL = "https://futsseapi.eastmoney.com/list/{board}"
_HTML_TAG = re.compile(r"<[^>]+>")
EM_FIELDS = "f12,f13,f14,f2,f3,f4,f6,f18,f86,f104,f105,f106"
EM_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; market-board/0.1)",
    "Referer": "https://quote.eastmoney.com/",
}
SINA_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; market-board/0.1)",
    "Referer": "http://finance.sina.com.cn",
}
FUT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; market-board/0.1)",
    "Referer": "https://quote.eastmoney.com/",
}

_DATE = re.compile(r"\d{4}[-/]\d{2}[-/]\d{2}")
_TIME = re.compile(r"\d{1,2}:\d{2}:\d{2}")
_DT = re.compile(r"\d{4}-\d{2}-\d{2} \d{1,2}:\d{2}:\d{2}")
_XD_PREFIX = re.compile(r"^(XD|XR|DR)")
_YYMM = re.compile(r"(?<!\d)(\d{2})(0[1-9]|1[0-2])(?!\d)")
_DATE_PREFIX = re.compile(r"^数据日\s+")

US30Y_NEAR = 5.25
US30Y_ALERT = 5.30

# Extra East Money rows used only for breadth / turnover (not a displayed index tile).
_STATS_SECIDS = ("1.000001", "0.399001", "0.399106")

_board_cache: dict[str, Any] = {"ts": 0.0, "data": None}
_last_good: dict[str, dict] = {}


@dataclass(frozen=True)
class Spec:
    id: str
    name: str
    group: str
    market: str
    em_secid: str | None = None
    sina_code: str | None = None
    sina_kind: str = "ashare"  # ashare | int | gb | hf | b | fx
    prefer: str = "em"  # em | sina
    extra: dict = field(default_factory=dict)


A_SHARES = [
    Spec("601288", "农业银行", "a_shares", "cn", "1.601288", "sh601288"),
    Spec("601899", "紫金矿业", "a_shares", "cn", "1.601899", "sh601899"),
    Spec("600900", "长江电力", "a_shares", "cn", "1.600900", "sh600900"),
    Spec("001309", "德明利", "a_shares", "cn", "0.001309", "sz001309"),
    Spec("002484", "江海股份", "a_shares", "cn", "0.002484", "sz002484"),
    Spec("688008", "澜起科技", "a_shares", "cn", "1.688008", "sh688008"),
    Spec("300951", "博硕科技", "a_shares", "cn", "0.300951", "sz300951"),
    Spec("600105", "永鼎股份", "a_shares", "cn", "1.600105", "sh600105"),
    Spec("002916", "深南电路", "a_shares", "cn", "0.002916", "sz002916"),
    Spec("688825", "长鑫科技", "a_shares", "cn", "1.688825", "sh688825"),
    Spec("601138", "工业富联", "a_shares", "cn", "1.601138", "sh601138"),
]

INDICES_FIXED = [
    Spec("000001", "上证", "indices", "cn", "1.000001", "sh000001"),
    Spec("000300", "沪深300", "indices", "cn", "1.000300", "sh000300"),
    Spec("399006", "创业板", "indices", "cn", "0.399006", "sz399006"),
    Spec("000688", "科创50", "indices", "cn", "1.000688", "sh000688"),
    Spec("HSI", "恒生", "indices", "hk", "100.HSI", "int_hangseng", "int"),
    Spec("KOSPI", "KOSPI", "indices", "kr", "100.KS11", "b_KOSPI", "b"),
    Spec("N225", "日经", "indices", "jp", "100.N225", None),  # sina int_nikkei is stale
    Spec("STOXX600", "STOXX600", "indices", "eu", "100.SXXP", None, "int"),
    Spec("DAX", "DAX", "indices", "eu", "100.GDAXI", "b_DAX", "b"),
    Spec("FTSE", "FTSE", "indices", "eu", "100.FTSE", "b_FTSE", "b"),
]

# Dedicated tiles. Cash and futures never share an id or silently swap.
US_CASH = [
    Spec("SPX", "标普500 · 现金", "indices", "us_cash", "100.SPX", "gb_inx", "gb", extra={"flag": "现金"}),
    Spec("NDX", "纳斯达克100 · 现金", "indices", "us_cash", None, "gb_ndx", "gb", "sina", extra={"flag": "现金"}),
]
US_FUT = [
    Spec(
        "ES",
        "标普500 · 期货",
        "indices",
        "us_fut",
        None,
        "hf_ES",
        "hf",
        "sina",
        extra={"flag": "期货", "change_basis": "昨结", "root": "ES"},
    ),
    Spec(
        "NQ",
        "纳斯达克100 · 期货",
        "indices",
        "us_fut",
        None,
        "hf_NQ",
        "hf",
        "sina",
        extra={"flag": "期货", "change_basis": "昨结", "root": "NQ"},
    ),
]

US_AI = [
    Spec("NVDA", "英伟达", "us_ai", "us_cash", "105.NVDA", "gb_nvda", "gb", extra={"us_equity": True}),
    Spec("AVGO", "博通", "us_ai", "us_cash", "105.AVGO", "gb_avgo", "gb", extra={"us_equity": True}),
    Spec("TSM", "台积电", "us_ai", "us_cash", "106.TSM", "gb_tsm", "gb", extra={"us_equity": True}),
    Spec("MU", "美光", "us_ai", "us_cash", "105.MU", "gb_mu", "gb", extra={"us_equity": True}),
    Spec("MRVL", "迈威尔", "us_ai", "us_cash", "105.MRVL", "gb_mrvl", "gb", extra={"us_equity": True}),
    Spec("CRWV", "CoreWeave", "us_ai", "us_cash", "105.CRWV", "gb_crwv", "gb", extra={"us_equity": True}),
]

HBM = [
    Spec("000660", "SK海力士", "hbm", "kr", "177.000660", None),
]

MACRO = [
    Spec("US10Y", "美债10年", "macro", "us_cash", "171.US10Y", None, extra={"yield": True}),
    Spec("US30Y", "美债30年", "macro", "us_cash", "171.US30Y", None, extra={"yield": True}),
    Spec("DXY", "美元指数", "macro", "us_fut", "100.UDI", "DINIW", "fx", extra={"fx": True}),
    Spec("USDCNY", "美元兑人民币", "macro", "cn", "133.USDCNH", "USDCNY", "fx", extra={"fx": True}),
    Spec("VIX", "VIX", "macro", "us_cash", None, "b_VIX", "b", "sina"),
    Spec(
        "GOLD",
        "黄金",
        "macro",
        "us_fut",
        "101.GC00Y",
        "hf_GC",
        "hf",
        "sina",
        extra={"change_basis": "昨结", "root": "GC", "fut_board": "COMEX"},
    ),
    Spec(
        "WTI",
        "WTI原油",
        "macro",
        "us_fut",
        "102.CL00Y",
        "hf_CL",
        "hf",
        "sina",
        extra={"change_basis": "昨结", "root": "CL", "fut_board": "NYMEX"},
    ),
    Spec(
        "BRENT",
        "布伦特原油",
        "macro",
        "us_fut",
        "112.B00Y",
        "hf_OIL",
        "hf",
        "sina",
        extra={"change_basis": "昨结", "root": "B", "fut_board": "IPE"},
    ),
]

CN_TURNOVER = Spec("CN_TURNOVER", "两市成交额", "indices", "cn", extra={"kind": "amount"})
CN_AD = Spec("CN_AD", "涨跌家数", "indices", "cn", extra={"kind": "breadth"})

# Extra yield points for the curve strip only. 10Y/30Y stay in MACRO (required panel).
YIELD_EXTRA = [
    Spec("US2Y", "美债2年", "yields", "us_cash", "171.US2Y", None, extra={"yield": True}),
    Spec("US5Y", "美债5年", "yields", "us_cash", "171.US5Y", None, extra={"yield": True}),
]


def all_specs() -> list[Spec]:
    return [*INDICES_FIXED, *US_CASH, *US_FUT, *A_SHARES, *US_AI, *HBM, *MACRO, *YIELD_EXTRA]


INDEX_IDS = [
    "000001",
    "000300",
    "399006",
    "000688",
    "HSI",
    "KOSPI",
    "N225",
    "STOXX600",
    "DAX",
    "FTSE",
    "ES",
    "NQ",
    "SPX",
    "NDX",
    "CN_TURNOVER",
    "CN_AD",
]
WATCH_CN_IDS = [s.id for s in A_SHARES]
WATCH_US_IDS = [s.id for s in US_AI]
HBM_IDS = [s.id for s in HBM]
MACRO_IDS = [s.id for s in MACRO]
YIELD_CURVE_IDS = ["US2Y", "US5Y", "US10Y", "US30Y"]
COMMODITY_IDS = ["GOLD", "WTI", "BRENT"]
YIELD_EXTRA_IDS = [s.id for s in YIELD_EXTRA]


def _num(v: Any) -> float | None:
    if v is None or v == "" or v == "-":
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if x != x:  # NaN
        return None
    return x


def _valid_last(v: float | None) -> float | None:
    if v is None or v == 0:
        return None
    return v


def empty_quote(spec: Spec, *, session: str = "closed") -> dict:
    q = {
        "id": spec.id,
        "name": spec.name,
        "last": None,
        "change_pct": None,
        "time": None,
        "session": session,
        "stale": False,
        "overnight": False,
        "error": ERROR_TEXT,
        "source": None,
    }
    if spec.extra.get("flag"):
        q["flag"] = spec.extra["flag"]
    if spec.extra.get("kind"):
        q["kind"] = spec.extra["kind"]
    if spec.extra.get("change_basis"):
        q["change_basis"] = spec.extra["change_basis"]
    return q


def _session_of(spec: Spec, now: datetime) -> str:
    if spec.extra.get("us_equity") or spec.group == "us_ai":
        return us_equity_session(now)
    if spec.extra.get("yield"):
        return "closed"
    if spec.extra.get("fx"):
        return "open" if now.astimezone(ET).weekday() < 5 else "closed"
    return "open" if is_open(spec.market, now) else "closed"


def us30y_status(last: float | None) -> str | None:
    """Band labels belong to US30Y only. Status copy, not a trade signal."""
    if last is None:
        return None
    if last >= US30Y_ALERT:
        return "警报"
    if last >= US30Y_NEAR:
        return "接近"
    return None


def detect_xd(name: str | None) -> str | None:
    if not name:
        return None
    m = _XD_PREFIX.match(str(name).strip())
    return m.group(1) if m else None


def parse_quote_time(qtime: str | None) -> datetime | None:
    if not qtime:
        return None
    text = _DATE_PREFIX.sub("", str(qtime)).strip()
    if not text:
        return None
    candidates = [text]
    if " " in text:
        candidates.append(text[:19] if len(text) >= 19 else text)
    for raw in candidates:
        for fmt in (
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d %H:%M",
            "%Y/%m/%d %H:%M:%S",
            "%Y/%m/%d %H:%M",
            "%Y-%m-%d",
            "%Y/%m/%d",
        ):
            try:
                return datetime.strptime(raw, fmt).replace(tzinfo=SH)
            except ValueError:
                continue
    return None


def _venue_tz(market: str) -> ZoneInfo:
    if market in {"us_cash", "us_fut"}:
        return ET
    return SH


def annotate_freshness(q: dict, now: datetime, market: str) -> dict:
    """Mark previous-session / old prints so they do not look live."""
    raw = q.get("time")
    dt = parse_quote_time(raw)
    if dt is None:
        return q
    venue_now = now.astimezone(_venue_tz(market))
    venue_quote = dt.astimezone(_venue_tz(market))
    age = now - dt
    overnight = venue_quote.date() < venue_now.date() or age >= timedelta(hours=18)
    if overnight:
        q["overnight"] = True
        q["stale"] = True
        date_only = isinstance(raw, str) and _DATE.fullmatch(_DATE_PREFIX.sub("", raw).strip()) is not None
        if date_only or (isinstance(raw, str) and str(raw).startswith("数据日")):
            q["time_label"] = f"数据日 {venue_quote.strftime('%Y-%m-%d')} · 隔夜"
        else:
            q["time_label"] = f"数据 {venue_quote.strftime('%H:%M')} · 隔夜"
    return q


def make_quote(
    spec: Spec,
    *,
    last: float | None,
    change_pct: float | None,
    qtime: str | None,
    source: str | None,
    now: datetime,
    stale: bool = False,
    quote_kind: str | None = None,
    feed_name: str | None = None,
    contract_month: str | None = None,
    change_basis: str | None = None,
) -> dict:
    last = _valid_last(last)
    if last is None:
        return empty_quote(spec, session=_session_of(spec, now))
    if change_pct is not None:
        change_pct = round(change_pct, 2)
    session = _session_of(spec, now)
    if spec.extra.get("yield"):
        if quote_kind == "live":
            session = "open"
        elif quote_kind == "daily":
            session = "closed"
    q = {
        "id": spec.id,
        "name": spec.name,
        "last": last,
        "change_pct": change_pct,
        "time": qtime,
        "session": session,
        "stale": stale,
        "overnight": False,
        "error": None,
        "source": source,
    }
    if spec.extra.get("flag"):
        q["flag"] = spec.extra["flag"]
    if spec.extra.get("kind"):
        q["kind"] = spec.extra["kind"]
    if change_basis:
        q["change_basis"] = change_basis
    if spec.extra.get("yield"):
        q["unit"] = "%"
        if quote_kind == "live":
            q["quote_kind"] = "live"
            q["quote_kind_label"] = "活价"
        elif quote_kind == "daily":
            q["quote_kind"] = "daily"
            q["quote_kind_label"] = "日表"
        if spec.id == "US30Y":
            status = us30y_status(last)
            if status:
                q["status"] = status
                q["status_label"] = f"状态 · {status}"
                q["status_kind"] = "status"
        # US10Y never inherits 5.25 / 5.30 band tags.
    xd = detect_xd(feed_name)
    if xd:
        q["ex_div"] = xd
    if contract_month:
        q["contract_month"] = contract_month
        root = spec.extra.get("root")
        q["contract_label"] = f"{root} {contract_month}" if root else contract_month
    annotate_freshness(q, now, spec.market)
    return q


def parse_eastmoney_ulist(payload: dict) -> dict[str, dict]:
    """Map East Money ulist rows by f12 code (and secid market.f12)."""
    out: dict[str, dict] = {}
    diff = (payload or {}).get("data", {}) or {}
    rows = diff.get("diff") or []
    if isinstance(rows, dict):
        rows = list(rows.values())
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = str(row.get("f12") or "").strip()
        if not code:
            continue
        mkt = row.get("f13")
        last = _num(row.get("f2"))
        pct = _num(row.get("f3"))
        name = row.get("f14")
        qtime = None
        ts = _num(row.get("f86"))
        if ts and ts > 1_000_000_000:
            qtime = datetime.fromtimestamp(int(ts), tz=SH).strftime("%Y-%m-%d %H:%M:%S")
        rec = {
            "last": last,
            "change_pct": pct,
            "name": name,
            "time": qtime,
            "amount": _num(row.get("f6")),
            "up": _intish(row.get("f104")),
            "down": _intish(row.get("f105")),
            "flat": _intish(row.get("f106")),
        }
        out[code] = rec
        if mkt is not None:
            out[f"{mkt}.{code}"] = rec
    return out


def _intish(v: Any) -> int | None:
    n = _num(v)
    if n is None:
        return None
    return int(n)


def _pct_from_last_prev(last: float | None, prev: float | None) -> float | None:
    if last is None or prev is None or prev == 0:
        return None
    return (last - prev) / prev * 100.0


def parse_sina_block(text: str) -> dict[str, dict]:
    """Parse hq.sinajs.cn JS assignments into {code: rec}."""
    out: dict[str, dict] = {}
    chunks = text.replace("\n", ";").split(";")
    for raw_line in chunks:
        line = raw_line.strip()
        if not line or "hq_str_" not in line:
            continue
        m = re.search(r"hq_str_([A-Za-z0-9_]+)=\"(.*)\"", line)
        if not m:
            continue
        code, body = m.group(1), m.group(2)
        if not body:
            continue
        fields = body.split(",")
        rec = _parse_sina_fields(code, fields)
        if rec:
            out[code] = rec
    return out


def _first_date_time(fields: list[str]) -> str | None:
    joined = " ".join(fields)
    dt = _DT.search(joined)
    if dt:
        return dt.group(0)
    d = None
    t = None
    for f in fields:
        if _DATE.fullmatch(f):
            d = f
        elif _TIME.fullmatch(f) and t is None:
            t = f
    if d and t:
        return f"{d} {t}"
    if d:
        return d
    return None


def _parse_sina_fields(code: str, fields: list[str]) -> dict | None:
    if code.startswith("hf_"):
        last = _num(fields[0] if fields else None)
        prev = _num(fields[7] if len(fields) > 7 else None)
        qtime = _first_date_time(fields)
        return {
            "last": last,
            "change_pct": _pct_from_last_prev(last, prev),
            "time": qtime,
            "change_basis": "昨结",
        }
    if code.startswith("rt_hk") or code.startswith("hk"):
        last = _num(fields[6] if len(fields) > 6 else None)
        pct = _num(fields[8] if len(fields) > 8 else None)
        qtime = _first_date_time(fields)
        return {"last": last, "change_pct": pct, "time": qtime}
    if code.startswith("gb_") or code.startswith("usr_"):
        last = _num(fields[1] if len(fields) > 1 else None)
        pct = _num(fields[2] if len(fields) > 2 else None)
        qtime = fields[3].strip() if len(fields) > 3 and fields[3].strip() else _first_date_time(fields)
        return {"last": last, "change_pct": pct, "time": qtime or None}
    if code.startswith("int_"):
        last = _num(fields[1] if len(fields) > 1 else None)
        pct = _num(fields[3] if len(fields) > 3 else None)
        return {"last": last, "change_pct": pct, "time": _first_date_time(fields)}
    if code.startswith("b_"):
        last = _num(fields[1] if len(fields) > 1 else None)
        pct = _num(fields[3] if len(fields) > 3 else None)
        return {"last": last, "change_pct": pct, "time": _first_date_time(fields)}
    if code in {"DINIW", "USDCNY"} or code.startswith("fx_"):
        last = _num(fields[1] if fields else None)
        prev = _num(fields[8] if len(fields) > 8 else None)
        if prev is None:
            prev = _num(fields[3] if len(fields) > 3 else None)
        return {
            "last": last,
            "change_pct": _pct_from_last_prev(last, prev),
            "time": _first_date_time(fields),
        }
    # A-share / A-index: name, open, prev, last, ..., date, time
    if len(fields) < 4:
        return None
    last = _num(fields[3])
    prev = _num(fields[2])
    qtime = None
    if len(fields) >= 32:
        date, tm = fields[30].strip(), fields[31].strip()
        if date:
            qtime = f"{date} {tm}".strip()
    else:
        qtime = _first_date_time(fields)
    name = fields[0].strip() if fields and fields[0].strip() else None
    return {"last": last, "change_pct": _pct_from_last_prev(last, prev), "time": qtime, "name": name}


def parse_datacenter_yields(payload: dict) -> dict[str, dict]:
    """Daily China-US treasury table. US fields may be null for an unfinished day."""
    rows = ((payload or {}).get("result") or {}).get("data") or []
    first: dict[str, dict] = {}
    prev: dict[str, float] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        day = str(row.get("SOLAR_DATE") or "")[:10]
        vals = {"US10Y": _num(row.get("EMG00001310")), "US30Y": _num(row.get("EMG00001312"))}
        for key, val in vals.items():
            if val is None:
                continue
            if key not in first:
                first[key] = {"last": val, "time": f"数据日 {day}", "note": "数据日", "quote_kind": "daily"}
            elif key not in prev:
                prev[key] = val
        if len(first) == 2 and len(prev) == 2:
            break
    out: dict[str, dict] = {}
    for key, rec in first.items():
        chg = None
        p = prev.get(key)
        if p not in (None, 0):
            chg = (rec["last"] - p) / p * 100.0
        rec = dict(rec)
        rec["change_pct"] = chg
        out[key] = rec
    return out


def yymm_to_iso(yymm: str) -> str | None:
    if len(yymm) != 4 or not yymm.isdigit():
        return None
    yy, mm = int(yymm[:2]), int(yymm[2:])
    if mm < 1 or mm > 12:
        return None
    return f"{2000 + yy:04d}-{mm:02d}"


def contract_month_from_text(name: str | None, code: str | None = None) -> str | None:
    """Parse 2026-12 from names like COMEX黄金2612 or codes like GC26Z."""
    if name:
        m = _YYMM.search(re.sub(r"\s+", "", name))
        if m:
            iso = yymm_to_iso(m.group(1) + m.group(2))
            if iso:
                return iso
    if code:
        m = re.search(r"(\d{2})([FGHJKMNQUVXZ])$", code.upper())
        if m:
            months = {
                "F": "01",
                "G": "02",
                "H": "03",
                "J": "04",
                "K": "05",
                "M": "06",
                "N": "07",
                "Q": "08",
                "U": "09",
                "V": "10",
                "X": "11",
                "Z": "12",
            }
            mm = months.get(m.group(2))
            if mm:
                return f"{2000 + int(m.group(1)):04d}-{mm}"
    return None


def pick_front_month(items: list[dict], prefix: str) -> str | None:
    """Match 主连 (xx00Y) price to a dated contract. None if the list has no stable month."""
    cont = next((i for i in items if (i.get("dm") or "") == f"{prefix}00Y"), None)
    if not cont:
        return None
    price = _num(cont.get("p"))
    if price is None:
        return None
    dated: list[tuple[float, int, dict]] = []
    for item in items:
        dm = str(item.get("dm") or "")
        if not dm.startswith(prefix) or dm.endswith("00Y"):
            continue
        if len(dm) > len(prefix) and dm[len(prefix) : len(prefix) + 1].isalpha():
            # skip MGC / QM micros when prefix is GC / CL
            continue
        p = _num(item.get("p"))
        if p is None:
            continue
        tol = max(0.02, abs(price) * 0.0008)
        if abs(p - price) > tol:
            continue
        ccl = int(item.get("ccl") or 0)
        dated.append((abs(p - price), -ccl, item))
    if not dated:
        return None
    dated.sort(key=lambda x: (x[0], x[1]))
    winner = dated[0][2]
    return contract_month_from_text(winner.get("name"), winner.get("dm"))


def parse_fut_board(payload: dict, prefix: str) -> str | None:
    items = (payload or {}).get("list") or []
    if not isinstance(items, list):
        return None
    return pick_front_month([i for i in items if isinstance(i, dict)], prefix)


def empty_strip(*, kind: str = "list") -> dict:
    if kind == "flow":
        return {"error": ERROR_TEXT, "source": None, "in": [], "out": []}
    if kind == "sectors":
        return {"error": ERROR_TEXT, "source": None, "up": [], "down": []}
    return {"error": ERROR_TEXT, "source": None, "items": []}


def parse_sina_zhibo(payload: dict, *, limit: int = 12) -> dict:
    """Sina 7x24 zhibo feed. Titles only — never invent a headline."""
    feed = (((payload or {}).get("result") or {}).get("data") or {}).get("feed") or {}
    rows = feed.get("list") or []
    items: list[dict] = []
    if not isinstance(rows, list):
        return empty_strip()
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = _HTML_TAG.sub("", str(row.get("rich_text") or row.get("title") or "")).strip()
        if not title:
            continue
        items.append(
            {
                "title": title,
                "time": str(row.get("create_time") or "").strip() or None,
            }
        )
        if len(items) >= limit:
            break
    if not items:
        return empty_strip()
    return {"error": None, "source": "sina", "items": items}


def parse_eastmoney_clist(payload: dict) -> list[dict]:
    diff = ((payload or {}).get("data") or {}).get("diff") or []
    if isinstance(diff, dict):
        diff = list(diff.values())
    out: list[dict] = []
    if not isinstance(diff, list):
        return out
    for row in diff:
        if not isinstance(row, dict):
            continue
        name = str(row.get("f14") or "").strip()
        if not name:
            continue
        out.append(
            {
                "id": str(row.get("f12") or "").strip() or None,
                "name": name,
                "last": _num(row.get("f2")),
                "change_pct": _num(row.get("f3")),
                "flow": _num(row.get("f62")),
            }
        )
    return out


def sector_change_strip(rows: list[dict], *, limit: int = 6) -> dict:
    ranked = [r for r in rows if r.get("change_pct") is not None]
    if not ranked:
        return empty_strip(kind="sectors")
    ranked.sort(key=lambda r: r["change_pct"], reverse=True)
    up = [{"name": r["name"], "change_pct": r["change_pct"]} for r in ranked[:limit]]
    down = [{"name": r["name"], "change_pct": r["change_pct"]} for r in ranked[-limit:][::-1]]
    return {"error": None, "source": "eastmoney", "up": up, "down": down}


def sector_flow_strip(rows: list[dict], *, limit: int = 4) -> dict:
    ranked = [r for r in rows if r.get("flow") is not None]
    if not ranked:
        return empty_strip(kind="flow")
    ranked.sort(key=lambda r: r["flow"], reverse=True)
    inflow = [
        {"name": r["name"], "change_pct": r.get("change_pct"), "flow": r["flow"]}
        for r in ranked[:limit]
    ]
    outflow = [
        {"name": r["name"], "change_pct": r.get("change_pct"), "flow": r["flow"]}
        for r in ranked[-limit:][::-1]
    ]
    return {"error": None, "source": "eastmoney", "in": inflow, "out": outflow}


def yield_spread(ten: dict | None, two: dict | None) -> dict:
    """10Y minus 2Y in percentage points. Missing leg → 未取到, never invent."""
    spec = Spec("US10Y_US2Y", "10Y-2Y", "yields", "us_cash", extra={"yield": True})
    t_last = (ten or {}).get("last")
    y_last = (two or {}).get("last")
    if t_last is None or y_last is None:
        return empty_quote(spec)
    q = empty_quote(spec)
    q["error"] = None
    q["last"] = round(float(t_last) - float(y_last), 3)
    q["change_pct"] = None
    q["unit"] = "百分点"
    q["source"] = ten.get("source") or two.get("source")
    q["quote_kind"] = ten.get("quote_kind") or two.get("quote_kind")
    q["quote_kind_label"] = ten.get("quote_kind_label") or two.get("quote_kind_label")
    if ten.get("time"):
        q["time"] = ten.get("time")
    if ten.get("time_label"):
        q["time_label"] = ten.get("time_label")
    q["session"] = ten.get("session") or "closed"
    return q


async def _get_json(client: httpx.AsyncClient, url: str, headers: dict, params: dict | None = None) -> dict | None:
    try:
        r = await client.get(url, headers=headers, params=params)
        if r.status_code >= 400:
            return None
        return r.json()
    except Exception:
        return None


async def _get_text(client: httpx.AsyncClient, url: str, headers: dict) -> str | None:
    try:
        r = await client.get(url, headers=headers)
        if r.status_code >= 400:
            return None
        raw = r.content
        for enc in ("gb18030", "gbk", "utf-8"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", "replace")
    except Exception:
        return None


async def fetch_eastmoney(client: httpx.AsyncClient, secids: list[str]) -> dict[str, dict]:
    if not secids:
        return {}
    params = {"fltt": "2", "invt": "2", "fields": EM_FIELDS, "secids": ",".join(secids)}
    last_err = None
    for url in EM_URLS:
        payload = await _get_json(client, url, EM_HEADERS, params)
        if not payload:
            last_err = "empty"
            continue
        parsed = parse_eastmoney_ulist(payload)
        if parsed:
            return parsed
        last_err = last_err or "no-rows"
    return {}


async def fetch_sina(client: httpx.AsyncClient, codes: list[str]) -> dict[str, dict]:
    if not codes:
        return {}
    text = await _get_text(client, SINA_URL + ",".join(codes), SINA_HEADERS)
    if not text:
        return {}
    return parse_sina_block(text)


async def fetch_yields_daily(client: httpx.AsyncClient) -> dict[str, dict]:
    url = (
        "https://datacenter-web.eastmoney.com/api/data/v1/get"
        "?reportName=RPTA_WEB_TREASURYYIELD&columns=ALL"
        "&sortColumns=SOLAR_DATE&sortTypes=-1&pageNumber=1&pageSize=8"
    )
    payload = await _get_json(client, url, EM_HEADERS)
    if not payload:
        return {}
    try:
        return parse_datacenter_yields(payload)
    except Exception:
        return {}


async def fetch_headlines(client: httpx.AsyncClient) -> dict:
    payload = await _get_json(
        client,
        SINA_ZHIBO_URL,
        SINA_HEADERS,
        {"zhibo_id": "152", "page": "1", "page_size": "12", "tag_id": "0", "dire": "f"},
    )
    if not payload:
        return empty_strip()
    try:
        return parse_sina_zhibo(payload)
    except Exception:
        return empty_strip()


async def fetch_sector_rows(client: httpx.AsyncClient) -> list[dict]:
    params = {
        "pn": "1",
        "pz": "80",
        "po": "1",
        "np": "1",
        "fltt": "2",
        "invt": "2",
        "fid": "f3",
        "fs": "m:90+t:2",
        "fields": "f12,f14,f2,f3,f62",
    }
    for url in EM_CLIST_URLS:
        payload = await _get_json(client, url, EM_HEADERS, params)
        if not payload:
            continue
        try:
            rows = parse_eastmoney_clist(payload)
        except Exception:
            continue
        if rows:
            return rows
    return []


async def fetch_fut_months(client: httpx.AsyncClient) -> dict[str, str]:
    """Best-effort 主连 month from East Money futures boards. Isolated per board."""
    jobs = [
        ("GOLD", "COMEX", "GC"),
        ("WTI", "NYMEX", "CL"),
        ("BRENT", "IPE", "B"),
    ]

    async def one(key: str, board: str, prefix: str) -> tuple[str, str | None]:
        url = FUT_LIST_URL.format(board=board)
        payload = await _get_json(
            client,
            url,
            FUT_HEADERS,
            {"orderBy": "zdf", "sort": "desc", "pageSize": "120", "pageIndex": "0"},
        )
        if not payload:
            return key, None
        try:
            return key, parse_fut_board(payload, prefix)
        except Exception:
            return key, None

    pairs = await asyncio.gather(*(one(*j) for j in jobs))
    return {k: v for k, v in pairs if v}


def _pick(spec: Spec, em: dict, sina: dict, daily: dict) -> tuple[dict, str] | None:
    em_rec = None
    if spec.em_secid:
        em_rec = em.get(spec.em_secid) or em.get(spec.em_secid.split(".", 1)[-1])
        if em_rec is None and spec.id in em:
            em_rec = em.get(spec.id)
    sina_rec = sina.get(spec.sina_code) if spec.sina_code else None
    daily_rec = daily.get(spec.id) if spec.extra.get("yield") else None

    if spec.prefer == "em":
        candidates = [("eastmoney", em_rec), ("sina", sina_rec)]
    else:
        candidates = [("sina", sina_rec), ("eastmoney", em_rec)]
    for source_name, rec in candidates:
        if rec and _valid_last(rec.get("last")) is not None:
            out = dict(rec)
            if spec.extra.get("yield"):
                out["quote_kind"] = "live"
            return out, source_name
    if daily_rec and _valid_last(daily_rec.get("last")) is not None:
        out = dict(daily_rec)
        out["quote_kind"] = out.get("quote_kind") or "daily"
        return out, "eastmoney"
    return None


def _apply_or_miss(
    spec: Spec,
    picked: tuple[dict, str] | None,
    now: datetime,
    months: dict[str, str] | None = None,
) -> dict:
    session = _session_of(spec, now)
    if picked is None:
        prev = _last_good.get(spec.id)
        # Only reuse a real previous fetch when the venue is closed (last close / 缓存).
        if prev and prev.get("last") is not None and session == "closed":
            q = dict(prev)
            q["stale"] = True
            saved = q.pop("_saved_at", None)
            if isinstance(saved, (int, float)):
                q["cache_age_s"] = max(0, int(time.monotonic() - saved))
                q["time_label"] = f"缓存 {q['cache_age_s']}s"
            else:
                q["time_label"] = "缓存"
            if spec.extra.get("us_equity") or spec.group == "us_ai":
                q["session"] = session
            else:
                q["session"] = "closed"
            return q
        return empty_quote(spec, session=session)
    rec, source = picked
    month = None
    if spec.extra.get("root") and months:
        month = months.get(spec.id)
    q = make_quote(
        spec,
        last=rec.get("last"),
        change_pct=rec.get("change_pct"),
        qtime=rec.get("time"),
        source=source,
        now=now,
        quote_kind=rec.get("quote_kind"),
        feed_name=rec.get("name"),
        contract_month=month,
        change_basis=rec.get("change_basis")
        or (
            spec.extra.get("change_basis")
            if source == "sina" and spec.sina_kind == "hf"
            else None
        ),
    )
    if rec.get("note"):
        q["note"] = rec["note"]
    if q.get("last") is not None:
        stored = dict(q)
        stored["_saved_at"] = time.monotonic()
        _last_good[spec.id] = stored
    return q


def _em_rec(em: dict, *keys: str) -> dict | None:
    for key in keys:
        rec = em.get(key)
        if rec:
            return rec
    return None


def _cn_turnover(em: dict, now: datetime) -> dict:
    spec = CN_TURNOVER
    sh = _em_rec(em, "1.000001", "000001")
    sz = _em_rec(em, "0.399106", "399106", "0.399001", "399001")
    amounts = [r.get("amount") for r in (sh, sz) if r]
    if not amounts or any(a is None for a in amounts):
        return empty_quote(spec, session=_session_of(spec, now))
    total = sum(float(a) for a in amounts)
    q = make_quote(spec, last=total, change_pct=None, qtime=None, source="eastmoney", now=now)
    q["kind"] = "amount"
    return q


def _cn_ad(em: dict, now: datetime) -> dict:
    spec = CN_AD
    sh = _em_rec(em, "1.000001", "000001")
    sz = _em_rec(em, "0.399106", "399106", "0.399001", "399001")
    if not sh or not sz:
        return empty_quote(spec, session=_session_of(spec, now))
    up = (sh.get("up"), sz.get("up"))
    down = (sh.get("down"), sz.get("down"))
    flat = (sh.get("flat"), sz.get("flat"))
    if any(v is None for v in (*up, *down)):
        return empty_quote(spec, session=_session_of(spec, now))
    u, d = int(up[0]) + int(up[1]), int(down[0]) + int(down[1])
    f = None
    if all(v is not None for v in flat):
        f = int(flat[0]) + int(flat[1])
    # last stays null: this tile is counts, not a price. Missing price fields must not be faked.
    q = empty_quote(spec, session=_session_of(spec, now))
    if u is None or d is None:
        return q
    q["error"] = None
    q["source"] = "eastmoney"
    q["up"] = u
    q["down"] = d
    q["flat"] = f
    q["kind"] = "breadth"
    q["last"] = None
    q["change_pct"] = None
    return q


async def _load_raw(client: httpx.AsyncClient) -> tuple[dict, dict, dict, dict, dict, list]:
    specs = all_specs()
    secids = [s.em_secid for s in specs if s.em_secid]
    for extra in _STATS_SECIDS:
        if extra not in secids:
            secids.append(extra)
    # TSM NYSE fallback secid
    if "106.TSM" not in secids:
        secids.append("105.TSM")
    codes = [s.sina_code for s in specs if s.sina_code]
    em, sina, daily, months, headlines, sector_rows = await asyncio.gather(
        fetch_eastmoney(client, secids),
        fetch_sina(client, codes),
        fetch_yields_daily(client),
        fetch_fut_months(client),
        fetch_headlines(client),
        fetch_sector_rows(client),
    )
    return em, sina, daily, months, headlines, sector_rows


def _assemble(
    em: dict,
    sina: dict,
    daily: dict,
    now: datetime,
    months: dict[str, str] | None = None,
    headlines: dict | None = None,
    sector_rows: list[dict] | None = None,
) -> dict:
    months = months or {}

    def one(spec: Spec) -> dict:
        try:
            q = _apply_or_miss(spec, _pick(spec, em, sina, daily), now, months)
        except Exception:
            q = empty_quote(spec, session=_session_of(spec, now))
        return q

    indices = [one(s) for s in (*INDICES_FIXED, *US_FUT, *US_CASH)]
    indices.append(_cn_turnover(em, now))
    indices.append(_cn_ad(em, now))

    a_shares = [one(s) for s in A_SHARES]
    us_ai = [one(s) for s in US_AI]
    hbm = [one(s) for s in HBM]
    macro = [one(s) for s in MACRO]
    extra_yields = [one(s) for s in YIELD_EXTRA]
    by_id = {q["id"]: q for q in (*macro, *extra_yields)}
    yields = [by_id[i] for i in YIELD_CURVE_IDS if i in by_id]
    commodities = [by_id[i] for i in COMMODITY_IDS if i in by_id]
    spread = yield_spread(by_id.get("US10Y"), by_id.get("US2Y"))
    news = headlines if isinstance(headlines, dict) else empty_strip()
    rows = sector_rows if isinstance(sector_rows, list) else []
    sectors = sector_change_strip(rows)
    flows = sector_flow_strip(rows)
    return {
        "as_of": now.astimezone(SH).strftime("%Y-%m-%d %H:%M:%S"),
        "timezone": "Asia/Shanghai",
        "disclaimer": "公开行情整理，不是投资建议。",
        "markets": market_statuses(now),
        "quotes": {
            "indices": indices,
            "a_shares": a_shares,
            "us_ai": us_ai,
            "hbm": hbm,
            "macro": macro,
            "yields": yields,
        },
        "indices": indices,
        "watch_cn": a_shares,
        "watch_us": us_ai,
        "hbm": hbm,
        "macro": macro,
        "yields": yields,
        "commodities": commodities,
        "yield_spread": spread,
        "headlines": news,
        "sectors": sectors,
        "sector_flow": flows,
    }


async def build_board(
    *,
    client: httpx.AsyncClient | None = None,
    now: datetime | None = None,
    use_cache: bool = True,
) -> dict:
    now = now or datetime.now(tz=SH)
    if use_cache and _board_cache["data"] is not None:
        if time.monotonic() - _board_cache["ts"] < CACHE_TTL:
            return _board_cache["data"]

    own = client is None
    if own:
        client = httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True)
    try:
        em, sina, daily, months, headlines, sector_rows = await _load_raw(client)
        data = _assemble(em, sina, daily, now, months, headlines, sector_rows)
    finally:
        if own:
            await client.aclose()

    _board_cache["ts"] = time.monotonic()
    _board_cache["data"] = data
    return data


def reset_caches() -> None:
    _board_cache["ts"] = 0.0
    _board_cache["data"] = None
    _last_good.clear()


assemble_board = _assemble
clear_cache = reset_caches
