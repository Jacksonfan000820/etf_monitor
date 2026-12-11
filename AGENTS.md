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

# Repository development guide

Read README.md and market-digest/AGENTS.md before changes. Preserve the root ETF database,
reports, fixtures, CLI and tests. The digest is independent in `market-digest/`; do not
silently replace it.

## 架构（v3，2026-12-11 重构 + 远端合并）

```
etf_core.py               核心数据层：抓取/解析/入库/口径。唯一真相源
flow_quality.py           Farside 严格解析 + NYSE 真实交易日历。唯一实现
  ├── etf_db.py            统一入口（--fetch / --report / --json）
  ├── enhanced_etf_report.py   日报 HTML + 截图
  ├── gen_dashboard.py         长期趋势看板
  ├── etf_health_check.py     每日 10:30 巡检
  └── etf_completion_check.py 每日 17:00 补全复核
test_etf.py               自测（36 项离线 + 4 项联网）
test_scripts.py           维护脚本与离线边界测试
fixtures/                 历史源表回归样本
market-digest/            独立日报模块（ETF 摘要 + RSS + 公告证据 → 可选飞书）
scripts/check.py          两套测试与编译统一入口
scripts/offline_demo.py   不联网的历史样本预览
docs/                     架构 / 运维 / 贡献 / 安全
_archive/                 已废弃的旧宽表脚本，仅备查
```

> ⚠️ **必须用 `/usr/bin/python3`**（playwright / curl_cffi / exchange_calendars 只装在
> macOS 系统 Python 3.9.6）。⚠️ **配色语义（主人指定）**：绿 = 流入，红 = 流出。
> BTC 深色 / ETH 浅色。

> ⚠️ **不要引入 `pandas_market_calendars`**：4.4+ 要求 Python ≥3.10，会让本机 3.9 直接
> `TypeError: unsupported operand type(s) for |`。日历统一走 `exchange_calendars`
> （market-digest 本来就在用它）。

## 数据库（v3 长表，替代旧宽表）

```
flows(date, asset, ticker, flow)        -- NULL = 未报送，0.0 = 真实零流
daily(date, asset, total, published, n_reported, n_active, complete)
prices(date, btc_price, eth_price, fear_greed, fetched_at)
fetch_log(ts, asset, rows, latest, warnings)
```

旧 `btc_flows` / `eth_flows` 已改名 `*_legacy`（不删除）。**废弃原因**：按列位置硬编码
ticker，Farside 调表头后同一列在不同日期代表不同基金（`GBTC` 列 2024 年是 GBTC、2026 年
是 BITB），无法在读取时还原。

