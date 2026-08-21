# 全球市场看板

本机自托管的薄行情页。只整理公开行情，**不是投资建议**，不写买卖、不写目标价。

## 怎么打开

```bash
cd /home/box/market-board
./run.sh
```

浏览器打开：<http://127.0.0.1:8787>

JSON：<http://127.0.0.1:8787/api/board>

`run.sh` 会执行 `uv sync` 后用 uvicorn 绑在 `127.0.0.1:8787`。8765 留给 finance MCP，不要占用。

## Docker

```bash
docker compose up --build
```

映射同样是本机 `127.0.0.1:8787`。

## 数据

优先东方财富 `push2` / `push2delay` 与新浪 `hq.sinajs.cn`。期货主连月份来自东财 futsse 公开列表，取不到就不写月份。单只失败显示「未取到」，不编价格。内存缓存 20 秒，HTTP 超时 8 秒。

涨跌颜色按内地惯例：红涨绿跌。
