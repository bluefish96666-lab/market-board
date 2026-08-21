import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from app.quotes import (
    ERROR_TEXT,
    Spec,
    build_board,
    empty_quote,
    parse_eastmoney_ulist,
    reset_caches,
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
    for key in ("indices", "watch_cn", "watch_us", "macro"):
        rows = board[key]
        assert rows, key
        for q in rows:
            assert q["error"] == ERROR_TEXT
            assert q["last"] is None
            assert q["change_pct"] is None