`total` 只在全部已上市基金都报送时才给值；`published` 保留 Farside 原样 Total
（哪怕只是部分合计）供对账。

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
/usr/bin/python3 etf_db.py              # 抓数 + 入库 + 导 CSV（约 2s，默认不出图）
/usr/bin/python3 etf_db.py --report     # 只出图（可选，不联网）
/usr/bin/python3 etf_db.py --import     # 从 data/*.csv 回灌库（不联网）
/usr/bin/python3 gen_dashboard.py       # 趋势看板
/usr/bin/python3 test_etf.py            # 54 项离线自测
/usr/bin/python3 test_etf.py --live     # 追加联网 + 截图
```

> **默认不出日报图**（2026-12-11 主人定）：只抓数、存 CSV。图片要显式 `--report`。

## 数据存储（v3.1，2026-12-11）

**真相源是 `data/*.csv`，提交进 Git；`etf_flows.db` 只是本地缓存。**

| 文件 | 内容 | 排序 |
|---|---|---|
| `data/daily.csv` | `date,asset,total,published,n_reported,n_active,complete` | asset,date |
| `data/flows.csv` | `date,asset,ticker,flow` | asset,ticker,date |
| `data/prices.csv` | `date,btc_price,eth_price,fear_greed` | date |

- **空串 = 未报送，`0` = 真实零流**。绝不可互换（历史事故根因）。
- `prices.csv` **不含 `fetched_at`**：那是每次运行都变的时间戳，写进去会天天制造假 diff。
- 导出幂等，内容没变 Git 不会产生提交。
- 字段语义给外部看的版本在 `data/README.md`。

自动运行：`.github/workflows/etf-flows.yml`，周一至周六北京 10:30 + 18:00，抓完自动提交 CSV。

两套测试（按目录分开跑）：

- 根目录：`/usr/bin/python3 -m unittest -v test_etf test_scripts`
- `market-digest/`：`python -m unittest discover -s tests -v`
- 统一入口：`python scripts/check.py`（缺测试依赖时明确失败，不假装跳过）

`ETF_DB_PATH` 可覆盖库路径（测试用临时库）。

## 准确性硬规矩

缺头号基金（`IBIT` / `ETHA`）→ 只报已报数字，不推断方向（实证 3 次方向翻转）。
缺 ≥3 只 → 当日合计不可用。缺 1-2 只小基金 → 标注后可引用。
代码实现为 `etf_core.SEVERITY_OK/MINOR/MAJOR`，报告自动降级措辞。

解析全程 fail-closed：未知列、行宽不符、合并单元格、明细≠Total、同日冲突，一律抛
`ValueError`，绝不"猜一格继续跑"。

## 定时任务（2026-12-11 大改：抓数全交 GitHub，本地只拉取）

**抓数已全部交给 GitHub Actions**，本机不再联网抓 Farside、不再出图。本地只剩「拉取 + 通知」。

| 任务 | 频率 | 状态 | 说明 |
|---|---|---|---|
| `etf-flows.yml`（GitHub Actions） | 周一至周六 10:30 / 18:00 | ✅ 主力 | 抓数 → 提交 data/*.csv |
| 个人事务提醒中枢（含 ETF 块） | 每天 09:00 | ✅ 唯一推送 | `71fc9e92-e5b3-4217-8d46-c9e99ba91910` |
| ETF 资金流向日报 | 每天 10:00 | ⏸ 已暂停 | 出图那套，被 GitHub + 09:00 简报取代 |
| 数据健康巡检 | 每天 10:30 | ⏸ 已暂停 | GitHub Actions 自身失败会发邮件 |
| 补全复核 | 每天 17:00 | ⏸ 已暂停 | GitHub 18:00 那趟已覆盖 |
| 晚间 ETF 资金流 | 每天 21:00 | ⏸ 已暂停 | 与 09:00 重复，已合并 |

**本地通知链路**（`~/Documents/提醒器/etf_brief.py`）：

```
git pull（拉 GitHub 提交的 data/*.csv）
  → etf_db.py --import（回灌本地 etf_flows.db）
    → 输出等宽文本块 → 09:00 邮件
```

`etf_brief.py --pull` 干前两步；`--refresh` 保留为别名。**这个脚本 2026-12-11 重写过**：
旧版读 `btc_flows` / `eth_flows`（v3 已改名 `*_legacy`），从重构起就一直报
`no such table`，提醒已坏了近一天。新版直接读 `daily` 表，并按 v3 口径处理 NULL。

> ⚠️ 本地跑 `etf_db.py`（不带参数）会联网抓数并改写 `data/prices.csv` 的今日价格行。
> 想只同步不抓数，用 `etf_db.py --import`。

GitHub Actions 侧（远端）：`.github/workflows/tests.yml` 跑两套测试，
`market-digest.yml` 每天 09:00 Asia/Shanghai 出摘要（默认不发送）。

## 性能基线（2026-12-11 实测）

| 环节 | 旧版 | 新版 |
|---|---|---|
| 抓数+入库+截图 | 41.8s | 2.4s |
| 只出报告 | 1.1s | 0.84s |
| 趋势看板 | 缺 echarts 即崩 | 0.09s，依赖自动下载 |

旧版慢因：价格源串行重试 binance.com（10s×3）+ coingecko（×3）+ 每轮 sleep 2s，
在本机 30 秒全在超时空转。新版三路并行 + 只打可达源 + 一次抓全量历史。

## 提交纪律

Defaults must remain dry run. 不提交密钥、真实飞书 webhook、私人 X 导出、
生成的报告、虚拟环境或缓存。没有用户授权与验收，不启用定时、真实消息、
新凭证或生产部署。

实际范围：ETF 解析、有界 RSS/Atom 摘录、显式提供的授权 X 导出导入、配置化的
官方公告证据、有界的 Binance/OKX 上新候选、可选飞书发送。**未实现/未验证**：
X 自动监控、交易所活动全量发现与资格校验、全量美股/加密新闻、飞书签名投递、
端到端线上可用性。文档与状态汇报必须保留这些边界。离线测试通过不代表线上源可用。