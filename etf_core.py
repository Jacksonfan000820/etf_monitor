#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ETF 资金流向 · 核心数据层（唯一真相源）

设计原则
--------
1. 表头驱动解析：每次抓取都从 Farside 的 <thead> 动态读出 ticker 顺序，
   不再按位置硬编码列名 —— 这是历史上所有"列错位"事故的根因。
2. 长表存储：flows(date, asset, ticker, flow)。新增基金自动适配，不需要 ALTER TABLE。
3. '-' 与 0 严格区分：'-' 存 NULL（未报送），0.0 存 0.0（真实零流）。
   未报送日不再被当成"零流入"混进 7 日 / 30 日窗口。
4. 一次抓全量历史：Farside 的 all-data 页含完整历史，每次运行顺带校正历史回改。
5. 完整性判定：complete = 每只基金都已报送；未上市期间（首报日之前）视为 N/A 不算缺失。

对外接口（供 etf_db.py / enhanced_etf_report.py / 巡检脚本复用）
"""
from __future__ import annotations

import os
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, 'etf_flows.db')

SCHEMA_VERSION = 2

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
    },
}

# 配色语义（主人指定）：绿 = 流入，红 = 流出。BTC 深色 / ETH 浅色。
POS_COLOR = '#16a34a'
NEG_COLOR = '#dc2626'
ZERO_COLOR = '#94a3b8'

# ---------------------------------------------------------------- 交易日历

# 美股休市日（Farside 无数据）。2025-2027 全量列出，跨年后不必改代码。
US_HOLIDAYS = {
    # 2025
    '2025-01-01', '2025-01-20', '2025-02-17', '2025-04-18', '2025-05-26',
    '2025-06-19', '2025-07-04', '2025-09-01', '2025-11-27', '2025-12-25',
    # 2026
    '2026-01-01', '2026-01-19', '2026-02-16', '2026-04-03', '2026-05-25',
    '2026-06-19', '2026-07-03', '2026-09-07', '2026-11-26', '2026-12-25',
    # 2027
    '2027-01-01', '2027-01-18', '2027-02-15', '2027-03-26', '2027-05-31',
    '2027-06-18', '2027-07-05', '2027-09-06', '2027-11-25', '2027-12-24',
}


def is_us_trading_day(d: date) -> bool:
    if d.weekday() >= 5:
        return False
    return d.isoformat() not in US_HOLIDAYS


def prev_us_trading_day(d: date) -> date:
    d -= timedelta(days=1)
    for _ in range(15):
        if is_us_trading_day(d):
            return d
        d -= timedelta(days=1)
    raise RuntimeError('往前 15 天找不到美股交易日，日历有问题')


def expected_latest_trading_day(now: datetime | None = None) -> date:
    """按北京时间推算 Farside 此刻应当已发布的最新一个美股交易日。

    Farside 在 US 工作日 16:00-20:00 ET 发布 ≈ 北京时间次日 04:00-08:00。
    故北京时间 08:00 之后，最近一个已收盘的美股交易日应已到位；08:00 之前则再往前一个。
    """
    now = now or datetime.now()
    back = 1 if now.hour >= 8 else 2
    d = now.date() - timedelta(days=back)
    for _ in range(15):
        if is_us_trading_day(d):
            return d
        d -= timedelta(days=1)
    raise RuntimeError('往前 15 天找不到美股交易日，日历有问题')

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
    total      REAL,              -- Farside Total 列；全部未报送时为 NULL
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

_MONTHS = {m: i + 1 for i, m in enumerate(
    ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'])}

_TAG_RE = re.compile(r'<[^>]+>')
_DATE_RE = re.compile(r'^(\d{1,2})\s+([A-Z][a-z]{2})\s+(\d{4})$')
_ENTITY_RE = re.compile(r'&(nbsp|#160|amp|#39|quot);')


def _clean(cell: str) -> str:
    text = _TAG_RE.sub('', cell)
    text = _ENTITY_RE.sub(
        lambda m: {'nbsp': ' ', '#160': ' ', 'amp': '&', '#39': "'", 'quot': '"'}[m.group(1)], text)
    return text.replace('\u00a0', ' ').strip()


def _num(text: str) -> float | None:
    """Farside 数值：'123.4' / '(123.4)' 负数 / '1,234.5' / '-' 未报送。"""
    s = text.replace(',', '').replace('$', '').strip()
    if s in ('', '-', 'NA', 'N/A'):
        return None
    neg = s.startswith('(') and s.endswith(')')
    if neg:
        s = s[1:-1]
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


def parse_farside_html(html: str) -> tuple[list[str], list[dict]]:
    """从 Farside 页面解析出 (ticker 顺序, 每日记录)。

    表头从 <thead> 动态读取 —— Farside 增删基金时无需改代码。
    """
    ths = [_clean(t) for t in re.findall(r'<th[^>]*>(.*?)</th>', html, re.S)]
    try:
        idx_total = ths.index('Total')
    except ValueError:
        raise ValueError('Farside 页面结构变了：找不到 Total 表头')
    tickers = [t for t in ths[:idx_total] if t and t != 'Date']
    if not tickers:
        raise ValueError('Farside 页面结构变了：表头里没有基金列')

    expect = len(tickers) + 1  # 基金列 + Total
    records = []
    for tr in re.findall(r'<tr[^>]*>(.*?)</tr>', html, re.S):
        cells = [_clean(c) for c in re.findall(r'<td[^>]*>(.*?)</td>', tr, re.S)]
        if not cells:
            continue
        m = _DATE_RE.match(cells[0])
        if not m:
            continue  # Total / Average / Maximum / Minimum 等汇总行
        day, mon, year = int(m.group(1)), _MONTHS.get(m.group(2)), int(m.group(3))
        if not mon:
            continue
        vals = cells[1:]
        if len(vals) < expect:
            continue  # 结构不完整的行直接跳过，不猜
        flows = {}
        for i, tk in enumerate(tickers):
            flows[tk] = _num(vals[i])
        total = _num(vals[len(tickers)])
        records.append({
            'date': f'{year:04d}-{mon:02d}-{day:02d}',
            'flows': flows,
            'total': total,
        })
    records.sort(key=lambda r: r['date'])
    return tickers, records


def fetch_farside(asset: str, tries: int = 4) -> tuple[list[str], list[dict]]:
    """抓单资产全量历史。Cloudflare 首抓常被拦，重试即可。"""
    from curl_cffi import requests

    url = ASSETS[asset]['url']
    last_err = None
    for i in range(1, tries + 1):
        try:
            r = requests.get(url, impersonate='chrome131',
                             headers={'User-Agent': _UA}, timeout=25)
            html = r.text
            if r.status_code == 200 and 'Just a moment' not in html and 'ETF' in html:
                return parse_farside_html(html)
            last_err = f'status={r.status_code} challenge={"Just a moment" in html}'
        except Exception as e:  # noqa: BLE001 - 网络异常统一重试
            last_err = f'{type(e).__name__}: {e}'
        if i < tries:
            time.sleep(1.5 * i)
    raise RuntimeError(f'{asset} 抓取失败（{tries} 次）：{last_err}')

# ---------------------------------------------------------------- 价格 / 情绪

# 本机实测：binance.com / coinbase / kraken / coingecko 全部超时（被网络环境拦），
# data-api.binance.vision（币安公共数据镜像）0.3s、mempool.space 0.7s 可用。
PRICE_SOURCES = [
    ('binance-vision',
     'https://data-api.binance.vision/api/v3/ticker/price?symbol=BTCUSDT',
     'https://data-api.binance.vision/api/v3/ticker/price?symbol=ETHUSDT',
     lambda d: float(d['price'])),
    ('mempool',
     'https://mempool.space/api/v1/prices',
     'https://mempool.space/api/v1/prices',
     lambda d: float(d['USD'])),
]

# mempool 一次返回两币种，单独处理
def _fetch_prices() -> dict:
    from curl_cffi import requests

    out = {'btc': None, 'eth': None, 'fg': None, 'source': None}

    # --- 1. 币安公共镜像（主源，一次请求拿两个币） ---
    try:
        r = requests.get(
            'https://data-api.binance.vision/api/v3/ticker/price?symbols=["BTCUSDT","ETHUSDT"]',
            impersonate='chrome131', headers={'User-Agent': _UA}, timeout=6)
        data = {d['symbol']: float(d['price']) for d in r.json()}
        out['btc'], out['eth'] = data.get('BTCUSDT'), data.get('ETHUSDT')
        if out['btc'] and out['eth']:
            out['source'] = 'binance-vision'
    except Exception:  # noqa: BLE001
        pass

    # --- 2. mempool.space 兜底 ---
    if not (out['btc'] and out['eth']):
        try:
            r = requests.get('https://mempool.space/api/v1/prices',
                             impersonate='chrome131', headers={'User-Agent': _UA}, timeout=6)
            d = r.json()
            out['btc'] = out['btc'] or float(d['USD'])
            out['eth'] = out['eth'] or float(d['USD'] * 0.0305)
            out['source'] = out['source'] or 'mempool(eth=btc*估算)'
        except Exception:  # noqa: BLE001
            pass

    # --- 3. 恐慌贪婪（Alternative.me） ---
    try:
        r = requests.get('https://api.alternative.me/fng/?limit=1',
                         impersonate='chrome131', headers={'User-Agent': _UA}, timeout=6)
        out['fg'] = int(r.json()['data'][0]['value'])
    except Exception:  # noqa: BLE001
        pass
    return out


def fetch_all() -> dict:
    """并行抓 BTC / ETH / 价格，总耗时 ≈ 最慢一路。"""
    result = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        fut_btc = pool.submit(fetch_farside, 'BTC')
        fut_eth = pool.submit(fetch_farside, 'ETH')
        fut_px = pool.submit(_fetch_prices)
        for asset, fut in (('BTC', fut_btc), ('ETH', fut_eth)):
            tickers, records = fut.result()
            result[asset] = {'tickers': tickers, 'records': records}
        result['prices'] = fut_px.result()
    return result

# ---------------------------------------------------------------- 入库

def _first_seen(records: list[dict], tickers: list[str]) -> dict[str, str]:
    """每只基金首次出现在数据中的日期 —— 之前的日子算"未上市"，不算缺报。"""
    seen = {}
    for rec in records:
        for tk in tickers:
            if tk not in seen and rec['flows'].get(tk) is not None:
                seen[tk] = rec['date']
    return seen


def store(conn: sqlite3.Connection, asset: str, tickers: list[str],
          records: list[dict]) -> dict:
    """把抓取结果写入 flows / daily，并返回统计。整段用事务，失败不留半截。"""
    init_schema(conn)
    first_seen = _first_seen(records, tickers)
    now = datetime.now().isoformat(timespec='seconds')

    flow_rows, daily_rows, warnings = [], [], []
    for rec in records:
        d = rec['date']
        flows = rec['flows']
        active = [tk for tk in tickers if tk not in first_seen or first_seen[tk] <= d]
        reported = [tk for tk in active if flows.get(tk) is not None]
        n_reported, n_active = len(reported), len(active)
        complete = 1 if n_active and n_reported == n_active else 0

        for tk in tickers:
            flow_rows.append((d, asset, tk, flows.get(tk)))
        daily_rows.append((d, asset, rec['total'] if n_reported else None,
                           n_reported, n_active, complete))

        # 自校验：已报送基金之和应等于 Total 列
        if complete and rec['total'] is not None:
            ssum = sum(flows[tk] for tk in active)
            if abs(ssum - rec['total']) > 0.25:
                warnings.append(f'{asset} {d} 明细和 {ssum:.1f} ≠ Total {rec["total"]:.1f}')

    with conn:  # 事务
        conn.executemany(
            'INSERT INTO flows(date,asset,ticker,flow) VALUES(?,?,?,?) '
            'ON CONFLICT(date,asset,ticker) DO UPDATE SET flow=excluded.flow', flow_rows)
        conn.executemany(
            'INSERT INTO daily(date,asset,total,n_reported,n_active,complete) '
            'VALUES(?,?,?,?,?,?) '
            'ON CONFLICT(date,asset) DO UPDATE SET total=excluded.total, '
            'n_reported=excluded.n_reported, n_active=excluded.n_active, '
            'complete=excluded.complete', daily_rows)
        conn.execute(
            'INSERT INTO fetch_log(ts,asset,rows,latest,warnings) VALUES(?,?,?,?,?)',
            (now, asset, len(records), records[-1]['date'] if records else None,
             '; '.join(warnings[:5]) if warnings else None))

    return {
        'rows': len(records),
        'latest': records[-1]['date'] if records else None,
        'tickers': tickers,
        'warnings': warnings,
    }


def store_prices(conn: sqlite3.Connection, prices: dict, when: date | None = None) -> bool:
    """只写有值的字段；已有当日 BTC 价时保留，不被 NULL 冲掉。"""
    if not (prices.get('btc') or prices.get('eth') or prices.get('fg')):
        return False
    d = (when or date.today()).isoformat()
    with conn:
        conn.execute(
            'INSERT INTO prices(date,btc_price,eth_price,fear_greed,fetched_at) '
            'VALUES(?,?,?,?,?) '
            'ON CONFLICT(date) DO UPDATE SET '
            'btc_price=COALESCE(excluded.btc_price, prices.btc_price), '
            'eth_price=COALESCE(excluded.eth_price, prices.eth_price), '
            'fear_greed=COALESCE(excluded.fear_greed, prices.fear_greed), '
            'fetched_at=excluded.fetched_at',
            (d, prices.get('btc'), prices.get('eth'), prices.get('fg'),
             datetime.now().isoformat(timespec='seconds')))
    return True

# ---------------------------------------------------------------- 读取 / 汇总

def load_series(conn: sqlite3.Connection, asset: str, limit: int | None = None) -> list[dict]:
    """返回按日期升序的交易日序列（跳过整天未报送的占位行）。

    每项：{date, total, complete, n_reported, n_active, flows:{ticker: value}}
    """
    sql = ('SELECT d.date, d.total, d.complete, d.n_reported, d.n_active, '
           'f.ticker, f.flow '
           'FROM daily d LEFT JOIN flows f ON f.date=d.date AND f.asset=d.asset '
           'WHERE d.asset=? AND d.total IS NOT NULL '
           'ORDER BY d.date')
    days: dict[str, dict] = {}
    for row in conn.execute(sql, (asset,)):
        day = days.get(row['date'])
        if day is None:
            day = days[row['date']] = {
                'date': row['date'],
                'total': row['total'],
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


def severity(asset: str, n_reported: int, n_active: int,
             missing: list[str]) -> str:
    if n_active and n_reported == n_active:
        return SEVERITY_OK
    if HEAD_FUND.get(asset) in missing:
        return SEVERITY_MAJOR
    if len(missing) >= 3:
        return SEVERITY_MAJOR
    return SEVERITY_MINOR


def day_missing(day: dict) -> list[str]:
    return [tk for tk, v in day['flows'].items() if v is None]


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
                       ('ok' if d['complete'] else 'major')) for d in win}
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
        'SELECT date,btc_price,eth_price,fear_greed,fear_greed FROM prices '
        'ORDER BY date DESC LIMIT 1').fetchone()
    if not row:
        return {}
    return {'date': row['date'], 'btc': row['btc_price'],
            'eth': row['eth_price'], 'fg': row['fear_greed']}


def db_stats(conn: sqlite3.Connection) -> dict:
    out = {}
    for asset in ASSETS:
        r = conn.execute(
            'SELECT COUNT(*), MIN(date), MAX(date) FROM daily '
            'WHERE asset=? AND total IS NOT NULL', (asset,)).fetchone()
        out[asset] = {'days': r[0], 'first': r[1], 'last': r[2]}
    r = conn.execute('SELECT COUNT(*), MIN(date), MAX(date) FROM prices').fetchone()
    out['prices'] = {'days': r[0], 'first': r[1], 'last': r[2]}
    return out


def sync(db_path: str | None = None, verbose: bool = True) -> dict:
    """一条命令完成：抓全量 → 入库 → 写价格。返回诊断信息。"""
    t0 = time.perf_counter()
    conn = connect(db_path)
    try:
        init_schema(conn)
        migrated = migrate_legacy(conn)
        data = fetch_all()
        t_fetch = time.perf_counter() - t0

        stats = {}
        for asset in ASSETS:
            stats[asset] = store(conn, asset, data[asset]['tickers'],
                                 data[asset]['records'])
        price_ok = store_prices(conn, data['prices'])
        stats['prices'] = data['prices']
        stats['prices_written'] = price_ok
        stats['migrated'] = migrated
        stats['elapsed_fetch'] = round(t_fetch, 2)
        stats['elapsed_total'] = round(time.perf_counter() - t0, 2)
        stats['elapsed_report'] = 0.0
        if verbose:
            for asset in ASSETS:
                s = stats[asset]
                print(f'  {asset}: {s["rows"]} 行 / {len(s["tickers"])} 只基金 / 最新 {s["latest"]}')
                for w in s['warnings']:
                    print(f'    ⚠ {w}')
            p = data['prices']
            print(f'  价格: BTC {p["btc"]} / ETH {p["eth"]} / 恐慌贪婪 {p["fg"]}'
                  f' (来源 {p["source"]})')
            if migrated:
                print(f'  旧表已改名: {", ".join(migrated)}')
            print(f'  抓取入库 {stats["elapsed_fetch"]}s')
        return stats
    finally:
        conn.close()


if __name__ == '__main__':
    import json
    import sys
    if '--selftest' in sys.argv:
        # 本地自检：不联网，用内置样本验证解析与口径
        sample = '''
        <table><thead><tr><th>Date</th><th>IBIT</th><th>FBTC</th><th>BTC</th><th>Total</th></tr></thead>
        <tbody>
        <tr><td>9 Dec 2026</td><td>60.9</td><td>130.1</td><td>(4.2)</td><td>186.8</td></tr>
        <tr><td>10 Dec 2026</td><td>-</td><td>-</td><td>-</td><td>0.0</td></tr>
        </tbody></table>'''
        tickers, recs = parse_farside_html(sample)
        print(json.dumps({'tickers': tickers, 'records': recs}, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(sync(), ensure_ascii=False, indent=2, default=str))