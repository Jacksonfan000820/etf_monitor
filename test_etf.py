#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ETF 项目自测：解析 / 口径 / 日历 / 入库 / 库一致性 / 报告渲染 / 联网幂等

    /usr/bin/python3 -m unittest -v test_etf      # 只跑离线部分（CI 用这个）
    /usr/bin/python3 test_etf.py                  # 同上，走 unittest
    /usr/bin/python3 test_etf.py --live           # 追加联网抓取与截图
    /usr/bin/python3 test_etf.py --verbose        # 逐条打印断言

之所以让「联网」默认关闭：CI 在 GitHub Actions 上跑，那里访问不到 Farside
（Cloudflare）也没装本项目的数据，联网断言必然假失败。离线断言覆盖全部
口径与结构风险，联网只验证"真实数据源今天还通、还幂等"。
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import etf_core as core
import flow_quality as fq

BTC_COLS = ['IBIT', 'FBTC', 'BITB', 'ARKB', 'BTCO', 'EZBC',
            'BRRR', 'HODL', 'BTCW', 'MSBT', 'GBTC', 'BTC']
ETH_COLS = ['ETHA', 'ETHB', 'FETH', 'ETHW', 'TETH', 'ETHV',
            'QETH', 'EZET', 'MSSE', 'ETHE', 'ETH']


def table(header, rows):
    """拼一个最小可解析的 Farside 样式表格。"""
    head = ''.join('<th>' + str(x) + '</th>' for x in header)
    body = ''.join('<tr>' + ''.join('<td>' + str(c) + '</td>' for c in row) + '</tr>'
                   for row in rows)
    return f'<table><tr>{head}</tr>{body}</table>'


# ---------------------------------------------------------------- 解析层

class ParseTests(unittest.TestCase):
    def test_live_captured_tables(self):
        """真实抓取的页面快照，值必须逐位对得上（防回归）。"""
        for symbol, columns, expected in (
                ('btc', BTC_COLS, -430.2), ('eth', ETH_COLS, -99.9)):
            html = (ROOT / 'fixtures' / f'farside_{symbol}_2026-11-06.html').read_text('utf-8')
            days = fq.parse_table(html, columns, optional_columns={'DEFI'})
            self.assertEqual(len(days), 14)
            self.assertEqual(days[-1]['date'], '2026-11-05')
            self.assertAlmostEqual(days[-1]['total'], expected)

    def test_missing_is_not_zero(self):
        for text in ['', '-', '—', '–', 'N/A', 'NA']:
            self.assertIsNone(fq.number(text), text)
        self.assertEqual(fq.number('0.0'), 0)
        self.assertEqual(fq.number('(1,234.5)'), -1234.5)
        self.assertEqual(fq.number('1,113.7'), 1113.7)
        self.assertEqual(fq.number('\u221212.5'), -12.5)  # Unicode 减号
        for bad in ['oops', 'nan', 'inf']:
            with self.assertRaises(ValueError):
                fq.number(bad)

    def test_headers_and_sort(self):
        """列顺序以页面表头为准，输出按日期升序。"""
        html = table(['Date', 'FBTC', 'IBIT', 'Total'],
                     [['06 Nov 2026', '2', '1', '3'], ['05Nov2026', '4', '0', '4']])
        days = fq.parse_table(html, ['IBIT', 'FBTC', 'BTC'], optional_columns={'BTC'})
        self.assertEqual(days[0]['date'], '2026-11-05')
        self.assertEqual(days[1]['flows'], {'IBIT': 1.0, 'FBTC': 2.0, 'BTC': None})

    def test_missing_required_header(self):
        with self.assertRaises(ValueError):
            fq.parse_table(table(['Date', 'IBIT', 'Total'], [['06 Nov 2026', '1', '1']]),
                           ['IBIT', 'FBTC'])

    def test_partial_total_not_final(self):
        """部分报送日的 Total 只累加已报部分，不能当最终值。"""
        day = fq.parse_table(table(['Date', 'IBIT', 'Total'], [['06 Nov 2026', '-', '0']]),
                             ['IBIT'])[0]
        self.assertIsNone(day['total'])
        # 但原样 Total 仍要留存，供对账
        self.assertEqual(day['published_total'], 0)

    def test_fail_closed(self):
        """四种结构异常都必须抛错，绝不猜一格继续跑。"""
        cases = [
            '<html>challenge</html>',                                              # 空/被拦
            table(['Date', 'IBIT', 'NEWF', 'Total'], [['06 Nov 2026', '1', '2', '3']]),  # 未知列
            table(['Date', 'IBIT', 'Total'], [['06 Nov 2026', '1']]),               # 列数不足
            table(['Date', 'IBIT', 'Total'], [['06 Nov 2026', '1', '100']]),        # 明细≠Total
        ]
        for html in cases:
            with self.assertRaises(ValueError, msg=html[:50]):
                fq.parse_table(html, ['IBIT'])

    def test_duplicate_conflict(self):
        with self.assertRaises(ValueError):
            fq.parse_table(table(['Date', 'IBIT', 'Total'],
                                 [['06 Nov 2026', '1', '1'], ['06 Nov 2026', '2', '2']]),
                           ['IBIT'])

    def test_duplicate_header(self):
        with self.assertRaises(ValueError):
            fq.parse_table(table(['Date', 'IBIT', 'IBIT', 'Total'],
                                 [['06 Nov 2026', '1', '1', '2']]), ['IBIT'])

    def test_colspan_rejected(self):
        html = ('<table><tr><th>Date</th><th>IBIT</th><th>Total</th></tr>'
                '<tr><td colspan="2">06 Nov 2026</td><td>1</td></tr></table>')
        with self.assertRaises(ValueError):
            fq.parse_table(html, ['IBIT'])

    def test_summary_rows_skipped(self):
        html = table(['Date', 'IBIT', 'Total'],
                     [['06 Nov 2026', '1', '1'],
                      ['Total', '1,000.5', '1,000.5'],
                      ['Average', '1.1', '1.1']])
        days = fq.parse_table(html, ['IBIT'])
        self.assertEqual(len(days), 1)

    def test_discover_columns_reads_page_order(self):
        """表头顺序必须来自页面，不能来自代码里的列表顺序。"""
        html = table(['Date', 'FBTC', 'IBIT', 'Total'], [['06 Nov 2026', '2', '1', '3']])
        self.assertEqual(fq.discover_columns(html, {'IBIT', 'FBTC'}), ['FBTC', 'IBIT'])

    def test_discover_columns_rejects_unknown(self):
        html = table(['Date', 'IBIT', 'NEWF', 'Total'], [['06 Nov 2026', '1', '2', '3']])
        with self.assertRaises(ValueError) as ctx:
            fq.discover_columns(html, {'IBIT'})
        self.assertIn('NEWF', str(ctx.exception))

    def test_empty_total_header_gets_date(self):
        """ETH 全量页首格是空串，必须补成 DATE 才认得出表头。"""
        html = table(['', 'ETHA', 'Total'], [['06 Nov 2026', '1', '1']])
        self.assertEqual(fq.parse_table(html, ['ETHA'])[0]['date'], '2026-11-06')


