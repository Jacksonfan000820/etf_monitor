# data/ — 数据快照（CSV）

这里是本项目**提交进版本库的数据真相源**。`etf_flows.db` 是本地缓存，随时可以从这些
CSV 用 `python etf_db.py --import` 重建。

每天由 GitHub Actions（`.github/workflows/etf-flows.yml`）自动抓取并提交，内容有变化才
产生提交，所以 `git log data/` 本身就是一部资金流编年史。

## 三个文件

`daily.csv` — 每个资产每天的合计

| 列 | 含义 |
|---|---|
| `date` | 美股交易日（YYYY-MM-DD，非交易日不会出现） |
| `asset` | `BTC` / `ETH` |
| `total` | 当日净流入，单位**百万美元**。空 = 当天没有可用合计 |
| `published` | Farside 页面原样 Total，可能只是部分基金合计，仅供对账 |
| `n_reported` | 当日已报送的基金数 |
| `n_active` | 当日已上市的基金数 |
| `complete` | `1` = 全部已上市基金都报送了 |

`flows.csv` — 逐只基金的明细

| 列 | 含义 |
|---|---|
| `date` / `asset` / `ticker` | 主键 |
| `flow` | 净流入（百万美元）。**空 = 未报送，`0` = 真实零流** |

`prices.csv` — 价格与情绪

| 列 | 含义 |
|---|---|
| `date` | 抓取日（北京时间） |
| `btc_price` / `eth_price` | USD |
| `fear_greed` | 0–100 恐慌贪婪指数，空 = 当日未取到 |

## 读这些文件时必须知道的三件事

1. **空 ≠ 0。** 空单元格表示「这只基金当天没报送」，不是「零流入」。把空当 0 会让
   7 日 / 30 日窗口系统性偏低，历史上因此得出过方向相反的结论。
2. **`total` 为空的日子不要算进窗口平均。** `complete=0` 且 `n_reported` 很少时，
   `published` 只是残缺合计。
3. **缺 `IBIT`（BTC）或 `ETHA`（ETH）的当天，方向不可信。** 这两只是头部基金，
   缺了它们合计常会翻向。

## 为什么这些文件值得 commit

`etf_flows.db` 是二进制，Git 看不了差异、review 不了改动，也容易被误提交成
几百 MB 的历史包袱。换成 CSV 之后：

- `git log -- data/daily.csv` 就是一部资金流编年史，每天多少、哪只基金改了口径，一目了然
- 可以 `git diff` 看清 Farside 到底回改了哪一行
- 任何人 clone 下来 `python etf_db.py --import` 就能得到完整可查的数据库
- 外部脚本可以直接喂 CSV，不需要装 Python 或理解 SQLite

因为资金流是**只增不改**的，导出时如果新行数比磁盘上已有的少，代码会**直接报错**而不是
覆盖 —— 防止空库把历史砍掉。确实需要收缩（例如清掉错误行）时显式传 `allow_shrink=True`。

## 数据来源

资金流 [Farside Investors](https://farside.co.uk/)，价格
[Binance](https://data-api.binance.vision/)，情绪 [Alternative.me](https://alternative.me/)。
抓取代码 `etf_core.py`，解析与校验 `flow_quality.py`（fail-closed：页面结构不符直接报错，
绝不猜一格继续跑）。

这些是第三方数据，按原样提供，不保证准确、及时或持续可用。代码许可是 MIT，
**不授予第三方数据的再分发权**——使用前请自行核对各来源的条款。