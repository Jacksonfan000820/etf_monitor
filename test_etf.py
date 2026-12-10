#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ETF 项目自测：解析 / 口径 / 完整性 / 库一致性 / 报告渲染

    /usr/bin/python3 test_etf.py          # 全部（含联网抓取与截图，约 5s）
    /usr/bin/python3 test_etf.py --offline # 只跑离线部分（不联网，约 1s）

任何一项失败以非零退出码结束，可直接挂到 CI 或巡检里。
"""
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import etf_core as core

PASS, FAIL = [], []


def check(name, cond, detail=''):
    if cond:
        PASS.append(name)
        print(f'  ✓ {name}')
    else:
        FAIL.append((name, detail))
        print(f'  ✗ {name}  {detail}')


# ---------------------------------------------------------------- 解析层

def test_parse():
    print('[解析层]')
    html = '''<table><thead><tr>
      <th>Date</th><th>&nbsp; IBIT</th><th>FBTC</th><th>BTC</th><th>Total</th>
    </tr></thead><tbody>
      <tr><td>9 Dec 2026</td><td>60.9</td><td>130.1</td><td>(4.2)</td><td>186.8</td></tr>
      <tr><td>10 Dec 2026</td><td>-</td><td>-</td><td>-</td><td>0.0</td></tr>
      <tr><td>Total</td><td>1,000.5</td><td>2,000</td><td>(30)</td><td>3,000</td></tr>
      <tr><td>Average</td><td>1.1</td><td>2.2</td><td>0.3</td><td>3.3</td></tr>
    </tbody></table>'''
    tickers, recs = core.parse_farside_html(html)
    check('表头动态识别（含 &nbsp; 与空格）', tickers == ['IBIT', 'FBTC', 'BTC'], tickers)
    check('汇总行被剔除（只留 2 个日期行）', len(recs) == 2, len(recs))
    check('日期格式化为 ISO', recs[0]['date'] == '2026-12-09', recs[0]['date'])
    check('括号负数解析', recs[0]['flows']['BTC'] == -4.2, recs[0]['flows'])
    check("'-' 解析为 None 而非 0", recs[1]['flows']['IBIT'] is None, recs[1]['flows'])
    check('千分位逗号解析', core._num('1,000.5') == 1000.5, core._num('1,000.5'))
    check('纯 0 与 None 可区分', core._num('0.0') == 0.0 and core._num('-') is None)

    # 表头变更（新增基金）应自动跟随，不需要改代码
    html2 = html.replace('<th>BTC</th><th>Total</th>',
                         '<th>BTC</th><th>NEWF</th><th>Total</th>').replace(
        '<td>(4.2)</td><td>186.8</td>', '<td>(4.2)</td><td>5.0</td><td>191.8</td>')
    tk2, rec2 = core.parse_farside_html(html2)
    check('新增基金自动纳入表头', 'NEWF' in tk2, tk2)
    check('新增基金数值正确', rec2[0]['flows'].get('NEWF') == 5.0, rec2[0]['flows'])


# ---------------------------------------------------------------- 口径层

def test_severity():
    print('[完整性分级]')
    check('全部报送 = ok',
          core.severity('BTC', 12, 12, []) == core.SEVERITY_OK)
    check('缺头号基金 = major（即使只缺 1 只）',
          core.severity('BTC', 11, 12, ['IBIT']) == core.SEVERITY_MAJOR)
    check('ETH 缺 ETHA = major',
          core.severity('ETH', 10, 11, ['ETHA']) == core.SEVERITY_MAJOR)
    check('缺 1 只小基金 = minor',
          core.severity('ETH', 10, 11, ['EZET']) == core.SEVERITY_MINOR)
    check('缺 3 只（无头号）= major',
          core.severity('ETH', 8, 11, ['ETHB', 'TETH', 'MSSE']) == core.SEVERITY_MAJOR)
    check('缺 2 只小基金 = minor',
          core.severity('BTC', 10, 12, ['MSBT', 'BTC']) == core.SEVERITY_MINOR)


def test_calendar():
    print('[交易日历]')
    check('周六非交易日', not core.is_us_trading_day(date(2026, 12, 12)))
    check('周日非交易日', not core.is_us_trading_day(date(2026, 12, 13)))
    check('圣诞休市', not core.is_us_trading_day(date(2026, 12, 25)))
    check('普通工作日是交易日', core.is_us_trading_day(date(2026, 12, 10)))
    check('2027 元旦休市（跨年可用）', not core.is_us_trading_day(date(2027, 1, 1)))
    # 北京时间 10:00 应指向昨天（12-10 周四）
    exp = core.expected_latest_trading_day(datetime(2026, 12, 11, 10, 0))
    check('10:00 应到 12-10', exp == date(2026, 12, 10), exp)
    # 北京时间 02:00（美东还没发布）应指向 12-09
    exp2 = core.expected_latest_trading_day(datetime(2026, 12, 11, 2, 0))
    check('02:00 应到 12-09', exp2 == date(2026, 12, 9), exp2)
    # 周一早上应跨过周末
    exp3 = core.expected_latest_trading_day(datetime(2026, 12, 14, 9, 0))
    check('周一 09:00 跨周末到 12-11', exp3 == date(2026, 12, 11), exp3)
    check('prev 从周一回到周五',
          core.prev_us_trading_day(date(2026, 12, 14)) == date(2026, 12, 11))


# ---------------------------------------------------------------- 库层

def _mini_db(path):
    """用一段可控样本造库，验证 store/load 的边界行为。"""
    html = '''<table><thead><tr>
      <th>Date</th><th>IBIT</th><th>FBTC</th><th>Total</th>
    </tr></thead><tbody>
      <tr><td>8 Dec 2026</td><td>10.0</td><td>5.0</td><td>15.0</td></tr>
      <tr><td>9 Dec 2026</td><td>20.0</td><td>(2.0)</td><td>18.0</td></tr>
      <tr><td>10 Dec 2026</td><td>-</td><td>-</td><td>0.0</td></tr>
    </tbody></table>'''
    tk, recs = core.parse_farside_html(html)
    conn = core.connect(path)
    core.init_schema(conn)
    stats = core.store(conn, 'BTC', tk, recs)
    return conn, stats


def test_store():
    print('[入库与读取]')
    tmp = tempfile.mkdtemp()
    try:
        path = os.path.join(tmp, 't.db')
        conn, stats = _mini_db(path)

        check('全部未报送的行不产生 total', stats['warnings'] == [], stats['warnings'])
        series = core.load_series(conn, 'BTC')
        check('未报送日不进序列（3 行 → 2 个有效日）', len(series) == 2, len(series))
        check('有效日合计正确', series[1]['total'] == 18.0, series[1]['total'])
        check('完整日标记正确', series[0]['complete'] and series[1]['complete'])
        check('明细保留负数', series[1]['flows']['FBTC'] == -2.0, series[1]['flows'])

        # 空行在库里是 total=NULL
        row = conn.execute(
            "SELECT total,n_reported,complete FROM daily WHERE date='2026-12-10'").fetchone()
        check('空行 total 为 NULL', row['total'] is None, dict(row))
        check('空行 n_reported=0', row['n_reported'] == 0, dict(row))

        # 重复同步不应产生重复行（幂等）
        _tick, _recs = core.parse_farside_html('''<table><thead><tr>
          <th>Date</th><th>IBIT</th><th>FBTC</th><th>Total</th></tr></thead><tbody>
          <tr><td>8 Dec 2026</td><td>10.0</td><td>5.0</td><td>15.0</td></tr>
          <tr><td>9 Dec 2026</td><td>20.0</td><td>(2.0)</td><td>18.0</td></tr>
          </tbody></table>''')
        core.store(conn, 'BTC', _tick, _recs)
        n = conn.execute(
            "SELECT COUNT(*) FROM daily WHERE asset='BTC'").fetchone()[0]
        check('重复入库幂等（不产生重复行）', n == 3, n)

        # 窗口计算
        w = core.window_sum(series, 2, 'BTC')
        check('窗口合计', w['total'] == 33.0, w['total'])
        check('窗口可靠标记', w['reliable'] is True, w['reliable'])
        conn.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_live_db():
    print('[生产库一致性]')
    if not os.path.exists(core.DB_PATH):
        check('生产库存在', False, core.DB_PATH)
        return
    conn = core.connect(readonly=True)
    try:
        for asset in ('BTC', 'ETH'):
            series = core.load_series(conn, asset)
            check(f'{asset} 有数据（{len(series)} 日）', len(series) > 100, len(series))

            # 库内合计 vs 明细逐日求和（完整日必须相等）
            bad = []
            for d in series:
                if not d['complete']:
                    continue
                s = sum(v for v in d['flows'].values() if v is not None)
                if abs(s - d['total']) > 0.25:
                    bad.append((d['date'], round(s, 1), d['total']))
            check(f'{asset} 完整日明细和 = Total', not bad, bad[:3])

            # 日期必须唯一且升序
            dates = [d['date'] for d in series]
            check(f'{asset} 日期唯一', len(dates) == len(set(dates)))
            check(f'{asset} 日期升序', dates == sorted(dates))

            # 不应存在「全零的未报送日」混入（旧版的根本 bug）。
            # 注意区分：全部 '-' = 未报送（绝不能进序列）；全部 '0.0' = 真实零流（合法）。
            # 判别依据是 n_reported，不是 total 是否为 0。
            phantoms = [d['date'] for d in series if d['n_reported'] == 0]
            check(f'{asset} 无伪零日污染', not phantoms, phantoms[:5])

        # 价格表
        px = core.latest_prices(conn)
        check('价格表有数据', bool(px.get('btc')), px)
        check('BTC 价格在合理区间（1k~1M）',
              px.get('btc') and 1000 < px['btc'] < 1_000_000, px.get('btc'))
        check('恐慌贪婪在 0-100', px.get('fg') is not None and 0 <= px['fg'] <= 100,
              px.get('fg'))
    finally:
        conn.close()


def test_report():
    print('[报告渲染]')
    conn = core.connect(readonly=True)
    try:
        import enhanced_etf_report as rep
        html = rep.build_html(conn)
        check('HTML 非空', len(html) > 5000, len(html))
        check('含整体结构', html.count('<html') == 1 and 'ETF 资金流向日报' in html)
        check('无 None 泄漏到页面', '>None<' not in html and 'NoneM' not in html)
        check('无未替换的占位符', '{' not in html.split('<style>')[0])
        # 关键数字必须出现
        series = core.load_series(conn, 'BTC')
        w7 = core.window_sum(series, 7, 'BTC')
        check('页面含 7 日 BTC 数字', rep.fm(w7['total']) in html, rep.fm(w7['total']))
    finally:
        conn.close()


def test_render_and_layout():
    print('[截图与布局]')
    from playwright.sync_api import sync_playwright
    conn = core.connect(readonly=True)
    try:
        import enhanced_etf_report as rep
        html_path, png_path = rep.render(conn)
        check('PNG 已生成', png_path.exists() and png_path.stat().st_size > 20000,
              png_path.stat().st_size if png_path.exists() else 'missing')

        with sync_playwright() as pw:
            b = pw.chromium.launch()
            pg = b.new_page(viewport={'width': 1280, 'height': 900})
            errs = []
            pg.on('pageerror', lambda e: errs.append(str(e)))
            pg.goto(f'file://{html_path}', wait_until='load')
            pg.wait_for_timeout(250)
            check('无 JS 运行错误', not errs, errs)
            overflow = pg.evaluate('''() => {
              const out=[], vw=document.documentElement.clientWidth;
              document.querySelectorAll('*').forEach(el=>{
                const r=el.getBoundingClientRect();
                if(r.width && (r.right>vw+1 || r.left<-1)) out.push(el.className);
              });
              return [...new Set(out)];
            }''')
            check('无元素横向越界', not overflow, overflow)
            vh = pg.evaluate('document.body.scrollHeight')
            check('页面高度合理（<4000px）', vh < 4000, vh)
            b.close()
    finally:
        conn.close()


def test_sync_idempotent():
    print('[联网同步幂等]')
    before = core.connect(readonly=True)
    n0 = {a: before.execute(
        'SELECT COUNT(*) FROM daily WHERE asset=?', (a,)).fetchone()[0] for a in ('BTC', 'ETH')}
    before.close()

    stats = core.sync(verbose=False)
    check('同步成功', stats['BTC']['rows'] > 100 and stats['ETH']['rows'] > 100, stats['BTC']['rows'])
    check('无自校验告警', not stats['BTC']['warnings'] and not stats['ETH']['warnings'],
          stats['BTC']['warnings'] + stats['ETH']['warnings'])
    check('抓取耗时 < 15s', stats['elapsed_fetch'] < 15, stats['elapsed_fetch'])

    after = core.connect(readonly=True)
    n1 = {a: after.execute(
        'SELECT COUNT(*) FROM daily WHERE asset=?', (a,)).fetchone()[0] for a in ('BTC', 'ETH')}
    after.close()
    check('重复同步行数不膨胀', n0 == n1, f'{n0} -> {n1}')


def main():
    offline = '--offline' in sys.argv
    print('=' * 56)
    test_parse()
    test_severity()
    test_calendar()
    test_store()
    test_live_db()
    test_report()
    if not offline:
        test_render_and_layout()
        test_sync_idempotent()

    print('=' * 56)
    print(f'通过 {len(PASS)} 项，失败 {len(FAIL)} 项')
    for name, detail in FAIL:
        print(f'  ✗ {name}: {detail}')
    return 1 if FAIL else 0


if __name__ == '__main__':
    sys.exit(main())