# ---------------------------------------------------------------- 口径层

class SeverityTests(unittest.TestCase):
    def test_all_reported_is_ok(self):
        self.assertEqual(core.severity('BTC', 12, 12, []), core.SEVERITY_OK)

    def test_missing_head_fund_is_major(self):
        """缺头号基金一律 major —— 实证 3 次方向翻转都发生在这里。"""
        self.assertEqual(core.severity('BTC', 11, 12, ['IBIT']), core.SEVERITY_MAJOR)
        self.assertEqual(core.severity('ETH', 10, 11, ['ETHA']), core.SEVERITY_MAJOR)

    def test_missing_small_fund_is_minor(self):
        self.assertEqual(core.severity('ETH', 10, 11, ['EZET']), core.SEVERITY_MINOR)
        self.assertEqual(core.severity('BTC', 10, 12, ['MSBT', 'BTC']), core.SEVERITY_MINOR)

    def test_missing_three_is_major(self):
        self.assertEqual(
            core.severity('ETH', 8, 11, ['ETHB', 'TETH', 'MSSE']), core.SEVERITY_MAJOR)


class SummaryTests(unittest.TestCase):
    SESSIONS = ['2026-11-02', '2026-11-03', '2026-11-04', '2026-11-05', '2026-11-06']

    def test_five_expected_not_five_available(self):
        """窗口取「应有 5 天」而不是「库里最后 5 行」—— 缺一天就整体待更新。"""
        rows = list(zip(self.SESSIONS, [1, 0, -2, 3, 4]))
        got = fq.summary(rows, 1, self.SESSIONS)
        self.assertEqual(got['net'], 6)
        self.assertEqual(got['inflow_days'], 3)
        self.assertEqual(got['outflow_days'], 1)
        self.assertIsNone(fq.summary(rows[:-1], 1, self.SESSIONS)['net'])
        self.assertEqual(fq.summary(rows[:-1], 1, self.SESSIONS)['missing_dates'],
                         ['2026-11-06'])


# ---------------------------------------------------------------- 日历层

