# 运行维护手册

## 每次变更或发布

1. 安装两份 requirements。**本机生产必须用 `/usr/bin/python3`（系统 3.9.6）**，
   playwright / curl_cffi / exchange_calendars 都装在那里；CI 用 3.9 + 3.11 双版本矩阵。
2. `python scripts/check.py`，记录提交、Python 版本、失败和跳过项。
3. `python scripts/offline_demo.py` 确认历史样本仍可解析。
4. `python -m unittest test_etf test_scripts -v` 跑根目录离线套件（CI 同款）；
   需要联网与截图时用 `/usr/bin/python3 test_etf.py --live`。
4. 对真实来源只做受控 dry run，逐源检查状态、源日期、抓取时间和单位。退出码为 0 不等于所有源可用。
5. 核对最终提交的 Actions 结果；先以草稿 PR 审阅功能、配置与文档差异。
6. 真实发送、定时或部署须有对应授权、目标和验收记录，不从代码合并推导已上线。

## 运行产物

| 文件 | 内容 | 维护要求 |
| --- | --- | --- |
| **data/*.csv** | **数据真相源**（daily / flows / prices），纯文本可 diff | **提交进 Git**，由 Actions 自动更新 |
| etf_flows.db | 本地缓存，可从 CSV 重建 | 私有保存、修改前备份，**不提交**（二进制无法 review） |
| /tmp/etf_report_enhanced_*.html / png | 日报截图 | 默认不生成；`--report` 才出，临时文件 |
| etf_trend_dashboard.html | 长期趋势看板（单文件，内嵌 ECharts） | 版本管理内保留，`gen_dashboard.py` 可重建 |
| market-digest/out/ | JSON / 文本日报 | 默认不提交；分享前核对内容许可及隐私 |
| 私有 X 导出 | 用户授权提供的记录 | 存私有目录，不放 Git、CI artifact 或公开 issue |

### CSV 快照的运维要点

- **导出于抓数末尾自动完成**，不需要单独命令。想手动重导：`python -c "import etf_core as c; cn=c.connect(readonly=True); c.export_csv(cn)"`。
- **导出是幂等的**：库没变就不会有新文件内容，所以 Git 不会产生空提交。若发现每天都有
  无意义 diff，先查是不是把 `fetched_at` 之类的时间戳写进去了。
- **`prices.csv` 故意不含 `fetched_at`**。原因同上：每次运行都变的字段会让编年史变成噪音。
- **本地重建**：`python etf_db.py --import`（不联网）。CI 也用它验证「CSV 能独立重建出可用库」。
- **有变化也有可能在无交易日发生**：Farside 会回改历史行（机构补报），这类修正同样会被提交，
  这是期望行为，不是 bug。看 `git log -- data/daily.csv` 能追到是哪天改了什么。

#### 空库必须先打底（2026-12-11 事故）

CI 每次都是全新 checkout，`etf_flows.db` 在 `.gitignore` 里，所以库是空的。
资金流没问题——Farside 每次返回全量历史；但 **`prices` 是逐日快照，只能抓到「今天」**。
首次上线时就因此把 165 行 `prices.csv` 覆盖成了 1 行。

现在 `sync()` 在库为空时会先 `import_csv()` 打底，再抓增量。另外 `export_csv()` 加了
**行数缩水硬拦**：新行数少于磁盘已有行数直接 `ValueError`，不会静默覆盖。
真需要收缩时显式传 `allow_shrink=True`。

如果哪天在 CI 日志里看到「疑似库不完整（空库未打底？）」，先查 `data/*.csv` 是否
被误删或 checkout 没拿到，不要直接关掉这道检查。

SQLite 备份应在脚本不运行时进行，或使用 SQLite backup API 获得一致快照。备份也包含历史数据，按同样权限保存。恢复时先在独立副本验证，不覆盖唯一原库。不要手工删除数据库来解决 schema 问题。

## 故障排查

- **测试依赖缺失**：用当前虚拟环境 `python -m pip` 安装两份 requirements；不要把日历 skip 当成功。
- **`TypeError: unsupported operand type(s) for |`**：装进了 `pandas_market_calendars`，
  它 4.4+ 需要 Python ≥3.10。本项目只用 `exchange_calendars`，把它卸掉即可。
- **ETF unavailable / schema 错误**：检查源是否返回挑战页、字段变化或缺报；使用去敏的页面 fixture 建立回归。不要自动改成 0。
- **数据 stale / pending**：核对最近已收盘美国交易日以及缺报日期。北京时间早上并不保证所有基金已报齐。
- **新闻为空**：可能是时间窗口过滤、未知时间、源失败或配置为空，查看每个源的状态，不宣称“市场无新闻”。
- **截图失败**：安装 Chromium；先保留 HTML。浏览器安装并非解析测试前置条件。
- **飞书失败或结果不确定**：先在目标会话核对是否已收到，不盲重试；日志不得包含 webhook 或原始凭据。签名及其他能力以发送模块实际实现为准。
- **CI 绿但日报异常**：CI 主要验证离线逻辑；单源失败允许降级，仍需查看 report.json。生产调度、告警、去重和补跑不能假设已实现。

## 运维边界

不要运行两份写同一数据库的采集实例（`etf_core.connect()` 已开 WAL，但没有跨进程写锁）。
同一时刻只允许一个 `etf_db.py --fetch` 在跑；用 `ETF_DB_PATH` 指向不同文件做测试。依赖版本范围尚不是可复现 hash 锁；更新依赖后重跑全部测试。暂不承诺 SLO、连续运行、全天候告警或历史补齐。建议先稳定单源质量，再扩展覆盖与生产功能。
