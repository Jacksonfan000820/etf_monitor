# 知识库 · 唯一真相源（最高优先级，动手前先读）

> **主入口：`~/.codex/AGENTS.md`（以 Codex 为主）**
> **唯一真相源：Obsidian Vault** `~/Documents/ObsidianVault`（宪法 `知识库章程.md`，入口规范 `AGENTS.md`）

1. **业务数据一律写 Vault** —— 金额、日期、结论、决策、人名、ID、阈值，不写进本文件
2. **本文件只放** 项目专属技术细节（脚本路径、环境变量名、接口参数、命令用法），**不复制业务数字**
3. **动手前先搜库**：`grep -rn "关键词" ~/Documents/ObsidianVault`（别重复造，别记出跟库里冲突的数）
4. **发现别处已有同数据** → 改成指向，不要复制（同一指标两处两个值，比漏记更危险）
5. **工具坑 / 读表纪律** → `~/Documents/ObsidianVault/03-工具与AI/数据源操作手册.md`
6. 拿不准标 `⚠️待核实`，宁可漏记不可错记

---

# 比特币 ETF 资金流向监控

## 架构（v3，2026-12-11 重构）

```
etf_core.py               核心数据层：抓取/解析/入库/口径。唯一真相源
  ├── etf_db.py            抓数入口（--fetch / --report / --json）
  ├── enhanced_etf_report.py   日报 HTML + 截图
  ├── gen_dashboard.py         长期趋势看板
  ├── etf_health_check.py     每日 10:30 巡检
  └── etf_completion_check.py 每日 17:00 补全复核
test_etf.py               自测（60 项，--offline 可离线跑）
_archive/                 已废弃的旧宽表脚本，仅备查
```

> ⚠️ **必须用 `/usr/bin/python3`**（playwright / curl_cffi 只装在 macOS 系统 Python 3.9）。
> ⚠️ **配色语义（主人指定）**：绿 = 流入，红 = 流出。BTC 深色 / ETH 浅色。

## 数据库（v3 长表，替代旧宽表）

```
flows(date, asset, ticker, flow)   -- NULL = 未报送，0.0 = 真实零流
daily(date, asset, total, n_reported, n_active, complete)
prices(date, btc_price, eth_price, fear_greed, fetched_at)
fetch_log(ts, asset, rows, latest, warnings)
```

旧 `btc_flows` / `eth_flows` 已改名 `*_legacy`。**废弃原因**：按列位置硬编码 ticker，
Farside 调表头后同一列在不同日期代表不同基金（`GBTC` 列 2024 年是 GBTC、2026 年是 BITB），
无法在读取时还原。新版每次从 `<thead>` 动态读表头，增删基金免维护。

## 数据源（本机实测）

| 用途 | 来源 | 状态 |
|---|---|---|
| 资金流 | `farside.co.uk/{bitcoin,ethereum}-etf-flow-all-data/` | ✅ curl_cffi + chrome131 |
| 价格 | `data-api.binance.vision` | ✅ 0.3s。**binance.com / coinbase / kraken / coingecko 本机全部超时** |
| 价格兜底 | `mempool.space/api/v1/prices` | ✅ 仅 BTC 权威 |
| 情绪 | `api.alternative.me/fng/` | ✅ |
| 截图 | Playwright chromium | ✅ |

## 运行方式

```bash
cd /Users/a1/Documents/ai+探索/ETF监控
/usr/bin/python3 etf_db.py            # 抓数 + 入库 + 出图（约 2.4s）
/usr/bin/python3 etf_db.py --fetch    # 只入库
/usr/bin/python3 enhanced_etf_report.py  # 只出图
/usr/bin/python3 gen_dashboard.py     # 趋势看板
/usr/bin/python3 test_etf.py          # 自测
```

## 准确性硬规矩

缺头号基金（`IBIT` / `ETHA`）→ 只报已报数字，不推断方向（实证 3 次方向翻转）。
缺 ≥3 只 → 当日合计不可用。缺 1-2 只小基金 → 标注后可引用。
代码实现为 `etf_core.SEVERITY_OK/MINOR/MAJOR`，报告自动降级措辞。

## 定时任务

| 任务 | 频率 | automation id |
|---|---|---|
| ETF 资金流向日报 | 每天 10:00 | `automation-1786434400070` |
| 数据健康巡检 | 每天 10:30 | `d034b41b-f4e4-4318-8d68-110f54cbc95a` |
| 补全复核 | 每天 17:00 | `f16e3207-8162-495b-98ca-b7fe61972a86` |

日报投递：WorkBuddy 会话 + Obsidian `04-投资/ETF资金流向.md` + 邮件。

## 性能基线（2026-12-11 实测）

| 环节 | 旧版 | 新版 |
|---|---|---|
| 抓数+入库+截图 | 41.8s | 2.4s |
| 只出报告 | 1.1s | 0.84s |

旧版慢因：价格源串行重试 binance.com（10s×3）+ coingecko（×3）+ 每轮 sleep 2s，
在本机 30 秒全在超时空转。新版三路并行 + 只打可达源 + 一次抓全量历史。