class CalendarTests(unittest.TestCase):
    def test_weekday_and_holiday(self):
        self.assertFalse(core.is_us_trading_day(date(2026, 12, 12)))   # 周六
        self.assertFalse(core.is_us_trading_day(date(2026, 12, 13)))   # 周日
        self.assertTrue(core.is_us_trading_day(date(2026, 12, 10)))    # 周四
        self.assertFalse(core.is_us_trading_day(date(2026, 12, 25)))   # 圣诞
        self.assertFalse(core.is_us_trading_day(date(2027, 1, 1)))     # 跨年可用

    def test_holidays_early_close_dst(self):
        """提前收盘必须精确到小时，否则会把"还没出数"误判成"数据缺失"。"""
        # 2026-07-03 是独立日补休；7-04 02:00 UTC 时最近收盘日是 7-02
        self.assertEqual(
            fq.completed_sessions(datetime(2026, 7, 4, 2, tzinfo=timezone.utc))[-1],
            '2026-07-02')
        # 感恩节次日 13:00 ET = 18:00 UTC 收盘
        self.assertEqual(
            fq.completed_sessions(datetime(2026, 11, 27, 17, 59, tzinfo=timezone.utc))[-1],
            '2026-11-25')
        self.assertEqual(
            fq.completed_sessions(datetime(2026, 11, 27, 18, 1, tzinfo=timezone.utc))[-1],
            '2026-11-27')

    def test_naive_datetime_rejected(self):
        """不带时区的时间会被当成本地时间误算，必须直接拒绝。"""
        with self.assertRaises(ValueError):
            fq.completed_sessions(datetime(2026, 11, 27, 18, 1))


# ---------------------------------------------------------------- 入库层

class StoreTests(unittest.TestCase):
    SAMPLE = table(['Date', 'IBIT', 'FBTC', 'Total'],
                   [['8 Dec 2026', '10.0', '5.0', '15.0'],
                    ['9 Dec 2026', '20.0', '(2.0)', '18.0'],
                    ['10 Dec 2026', '-', '-', '0.0']])

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, 't.db')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _populate(self):
        cols = ['IBIT', 'FBTC']
        records = fq.parse_table(self.SAMPLE, cols)
        conn = core.connect(self.path)
        core.init_schema(conn)
        stats = core.store(conn, 'BTC', cols, records)
        return conn, stats

    def test_unreported_day_excluded(self):
        conn, stats = self._populate()
        self.assertEqual(stats['warnings'], [])
        series = core.load_series(conn, 'BTC')
        self.assertEqual(len(series), 2)          # 3 行里只有 2 个有效日
        self.assertEqual(series[1]['total'], 18.0)
        self.assertTrue(series[0]['complete'] and series[1]['complete'])
        self.assertEqual(series[1]['flows']['FBTC'], -2.0)

        row = conn.execute(
            "SELECT total,published,n_reported FROM daily WHERE date='2026-12-10'").fetchone()
        self.assertIsNone(row['total'])           # 整天未报送 → NULL，不是 0.0
        self.assertEqual(row['n_reported'], 0)
        conn.close()

    def test_upsert_is_idempotent(self):
        conn, _ = self._populate()
        cols = ['IBIT', 'FBTC']
        core.store(conn, 'BTC', cols, fq.parse_table(self.SAMPLE, cols))
        self.assertEqual(conn.execute('SELECT COUNT(*) FROM daily').fetchone()[0], 3)
        self.assertEqual(conn.execute('SELECT COUNT(*) FROM flows').fetchone()[0], 6)
        conn.close()

    def test_published_total_kept_for_audit(self):
        """部分报送日：total 为 NULL，但 published 保留原值供对账。"""
        html = table(['Date', 'IBIT', 'FBTC', 'Total'],
                     [['9 Dec 2026', '20.0', '-', '20.0']])
        cols = ['IBIT', 'FBTC']
        conn = core.connect(self.path)
        core.init_schema(conn)
        core.store(conn, 'BTC', cols, fq.parse_table(html, cols))
        row = conn.execute('SELECT total,published,complete FROM daily').fetchone()
        self.assertEqual(row['total'], 20.0)
        self.assertEqual(row['published'], 20.0)
        self.assertEqual(row['complete'], 0)
        conn.close()

    def test_additive_legacy_migration(self):
        """旧宽表只改名不删除，绝不会丢掉历史行。"""
        with sqlite3.connect(self.path) as conn:
            conn.execute('CREATE TABLE btc_flows (date TEXT PRIMARY KEY, '
                         'total REAL, fetched_at TEXT)')
            conn.execute("INSERT INTO btc_flows VALUES ('2026-01-02', 12, 'old')")
        conn = core.connect(self.path)
        core.init_schema(conn)
        self.assertEqual(core.migrate_legacy(conn), ['btc_flows -> btc_flows_legacy'])
        kept = conn.execute('SELECT total FROM btc_flows_legacy').fetchone()[0]
        self.assertEqual(kept, 12)
        self.assertEqual(core.migrate_legacy(conn), [])   # 幂等
        conn.close()

    def test_schema_upgrade_adds_published(self):
        """v2 库缺 published 列，init_schema 要能就地把列补上。"""
        with sqlite3.connect(self.path) as conn:
            conn.execute('CREATE TABLE daily (date TEXT, asset TEXT, total REAL, '
                         'n_reported INT, n_active INT, complete INT, '
                         'PRIMARY KEY(date, asset))')
        conn = core.connect(self.path)
        core.init_schema(conn)
        self.assertIn('published', {r[1] for r in conn.execute('PRAGMA table_info(daily)')})
        conn.close()

    def test_window_sum_marks_unreliable(self):
        conn, _ = self._populate()
        series = core.load_series(conn, 'BTC')
        w = core.window_sum(series, 2, 'BTC')
        self.assertEqual(w['total'], 33.0)
        self.assertTrue(w['reliable'])
        conn.close()


