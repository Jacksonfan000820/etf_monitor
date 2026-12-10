# ETF Monitor — BTC/ETH 现货 ETF 资金流向监控

每日抓取 BTC / ETH 现货 ETF 资金流向，存入 SQLite，生成日报截图与趋势看板。

## 一分钟跑通

```bash
cd /Users/a1/Documents/ai+探索/ETF监控
/usr/bin/python3 etf_db.py          # 抓数 + 入库 + 出日报截图（约 2.5s）
/usr/bin/python3 test_etf.py        # 自测（60 项）
```

> ⚠️ **必须用 `/usr/bin/python3`**（playwright / curl_cffi 只装在系统 Python 3.9）。
> 普通 `python3` 会报 `ModuleNotFoundError`。

## 文件职责

| 文件 | 职责 |
|---|---|
| `etf_core.py` | **核心数据层**：抓取、解析、入库、口径计算。所有脚本都从这里取数 |
| `etf_db.py` | 抓数入口：`--fetch` 只入库 / `--report` 只出图 / `--json` 机器可读 |
| `enhanced_etf_report.py` | 日报：HTML + Playwright 截图 |
| `gen_dashboard.py` | 长期趋势看板（单文件 HTML，内嵌 ECharts，离线可开） |
| `etf_health_check.py` | 每日巡检（看门狗），正常只输出 `[SILENT]` |
| `etf_completion_check.py` | 17:00 补全复核，判断上午的初步版是否已补齐 |
| `test_etf.py` | 自测套件，任何一项失败非零退出 |
| `_archive/` | 已废弃的历史脚本（旧的宽表抓取/解析，仅备查） |

## 数据库结构（v3 长表）

```
flows(date, asset, ticker, flow)      -- 长表：每行一只基金一天
daily(date, asset, total, n_reported, n_active, complete)
prices(date, btc_price, eth_price, fear_greed, fetched_at)
fetch_log(ts, asset, rows, latest, warnings)
```

**为什么从宽表改成长表**

旧版 `btc_flows` / `eth_flows` 按**列位置**硬编码 ticker。Farside 后来调整了表头顺序、
又新增了 MSBT / MSSE 两只基金，于是同一列在不同日期代表不同基金：

```
GBTC 列：2024-01-11 = −95.1（真的是 GBTC）
         2026-12-09 =  −6.2（实际是 BITB）
```

这种错位无法在读取时可靠还原，只能重建。现在每日从 Farside 的 `<thead>` **动态读取表头**，
Farside 再增删基金也不需要改代码。

**关键口径**

- `'-'` 存 `NULL`（未报送），`'0.0'` 存 `0.0`（真实零流）。旧版把两者都写 0.0，
  导致「美国休市日」被当成「零流入」混进 7 日 / 30 日窗口。
- 全未报送的日期 `daily.total = NULL`，不进序列，不会挤掉窗口内真实交易日。
- `complete = 1` 表示当日所有已上市基金都已报送；未上市的早期日期不算缺失。

## 数据源

| 用途 | 来源 | 备注 |
|---|---|---|
| 资金流 | `farside.co.uk/*-etf-flow-all-data/` | 全量历史页，curl_cffi + chrome131 绕 Cloudflare |
| 价格 | `data-api.binance.vision` | 币安公共镜像。实测 binance.com / coinbase / kraken / coingecko **在本机全部超时** |
| 价格兜底 | `mempool.space/api/v1/prices` | 仅 BTC 权威，ETH 按比例估算并标注 |
| 情绪 | `api.alternative.me/fng/` | 恐慌贪婪指数 |

## 准确性的硬规矩

这些规矩来自真实事故（3 次方向翻转、6 次同向补全、1 次 105 倍上修），不要放松：

1. **缺头号基金（BTC `IBIT` / ETH `ETHA`）就只陈述已报数字，不推断方向。**
   初步 −92.9 补全后 +102.7 是发生过的。
2. **缺 ≥3 只时，当日合计几乎无意义**，不能用于趋势判断。
3. **缺 1-2 只小基金（minor）** 可在标注后引用，方向基本可信、幅度可能小幅上修。
4. 趋势结论只基于没出现 major 缺口的窗口；窗口内 minor 缺口要在报告里标出来。

代码里对应 `etf_core.SEVERITY_OK / MINOR / MAJOR` 三级判定，
报告会自动降级措辞并打标签，不需要人工判断。

## 定时任务

| 时间 | 任务 | automation id |
|---|---|---|
| 每天 10:00 | ETF 资金流向日报 | `automation-1786434400070` |
| 每天 10:30 | 数据健康巡检 | `d034b41b-f4e4-4318-8d68-110f54cbc95a` |
| 每天 17:00 | 补全复核 | `f16e3207-8162-495b-98ca-b7fe61972a86` |

## 性能

| 环节 | 旧版 | 新版 |
|---|---|---|
| 抓数 + 入库 + 截图 | 41.8s | **2.4s** |
| 只出报告截图 | ~1.1s | 0.84s |
| 趋势看板 | 依赖 `/tmp/echarts.min.js`，缺失即崩 | 0.09s，依赖自动下载 |

旧版慢的原因：价格抓取串行尝试 binance.com（超时 10s×3）→ coingecko（超时×3），
再逐个 sleep 2s 重试，整条链路空转 30 秒以上。新版并行抓取 + 只用可达的源，
并把第一次抓取就拿到全量历史，省掉了增量补齐的反复请求。

## License

MIT © Jackson Fan