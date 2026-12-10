# 架构与边界

## 两条独立路径

1. `etf_db.py` → `etf_core.py` 抓 Farside 全量历史 + 价格/情绪 → `flow_quality.py` 严格解析与
   交易日校验 → SQLite 长表 → `enhanced_etf_report.py` 出 HTML/PNG → 可选 Playwright 截图。
2. `market-digest/digest.py` → ETF、`sources.py` RSS/Atom、授权提供的 X JSON、配置的官方公告
   → 标明状态的报告 → 本地 JSON / 文本 → 显式选择时才进入发送接口。

## 分层

```
flow_quality.py            解析与日历的**唯一实现**（无 IO、无 DB、无网络）
      ↑
etf_core.py                数据层：抓取编排、入库、口径计算（唯一真相源）
      ↑
etf_db.py                  CLI 编排：--fetch / --report / --json
enhanced_etf_report.py     渲染层：只读库，不算口径
gen_dashboard.py           渲染层：长期趋势看板
etf_health_check.py        巡检层：只读库 + 只读日历
etf_completion_check.py    复核层：只读库 + 只读日历
```

依赖方向严格单向：渲染层和巡检层都不允许自己算"完整度"或"交易日"，必须调
`etf_core.day_severity()` / `expected_latest_trading_day()`。这是为了避免同一指标
在两处出现两个值——历史上最贵的一次事故就是 7 日窗口在两处算法不一致。

## 解析与日历已统一

根模块与 digest 原先各自实现解析、各用一套日历（根用 `pandas_market_calendars`，
digest 用 `exchange_calendars`）。现已统一：

- **解析**：根模块走 `flow_quality.parse_table()`（fail-closed，表头驱动，`'-' ≠ 0`）。
  digest 保留自己更轻的实现（它只取 5 日窗口摘要，不写库），两者对同一页面的
  5 日窗口结论一致，且各自有 fixture 回归。
- **日历**：两处都用 `exchange_calendars`。`pandas_market_calendars` 4.4+ 要求
  Python ≥3.10，会让本机生产解释器（3.9.6）直接崩溃 —— 已从依赖中移除。

## 工程辅助

- `scripts/offline_demo.py` 仅解析版本管理中的历史表，输出 stdout，不依赖网络 / 日历 /
  数据库 / 机器人。基金列直接取自 `etf_core.ASSETS`，不另写一份。
- `scripts/check.py` 检查关键测试依赖，在两个正确工作目录执行测试，并编译源文件。
  它不是部署或实时可用性检查器。
- fixtures 用于重现 schema，不能伪装为当前数据。测试中模拟的 HTTP 与发送不能作为
  实际投递证明。

## 边界与剩余风险

- **旧库历史无法自动修复**：v3 之前 `btc_flows` / `eth_flows` 的错列与伪零，除从
  Farside 全量页重建之外没有可靠还原路径。旧表已改名 `*_legacy` 保留，但不再被任何
  代码读取。
- **源站改版是首要外部风险**：fail-closed 会让它在改版当天直接失败并告警，而不是
  静默写入错数据。这是有意选择。
- **发布滞后 4 小时是经验值**：`PUBLISH_LAG_HOURS` 若与实际不符，会在收盘后但未出数
  的窗口内提前判"缺失"。调整它需要重新验证 `expected_latest_trading_day()` 的边界用例。

## 尚未完成

全市场覆盖、X 自动监控、自动发现交易所活动、长期新闻快照、跨次运行去重、投递账本、
补跑、生产告警与完整依赖 hash 锁均不应被默认视为可用。发送能力与 Actions 部署应
分别检查实际代码和运行记录；详见运行手册及模块路线图。