# Market Intelligence

**以来源证据为基础的市场观察工具：BTC/ETH 现货 ETF 资金流、新闻摘录与本地日报。**

[![MIT License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.9%20%7C%203.11%20%7C%203.12-blue.svg)](https://www.python.org/)

从 ETF Monitor 扩展而来。当前是可测试的工程项目，不是全市场金融数据服务，也不是投资建议或自动交易系统。

## 能做什么

| 模块 | 当前实现 | 边界 |
| --- | --- | --- |
| ETF Monitor | Farside BTC/ETH 资金流、SQLite 长表、HTML 日报与趋势看板、价格及情绪指标、可选截图 | 数据延迟、缺报和源站改版都可能影响结果 |
| Market Digest | ETF 摘要、配置的 RSS/Atom 摘录、人工指定官方公告证据 | 不是全网新闻或交易所活动发现器 |
| X/KOL | 导入明确提供且有权使用的 JSON 导出 | 没有 X 自动监控、登录或 API 接入 |
| 输出 | 本地 JSON / 文本日报；可选飞书发送接口 | 默认不发送；真实投递与定时以部署验收为准 |

新闻标题和描述是来源摘录，不代表独立核实的事实。数据源失败必须显示 unavailable / stale / pending，不能用零或编造数据补齐。

## 30 秒离线预览

无需安装第三方依赖，也不联网：

```sh
python scripts/offline_demo.py
```

使用已纳入版本管理的历史 HTML 样本，输出标有 `historical_fixture_only` 的 JSON。**不联网、不写数据库、不发送消息，也不代表最新行情。** 可从任意工作目录运行。

## 安装与验证

```sh
python -m venv .venv
. .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt -r market-digest/requirements.txt
python scripts/check.py
```

统一检查入口运行根目录测试、digest 测试和 Python 编译检查；缺少日历等测试依赖时明确失败，避免把跳过日历测试误认为完整验证。各阶段失败后仍继续其他检查，最终返回非零退出码。测试只用 fixtures / mock，不发送真实消息。

> **本机生产环境例外**：这台机器的每日定时任务用的是 `/usr/bin/python3`（系统 Python 3.9.6），
> `curl_cffi` / `playwright` / `exchange_calendars` 都装在那里面。普通 `python3` 指向别处会报
> `ModuleNotFoundError`，务必按下面的命令写绝对路径。

Playwright 浏览器只在需要 ETF 截图时安装：

```sh
python -m playwright install chromium
```

## 运行 ETF Monitor

```sh
/usr/bin/python3 etf_db.py             # 抓全量 → 入库 → 导 data/*.csv（默认，不出图）
/usr/bin/python3 etf_db.py --report    # 只用现有库出日报截图（可选，不联网）
/usr/bin/python3 etf_db.py --import    # 从 data/*.csv 回灌数据库（不联网）
/usr/bin/python3 etf_db.py --json      # 机读摘要，供定时任务消费
```

**默认只抓数据、不出图。** 长期价值在库和 CSV 里，日报截图是一次性消费，需要时用
`--report` 显式生成。`ETF_DB_PATH` 可指向别的库（测试用），`ETF_SNAPSHOT_DIR` 可改 CSV 目录。

### 数据存在哪

| 位置 | 角色 | 是否入库 |
|---|---|---|
| `data/*.csv` | **数据真相源**，纯文本可 diff | ✅ 提交进 Git |
| `etf_flows.db` | 本地缓存，随时可从 CSV 重建 | ❌ 在 `.gitignore` 里 |

每次抓数结束自动导出 CSV；`git log data/` 就是一部资金流编年史。数据字段语义见
[`data/README.md`](data/README.md)——**读之前务必知道「空 ≠ 0」**。

### 自动运行（GitHub Actions）

`.github/workflows/etf-flows.yml` 每个交易日（周一至周六）北京时间 **10:30** 和 **18:00**
各跑一次：抓数 → 写 CSV → 内容有变化才提交。上午跑的是初步版，18:00 那次补全机构晚报的数据。

只提交 CSV，不提交数据库。想在本地复现线上数据：

```sh
git pull && python etf_db.py --import
```

### 项目结构

```text
etf_core.py               核心数据层：抓取、解析、入库、CSV 快照、口径计算（唯一真相源）
flow_quality.py           Farside 严格解析 + NYSE 真实交易日历（唯一实现）
etf_db.py                 统一入口：抓数 / 出报告 / 导入 CSV / 机读摘要
enhanced_etf_report.py    日报：HTML + Playwright 截图（可选）
gen_dashboard.py          长期趋势看板（单文件 HTML，内嵌 ECharts，离线可开）
etf_health_check.py       每日巡检（看门狗），正常只输出 [SILENT]
etf_completion_check.py   17:00 补全复核，判断上午的初步版是否已补齐
test_etf.py               ETF 回归测试（54 项离线 + 4 项联网）
test_scripts.py           维护脚本与离线边界测试
data/*.csv                提交进 Git 的数据快照（真相源），见 data/README.md
fixtures/                 历史源表回归样本
market-digest/            独立日报模块、源配置、测试与路线图
scripts/check.py          两套测试与编译统一入口
scripts/offline_demo.py   不联网的历史样本预览
docs/                     架构、运行维护、贡献与安全指南
_archive/                 已废弃的历史脚本（旧宽表抓取/解析，仅备查）
```

### 数据库结构（v3 长表）

```sql
flows(date, asset, ticker, flow)          -- 长表：每行 = 一只基金一天
daily(date, asset, total, published,
      n_reported, n_active, complete)     -- 每行 = 一个资产一天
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

这种错位无法在读取时可靠还原，只能重建。现在每次都从 Farside 的 `<thead>` **动态读表头**
（`flow_quality.discover_columns`），Farside 再增删基金也不需要改代码；反之，出现**未登记**的
基金列会直接报错，不会悄悄按位置读下去。

旧宽表只 `RENAME` 成 `*_legacy`，不删除，出问题还能查。

### 关键口径

- `'-'` 存 `NULL`（未报送），`'0.0'` 存 `0.0`（真实零流）。旧版把两者都写 0.0，
  导致「美国休市日」被当成「零流入」混进 7 日 / 30 日窗口。
- 全未报送的日期 `daily.total = NULL`，不进序列，不会挤掉窗口内真实交易日。
- `daily.published` 保留 Farside 原样 Total（哪怕只是部分合计），供对账；`daily.total`
  只在全部已上市基金都报送时才给值。
- `complete = 1` 表示当日所有已上市基金都已报送；未上市的早期日期不算缺失。
- 五交易日窗口按 **NYSE 真实已收盘会话**计算（`exchange_calendars`），精确到提前收盘日
  （感恩节次日 18:00 UTC、独立日前夜 20:00 UTC）。缺任一天不算窗口净额。
- `expected_latest_trading_day()` 额外扣掉 4 小时发布滞后 —— 收盘了但 Farside 还没出数
  不会被误判成"缺失"。

### 数据源

| 用途 | 来源 | 备注 |
| --- | --- | --- |
| 资金流 | `farside.co.uk/*-etf-flow-all-data/` | 全量历史页，curl_cffi + `impersonate=chrome131` 绕 Cloudflare |
| 价格 | `data-api.binance.vision` | 币安公共镜像。实测 binance.com / coinbase / kraken / coingecko **在本机全部超时** |
| 价格兜底 | `mempool.space/api/v1/prices` | 仅 BTC 权威；ETH 不在此源，取不到就留空 |
| 情绪 | `api.alternative.me/fng/` | 恐慌贪婪指数 |

### 准确性的硬规矩

这些规矩来自真实事故（3 次方向翻转、6 次同向补全、1 次 105 倍上修），不要放松：

1. **缺头号基金（BTC `IBIT` / ETH `ETHA`）就只陈述已报数字，不推断方向。**
   初步 −92.9 补全后 +102.7 是发生过的。
2. **缺 ≥3 只时，当日合计几乎无意义**，不能用于趋势判断。
3. **缺 1-2 只小基金（minor）** 可在标注后引用，方向基本可信、幅度可能小幅上修。
4. 趋势结论只基于没出现 major 缺口的窗口；窗口内 minor 缺口要在报告里标出来。

代码里对应 `etf_core.SEVERITY_OK / MINOR / MAJOR` 三级判定，
报告会自动降级措辞并打标签，不需要人工判断。

### 性能

| 环节 | 旧版 | 新版 |
| --- | --- | --- |
| 抓数 + 入库 + 截图 | 41.8s | **2.4s** |
| 只出报告截图 | ~1.1s | 0.84s |
| 趋势看板 | 依赖 `/tmp/echarts.min.js`，缺失即崩 | 0.09s，依赖自动下载 |

旧版慢的原因：价格抓取串行尝试 binance.com（超时 10s×3）→ coingecko（超时×3），
再逐个 sleep 2s 重试，整条链路空转 30 秒以上。新版并行抓取 BTC / ETH / 价格三路，
只用实测可达的源，并且第一次就抓全量历史，省掉了增量补齐的反复请求。

## 运行 Market Digest

```sh
cd market-digest
python digest.py
```

默认会联网采集已配置来源，只写 `out/report.json` 与 `out/report.txt`，不发送。
**dry run 指不发送，不代表离线。**

```sh
python digest.py --sources sources.json --announcements announcements.json --output out
python digest.py --x-posts /your/private/path/x-posts.json
```

配置、导入格式和发送约束详见 [模块说明](market-digest/README.md)。凭据只通过环境变量或
GitHub Actions Secrets 提供，不放在代码、命令参数、日志或公共 issue 中。不要为测试调用真实发送接口。

## 运行与维护

- [变更记录](CHANGELOG.md)：每个版本改了什么、修了哪些 bug。
- [运行手册](docs/OPERATIONS.md)：运行前检查、数据状态、故障排查、备份和发布。
- [贡献指南](docs/CONTRIBUTING.md)：开发约定、测试、变更说明与提交流程。
- [安全说明](docs/SECURITY.md)：敏感数据、源站边界与漏洞报告。
- [架构说明](docs/ARCHITECTURE.md)：模块边界、数据流与剩余风险。
- [后续路线](market-digest/docs/ROADMAP.md) / [验证边界](market-digest/docs/VALIDATION.md)：区分已实现、未验证与待做事项。

离线检查通过不等于线上源可用、投递成功或定时任务已启用。不要仅凭 workflow 存在或任务显示绿色
就宣称数据完整。发布应记录具体提交、测试结果、实时来源验证与实际部署状态。

## 数据来源与许可

ETF 来源 [Farside Investors](https://farside.co.uk/)，价格来源
[Binance](https://data-api.binance.vision/)，情绪来源 [Alternative.me](https://alternative.me/)。
新闻和公告保留原文链接。使用者需遵守各来源的许可、频率和访问限制，不绕过登录、付费墙或反爬限制。

代码采用 [MIT License](LICENSE) © Jackson Fan。代码许可不授予第三方新闻、数据或商标的再分发权。
项目不保证数据准确、及时或持续可用；任何金融决策应独立核实。