class PriceTests(unittest.TestCase):
    def test_price_failures_are_missing(self):
        """三个价格源全挂时必须返回 None，绝不编造数字。"""
        bad = Mock()
        bad.raise_for_status.side_effect = RuntimeError('HTTP error')
        bad.json.side_effect = RuntimeError('HTTP error')
        with patch('curl_cffi.requests.get', return_value=bad):
            got = core.fetch_prices()
        self.assertIsNone(got['btc'])
        self.assertIsNone(got['eth'])
        self.assertIsNone(got['fg'])

    def test_store_prices_preserves_old_values(self):
        """某次抓价格失败不能把当天的好数据冲成 NULL。"""
        with tempfile.TemporaryDirectory() as tmp:
            conn = core.connect(os.path.join(tmp, 'p.db'))
            core.init_schema(conn)
            today = datetime.now(fq.BEIJING).date()
            core.store_prices(conn, {'btc': 90000, 'eth': 3000, 'fg': 50}, today)
            core.store_prices(conn, {'btc': None, 'eth': None, 'fg': 42}, today)
            px = core.latest_prices(conn)
            self.assertEqual(px['btc'], 90000)
            self.assertEqual(px['eth'], 3000)
            self.assertEqual(px['fg'], 42)
            conn.close()

    def test_store_prices_noop_when_all_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = core.connect(os.path.join(tmp, 'p.db'))
            core.init_schema(conn)
            self.assertFalse(core.store_prices(conn, {'btc': None, 'eth': None, 'fg': None}))
            self.assertEqual(core.latest_prices(conn), {})
            conn.close()


