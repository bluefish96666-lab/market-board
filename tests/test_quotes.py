import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from app.quotes import (
    ERROR_TEXT,
    MACRO,
    US_CASH,
    US_FUT,
    Spec,
    annotate_freshness,
    assemble_board,
    build_board,
    detect_xd,
    empty_quote,
    make_quote,
    parse_eastmoney_ulist,
    parse_fut_board,
    parse_sina_block,
    pick_front_month,
    reset_caches,
    us30y_status,
)

SH = ZoneInfo("Asia/Shanghai")

EM_OK = {
    "rc": 0,
    "data": {
        "total": 1,
        "diff": [
            {
                "f2": 3905.2,
                "f3": 0.04,
                "f4": 1.48,
                "f12": "000001",
                "f13": 1,
                "f14": "上证指数",
                "f18": 3903.72,
            }
        ],
    },
}

US10Y = next(s for s in MACRO if s.id == "US10Y")
US30Y = next(s for s in MACRO if s.id == "US30Y")


def test_parse_eastmoney_happy():
    parsed = parse_eastmoney_ulist(EM_OK)
    rec = parsed["000001"]
    assert rec["last"] == 3905.2
    assert rec["change_pct"] == 0.04
    assert parsed["1.000001"]["last"] == 3905.2


def test_empty_quote_is_weiqudao():
    spec = Spec("000001", "上证", "indices", "cn")
    q = empty_quote(spec)
    assert q["error"] == ERROR_TEXT
    assert q["last"] is None
    assert q["change_pct"] is None


def test_missing_quote_stays_null():
    reset_caches()
    now = datetime(2026, 8, 21, 22, 0, tzinfo=SH)
    board = assemble_board({}, {}, {}, now)
    for key in ("indices", "watch_cn", "watch_us", "macro", "hbm"):
        rows = board[key]
        assert rows, key
        for q in rows:
            assert q["error"] == ERROR_TEXT
            assert q["last"] is None
            assert q["change_pct"] is None


def test_http_error_becomes_weiqudao():
    reset_caches()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="Bad Gateway")

    transport = httpx.MockTransport(handler)
    now = datetime(2026, 8, 22, 22, 0, tzinfo=SH)

    async def _run():
        async with httpx.AsyncClient(transport=transport, timeout=2.0) as client:
            return await build_board(client=client, now=now, use_cache=False)

    board = asyncio.run(_run())
    for key in ("indices", "watch_cn", "watch_us", "macro", "hbm"):
        rows = board[key]
        assert rows, key
        for q in rows:
            assert q["error"] == ERROR_TEXT
            assert q["last"] is None
            assert q["change_pct"] is None


def test_us10y_has_no_band_tag_logic():
    now = datetime(2026, 8, 21, 22, 0, tzinfo=SH)
    for last in (4.73, 5.25, 5.27, 5.31, 5.40):
        q = make_quote(
            US10Y,
            last=last,
            change_pct=0.3,
            qtime="2026-08-21 22:00:00",
            source="eastmoney",
            now=now,
            quote_kind="live",
        )
        assert q.get("tag") not in {"接近", "警报"}
        assert q.get("flag") not in {"接近", "警报"}
        assert q.get("status") is None
        assert q.get("status_label") is None
    assert us30y_status(5.27) == "接近"
    assert us30y_status(5.30) == "警报"


def test_us30y_tags_are_status_only():
    now = datetime(2026, 8, 21, 22, 0, tzinfo=SH)
    q = make_quote(
        US30Y,
        last=5.27,
        change_pct=0.28,
        qtime="2026-08-21 22:00:00",
        source="eastmoney",
        now=now,
        quote_kind="live",
    )
    assert q["status"] == "接近"
    assert q["status_kind"] == "status"
    assert q["status_label"] == "状态 · 接近"
    assert q.get("flag") != "接近"
    assert q.get("tag") != "接近"
    assert "做多" not in str(q)
    assert "做空" not in str(q)
    assert "信号" not in (q.get("status_label") or "")
    quiet = make_quote(
        US30Y,
        last=5.10,
        change_pct=0.1,
        qtime="2026-08-21 22:00:00",
        source="eastmoney",
        now=now,
        quote_kind="live",
    )
    assert quiet.get("status") is None


def test_yield_live_not_forced_closed():
    now = datetime(2026, 8, 21, 22, 0, tzinfo=SH)
    live = make_quote(
        US10Y,
        last=4.73,
        change_pct=0.3,
        qtime=None,
        source="eastmoney",
        now=now,
        quote_kind="live",
    )
    assert live["quote_kind"] == "live"
    assert live["quote_kind_label"] == "活价"
    assert live["session"] != "closed"
    daily = make_quote(
        US10Y,
        last=4.69,
        change_pct=0.8,
        qtime="数据日 2026-08-20",
        source="eastmoney",
        now=now,
        quote_kind="daily",
    )
    assert daily["quote_kind_label"] == "日表"
    assert daily["overnight"] is True


