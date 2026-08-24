from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.main import app
from app.quotes import (
    HBM_IDS,
    INDEX_IDS,
    MACRO_IDS,
    WATCH_CN_IDS,
    WATCH_US_IDS,
    assemble_board,
    parse_eastmoney_ulist,
    reset_caches,
)

SH = ZoneInfo("Asia/Shanghai")
client = TestClient(app)


def test_root_is_html():
    r = client.get("/")
    assert r.status_code == 200
    assert "行情看板" in r.text
    assert "公开行情整理，不是投资建议" in r.text
    assert "盘前" in r.text
    assert "HBM" in r.text
    assert "快讯" in r.text
    assert "宏观 · 收益率" in r.text
    assert "板块" in r.text
    assert "行业涨跌" in r.text
    assert "板块资金" in r.text
    assert "商品" in r.text


def test_api_board_200_and_required_ids():
    em = parse_eastmoney_ulist(
        {
            "data": {
                "diff": [
                    {
                        "f2": 3905.2,
                        "f3": 0.04,
                        "f6": 883423480098.6,
                        "f12": "000001",
                        "f13": 1,
                        "f14": "上证指数",
                        "f104": 1015,
                        "f105": 1254,
                        "f106": 85,
                    },
                    {"f2": 4618.9, "f3": 0.57, "f12": "000300", "f13": 1, "f14": "沪深300"},
                    {"f2": 3545.6, "f3": 1.43, "f12": "399006", "f13": 0, "f14": "创业板指"},
                    {"f2": 1653.56, "f3": 0.04, "f12": "000688", "f13": 1, "f14": "科创50"},
                    {"f2": 26009.46, "f3": 1.21, "f12": "HSI", "f13": 100, "f14": "恒生指数"},
                    {"f2": 6912.95, "f3": 0.88, "f12": "KS11", "f13": 100, "f14": "韩国KOSPI"},
                    {"f2": 66016.36, "f3": -0.3, "f12": "N225", "f13": 100, "f14": "日经225"},
                    {"f2": 654.37, "f3": 0.62, "f12": "SXXP", "f13": 100, "f14": "欧洲斯托克600"},
                    {"f2": 26160.57, "f3": 0.68, "f12": "GDAXI", "f13": 100, "f14": "德国DAX30"},
                    {"f2": 10829.58, "f3": 0.76, "f12": "FTSE", "f13": 100, "f14": "英国富时100"},
                    {"f2": 7664.38, "f3": 0.3, "f12": "SPX", "f13": 100, "f14": "标普500"},
                    {"f2": 6.78, "f3": -0.44, "f12": "601288", "f13": 1, "f14": "农业银行"},
                    {"f2": 34.74, "f3": 2.69, "f12": "601899", "f13": 1, "f14": "XD紫金矿"},
                    {"f2": 215.2, "f3": -0.76, "f12": "NVDA", "f13": 105, "f14": "英伟达"},
                    {"f2": 89.77, "f3": 0.01, "f12": "CRWV", "f13": 105, "f14": "CoreWeave Inc-A"},
                    {"f2": 1730000, "f3": 2.31, "f12": "000660", "f13": 177, "f14": "SK海力士"},
                    {"f2": 4644.7, "f3": 1.6, "f12": "GC00Y", "f13": 101, "f14": "COMEX黄金"},
                    {"f2": 86.45, "f3": -0.44, "f12": "CL00Y", "f13": 102, "f14": "NYMEX原油"},
                    {
                        "f2": 2539.5,
                        "f3": 0.49,
                        "f6": 995840925246.3,
                        "f12": "399106",
                        "f13": 0,
                        "f14": "深证综指",
                        "f104": 1416,
                        "f105": 1409,
                        "f106": 104,
                    },
                ]
            }
        }
    )
    yld = {
        "US10Y": {"last": 4.69, "change_pct": 0.86, "time": "数据日 2026-08-20", "note": "数据日", "quote_kind": "daily"},
        "US30Y": {"last": 5.23, "change_pct": 0.77, "time": "数据日 2026-08-20", "note": "数据日", "quote_kind": "daily"},
    }
    now = datetime(2026, 8, 21, 10, 0, tzinfo=SH)
    reset_caches()
    board = assemble_board(em, {}, yld, now)

    async def fake_build_board(**kwargs):
        return board

    with patch("app.main.build_board", fake_build_board):
        r = client.get("/api/board")
    assert r.status_code == 200
    data = r.json()
    assert set(data.keys()) >= {
        "as_of",
        "markets",
        "indices",
        "watch_cn",
        "watch_us",
        "macro",
        "hbm",
        "yields",
        "commodities",
        "yield_spread",
        "headlines",
        "sectors",
        "sector_flow",
    }
    assert {q["id"] for q in data["yields"]} >= {"US2Y", "US5Y", "US10Y", "US30Y"}
    assert {q["id"] for q in data["commodities"]} >= {"GOLD", "WTI", "BRENT"}
    assert data["headlines"]["error"] == "未取到"
    assert data["sector_flow"]["error"] == "未取到"
    idx = {q["id"] for q in data["indices"]}
    for i in INDEX_IDS:
        assert i in idx, i
    cn = {q["id"] for q in data["watch_cn"]}
    for i in WATCH_CN_IDS:
        assert i in cn, i
    us = {q["id"] for q in data["watch_us"]}
    for i in WATCH_US_IDS:
        assert i in us, i
    assert {q["id"] for q in data["hbm"]} >= set(HBM_IDS)
    mac = {q["id"] for q in data["macro"]}
    for i in MACRO_IDS:
        assert i in mac, i
    names = {m["name"] for m in data["markets"]}
    assert names == {"沪深", "港股", "韩国", "日本", "欧洲", "美股现金", "美股期货"}
    es = next(q for q in data["indices"] if q["id"] == "ES")
    spx = next(q for q in data["indices"] if q["id"] == "SPX")
    assert es["flag"] == "期货"
    assert spx["id"] != es["id"]
    assert spx["flag"] == "现金"
    assert "US_SP" not in idx
    assert data["watch_cn"][0]["id"] == "601288"
    assert data["watch_cn"][0]["last"] == 6.78
    zj = next(q for q in data["watch_cn"] if q["id"] == "601899")
    assert zj.get("ex_div") == "XD"
    ten = next(q for q in data["macro"] if q["id"] == "US10Y")
    thirty = next(q for q in data["macro"] if q["id"] == "US30Y")
    assert ten.get("status") is None
    assert ten.get("flag") not in {"接近", "警报"}
    assert thirty.get("status") is None  # 5.23 is below 5.25
    assert ten["quote_kind_label"] == "日表"
    turn = next(q for q in data["indices"] if q["id"] == "CN_TURNOVER")
    assert turn["last"] is not None
    ad = next(q for q in data["indices"] if q["id"] == "CN_AD")
    assert ad["up"] == 1015 + 1416
    assert ad["down"] == 1254 + 1409
    assert ad["last"] is None