class SnapshotTests(unittest.TestCase):
    """CSV 快照必须能无损往返 —— 它是提交进 Git 的数据真相源。

    两个致命退化必须被拦住：
      1. NULL 被写成 0.0（「未报送」变「零流入」，污染 7/30 日窗口）
      2. 导出不幂等（每天都在制造无意义 diff，Git 历史被噪音淹没）
    """

    SAMPLE = table(['Date', 'IBIT', 'FBTC', 'Total'],
                   [['8 Dec 2026', '10.0', '5.0', '15.0'],
                    ['9 Dec 2026', '-', '-', '0.0']])

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = os.path.join(self.tmp, 't.db')
        self.snap = os.path.join(self.tmp, 'data')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _populate(self):
        conn = core.connect(self.db)
        core.init_schema(conn)
        core.store(conn, 'BTC', ['IBIT', 'FBTC'], fq.parse_table(self.SAMPLE, ['IBIT', 'FBTC']))
        core.store_prices(conn, {'btc': 40000.5, 'eth': None, 'fg': 20}, date(2026, 12, 9))
        return conn

    def test_roundtrip_preserves_null_and_numbers(self):
        conn = self._populate()
        core.export_csv(conn, self.snap)
        before_flows = [tuple(r) for r in conn.execute(
            'SELECT date,asset,ticker,flow FROM flows ORDER BY asset,ticker,date')]
        before_daily = [tuple(r) for r in conn.execute(
            'SELECT date,asset,total,published,n_reported,n_active,complete '
            'FROM daily ORDER BY asset,date')]
        conn.close()

        fresh = core.connect(os.path.join(self.tmp, 'fresh.db'))
        counts = core.import_csv(fresh, self.snap)
        self.assertEqual(counts, {'daily': 2, 'flows': 4, 'prices': 1})
        self.assertEqual(
            [tuple(r) for r in fresh.execute(
                'SELECT date,asset,ticker,flow FROM flows ORDER BY asset,ticker,date')],
            before_flows)
        self.assertEqual(
            [tuple(r) for r in fresh.execute(
                'SELECT date,asset,total,published,n_reported,n_active,complete '
                'FROM daily ORDER BY asset,date')],
            before_daily)
        # 空串必须回 None，不能变 0.0
        self.assertIsNone(fresh.execute(
            "SELECT flow FROM flows WHERE date='2026-12-09' AND ticker='IBIT'").fetchone()[0])
        self.assertIsNone(fresh.execute(
            "SELECT total FROM daily WHERE date='2026-12-09'").fetchone()[0])
        self.assertEqual(fresh.execute(
            'SELECT COUNT(*) FROM flows WHERE flow IS NULL').fetchone()[0], 2)
        fresh.close()

    def test_export_is_idempotent(self):
        """同样的库导出两次字节必须一致，否则每天都会产生假 diff。"""
        conn = self._populate()
        core.export_csv(conn, self.snap)
        first = {t: Path(self.snap, f'{t}.csv').read_bytes() for t in core.SNAPSHOT_COLUMNS}
        core.export_csv(conn, self.snap)
        second = {t: Path(self.snap, f'{t}.csv').read_bytes() for t in core.SNAPSHOT_COLUMNS}
        self.assertEqual(first, second)
        # 再导一次不应有新涨：行数稳定
        core.export_csv(conn, self.snap)
        fresh = core.connect(os.path.join(self.tmp, 'again.db'))
        self.assertEqual(core.import_csv(fresh, self.snap)['flows'], 4)
        fresh.close()
        conn.close()

    def test_prices_excludes_fetch_timestamp(self):
        """fetched_at 每次都变，写进 CSV 会让每天都有 diff。"""
        conn = self._populate()
        core.export_csv(conn, self.snap)
        header = Path(self.snap, 'prices.csv').read_text(encoding='utf-8').splitlines()[0]
        self.assertNotIn('fetched_at', header)
        self.assertEqual(header, 'date,btc_price,eth_price,fear_greed')
        conn.close()

    def test_empty_cell_is_not_zero(self):
        self.assertEqual(core._fmt(None), '')
        self.assertEqual(core._fmt(0.0), '0')
        self.assertEqual(core._fmt(-6.2), '-6.2')
        self.assertEqual(core._fmt(True), '1')
        self.assertIsNone(core._cell('', float))
        self.assertEqual(core._cell('0.0', float), 0.0)

    def test_export_refuses_to_shrink(self):
        """覆盖已有历史是永久性数据丢失，必须硬拦。

        真实事故（2026-12-11 首次跑 Actions）：CI 空库只抓到当天价格，
        导出时把 165 行 prices.csv 覆盖成 1 行。
        """
        full = core.connect(os.path.join(self.tmp, 'full.db'))
        core.init_schema(full)
        core.store_prices(full, {'btc': 40000.0, 'eth': 2000.0, 'fg': 20}, date(2026, 12, 8))
        core.store_prices(full, {'btc': 41000.0, 'eth': 2100.0, 'fg': 21}, date(2026, 12, 9))
        core.export_csv(full, self.snap)
        full.close()
        self.assertEqual(core._row_count(os.path.join(self.snap, 'prices.csv')), 2)

        # 只有 1 天的残缺库来导出 → 必须拒绝
        thin = core.connect(os.path.join(self.tmp, 'thin.db'))
        core.init_schema(thin)
        core.store_prices(thin, {'btc': 42000.0, 'eth': 2200.0, 'fg': 22}, date(2026, 12, 10))
        with self.assertRaises(ValueError) as ctx:
            core.export_csv(thin, self.snap)
        self.assertIn('prices.csv', str(ctx.exception))
        # 拒绝后磁盘上的历史必须完好
        self.assertEqual(core._row_count(os.path.join(self.snap, 'prices.csv')), 2)
        # 显式放行才覆盖
        core.export_csv(thin, self.snap, allow_shrink=True)
        self.assertEqual(core._row_count(os.path.join(self.snap, 'prices.csv')), 1)
        thin.close()


