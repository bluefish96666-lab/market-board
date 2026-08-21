"""Public-quote fetchers. Never invent prices. Per-symbol failures stay isolated."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from app.hours import SH, is_open, market_statuses

TIMEOUT = 8.0
CACHE_TTL = 20.0
ERROR_TEXT = "未取到"

EM_URLS = [
    "https://push2delay.eastmoney.com/api/qt/ulist.np/get",
    "https://push2.eastmoney.com/api/qt/ulist.np/get",
]
SINA_URL = "https://hq.sinajs.cn/list="
EM_FIELDS = "f12,f13,f14,f2,f3,f4,f18,f86"
EM_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; market-board/0.1)",
    "Referer": "https://quote.eastmoney.com/",
}
SINA_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; market-board/0.1)",
    "Referer": "http://finance.sina.com.cn",
}

_DATE = re.compile(r"\d{4}[-/]\d{2}[-/]\d{2}")
_TIME = re.compile(r"\d{1,2}:\d{2}:\d{2}")
_DT = re.compile(r"\d{4}-\d{2}-\d{2} \d{1,2}:\d{2}:\d{2}")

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
    sina_kind: str = "ashare"  # ashare | int | gb | hf | b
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
    Spec("HSI", "恒生", "indices", "hk", "100.HSI", "int_hangseng", "int"),
    Spec("KOSPI", "KOSPI", "indices", "kr", "100.KS11", "b_KOSPI", "b"),
    Spec("N225", "日经", "indices", "jp", "100.N225", None),  # sina int_nikkei is stale
    Spec("STOXX600", "STOXX600", "indices", "eu", "100.SXXP", None, "int"),
    Spec("DAX", "DAX", "indices", "eu", "100.GDAXI", "b_DAX", "b"),
    Spec("FTSE", "FTSE", "indices", "eu", "100.FTSE", "b_FTSE", "b"),
]

US_CASH = [
    Spec("SPX", "标普500 · 现金", "indices", "us_cash", "100.SPX", "gb_inx", "gb"),
    Spec("NDX", "纳斯达克100 · 现金", "indices", "us_cash", None, "gb_ndx", "gb", "sina"),
]
US_FUT = [
    Spec("ES", "标普500 · 期货", "indices", "us_fut", None, "hf_ES", "hf", "sina"),
    Spec("NQ", "纳斯达克100 · 期货", "indices", "us_fut", None, "hf_NQ", "hf", "sina"),
]

US_AI = [
    Spec("NVDA", "英伟达", "us_ai", "us_cash", "105.NVDA", "gb_nvda", "gb"),
    Spec("AVGO", "博通", "us_ai", "us_cash", "105.AVGO", "gb_avgo", "gb"),
    Spec("TSM", "台积电", "us_ai", "us_cash", "106.TSM", "gb_tsm", "gb"),
    Spec("MU", "美光", "us_ai", "us_cash", "105.MU", "gb_mu", "gb"),
    Spec("MRVL", "迈威尔", "us_ai", "us_cash", "105.MRVL", "gb_mrvl", "gb"),
]

MACRO = [
    Spec("US10Y", "美债10年", "macro", "us_cash", "171.US10Y", None, extra={"yield": True}),
    Spec("US30Y", "美债30年", "macro", "us_cash", "171.US30Y", None, extra={"yield": True}),
    Spec("GOLD", "黄金", "macro", "us_fut", "101.GC00Y", "hf_GC", "hf"),
    Spec("WTI", "WTI原油", "macro", "us_fut", "102.CL00Y", "hf_CL", "hf"),
]


def all_specs() -> list[Spec]:
    return [*INDICES_FIXED, *US_CASH, *US_FUT, *A_SHARES, *US_AI, *MACRO]

INDEX_IDS = ["000001", "000300", "399006", "HSI", "KOSPI", "N225", "STOXX600", "DAX", "FTSE", "US_SP", "US_NQ"]
WATCH_CN_IDS = [s.id for s in A_SHARES]
WATCH_US_IDS = [s.id for s in US_AI]
MACRO_IDS = ["US10Y", "US30Y", "GOLD", "WTI"]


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
    return {
        "id": spec.id,
        "name": spec.name,
        "last": None,
        "change_pct": None,
        "time": None,
        "session": session,
        "stale": False,
        "error": ERROR_TEXT,
        "source": None,
    }


def _session_of(spec: Spec, now: datetime) -> str:
    return "open" if is_open(spec.market, now) else "closed"


def _yield_tag(last: float | None) -> str | None:
    if last is None:
        return None
    if last >= 5.30:
        return "警报"
    if last >= 5.25:
        return "接近"
    return None


def make_quote(
    spec: Spec,
    *,
    last: float | None,
    change_pct: float | None,
    qtime: str | None,
    source: str | None,
    now: datetime,
    stale: bool = False,
) -> dict:
    last = _valid_last(last)
    if last is None:
        return empty_quote(spec, session=_session_of(spec, now))
    if change_pct is not None:
        change_pct = round(change_pct, 2)
    q = {
        "id": spec.id,
        "name": spec.name,
        "last": last,
        "change_pct": change_pct,
        "time": qtime,
        "session": _session_of(spec, now),
        "stale": stale,
        "error": None,
        "source": source,
    }
    if spec.extra.get("yield"):
        tag = _yield_tag(last)
        q["tag"] = tag
        q["flag"] = tag
        q["unit"] = "%"
        q["session"] = "closed"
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
        rec = {"last": last, "change_pct": pct, "name": name, "time": qtime}
        out[code] = rec
        if mkt is not None:
            out[f"{mkt}.{code}"] = rec
    return out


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
        return {"last": last, "change_pct": _pct_from_last_prev(last, prev), "time": qtime}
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
    return {"last": last, "change_pct": _pct_from_last_prev(last, prev), "time": qtime}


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
                first[key] = {"last": val, "time": f"数据日 {day}", "note": "数据日"}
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
            return rec, source_name
    if daily_rec and _valid_last(daily_rec.get("last")) is not None:
        return daily_rec, "eastmoney"
    return None


def _apply_or_miss(spec: Spec, picked: tuple[dict, str] | None, now: datetime) -> dict:
    session = _session_of(spec, now)
    if picked is None:
        prev = _last_good.get(spec.id)
        # Only reuse a real previous fetch when the venue is closed (last close / 缓存).
        if prev and prev.get("last") is not None and session == "closed":
            q = dict(prev)
            q["stale"] = True
            q["session"] = "closed"
            return q
        return empty_quote(spec, session=session)
    rec, source = picked
    q = make_quote(
        spec,
        last=rec.get("last"),
        change_pct=rec.get("change_pct"),
        qtime=rec.get("time"),
        source=source,
        now=now,
    )
    if rec.get("note"):
        q["note"] = rec["note"]
    if q.get("last") is not None:
        _last_good[spec.id] = dict(q)
    return q


async def _load_raw(client: httpx.AsyncClient) -> tuple[dict, dict, dict]:
    specs = all_specs()
    secids = [s.em_secid for s in specs if s.em_secid]
    # TSM NYSE fallback secid
    if "106.TSM" not in secids:
        secids.append("105.TSM")
    codes = [s.sina_code for s in specs if s.sina_code]
    em, sina, daily = await asyncio.gather(
        fetch_eastmoney(client, secids),
        fetch_sina(client, codes),
        fetch_yields_daily(client),
    )
    return em, sina, daily


def _slot(q: dict, slot_id: str, name: str, flag: str) -> dict:
    out = dict(q)
    out["id"] = slot_id
    out["name"] = name
    if out.get("error") is None:
        out["flag"] = flag
    else:
        out["flag"] = flag
    return out


def _assemble(em: dict, sina: dict, daily: dict, now: datetime) -> dict:
    def one(spec: Spec) -> dict:
        try:
            q = _apply_or_miss(spec, _pick(spec, em, sina, daily), now)
        except Exception:
            q = empty_quote(spec, session=_session_of(spec, now))
        if spec.extra.get("yield") and q.get("tag"):
            q["flag"] = q.get("tag")
        return q

    indices = [one(s) for s in INDICES_FIXED]
    if is_open("us_cash", now):
        indices.append(_slot(one(US_CASH[0]), "US_SP", "标普500", "现金"))
        indices.append(_slot(one(US_CASH[1]), "US_NQ", "纳斯达克100", "现金"))
    else:
        indices.append(_slot(one(US_FUT[0]), "US_SP", "ES", "期货"))
        indices.append(_slot(one(US_FUT[1]), "US_NQ", "NQ", "期货"))

    a_shares = [one(s) for s in A_SHARES]
    us_ai = [one(s) for s in US_AI]
    macro = [one(s) for s in MACRO]
    return {
        "as_of": now.astimezone(SH).strftime("%Y-%m-%d %H:%M:%S"),
        "timezone": "Asia/Shanghai",
        "disclaimer": "公开行情整理，不是投资建议。",
        "markets": market_statuses(now),
        "quotes": {
            "indices": indices,
            "a_shares": a_shares,
            "us_ai": us_ai,
            "macro": macro,
        },
        "indices": indices,
        "watch_cn": a_shares,
        "watch_us": us_ai,
        "macro": macro,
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
        em, sina, daily = await _load_raw(client)
        data = _assemble(em, sina, daily, now)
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
