# 变更记录

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。本项目在 2026-12-11
之前没有维护变更日志，历史改动以 `git log` 为准。

## [2026-12-11] 数据入 Git + 每日自动抓取

从「本机每天出图」转为「云端每天抓数据、数据进版本库」。默认不再生成日报截图。

对应提交：`870c98e` `8d95b9f` `b99dd25` `1e0088c` `372e89f`

### 变更

**默认行为改为只抓数据**

`etf_db.py` 不带参数现在执行「抓数 → 入库 → 导出 CSV」，不再截图。日报截图改为
`--report` 显式触发。理由：图片是一次性消费，数据的长期价值在库和 CSV 里。

**数据真相源迁到 `data/*.csv`**

| 文件 | 行数 | 内容 |
|---|---|---|
| `data/daily.csv` | 1,358 | 每资产每日合计 + 完整度 |
| `data/flows.csv` | 15,686 | 逐只基金明细（含 1,927 个未报送 NULL） |
| `data/prices.csv` | 165 | 价格与恐慌贪婪指数 |

`etf_flows.db` 降为本地缓存，仍在 `.gitignore` 中，随时可用 `--import` 从 CSV 重建。
选 CSV 而非 SQLite 进 Git 的原因：二进制看不了 diff、review 不了改动，且历史积累后
体积不可控。字段语义对外版本写在 `data/README.md`。

**新增 `etf_db.py --import`**

从 `data/*.csv` 回灌数据库，不联网。CI 用它验证「已提交的 CSV 能独立重建出可用库」。

**新增每日自动抓取 workflow**

`.github/workflows/etf-flows.yml`，周一至周六北京时间 10:30 与 18:00 各一次：

- 上午拿 Farside 初步版，傍晚补机构晚报数据
- 只有内容变化才产生提交，提交信息从数据里生成，形如
  `data: BTC -86.3M (10/12 已报) / ETH -67.3M (9/11 已报)`
- 只提交 CSV，不提交数据库
- 抓取失败即整个 job 失败，绝不提交半截数据

**`etf_health_check.py` 改查 CSV 快照**

不再检查截图产物（已经不出图了），改为核对 `data/*.csv` 是否与库同步。

### 修复

**空库会覆盖 Git 里的价格历史（数据丢失）**

首次真实运行 Actions 时暴露：`prices.csv` 从 165 行被砍成 1 行。

根因是 CI 每次全新 checkout，`etf_flows.db` 在 `.gitignore` 里所以库是空的。
资金流没受影响——Farside 每次返回全量历史，`flows` / `daily` 侥幸完整；但 `prices`
是逐日快照，只能抓到「今天」，导出时就用 1 行覆盖了 165 行。

两层修复：

1. `sync()` 在库为空时先 `import_csv()` 打底再抓增量，`stats.seeded` 记录打底行数
2. `export_csv()` 增加行数缩水硬拦——新行数少于磁盘已有行数直接 `ValueError`，
   不静默覆盖。这三张表都是只增不改的，缩水唯一可能就是库不完整；需要收缩时
   显式传 `allow_shrink=True`

**CI 的 Python 3.9 必然失败（与代码无关）**

`ubuntu-latest` 升到 Ubuntu 26.04 后，`setup-python` 不再提供 Python 3.9，
报 `The version '3.9' with architecture 'x64' was not found for Ubuntu 26.04`。
此前几个提交的 CI 一直是红的，只是没人注意。3.9 单独钉到 `ubuntu-22.04`，
3.11 留在 `ubuntu-latest`。

### 测试

根目录 46 → 57 项，新增 11 项：

| 测试类 | 覆盖 |
|---|---|
| `SnapshotTests` | CSV 往返无损（含 NULL 保留）、导出幂等、空≠0、不含时间戳、拒绝缩水 |
| `SnapshotGuardTests` | 守护已提交 CSV：列序稳定、无伪零日、排序确定性、未知资产 |
| `SyncSeedingTests` | 空库从 CSV 打底、无 CSV 时空转 |

`market-digest` 56 项不变。远端 CI 全绿（3.9 + 3.11 + digest + offline-demo）。

### 运行数据

- 抓数入库导 CSV：约 2.1s（原 41.8s，提速约 20 倍）
- 本地快照 452 KB，15,687 行明细
- 二次运行只改今日价格 1 行，历史 165 天完好，验证幂等生效

### 升级注意

- 旧的 `etf_db.py --fetch` 参数仍可用，但已等同于默认行为
- 依赖 `--report` 出图的脚本不受影响
- 从旧版本升级后首次运行会自动导出 `data/*.csv`，可直接提交