def test_es_nq_tiles_remain_futures():
    reset_caches()
    now_cash_closed = datetime(2026, 8, 21, 10, 0, tzinfo=SH)
    now_cash_open = datetime(2026, 8, 21, 22, 30, tzinfo=SH)
    for now in (now_cash_closed, now_cash_open):
        board = assemble_board({}, {}, {}, now)
        by_id = {q["id"]: q for q in board["indices"]}
        assert "ES" in by_id and "NQ" in by_id
        assert "SPX" in by_id and "NDX" in by_id
        assert by_id["ES"]["id"] == "ES"
        assert by_id["SPX"]["id"] == "SPX"
        assert by_id["ES"]["id"] != by_id["SPX"]["id"]
        assert by_id["ES"]["flag"] == "期货"
        assert by_id["NQ"]["flag"] == "期货"
        assert by_id["SPX"]["flag"] == "现金"
        assert by_id["NDX"]["flag"] == "现金"
        assert by_id["ES"]["change_basis"] == "昨结"
        assert by_id["NQ"]["change_basis"] == "昨结"
    assert US_FUT[0].id == "ES" and US_CASH[0].id == "SPX"


def test_stale_timestamp_flagged():
    now = datetime(2026, 8, 21, 10, 0, tzinfo=SH)
    spec = Spec("601288", "农业银行", "a_shares", "cn", "1.601288", "sh601288")
    q = make_quote(
        spec,
        last=6.78,
        change_pct=-0.44,
        qtime="2026-08-20 15:00:00",
        source="eastmoney",
        now=now,
    )
    assert q["overnight"] is True
    assert q["stale"] is True
    assert q["time_label"] == "数据 15:00 · 隔夜"
    fresh = make_quote(
        spec,
        last=6.78,
        change_pct=-0.44,
        qtime="2026-08-21 15:00:00",
        source="eastmoney",
        now=now,
    )
    assert fresh["overnight"] is False
    assert "隔夜" not in (fresh.get("time_label") or "")


def test_annotate_freshness_cache_copy():
    now = datetime(2026, 8, 21, 10, 0, tzinfo=SH)
    q = {"time": "2026-08-20 22:15:00", "stale": False, "overnight": False}
    out = annotate_freshness(q, now, "cn")
    assert out["overnight"] is True
    assert "隔夜" in out["time_label"]


def test_xd_from_feed_name_only():
    assert detect_xd("XD紫金矿") == "XD"
    assert detect_xd("XR某某") == "XR"
    assert detect_xd("紫金矿业") is None
    now = datetime(2026, 8, 21, 16, 0, tzinfo=SH)
    spec = Spec("601899", "紫金矿业", "a_shares", "cn", "1.601899", "sh601899")
    q = make_quote(
        spec,
        last=34.74,
        change_pct=2.69,
        qtime="2026-08-21 15:00:00",
        source="eastmoney",
        now=now,
        feed_name="XD紫金矿",
    )
    assert q["ex_div"] == "XD"
    bare = make_quote(
        spec,
        last=34.74,
        change_pct=2.69,
        qtime="2026-08-21 15:00:00",
        source="eastmoney",
        now=now,
        feed_name="紫金矿业",
    )
    assert "ex_div" not in bare


def test_sina_hf_change_vs_settlement():
    text = (
        'var hq_str_hf_GC="4658.647,,4657.600,4657.900,4665.500,4565.500,'
        '23:26:32,4571.400,4577.000,0,3,1,2026-08-21,纽约黄金,0";'
    )
    parsed = parse_sina_block(text)
    rec = parsed["hf_GC"]
    assert rec["last"] == 4658.647
    assert rec["change_basis"] == "昨结"
    expected = (4658.647 - 4571.400) / 4571.400 * 100.0
    assert abs(rec["change_pct"] - expected) < 1e-9


def test_pick_front_month_matches_continuous():
    items = [
        {"dm": "GC00Y", "name": "COMEX黄金", "p": 4654.4, "ccl": 10},
        {"dm": "GC26Z", "name": "COMEX黄金2612", "p": 4654.4, "ccl": 80},
        {"dm": "GC26U", "name": "COMEX黄金2609", "p": 4604.6, "ccl": 20},
        {"dm": "MGC26Z", "name": "微型黄金2612", "p": 4654.4, "ccl": 5},
    ]
    assert pick_front_month(items, "GC") == "2026-12"
    payload = {"list": items}
    assert parse_fut_board(payload, "GC") == "2026-12"
    assert pick_front_month([{"dm": "GC00Y", "name": "COMEX黄金", "p": 4654.4}], "GC") is None


def test_us_ai_premarket_session_on_quote():
    now = datetime(2026, 8, 21, 20, 30, tzinfo=SH)
    spec = Spec("NVDA", "英伟达", "us_ai", "us_cash", extra={"us_equity": True})
    q = make_quote(
        spec,
        last=214.62,
        change_pct=-1.03,
        qtime="2026-08-21 20:25:00",
        source="sina",
        now=now,
    )
    assert q["session"] == "premarket"
    closed = make_quote(
        spec,
        last=214.62,
        change_pct=-1.03,
        qtime="2026-08-21 20:25:00",
        source="sina",
        now=datetime(2026, 8, 22, 12, 0, tzinfo=SH),
    )
    assert closed["session"] == "closed"
