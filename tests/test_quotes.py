import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from app.quotes import (
    ERROR_TEXT,
    MACRO,
    US_CASH,
    US_FUT,
    YIELD_EXTRA,
    Spec,
    annotate_freshness,
    assemble_board,
    build_board,
    detect_xd,
    empty_quote,
    make_quote,
    parse_eastmoney_clist,
    parse_eastmoney_ulist,
    parse_fut_board,
    parse_sina_block,
    parse_sina_zhibo,
    pick_front_month,
    reset_caches,
    sector_change_strip,
    sector_flow_strip,
    us30y_status,
    yield_spread,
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
    for key in ("indices", "watch_cn", "watch_us", "macro", "hbm", "yields", "commodities"):
        rows = board[key]
        assert rows, key
        for q in rows:
            assert q["error"] == ERROR_TEXT
            assert q["last"] is None
            assert q["change_pct"] is None
    assert board["headlines"]["error"] == ERROR_TEXT
    assert board["headlines"]["items"] == []
    assert board["sector_flow"]["error"] == ERROR_TEXT
    assert board["sectors"]["error"] == ERROR_TEXT
    assert board["yield_spread"]["error"] == ERROR_TEXT
    assert board["yield_spread"]["last"] is None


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
    for key in ("indices", "watch_cn", "watch_us", "macro", "hbm", "yields"):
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


def test_parse_sina_zhibo_titles_only():
    payload = {
        "result": {
            "data": {
                "feed": {
                    "list": [
                        {"rich_text": "<p>WTI原油日内跌2%</p>", "create_time": "2026-08-24 09:17:19"},
                        {"rich_text": "", "create_time": "2026-08-24 09:17:00"},
                        {"title": "第二则快讯", "create_time": "2026-08-24 09:16:00"},
                    ]
                }
            }
        }
    }
    parsed = parse_sina_zhibo(payload)
    assert parsed["error"] is None
    assert parsed["source"] == "sina"
    assert parsed["items"][0]["title"] == "WTI原油日内跌2%"
    assert parsed["items"][1]["title"] == "第二则快讯"
    assert parse_sina_zhibo({})["error"] == ERROR_TEXT
    assert parse_sina_zhibo({})["items"] == []


def test_sector_flow_dash_is_missing():
    payload = {
        "data": {
            "diff": [
                {"f12": "BK01", "f14": "稀土", "f3": 0.37, "f62": "-"},
                {"f12": "BK02", "f14": "钨", "f3": 2.82, "f62": "-"},
                {"f12": "BK03", "f14": "钼", "f3": -1.10, "f62": "-"},
            ]
        }
    }
    rows = parse_eastmoney_clist(payload)
    assert rows[0]["flow"] is None
    heat = sector_change_strip(rows, limit=2)
    assert heat["error"] is None
    assert heat["up"][0]["name"] == "钨"
    assert heat["down"][0]["name"] == "钼"
    flow = sector_flow_strip(rows)
    assert flow["error"] == ERROR_TEXT
    assert flow["in"] == []
    assert flow["out"] == []


def test_sector_flow_uses_real_f62_only():
    rows = [
        {"name": "电力", "change_pct": 1.2, "flow": 8.5e8},
        {"name": "银行", "change_pct": -0.3, "flow": -2.1e8},
        {"name": "煤炭", "change_pct": 0.4, "flow": 1.0e8},
    ]
    flow = sector_flow_strip(rows, limit=1)
    assert flow["error"] is None
    assert flow["in"][0]["name"] == "电力"
    assert flow["out"][0]["name"] == "银行"


def test_yield_spread_and_extra_have_no_band_tags():
    now = datetime(2026, 8, 21, 22, 0, tzinfo=SH)
    two = make_quote(
        YIELD_EXTRA[0],
        last=4.23,
        change_pct=-0.25,
        qtime="2026-08-21 22:00:00",
        source="eastmoney",
        now=now,
        quote_kind="live",
    )
    ten = make_quote(
        next(s for s in MACRO if s.id == "US10Y"),
        last=4.72,
        change_pct=-0.34,
        qtime="2026-08-21 22:00:00",
        source="eastmoney",
        now=now,
        quote_kind="live",
    )
    assert two.get("status") is None
    assert two["quote_kind_label"] == "活价"
    spread = yield_spread(ten, two)
    assert spread["error"] is None
    assert abs(spread["last"] - 0.49) < 1e-9
    assert spread.get("status") is None
    assert spread.get("flag") not in {"接近", "警报"}
    assert yield_spread(ten, {"last": None})["error"] == ERROR_TEXT
    assert yield_spread(ten, {"last": None})["last"] is None


def test_yield_curve_ids_on_board():
    reset_caches()
    now = datetime(2026, 8, 21, 22, 0, tzinfo=SH)
    em = parse_eastmoney_ulist(
        {
            "data": {
                "diff": [
                    {"f2": 4.2273, "f3": -0.25, "f12": "US2Y", "f13": 171, "f14": "美国2年期国债收益率"},
                    {"f2": 4.4117, "f3": -0.32, "f12": "US5Y", "f13": 171, "f14": "美国5年期国债收益率"},
                    {"f2": 4.718, "f3": -0.34, "f12": "US10Y", "f13": 171, "f14": "美国10年期国债收益率"},
                    {"f2": 5.255, "f3": -0.32, "f12": "US30Y", "f13": 171, "f14": "美国30年期国债收益率"},
                ]
            }
        }
    )
    board = assemble_board(em, {}, {}, now)
    by_id = {q["id"]: q for q in board["yields"]}
    assert by_id["US2Y"]["last"] == 4.2273
    assert by_id["US10Y"]["last"] == 4.718
    assert board["yield_spread"]["last"] == 0.491
    assert board["yield_spread"].get("status") is None
    thirty = next(q for q in board["macro"] if q["id"] == "US30Y")
    assert thirty.get("status") == "接近"
    assert thirty["status_kind"] == "status"