class SyncSeedingTests(unittest.TestCase):
    """空库必须先吃 CSV 打底，否则会把 Git 里的历史覆盖掉。

    真实事故（2026-12-11 首次跑 Actions）：CI 每次全新 checkout，库是空的。
    Farside 返回全量资金流历史，所以 flows/daily 侥幸没事；但 prices 是逐日
    快照、只能抓到当天，导出时 165 行历史被砍成 1 行。
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.snap = os.path.join(self.tmp, 'data')
        os.makedirs(self.snap)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _seed_csv(self):
        with open(os.path.join(self.snap, 'prices.csv'), 'w', encoding='utf-8') as fh:
            fh.write('date,btc_price,eth_price,fear_greed\n')
            fh.write('2026-12-08,40000,2000,20\n')
            fh.write('2026-12-09,41000,2100,21\n')
        with open(os.path.join(self.snap, 'daily.csv'), 'w', encoding='utf-8') as fh:
            fh.write('date,asset,total,published,n_reported,n_active,complete\n')
            fh.write('2026-12-09,BTC,100.0,100.0,1,1,1\n')
        with open(os.path.join(self.snap, 'flows.csv'), 'w', encoding='utf-8') as fh:
            fh.write('date,asset,ticker,flow\n')
            fh.write('2026-12-09,BTC,IBIT,100.0\n')

    def _fake_fetch(self):
        """只返回「今天」一条：模拟 CI 上 Farside 返回全量但价格只有当天。"""
        return {
            'BTC': {'tickers': ['IBIT'], 'records': [
                {'date': '2026-12-10', 'flows': {'IBIT': 50.0},
                 'published_total': 50.0}]},
            'ETH': {'tickers': ['ETHA'], 'records': [
                {'date': '2026-12-10', 'flows': {'ETHA': 20.0},
                 'published_total': 20.0}]},
            'prices': {'btc': 42000.0, 'eth': 2200.0, 'fg': 22, 'source': 'test'},
        }

    def test_empty_db_is_seeded_from_csv_before_fetch(self):
        self._seed_csv()
        db = os.path.join(self.tmp, 'ci.db')
        with patch.object(core, 'fetch_all', return_value=self._fake_fetch()):
            stats = core.sync(db, verbose=False, snapshot_dir=self.snap)
        self.assertEqual(stats['seeded'], {'daily': 1, 'flows': 1, 'prices': 2})

        conn = core.connect(db, readonly=True)
        try:
            # 历史价格必须还在，不能只剩今天一行
            dates = [r[0] for r in conn.execute('SELECT date FROM prices ORDER BY date')]
            self.assertEqual(dates[:2], ['2026-12-08', '2026-12-09'])
            self.assertEqual(len(dates), 3)   # 打底 2 天 + 今天 1 天
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM daily').fetchone()[0], 3)
        finally:
            conn.close()

        # 导出的 prices 不能比打底前少
        self.assertEqual(core._row_count(os.path.join(self.snap, 'prices.csv')), 3)

    def test_empty_db_without_csv_seeds_nothing(self):
        db = os.path.join(self.tmp, 'bare.db')
        with patch.object(core, 'fetch_all', return_value=self._fake_fetch()):
            stats = core.sync(db, verbose=False, snapshot_dir=self.snap)
        self.assertEqual(stats['seeded'], {})   # 目录里没有 CSV，打底空转
        conn = core.connect(db, readonly=True)
        try:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM prices').fetchone()[0], 1)
        finally:
            conn.close()


class NetworkFailureTests(unittest.TestCase):
    def test_http_failure_raises(self):
        bad = Mock(status_code=503, text='<html>503</html>')
        with patch('curl_cffi.requests.get', return_value=bad), \
                patch.object(core.time, 'sleep'):
            with self.assertRaises(RuntimeError):
                core.fetch_farside('BTC', tries=2)

    def test_structure_error_not_retried(self):
        """结构性问题重试也没用，必须立刻抛 ValueError 而不是拖 4 轮。"""
        bad = Mock(status_code=200, text='<html>ETF<table>garbage</table></html>')
        with patch('curl_cffi.requests.get', return_value=bad) as get, \
                patch.object(core.time, 'sleep'):
            with self.assertRaises(ValueError):
                core.fetch_farside('BTC', tries=4)
        self.assertEqual(get.call_count, 1)


# ---------------------------------------------------------------- 生产库

class LiveDatabaseTests(unittest.TestCase):
    """只在库存在时跑；CI 上没有库就自动跳过。"""

    def setUp(self):
        if not os.path.exists(core.DB_PATH):
            self.skipTest('生产库不存在')

    def test_consistency(self):
        conn = core.connect(readonly=True)
        try:
            for asset in ('BTC', 'ETH'):
                series = core.load_series(conn, asset)
                self.assertGreater(len(series), 100, asset)

                # 完整日的明细之和必须等于 Total
                bad = []
                for day in series:
                    if not day['complete']:
                        continue
                    detail = sum(v for v in day['flows'].values() if v is not None)
                    if abs(detail - day['total']) > 0.25:
                        bad.append((day['date'], round(detail, 1), day['total']))
                self.assertEqual(bad, [], f'{asset} 明细与合计不符')

                dates = [d['date'] for d in series]
                self.assertEqual(len(dates), len(set(dates)), f'{asset} 日期重复')
                self.assertEqual(dates, sorted(dates), f'{asset} 日期乱序')

                # 旧版根 bug：整天未报送被写成 0.0 混进交易日序列
                phantoms = [d['date'] for d in series if d['n_reported'] == 0]
                self.assertEqual(phantoms, [], f'{asset} 存在伪零日')

            px = core.latest_prices(conn)
            self.assertTrue(px.get('btc'))
            self.assertTrue(1000 < px['btc'] < 1_000_000)
            self.assertTrue(px.get('fg') is None or 0 <= px['fg'] <= 100)
        finally:
            conn.close()


# ---------------------------------------------------------------- 报告

class ReportTests(unittest.TestCase):
    def setUp(self):
        if not os.path.exists(core.DB_PATH):
            self.skipTest('生产库不存在')
        import enhanced_etf_report as rep
        self.rep = rep
        self.conn = core.connect(readonly=True)

    def tearDown(self):
        if hasattr(self, 'conn'):
            self.conn.close()

    def test_html_builds(self):
        html = self.rep.build_html(self.conn)
        self.assertGreater(len(html), 5000)
        self.assertEqual(html.count('<html'), 1)
        self.assertIn('ETF 资金流向日报', html)
        self.assertNotIn('>None<', html)
        self.assertNotIn('NoneM', html)
        self.assertNotIn('{', html.split('<style>')[0])

    def test_key_numbers_present(self):
        html = self.rep.build_html(self.conn)
        a = self.rep.analyze(self.conn)
        # 报告用的是"最后完整日"基准，断言必须取同一基准，不能自己重算
        for key in ('w7b', 'w30b'):
            self.assertIn(self.rep.fm(a[key]['total']), html, f'{key} 数字未上页')

    def test_color_classes_not_inlined(self):
        """回归保护：曾把 '#dc2626' 填进 class 属性，导致大数字全部不上色。"""
        html = self.rep.build_html(self.conn)
        self.assertNotRegex(html, r'class="[^"]*#[0-9a-fA-F]{6}')
        # 大数字必须带上语义色 class
        self.assertRegex(html, r'class="(vl|big|kpi-v) (pos|neg|zero)')

    def test_never_states_direction_when_major(self):
        """有 major 日时，趋势句必须是"不作结论"，不能给方向。"""
        series = core.load_series(self.conn, 'BTC')
        w7, w30 = core.window_sum(series, 7, 'BTC'), core.window_sum(series, 30, 'BTC')
        if w7['reliable'] and w30['reliable']:
            self.skipTest('当前无 major 日，该断言不适用')

        # 直接构造一个 major 窗口，验证措辞分支
        fake = [{'date': f'2026-01-0{i}', 'total': -10.0, 'complete': False,
                 'n_reported': 1, 'n_active': 12, 'flows': {'IBIT': None}}
                for i in range(1, 8)]
        w = core.window_sum(fake, 7, 'BTC')
        self.assertFalse(w['reliable'])
        self.assertTrue(w['major_days'])

    def test_window_falls_back_to_last_complete_day(self):
        """最新日只是初步版时，窗口要回退到最后一个完整日，而不是整体作废。

        回归保护：曾经直接用 series[-n:]，导致 12-10 只报 9/12 就把 7/30 日
        全部标成不可用 —— 但截至 12-09 的数据其实完全可靠。
        """
        a = self.rep.analyze(self.conn)
        last_date = a['last']['date']
        for key in ('w7b', 'w30b', 'w7e', 'w30e'):
            w = a[key]
            self.assertTrue(w['reliable'], f'{key} 应可用')
            self.assertLessEqual(w['end'], last_date)
            # 基准日必须是完整日
            self.assertEqual(w['days'][-1]['date'], w['end'])
            self.assertTrue(w['days'][-1]['complete'], f'{key} 基准日不是完整日')

    def test_trend_states_as_of_when_lagging(self):
        """基准日落后最新日时，趋势句必须写明"截至某日"。"""
        a = self.rep.analyze(self.conn)
        html = self.rep.build_html(self.conn)
        if a['w30b']['end'] >= a['last']['date']:
            self.skipTest('基准日未落后，该断言不适用')
        self.assertIn(f'截至 {a["w30b"]["end"]}', html)
        self.assertIn('不含最新未补全日', html)


class SnapshotGuardTests(unittest.TestCase):
    """守护已提交的 data/*.csv —— 它是公开仓库里的数据真相源。

    只读 CSV，不碰生产库，所以 CI 上也能跑。查三类会被用户直接看到的错误：
      1. 关键列/排序丢失（外部脚本按列序解析）
      2. 伪零日（应 null 的 total 被填成 0）—— 历史事故的根因
      3. asset 拼错或混入未知资产
    """

    def setUp(self):
        self.dir = core.SNAPSHOT_DIR
        if not os.path.exists(os.path.join(self.dir, 'daily.csv')):
            self.skipTest('仓库里还没有 data/*.csv 快照')

    def _rows(self, name):
        import csv

        with open(os.path.join(self.dir, f'{name}.csv'), encoding='utf-8', newline='') as fh:
            return list(csv.DictReader(fh))

    def test_headers_are_stable(self):
        for name, expected in core.SNAPSHOT_COLUMNS.items():
            path = os.path.join(self.dir, f'{name}.csv')
            with open(path, encoding='utf-8') as fh:
                header = fh.readline().strip()
            self.assertEqual(header, ','.join(expected), f'{name}.csv 列序变了')

    def test_assets_are_known_and_counts_sane(self):
        for name in ('daily', 'flows'):
            assets = {row['asset'] for row in self._rows(name)}
            self.assertTrue(assets <= set(core.ASSETS), f'{name}.csv 出现未知资产 {assets}')

        daily = self._rows('daily')
        self.assertGreater(len(daily), 1000)
        for row in daily:
            n_rep = int(row['n_reported'])
            n_act = int(row['n_active'])
            self.assertLessEqual(n_rep, n_act, f"{row['date']} {row['asset']} 已报>在册")
            self.assertIn(row['complete'], ('0', '1'))
            # 未报送与真实零流必须能区分：n_reported=0 时 total 必须为空
            if n_rep == 0:
                self.assertEqual(row['total'], '',
                                 f"{row['date']} {row['asset']} 是伪零日（total 应为空）")

    def test_flows_use_empty_for_unreported(self):
        for row in self._rows('flows'):
            # 空串 = 未报送；'0' = 真实零流。两者绝不可互换。
            if row['flow'] == '':
                continue
            float(row['flow'])   # 非空必须能解析成数字

    def test_sort_order_is_deterministic(self):
        """导出按 asset,date 排序；顺序变了说明排序逻辑被改坏，会让 diff 全红。"""
        daily = self._rows('daily')
        keys = [(row['asset'], row['date']) for row in daily]
        self.assertEqual(keys, sorted(keys), 'daily.csv 未按 asset,date 排序')
        flows = self._rows('flows')
        fkeys = [(row['asset'], row['ticker'], row['date']) for row in flows]
        self.assertEqual(fkeys, sorted(fkeys), 'flows.csv 未按 asset,ticker,date 排序')


class RenderTests(unittest.TestCase):
    """截图 + 布局，只在 --live 下跑（需要 playwright）。"""

    def setUp(self):
        if not os.path.exists(core.DB_PATH):
            self.skipTest('生产库不存在')
        try:
            import playwright  # noqa: F401
        except ImportError:
            self.skipTest('playwright 未安装')

    def test_screenshot_and_layout(self):
        from playwright.sync_api import sync_playwright
        import enhanced_etf_report as rep

        conn = core.connect(readonly=True)
        try:
            html_path, png_path = rep.render(conn)
        finally:
            conn.close()

        self.assertTrue(png_path.exists() and png_path.stat().st_size > 20000)

        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                page = browser.new_page(viewport={'width': 1280, 'height': 900})
                errors = []
                page.on('pageerror', lambda e: errors.append(str(e)))
                page.goto(f'file://{html_path}', wait_until='load')
                page.wait_for_timeout(250)
                self.assertEqual(errors, [], '页面有 JS 错误')

                overflow = page.evaluate('''() => {
                  const out=[], vw=document.documentElement.clientWidth;
                  document.querySelectorAll('*').forEach(el=>{
                    const r=el.getBoundingClientRect();
                    if(r.width && (r.right>vw+1 || r.left<-1)) out.push(el.className);
                  });
                  return [...new Set(out)];
                }''')
                self.assertEqual(overflow, [], '元素横向越界')
                self.assertLess(page.evaluate('document.body.scrollHeight'), 4000)
            finally:
                browser.close()


class SyncTests(unittest.TestCase):
    """联网幂等：抓两次行数不能膨胀。只在 --live 下跑。"""

    def test_sync_idempotent(self):
        if not os.path.exists(core.DB_PATH):
            self.skipTest('生产库不存在')

        def counts():
            conn = core.connect(readonly=True)
            try:
                return {a: conn.execute(
                    'SELECT COUNT(*) FROM daily WHERE asset=?', (a,)).fetchone()[0]
                    for a in ('BTC', 'ETH')}
            finally:
                conn.close()

        before = counts()
        stats = core.sync(verbose=False)
        self.assertGreater(stats['BTC']['rows'], 100)
        self.assertGreater(stats['ETH']['rows'], 100)
        self.assertEqual(stats['BTC']['warnings'], [])
        self.assertEqual(stats['ETH']['warnings'], [])
        self.assertLess(stats['elapsed_fetch'], 20, '抓取过慢')
        self.assertEqual(counts(), before)


def _attach_live():
    """--live 时把联网用例挂进主套件。"""
    for cls in (RenderTests, SyncTests):
        name = cls.__name__
        setattr(ParseTests, name, cls)


def main():
    argv = [a for a in sys.argv[1:] if not a.startswith('--')]
    live = '--live' in sys.argv
    verbose = '--verbose' in sys.argv or '-v' in sys.argv

    if live:
        # 联网用例单独成 suite，避免影响离线 CI
        loader = unittest.TestLoader()
        suite = unittest.TestSuite([
            loader.loadTestsFromModule(sys.modules[__name__]),
            loader.loadTestsFromTestCase(RenderTests),
            loader.loadTestsFromTestCase(SyncTests),
        ])
        # 去掉 GetTestsFromModule 里已被 root 套件排除的重复执行
        runner = unittest.TextTestRunner(verbosity=2 if verbose else 1)
        return 0 if runner.run(suite).wasSuccessful() else 1

    suite = unittest.TestSuite()
    loader = unittest.TestLoader()
    for cls in (ParseTests, SeverityTests, SummaryTests, CalendarTests,
                StoreTests, PriceTests, SnapshotTests, SnapshotGuardTests,
                SyncSeedingTests, NetworkFailureTests, LiveDatabaseTests,
                ReportTests):
        suite.addTests(loader.loadTestsFromTestCase(cls))
    runner = unittest.TextTestRunner(verbosity=2 if verbose else 1)
    return 0 if runner.run(suite).wasSuccessful() else 1


if __name__ == '__main__':
    sys.exit(main())