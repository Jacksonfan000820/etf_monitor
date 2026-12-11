#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ETF 资金流向 · 核心数据层（唯一真相源）

设计原则
--------
1. **表头驱动解析**：列名每次从 Farside 页面表头动态读出（`flow_quality.discover_columns`），
   不再按位置硬编码 —— 这是历史上所有"列错位"事故的根因。出现未登记基金直接报错。
2. **长表存储**：flows(date, asset, ticker, flow)。新增基金自动适配，不需要 ALTER TABLE。
3. **'-' 与 0 严格区分**：'-' 存 NULL（未报送），0.0 存 0.0（真实零流）。
   未报送日不再被当成"零流入"混进 7 日 / 30 日窗口。
4. **一次抓全量历史**：Farside 的 all-data 页含完整历史，每次运行顺带校正历史回改。
5. **完整性分级**：complete / minor / major，缺头号基金（IBIT / ETHA）一律判 major，
   因为实证 3 次方向翻转都发生在缺头号基金时。
6. **交易日历用交易所真实会话**：不靠"工作日 − 硬编码假期"，提前收盘（13:00 ET）也精确。

对外接口（供 etf_db.py / enhanced_etf_report.py / 巡检脚本复用）
"""
from __future__ import annotations

import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import flow_quality as fq

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get('ETF_DB_PATH') or os.path.join(BASE_DIR, 'etf_flows.db')

SCHEMA_VERSION = 3

# ---------------------------------------------------------------- 资产定义

ASSETS = {
    'BTC': {
        'url': 'https://farside.co.uk/bitcoin-etf-flow-all-data/',
        'label': 'BTC ETF',
        'names': {
            'IBIT': '贝莱德', 'FBTC': '富达', 'BITB': 'Bitwise',
            'ARKB': '方舟·木头姐', 'BTCO': 'Invesco', 'EZBC': '富兰克林',
            'BRRR': 'Valkyrie', 'HODL': 'VanEck', 'BTCW': 'WisdomTree',
            'MSBT': '摩根士丹利', 'GBTC': '灰度', 'BTC': '灰度Mini',
        },
        # DEFI 已清盘，只在历史里有列；不强制出现，但登记了中文名。
        'optional': {'DEFI'},
        'optional_names': {'DEFI': '已清盘'},
    },
    'ETH': {
        'url': 'https://farside.co.uk/ethereum-etf-flow-all-data/',
        'label': 'ETH ETF',
        'names': {
            'ETHA': '贝莱德', 'ETHB': 'Bitwise', 'FETH': '富达',
            'ETHW': 'WisdomTree', 'TETH': 'ProShares', 'ETHV': 'VanEck',
            'QETH': 'Invesco', 'EZET': '富兰克林', 'MSSE': '摩根士丹利',
            'ETHE': '灰度', 'ETH': '灰度Mini',
        },
        'optional': set(),
        'optional_names': {},
    },
}

for _asset, _cfg in ASSETS.items():
    _cfg.setdefault('optional', set())

# 配色语义（主人指定）：绿 = 流入，红 = 流出。BTC 深色 / ETH 浅色。
POS_COLOR = '#16a34a'
NEG_COLOR = '#dc2626'
ZERO_COLOR = '#94a3b8'

# Farside 收盘后到放出 Total 的滞后（小时）。实测 1-3h，留 4h 余量。
PUBLISH_LAG_HOURS = 4

# ---------------------------------------------------------------- 交易日历


def trading_sessions(now: datetime, count: int = 30) -> list[str]:
    """截至 now 已收盘的最近 count 个 NYSE 交易日（升序 ISO 日期）。"""
    return fq.completed_sessions(now, count)


def expected_latest_trading_day(now: datetime | None = None) -> date:
    """此刻 Farside 上**应当**已经发布的最新一个美股交易日。

    不是"最近收盘日"——收盘到出数还有滞后。取最近收盘日，若它收盘至今
    不足 PUBLISH_LAG_HOURS，就退到再前一个交易日。
    这样在 07:00（数据还没出）不会误报"缺失"，在 10:00（已出）也不会漏报。
    """
    from datetime import timezone

    now = now or datetime.now(fq.BEIJING)
    if now.tzinfo is None:
        now = now.replace(tzinfo=fq.BEIJING)

    sessions = trading_sessions(now, count=10)
    if not sessions:
        raise RuntimeError('交易所日历里取不到交易日')

    closes = dict(fq._xnys_sessions())
    reference = now.astimezone(timezone.utc)
    for day in reversed(sessions):
        close = closes.get(day)
        if close is None:
            continue
        if reference - close >= timedelta(hours=PUBLISH_LAG_HOURS):
            return date.fromisoformat(day)

    return date.fromisoformat(sessions[0])


def is_us_trading_day(d: date) -> bool:
    """该日是否 NYSE 交易日。"""
    import exchange_calendars as xcals

    return bool(xcals.get_calendar('XNYS').is_session(d.isoformat()))


# ---------------------------------------------------------------- 数据库

DDL = """
CREATE TABLE IF NOT EXISTS flows (
    date    TEXT NOT NULL,
    asset   TEXT NOT NULL,
    ticker  TEXT NOT NULL,
    flow    REAL,                 -- NULL = Farside 显示 '-'（未报送）
    PRIMARY KEY (date, asset, ticker)
);
CREATE TABLE IF NOT EXISTS daily (
    date       TEXT NOT NULL,
    asset      TEXT NOT NULL,
    total      REAL,              -- 当日净额；全部未报送时为 NULL
    published  REAL,              -- Farside 原样 Total 列（可能只是部分合计）
    n_reported INTEGER NOT NULL,  -- 当日已报送基金数
    n_active   INTEGER NOT NULL,  -- 当时已上市基金数
    complete   INTEGER NOT NULL,  -- 1 = 全部已上市基金均已报送
    PRIMARY KEY (date, asset)
);
CREATE TABLE IF NOT EXISTS prices (
    date       TEXT PRIMARY KEY,
    btc_price  REAL,
    eth_price  REAL,
    fear_greed INTEGER,
    fetched_at TEXT
);
CREATE TABLE IF NOT EXISTS fetch_log (
    ts       TEXT NOT NULL,
    asset    TEXT NOT NULL,
    rows     INTEGER NOT NULL,
    latest   TEXT,
    warnings TEXT
);
CREATE INDEX IF NOT EXISTS idx_flows_asset_date ON flows(asset, date);
CREATE INDEX IF NOT EXISTS idx_daily_asset_date ON daily(asset, date);
"""


def connect(db_path: str | None = None, readonly: bool = False) -> sqlite3.Connection:
    path = db_path or DB_PATH
    if readonly and not os.path.exists(path):
        raise FileNotFoundError(path)
    if readonly:
        conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=15)
    else:
        conn = sqlite3.connect(path, timeout=15)
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA synchronous=NORMAL')
    conn.row_factory = sqlite3.Row
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(DDL)
    # 幂等增补：v2 库没有 published 列，补上（旧行留 NULL，不影响计算）
    cols = {row[1] for row in conn.execute('PRAGMA table_info(daily)')}
    if 'published' not in cols:
        conn.execute('ALTER TABLE daily ADD COLUMN published REAL')
    conn.commit()


def migrate_legacy(conn: sqlite3.Connection) -> list[str]:
    """把旧版宽表改名为 *_legacy 并备份，避免新旧两套口径并存。

    旧表（btc_flows / eth_flows）列名按位置硬编码、与 Farside 现行表头错位，
    且把 '-' 写成 0.0 —— 数据不可直接沿用，改为从 Farside 全量历史重建。
    旧表只改名不删除，出问题还能查。
    """
    done = []
    for old, new in (('btc_flows', 'btc_flows_legacy'), ('eth_flows', 'eth_flows_legacy')):
        exists_old = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (old,)).fetchone()
        exists_new = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (new,)).fetchone()
        if exists_old and not exists_new:
            conn.execute(f'ALTER TABLE {old} RENAME TO {new}')
            done.append(f'{old} -> {new}')
    if done:
        conn.commit()
    return done

# ---------------------------------------------------------------- 抓取

_UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
       '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')


def fetch_farside(asset: str, tries: int = 4) -> tuple[list[str], list[dict]]:
    """抓单个资产的全量历史。返回 (ticker 顺序, 每日记录)。

    Cloudflare 首抓常被拦，重试即可。解析全程 fail-closed：
    页面结构不对就抛错，不会把错位的列当数据写进库。
    """
    from curl_cffi import requests

    cfg = ASSETS[asset]
    known = set(cfg['names']) | cfg['optional']
    last_err = None
    for attempt in range(1, tries + 1):
        try:
            resp = requests.get(cfg['url'], impersonate='chrome131',
                                headers={'User-Agent': _UA}, timeout=25)
            html = resp.text
            if resp.status_code != 200 or 'Just a moment' in html or 'ETF' not in html:
                last_err = (f'status={resp.status_code} '
                            f'challenge={"Just a moment" in html} len={len(html)}')
            else:
                tickers = fq.discover_columns(html, known, cfg['optional'])
                records = fq.parse_table(html, tickers, cfg['optional'])
                today = datetime.now(fq.BEIJING).date().isoformat()
                future = [r['date'] for r in records if r['date'] > today]
                if future:
                    raise ValueError(f'{asset} 出现未来日期：{future[:3]}')
                return tickers, records
        except ValueError:
            raise  # 结构性问题重试也没用，立即暴露
        except Exception as e:  # noqa: BLE001 - 网络异常统一重试
            last_err = f'{type(e).__name__}: {e}'
        if attempt < tries:
            time.sleep(1.2 * attempt)
    raise RuntimeError(f'{asset} 抓取失败（{tries} 次）：{last_err}')

# ---------------------------------------------------------------- 价格 / 情绪

# 本机实测：binance.com / coinbase / kraken / coingecko 全部超时（被网络环境拦），
# data-api.binance.vision（币安公共数据镜像）0.3s、mempool.space 0.7s 可用。
_BINANCE = ('https://data-api.binance.vision/api/v3/ticker/price?symbols='
            '["BTCUSDT","ETHUSDT"]')
_MEMPOOL = 'https://mempool.space/api/v1/prices'
_FNG = 'https://api.alternative.me/fng/?limit=1'


def fetch_prices() -> dict:
    """价格 + 恐慌贪婪。任一源失败只让对应字段为 None，绝不返回假值。"""
    from curl_cffi import requests

    out = {'btc': None, 'eth': None, 'fg': None, 'source': None}

    try:
        resp = requests.get(_BINANCE, impersonate='chrome131',
                            headers={'User-Agent': _UA}, timeout=6)
        quotes = {item['symbol']: float(item['price']) for item in resp.json()}
        btc, eth = quotes.get('BTCUSDT'), quotes.get('ETHUSDT')
        if btc and eth and 0 < btc < 1e12 and 0 < eth < 1e12:
            out['btc'], out['eth'], out['source'] = btc, eth, 'binance-vision'
    except Exception:  # noqa: BLE001
        pass

    if not (out['btc'] and out['eth']):
        try:
            resp = requests.get(_MEMPOOL, impersonate='chrome131',
                                headers={'User-Agent': _UA}, timeout=6)
            usd = float(resp.json()['USD'])
            if usd and 0 < usd < 1e12:
                out['btc'] = out['btc'] or usd
                out['source'] = out['source'] or 'mempool'
        except Exception:  # noqa: BLE001
            pass

    try:
        resp = requests.get(_FNG, impersonate='chrome131',
                            headers={'User-Agent': _UA}, timeout=6)
        value = int(resp.json()['data'][0]['value'])
        if 0 <= value <= 100:
            out['fg'] = value
    except Exception:  # noqa: BLE001
        pass

    return out


def fetch_all() -> dict:
    """并行抓 BTC / ETH / 价格，总耗时 ≈ 最慢一路。"""
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {
            'BTC': pool.submit(fetch_farside, 'BTC'),
            'ETH': pool.submit(fetch_farside, 'ETH'),
            'prices': pool.submit(fetch_prices),
        }
        result = {}
        for asset in ASSETS:
            tickers, records = futures[asset].result()
            result[asset] = {'tickers': tickers, 'records': records}
        result['prices'] = futures['prices'].result()
    return result

# ---------------------------------------------------------------- 入库


def _first_seen(records: list[dict], tickers: list[str]) -> dict[str, str]:
    """每只基金首次出现在数据中的日期 —— 之前的日子算"未上市"，不算缺报。"""
    seen: dict[str, str] = {}
    for rec in records:
        for ticker in tickers:
            if ticker not in seen and rec['flows'].get(ticker) is not None:
                seen[ticker] = rec['date']
    return seen


def store(conn: sqlite3.Connection, asset: str, tickers: list[str],
          records: list[dict]) -> dict:
    """把抓取结果写入 flows / daily，并返回统计。整段用事务，失败不留半截。"""
    init_schema(conn)
    first_seen = _first_seen(records, tickers)
    stamp = datetime.now(fq.BEIJING).isoformat(timespec='seconds')

    flow_rows, daily_rows, warnings = [], [], []
    for rec in records:
        day = rec['date']
        flows = rec['flows']
        active = [t for t in tickers if first_seen.get(t, day) <= day]
        reported = [t for t in active if flows.get(t) is not None]
        n_reported, n_active = len(reported), len(active)
        complete = 1 if n_active and n_reported == n_active else 0

        for ticker in tickers:
            flow_rows.append((day, asset, ticker, flows.get(ticker)))

        # 一只都没报的日子（节假日占位）total 必须是 NULL，不能写成 0.0，
        # 否则会被当成"零流入交易日"污染 7/30 日窗口。
        total = rec['published_total'] if n_reported else None
        daily_rows.append((day, asset, total, rec['published_total'],
                           n_reported, n_active, complete))

        if complete and rec['published_total'] is not None:
            detail = sum(flows[t] for t in active)
            if abs(detail - rec['published_total']) > 0.25:
                warnings.append(
                    f'{asset} {day} 明细和 {detail:.1f} ≠ Total {rec["published_total"]:.1f}')

    with conn:  # 事务
        conn.executemany(
            'INSERT INTO flows(date,asset,ticker,flow) VALUES(?,?,?,?) '
            'ON CONFLICT(date,asset,ticker) DO UPDATE SET flow=excluded.flow', flow_rows)
        conn.executemany(
            'INSERT INTO daily(date,asset,total,published,n_reported,n_active,complete) '
            'VALUES(?,?,?,?,?,?,?) '
            'ON CONFLICT(date,asset) DO UPDATE SET total=excluded.total, '
            'published=excluded.published, n_reported=excluded.n_reported, '
            'n_active=excluded.n_active, complete=excluded.complete', daily_rows)
        conn.execute(
            'INSERT INTO fetch_log(ts,asset,rows,latest,warnings) VALUES(?,?,?,?,?)',
            (stamp, asset, len(records), records[-1]['date'] if records else None,
             '; '.join(warnings[:5]) if warnings else None))

    return {
        'rows': len(records),
        'latest': records[-1]['date'] if records else None,
        'tickers': tickers,
        'warnings': warnings,
    }


def store_prices(conn: sqlite3.Connection, prices: dict, when: date | None = None) -> bool:
    """只写有值的字段；已有当日数据时保留，不被 NULL 冲掉。"""
    if not (prices.get('btc') or prices.get('eth') or prices.get('fg')):
        return False
    day = (when or datetime.now(fq.BEIJING).date()).isoformat()
    with conn:
        conn.execute(
            'INSERT INTO prices(date,btc_price,eth_price,fear_greed,fetched_at) '
            'VALUES(?,?,?,?,?) '
            'ON CONFLICT(date) DO UPDATE SET '
            'btc_price=COALESCE(excluded.btc_price, prices.btc_price), '
            'eth_price=COALESCE(excluded.eth_price, prices.eth_price), '
            'fear_greed=COALESCE(excluded.fear_greed, prices.fear_greed), '
            'fetched_at=excluded.fetched_at',
            (day, prices.get('btc'), prices.get('eth'), prices.get('fg'),
             datetime.now(fq.BEIJING).isoformat(timespec='seconds')))
    return True

# ---------------------------------------------------------------- 读取 / 汇总


def _daily_columns(conn: sqlite3.Connection) -> set[str]:
    return {row[1] for row in conn.execute('PRAGMA table_info(daily)')}


def load_series(conn: sqlite3.Connection, asset: str, limit: int | None = None) -> list[dict]:
    """按日期升序的交易日序列（跳过整天未报送的占位行）。

    每项：{date, total, published, complete, n_reported, n_active, flows:{ticker: value}}

    对尚未迁移的旧库（daily 没有 published 列）也安全 —— 只读打开时不能
    ALTER TABLE，所以这里按列是否存在决定取不取。
    """
    published_expr = 'd.published' if 'published' in _daily_columns(conn) else 'NULL'
    sql = (f'SELECT d.date, d.total, {published_expr} AS published, d.complete, '
           'd.n_reported, d.n_active, f.ticker, f.flow '
           'FROM daily d LEFT JOIN flows f ON f.date=d.date AND f.asset=d.asset '
           'WHERE d.asset=? AND d.total IS NOT NULL '
           'ORDER BY d.date')
    try:
        rows = conn.execute(sql, (asset,)).fetchall()
    except sqlite3.OperationalError as exc:
        if 'no such table' in str(exc):
            raise RuntimeError(
                f'库里还没有数据表（{exc}）。先跑 `etf_db.py --fetch` 抓一次数。') from exc
        raise
    days: dict[str, dict] = {}
    for row in rows:
        day = days.get(row['date'])
        if day is None:
            day = days[row['date']] = {
                'date': row['date'],
                'total': row['total'],
                'published': row['published'],
                'complete': bool(row['complete']),
                'n_reported': row['n_reported'],
                'n_active': row['n_active'],
                'flows': {},
            }
        if row['ticker']:
            day['flows'][row['ticker']] = row['flow']
    series = list(days.values())
    return series[-limit:] if limit else series


# 头号基金：决定当日总量走向的那一只，缺它就等于不知道今天到底流入还是流出
HEAD_FUND = {'BTC': 'IBIT', 'ETH': 'ETHA'}

# 未报送的严重程度（历史事故沉淀，见 skill etf-flow-daily）
#   ok    : 全部报送，可用于任何结论
#   minor : 缺 1-2 只非头号基金，幅度可能小幅上修，方向基本可信 → 可标注后引用
#   major : 缺头号基金，或缺 ≥3 只 → 方向/幅度都不可保，只能陈述已报数字
SEVERITY_OK, SEVERITY_MINOR, SEVERITY_MAJOR = 'ok', 'minor', 'major'


def severity(asset: str, n_reported: int, n_active: int, missing: list[str]) -> str:
    if n_active and n_reported == n_active:
        return SEVERITY_OK
    if HEAD_FUND.get(asset) in missing:
        return SEVERITY_MAJOR
    if len(missing) >= 3:
        return SEVERITY_MAJOR
    return SEVERITY_MINOR


def day_missing(day: dict) -> list[str]:
    """当日未报送的基金（只算已上市的）。"""
    return [ticker for ticker, value in day['flows'].items() if value is None]


def day_severity(asset: str, day: dict) -> str:
    return severity(asset, day['n_reported'], day['n_active'], day_missing(day))


def window_sum(series: list[dict], n: int, asset: str | None = None) -> dict:
    """最近 n 个交易日的合计，附带窗口内的完整度信息。

    major_days 里只要有一天，整个窗口就不能用来下趋势结论 —— 因为 Farside 的
    Total 只累加已报送基金，缺报日会把总量系统性压低/抬高。
    """
    win = series[-n:]
    total = sum(d['total'] for d in win)
    sev = {d['date']: (day_severity(asset, d) if asset else
                       (SEVERITY_OK if d['complete'] else SEVERITY_MAJOR)) for d in win}
    major = [k for k, v in sev.items() if v == SEVERITY_MAJOR]
    minor = [k for k, v in sev.items() if v == SEVERITY_MINOR]
    return {
        'total': total,
        'days': win,
        'start': win[0]['date'] if win else None,
        'end': win[-1]['date'] if win else None,
        'n': len(win),
        'complete': not major and not minor,
        'reliable': not major,          # 可用于趋势结论
        'major_days': major,
        'minor_days': minor,
        'incomplete_days': [d['date'] for d in win if not d['complete']],
    }


def latest_prices(conn: sqlite3.Connection) -> dict:
    row = conn.execute(
        'SELECT date,btc_price,eth_price,fear_greed FROM prices '
        'ORDER BY date DESC LIMIT 1').fetchone()
    if not row:
        return {}
    return {'date': row['date'], 'btc': row['btc_price'],
            'eth': row['eth_price'], 'fg': row['fear_greed']}


def db_stats(conn: sqlite3.Connection) -> dict:
    out = {}
    for asset in ASSETS:
        row = conn.execute(
            'SELECT COUNT(*), MIN(date), MAX(date) FROM daily '
            'WHERE asset=? AND total IS NOT NULL', (asset,)).fetchone()
        out[asset] = {'days': row[0], 'first': row[1], 'last': row[2]}
    row = conn.execute('SELECT COUNT(*), MIN(date), MAX(date) FROM prices').fetchone()
    out['prices'] = {'days': row[0], 'first': row[1], 'last': row[2]}
    return out


def names_for(asset: str) -> dict:
    cfg = ASSETS[asset]
    return {**cfg.get('optional_names', {}), **cfg['names']}

# ---------------------------------------------------------------- CSV 快照（Git 友好）

# 数据库不入库（*.db 在 .gitignore 里、二进制无法 code review），改用纯文本 CSV
# 作为「数据真相源」。字段全小写 ASCII，列序固定，方便 GitHub 上看 diff 与外部复用。
SNAPSHOT_DIR = os.environ.get('ETF_SNAPSHOT_DIR') or os.path.join(BASE_DIR, 'data')

SNAPSHOT_COLUMNS = {
    'daily': ('date', 'asset', 'total', 'published', 'n_reported', 'n_active', 'complete'),
    'flows': ('date', 'asset', 'ticker', 'flow'),
    'prices': ('date', 'btc_price', 'eth_price', 'fear_greed'),
}


def _fmt(value) -> str:
    """CSV 单元格：None → 空串（关键！空 ≠ 0），浮点去掉浮点尾巴，bool → 1/0。"""
    if value is None:
        return ''
    if isinstance(value, bool):
        return '1' if value else '0'
    if isinstance(value, float):
        text = f'{value:.6f}'.rstrip('0').rstrip('.')
        return '0' if text in ('', '-0') else text
    return str(value)


def _cell(text: str, cast):
    """CSV 反序列化：空串一律回 None，绝不把空当 0。"""
    text = (text or '').strip()
    if text == '':
        return None
    return cast(text)


def _row_count(path: str) -> int:
    """已存在的 CSV 有多少数据行（不含表头）。文件不存在返回 0。"""
    if not os.path.exists(path):
        return 0
    with open(path, encoding='utf-8') as fh:
        return max(sum(1 for _ in fh) - 1, 0)


def export_csv(conn: sqlite3.Connection, out_dir: str | None = None,
               allow_shrink: bool = False) -> dict[str, str]:
    """把库导出成三份 CSV（daily / flows / prices）。返回 {表名: 路径}。

    幂等：同样的库导出同样的字节，所以「内容没变」时 Git 不会产生空提交。
    prices 不含 fetched_at —— 那是抓取时间戳，每次运行都变，会让每天都产生
    无意义的 diff。数据的「日期」才是唯一有意义的维度。

    **行数变少直接报错**（除非 allow_shrink）。这三张表都是只增不改的：资金流
    来自 Farside 全量历史，价格是一天一行。导出行数比磁盘上已有的少，唯一
    可能是库不完整（例如 CI 空库没打底），此时覆盖就等于永久删掉 Git 里的历史。
    2026-12-11 首次跑 Actions 时 prices.csv 就这样从 165 行被砍成 1 行。
    """
    import csv

    target = out_dir or SNAPSHOT_DIR
    os.makedirs(target, exist_ok=True)
    written: dict[str, str] = {}

    queries = {
        'daily': 'SELECT date,asset,total,published,n_reported,n_active,complete '
                 'FROM daily ORDER BY asset,date',
        'flows': 'SELECT date,asset,ticker,flow FROM flows ORDER BY asset,ticker,date',
        'prices': 'SELECT date,btc_price,eth_price,fear_greed FROM prices ORDER BY date',
    }
    for table, sql in queries.items():
        cols = SNAPSHOT_COLUMNS[table]
        path = os.path.join(target, f'{table}.csv')
        rows = [[_fmt(row[c]) for c in cols] for row in conn.execute(sql)]

        if not allow_shrink:
            before = _row_count(path)
            if before and len(rows) < before:
                raise ValueError(
                    f'{table}.csv 将要从 {before} 行缩到 {len(rows)} 行，'
                    f'疑似库不完整（空库未打底？）。拒绝覆盖，'
                    f'确认无误可 export_csv(..., allow_shrink=True)。')

        with open(path, 'w', encoding='utf-8', newline='') as fh:
            writer = csv.writer(fh, lineterminator='\n')
            writer.writerow(cols)
            writer.writerows(rows)
        written[table] = path
    return written


def import_csv(conn: sqlite3.Connection, src_dir: str | None = None) -> dict[str, int]:
    """把 CSV 回灌进库（CI 里用：Git 拉下来的 CSV → 建库）。

    用 INSERT OR REPLACE，与 store() 的语义一致，重复导入幂等。
    prices 的 fetched_at 用文件时间兜底，仅为满足 NOT NULL 之外的审计习惯。
    """
    import csv

    source = src_dir or SNAPSHOT_DIR
    init_schema(conn)
    counts: dict[str, int] = {}

    loaders = {
        'daily': ('INSERT OR REPLACE INTO daily'
                  '(date,asset,total,published,n_reported,n_active,complete) '
                  'VALUES(?,?,?,?,?,?,?)',
                  (str, str, float, float, int, int, int)),
        'flows': ('INSERT OR REPLACE INTO flows(date,asset,ticker,flow) VALUES(?,?,?,?)',
                  (str, str, str, float)),
        'prices': ('INSERT OR REPLACE INTO prices(date,btc_price,eth_price,fear_greed,'
                   'fetched_at) VALUES(?,?,?,?,?)',
                   (str, float, float, int, str)),
    }

    for table, (sql, casts) in loaders.items():
        path = os.path.join(source, f'{table}.csv')
        if not os.path.exists(path):
            continue
        rows = []
        with open(path, encoding='utf-8', newline='') as fh:
            reader = csv.DictReader(fh)
            for record in reader:
                values = [_cell(record.get(col), cast)
                          for col, cast in zip(SNAPSHOT_COLUMNS[table], casts)]
                if table == 'prices':
                    values.append('imported')
                # 主键列不允许为 None（空主键行视为损坏，直接跳过而非写脏数据）
                if any(v is None for v in values[:{'daily': 2, 'flows': 3, 'prices': 1}[table]]):
                    raise ValueError(f'{table}.csv 有主键为空的行：{record}')
                # 非主键的数值列允许为 None（未报送），但 n_reported 等计数列不允许
                if table == 'daily' and (values[4] is None or values[5] is None
                                         or values[6] is None):
                    raise ValueError(f'daily.csv 计数列为空：{record}')
                rows.append(values)
        with conn:
            conn.executemany(sql, rows)
        counts[table] = len(rows)
    return counts


def sync(db_path: str | None = None, verbose: bool = True,
         snapshot_dir: str | None = None) -> dict:
    """一条命令完成：抓全量 → 入库 → 写价格 → 导 CSV 快照。返回诊断信息。

    **空库会先用 CSV 快照打底。** 这一步不是可选的便利功能，是正确性要求：
    Farside 每次返回全量资金流历史，所以 flows/daily 从空库抓也是完整的；
    但 `prices` 是逐日快照，只能抓到「今天」。CI 每次都是全新 checkout（库在
    .gitignore 里），不打底就会用 1 行价格覆盖掉 165 行历史 —— 2026-12-11
    首次跑 Actions 时真实发生过。
    """
    t0 = time.perf_counter()
    conn = connect(db_path)
    try:
        init_schema(conn)
        migrated = migrate_legacy(conn)

        # 只在库确实是空的时候打底，避免用旧 CSV 覆盖本地已经更新的库
        seeded = None
        if not conn.execute('SELECT 1 FROM daily LIMIT 1').fetchone():
            try:
                seeded = import_csv(conn, snapshot_dir)
            except (FileNotFoundError, ValueError) as exc:
                if verbose:
                    print(f'  (CSV 打底跳过：{exc})')

        data = fetch_all()
        elapsed_fetch = time.perf_counter() - t0

        stats: dict = {}
        for asset in ASSETS:
            stats[asset] = store(conn, asset, data[asset]['tickers'],
                                 data[asset]['records'])
        stats['prices'] = data['prices']
        stats['prices_written'] = store_prices(conn, data['prices'])
        stats['migrated'] = migrated
        stats['seeded'] = seeded
        stats['elapsed_fetch'] = round(elapsed_fetch, 2)
        # CSV 快照是入库的收尾动作：库是本地缓存，CSV 才是要提交到 Git 的真相
        stats['snapshot'] = export_csv(conn, snapshot_dir)
        stats['elapsed_total'] = round(time.perf_counter() - t0, 2)

        if verbose:
            if seeded:
                print(f'  空库打底：' + ' / '.join(f'{k} {v}' for k, v in seeded.items()))
            for asset in ASSETS:
                s = stats[asset]
                print(f'  {asset}: {s["rows"]} 行 / {len(s["tickers"])} 只基金'
                      f' / 最新 {s["latest"]}')
                for warning in s['warnings']:
                    print(f'    ⚠ {warning}')
            p = data['prices']
            print(f'  价格: BTC {p["btc"]} / ETH {p["eth"]} / 恐慌贪婪 {p["fg"]}'
                  f' (来源 {p["source"]})')
            if migrated:
                print(f'  旧表已改名: {", ".join(migrated)}')
            print(f'  CSV 快照: {os.path.dirname(list(stats["snapshot"].values())[0])}')
            print(f'  抓取入库 {stats["elapsed_fetch"]}s')
        return stats
    finally:
        conn.close()


if __name__ == '__main__':
    import json
    import sys

    if '--selftest' in sys.argv:
        sample = '''
        <table><tr><td>Date</td><td>IBIT</td><td>FBTC</td><td>BTC</td><td>Total</td></tr>
        <tr><td>9 Dec 2026</td><td>60.9</td><td>130.1</td><td>(4.2)</td><td>186.8</td></tr>
        <tr><td>10 Dec 2026</td><td>-</td><td>-</td><td>-</td><td>0.0</td></tr>
        </table>'''
        print(json.dumps(fq.parse_table(sample, ['IBIT', 'FBTC', 'BTC']),
                         ensure_ascii=False, indent=2))
    else:
        print(json.dumps(sync(), ensure_ascii=False, indent=2, default=str))