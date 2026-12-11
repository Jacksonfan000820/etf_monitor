#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ETF 资金流向日报 — 生成 HTML + 截图

数据全部来自 etf_core（长表存储，ticker 即真实 ticker，无需任何映射层）。

准确性规则（历史事故沉淀，不要放松）
--------------------------------------
1. 只要当日缺头号基金（BTC IBIT / ETH ETHA），**只报已报数字，不下方向结论**
   —— 实证 3 次方向翻转、6 次同向补全，缺头号基金时方向不可保。
2. 缺报 ≥3 只时合计几乎无意义，报告显著标注「初步版」，趋势结论只用完整交易日。
3. 7/30 日窗口内若有初步日，窗口数字本身要标注，不能当成定稿引用。
"""
import sys
from datetime import datetime
from pathlib import Path

import etf_core as core

OUT_DIR = Path('/tmp')

POS, NEG, ZERO = core.POS_COLOR, core.NEG_COLOR, core.ZERO_COLOR


# ---------------------------------------------------------------- 格式化

def fm(v, decimals=1):
    """带符号金额：+$123.4M / −$123.4M / —"""
    if v is None:
        return '—'
    if v >= 0:
        return f'+${v:,.{decimals}f}M'
    return f'−${abs(v):,.{decimals}f}M'


def fm_short(v):
    if v is None:
        return '—'
    return f'+{v:.1f}' if v >= 0 else f'{v:.1f}'


def color(v):
    """语义色 class 名（配合 .pos / .neg 使用）。"""
    if v is None or v == 0:
        return 'zero'
    return 'pos' if v > 0 else 'neg'


def ink(v):
    """同 color() 但返回内联 style 值，用于 class 拼不进去的场景。"""
    if v is None:
        return ZERO
    return POS if v > 0 else (NEG if v < 0 else ZERO)


def fmt_price(v):
    return f'${v:,.0f}' if v else '—'

# ---------------------------------------------------------------- 分析

def analyze(conn):
    """汇总报告所需的全部数字，一次查询搞定。"""
    btc = core.load_series(conn, 'BTC')
    eth = core.load_series(conn, 'ETH')

    if not btc:
        raise RuntimeError('库里没有任何有效交易日数据（daily 表为空）')

    last = btc[-1]
    # ETH 可能比 BTC 少一天，按日期对齐到 BTC 的最新日
    eth_by_date = {d['date']: d for d in eth}
    y_eth = eth_by_date.get(last['date']) or (eth[-1] if eth else None)

    # 窗口基准 = 最后一个**完整**交易日。
    # 直接用最新日会把初步日的缺口带进整个窗口，让 7/30 日数字全部标红不可用 ——
    # 而截至上一个完整日的数据其实是可靠的。初步日本身仍照原样展示并标注。
    def last_complete(series):
        for d in reversed(series):
            if d['complete']:
                return d
        return None

    btc_complete = last_complete(btc)
    eth_complete = last_complete(eth)
    btc_base = btc[:btc.index(btc_complete) + 1] if btc_complete else btc
    eth_base = eth[:eth.index(eth_complete) + 1] if eth_complete else eth

    w7b = core.window_sum(btc_base, 7, 'BTC')
    w30b = core.window_sum(btc_base, 30, 'BTC')
    w7e = core.window_sum(eth_base, 7, 'ETH')
    w30e = core.window_sum(eth_base, 30, 'ETH')

    px = core.latest_prices(conn)
    stats = core.db_stats(conn)
    return {
        'btc': btc, 'eth': eth, 'last': last, 'y_eth': y_eth,
        'w7b': w7b, 'w30b': w30b, 'w7e': w7e, 'w30e': w30e,
        'btc_complete': btc_complete, 'eth_complete': eth_complete,
        'px': px, 'stats': stats,
    }


def completeness_note(asset, day, names):
    """把「初步版」讲清楚：缺了谁、严重到什么程度、能不能下结论。

    minor（缺 1-2 只非头号基金）：幅度可能小幅上修，方向基本可信 → 可标注后引用
    major（缺头号基金 / 缺 ≥3 只）：方向与幅度都不可保 → 只能陈述已报数字
    """
    if day is None:
        return ''
    missing = core.day_missing(day)
    if not missing:
        return ''
    sev = core.day_severity(asset, day)
    head = core.HEAD_FUND.get(asset)
    n = len(missing)
    if sev == core.SEVERITY_MAJOR:
        if head in missing:
            level = f'缺头号基金 {head}，方向可能翻转，仅列已报数字'
        else:
            level = f'缺 {n} 只，合计仅供参考，不作趋势判断'
    else:
        level = f'缺 {n} 只非头号基金，幅度可能上修，方向基本可信'
    named = '、'.join(f'{tk}({names.get(tk, "")})' for tk in missing[:4])
    return f'{level}｜缺 {named}'


def headline(w7b, w7e):
    b, e = w7b['total'], w7e['total']
    if not (w7b['reliable'] and w7e['reliable']):
        return '数据仍在补录，本期结论以已报部分为准'
    if b > 0 and e > 0:
        return '机构连续增持，BTC 与 ETH 双双净流入'
    if b < 0 and e < 0:
        return '机构阶段性减仓，BTC 与 ETH 双双净流出'
    return '资金流向分化，结构性机会显现'

# ---------------------------------------------------------------- HTML

def bar_rows(btc, eth, n=7):
    """近 n 日 BTC / ETH 双色对比条。宽度按窗口内最大绝对值归一。

    用 grid(日期 | 条 | 数值) 三列，数值自然流在条右侧 —— 避免绝对定位溢出卡片。
    """
    bmap = {d['date']: d for d in btc}
    emap = {d['date']: d for d in eth}
    dates = [d['date'] for d in btc[-n:]]
    vals = [(bmap.get(dt), emap.get(dt)) for dt in dates]
    peak = max([abs(x['total']) for pair in vals for x in pair if x] + [1])

    rows = []
    for dt, (b, e) in zip(dates, vals):
        def bar(day, kind):
            if not day:
                return ('<div class="bar-cell"><div class="bar-track"></div>'
                        '<span class="bar-val">—</span></div>')
            w = max(2, min(100, abs(day['total']) / peak * 100))
            cls = 'pos' if day['total'] >= 0 else 'neg'
            ghost = '' if day['complete'] else ' ghost'
            return (f'<div class="bar-cell">'
                    f'<div class="bar-track"><div class="bar bar-{kind}{ghost} {cls}" '
                    f'style="width:{w:.1f}%"></div></div>'
                    f'<span class="bar-val {cls}">{fm_short(day["total"])}</span></div>')

        rows.append(f'''
      <div class="bar-row">
        <div class="bar-date">{dt[5:]}</div>
        <div class="bar-group">{bar(b, 'btc')}{bar(e, 'eth')}</div>
      </div>''')
    return ''.join(rows)


def chips(day, names):
    """当日各基金明细 chips，绝对值降序。"""
    if not day:
        return '<span class="chip">无数据</span>'
    items = [(tk, v) for tk, v in day['flows'].items() if v is not None and abs(v) > 0.05]
    items.sort(key=lambda x: abs(x[1]), reverse=True)
    out = []
    for tk, v in items:
        cls = 'pos' if v > 0 else 'neg'
        out.append(f'<span class="chip {cls}"><b>{tk}</b>{fm_short(v)}</span>')
    return ''.join(out) or '<span class="chip">当日各基金均为零流</span>'


def build_html(conn, now=None):
    a = analyze(conn)
    now = now or datetime.now()

    last, y_eth = a['last'], a['y_eth']
    latest_date = last['date']  # 库里最新交易日，用于判断窗口基准是否落后
    w7b, w30b, w7e, w30e = a['w7b'], a['w30b'], a['w7e'], a['w30e']
    btc_names = core.names_for('BTC')
    eth_names = core.names_for('ETH')

    btc_incomplete = core.day_severity('BTC', last) != core.SEVERITY_OK
    eth_incomplete = bool(y_eth) and core.day_severity('ETH', y_eth) != core.SEVERITY_OK
    head = headline(w7b, w7e)

    # 趋势结论：只要窗口内有 major 日就不下结论；仅有 minor 日则标注后给结论。
    # 窗口基准是最后一个完整日，可能早于最新日 —— 必须把基准日写进句子，
    # 否则读者会误以为这个数字包含最新那天。
    def trend_text(w7, w30, asset, label):
        if not (w7['reliable'] and w30['reliable']):
            bad = len(w7['major_days']) + len(w30['major_days'])
            return (f'{label} 窗口内含 {bad} 个关键基金缺报日，合计不可比，'
                    f'不作趋势结论。')
        caveat = ''
        if w7['minor_days'] or w30['minor_days']:
            n = len(set(w7['minor_days']) | set(w30['minor_days']))
            caveat = f'（{n} 日缺小基金，幅度略偏低）'
        # 基准日落后于最新日时点明，避免把"截至某日"读成"含最新日"
        as_of = ''
        if w30['end'] and latest_date and w30['end'] < latest_date:
            as_of = f'（截至 {w30["end"]}，不含最新未补全日）'
        v7, v30 = w7['total'], w30['total']
        if v7 > 0 and v30 > 0:
            return (f'{label} 7 日 {fm(v7)}、30 日 {fm(v30)}，'
                    f'中期资金持续净流入{caveat}{as_of}。')
        if v7 < 0 and v30 < 0:
            return (f'{label} 7 日 {fm(v7)}、30 日 {fm(v30)}，'
                    f'中期资金持续净流出{caveat}{as_of}。')
        return (f'{label} 7 日 {fm(v7)}、30 日 {fm(v30)}，'
                f'短期与中期方向背离，属震荡整理{caveat}{as_of}。')

    btc_trend = trend_text(w7b, w30b, 'BTC', '<strong>BTC</strong>')
    eth_trend = trend_text(w7e, w30e, 'ETH', '<strong>ETH</strong>')

    # 头号基金动向（最能解释总量的一只）
    def leader_line(day, names, head_tk):
        if not day:
            return '—'
        v = day['flows'].get(head_tk)
        if v is None:
            return f'{head_tk} 尚未报送'
        return f'{head_tk}（{names.get(head_tk, "")}）{fm_short(v)}'

    btc_lead = leader_line(last, btc_names, 'IBIT')
    eth_lead = leader_line(y_eth, eth_names, 'ETHA')

    note_btc = completeness_note('BTC', last, btc_names)
    note_eth = completeness_note('ETH', y_eth, eth_names)

    def badge(day, asset='BTC'):
        if not day:
            return ''
        sev = core.day_severity(asset, day)
        if sev == core.SEVERITY_OK:
            return '<span class="tag tag-ok">已补全</span>'
        if sev == core.SEVERITY_MINOR:
            return f'<span class="tag tag-mild">{day["n_reported"]}/{day["n_active"]} 待补</span>'
        return f'<span class="tag tag-warn">初步版 {day["n_reported"]}/{day["n_active"]}</span>'

    def win_tag(w):
        if not w['major_days'] and not w['minor_days']:
            return ''
        if w['major_days']:
            return f'<span class="tag tag-warn">含 {len(w["major_days"])} 个关键缺报日</span>'
        return f'<span class="tag tag-mild">含 {len(w["minor_days"])} 个待补日</span>'

    fg = a['px'].get('fg')
    fg_band = ('极度恐慌' if fg is not None and fg < 25 else
               '恐慌' if fg is not None and fg < 45 else
               '中性' if fg is not None and fg < 55 else
               '贪婪' if fg is not None and fg < 75 else
               '极度贪婪' if fg is not None else '—')

    bars = bar_rows(a['btc'], a['eth'], 7)

    def kpi(label, value, sub='', cls=''):
        return (f'<div class="kpi"><div class="kpi-l">{label}</div>'
                f'<div class="kpi-v {cls}">{value}</div>'
                f'<div class="kpi-s">{sub}</div></div>')

    return f'''<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>ETF 资金流向日报 · {now:%Y.%m.%d}</title>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{background:linear-gradient(180deg,#f8fafc,#eef2f7);color:#0f172a;
 font-family:-apple-system,BlinkMacSystemFont,'SF Pro Display','PingFang SC',sans-serif;
 padding:48px 40px;-webkit-font-smoothing:antialiased}}
.wrap{{max-width:1120px;margin:0 auto}}
.hd{{display:flex;justify-content:space-between;align-items:baseline;
 padding-bottom:24px;margin-bottom:28px;border-bottom:1px solid #e2e8f0}}
.hd h1{{font-size:29px;font-weight:700;letter-spacing:-.6px}}
.hd .meta{{color:#64748b;font-size:13px;font-weight:500}}
.hd .src{{display:inline-block;padding:3px 10px;background:#fff;border:1px solid #e2e8f0;
 border-radius:20px;margin-left:8px;font-size:11px}}
.card{{background:#fff;border:1px solid #e2e8f0;border-radius:20px;
 box-shadow:0 1px 3px rgba(15,23,42,.04);padding:32px 36px;margin-bottom:22px}}
.eyebrow{{color:#64748b;font-size:12px;font-weight:600;letter-spacing:2px;
 text-transform:uppercase;margin-bottom:12px}}
.headline{{font-size:27px;font-weight:700;letter-spacing:-.4px;line-height:1.35;margin-bottom:26px}}
.nums{{display:grid;grid-template-columns:1fr 1fr;gap:44px;background:linear-gradient(180deg,#f8fafc,#f1f5f9);
 border-radius:16px;padding:26px 34px;margin-bottom:24px}}
.nums .lb{{color:#64748b;font-size:13px;font-weight:600;margin-bottom:12px;letter-spacing:.4px}}
.nums .vl{{font-size:64px;font-weight:700;font-variant-numeric:tabular-nums;
 line-height:1;letter-spacing:-2.5px}}
.pos{{color:{POS}}}.neg{{color:{NEG}}}.zero{{color:{ZERO}}}
.legend{{display:flex;gap:22px;font-size:11px;color:#64748b;text-transform:uppercase;
 letter-spacing:1.4px;font-weight:600;margin-bottom:14px;align-items:center}}
.dot{{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:7px;vertical-align:middle}}
.bar-row{{display:flex;gap:14px;align-items:center;padding:7px 0}}
.bar-date{{width:54px;flex-shrink:0;color:#64748b;font-size:12px;font-weight:600;
 font-variant-numeric:tabular-nums}}
.bar-group{{flex:1;min-width:0;display:flex;flex-direction:column;gap:4px}}
.bar-cell{{display:grid;grid-template-columns:1fr 62px;gap:8px;align-items:center;height:20px}}
.bar-track{{height:14px;background:#f1f5f9;border-radius:3px;overflow:hidden}}
.bar{{height:14px;border-radius:3px}}
.bar-pos{{background:#22c55e}}.bar-neg{{background:#ef4444}}
.bar-btc.pos{{background:#16a34a}}.bar-btc.neg{{background:#dc2626}}
.bar-eth.pos{{background:#34d399}}.bar-eth.neg{{background:#fb7185}}
.bar.ghost{{opacity:.45;background-image:repeating-linear-gradient(45deg,
 transparent,transparent 3px,rgba(255,255,255,.65) 3px,rgba(255,255,255,.65) 6px)}}
.bar-val{{font-size:11px;font-weight:600;white-space:nowrap;
 font-variant-numeric:tabular-nums;text-align:right}}
.bar-val.pos{{color:{POS}}}.bar-val.neg{{color:{NEG}}}
.grid2{{display:grid;grid-template-columns:1fr 1fr;gap:22px;margin-bottom:22px}}
.card .lb2{{color:#64748b;font-size:12px;font-weight:600;text-transform:uppercase;
 letter-spacing:1.4px;margin-bottom:12px;display:flex;align-items:center;gap:8px}}
.big{{font-size:48px;font-weight:700;font-variant-numeric:tabular-nums;
 letter-spacing:-2px;line-height:1;margin-bottom:16px}}
.chips{{display:flex;flex-wrap:wrap;gap:6px}}
.chip{{font-size:12px;padding:5px 10px;background:#f8fafc;border:1px solid #e2e8f0;
 border-radius:6px;font-variant-numeric:tabular-nums;font-weight:500;color:#475569}}
.chip b{{font-weight:700;margin-right:5px}}
.chip.pos{{color:#15803d;background:#ecfdf5;border-color:#6ee7b7}}
.chip.neg{{color:#dc2626;background:#fef2f2;border-color:#fca5a5}}
.tag{{font-size:10px;font-weight:700;padding:2px 8px;border-radius:20px;letter-spacing:.3px}}
.tag-ok{{background:#ecfdf5;color:#15803d}}
.tag-warn{{background:#fef3c7;color:#92400e}}
.tag-mild{{background:#eff6ff;color:#1d4ed8}}
.kpirow{{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin-bottom:22px}}
.kpi{{background:#fff;border:1px solid #e2e8f0;border-radius:14px;padding:16px 18px;
 box-shadow:0 1px 3px rgba(15,23,42,.04)}}
.kpi-l{{color:#64748b;font-size:11px;font-weight:600;letter-spacing:.6px;margin-bottom:8px}}
.kpi-v{{font-size:24px;font-weight:700;font-variant-numeric:tabular-nums;letter-spacing:-.5px}}
.kpi-s{{color:#94a3b8;font-size:11px;margin-top:3px}}
.note{{font-size:13px;line-height:1.85;color:#475569}}
.note strong{{color:#0f172a;font-weight:600}}
.note .warnline{{color:#92400e;background:#fffbeb;border-left:3px solid #f59e0b;
 padding:8px 12px;border-radius:6px;margin-top:10px;font-size:12px;line-height:1.6}}
.sum{{background:#0f172a;color:#fff;border-radius:20px;padding:28px 34px;
 display:flex;gap:20px;align-items:flex-start}}
.sum .ico{{font-size:24px;width:48px;height:48px;background:rgba(255,255,255,.08);
 border-radius:12px;display:flex;align-items:center;justify-content:center;flex-shrink:0}}
.sum .tx{{font-size:14px;line-height:1.85;color:#cbd5e1}}
.sum .tx strong{{color:#fff;font-weight:600}}
.ft{{text-align:center;color:#94a3b8;font-size:11px;margin-top:28px;letter-spacing:.7px}}
</style></head>
<body><div class="wrap">

<div class="hd">
  <h1>ETF 资金流向日报</h1>
  <div class="meta">{now:%Y.%m.%d} · 数据截至 {last['date'][5:]} 收盘
    <span class="src">Farside Investors</span></div>
</div>

<div class="card">
  <div class="eyebrow">近 7 日机构累计净流入 {win_tag(w7b)}{win_tag(w7e)}</div>
  <div class="headline">{head}</div>

  <div class="nums">
    <div>
      <div class="lb">BTC ETF</div>
      <div class="vl {color(w7b['total'])}">{fm(w7b['total'])}</div>
    </div>
    <div>
      <div class="lb">ETH ETF</div>
      <div class="vl {color(w7e['total'])}">{fm(w7e['total'])}</div>
    </div>
  </div>

  <div class="legend">
    <span><span class="dot" style="background:#16a34a"></span>BTC 日净流</span>
    <span><span class="dot" style="background:#34d399"></span>ETH 日净流</span>
    <span style="margin-left:auto;text-transform:none;letter-spacing:.2px;color:#94a3b8">
      绿=流入 · 红=流出 · 斜纹=未补全日</span>
  </div>
  {bars}
</div>

<div class="kpirow">
  {kpi('BTC 当日净流', fm(last['total']), f"{last['date'][5:]} {badge(last)}", color(last['total']))}
  {kpi('ETH 当日净流', fm(y_eth['total']) if y_eth else '—',
       f"{y_eth['date'][5:] if y_eth else ''} {badge(y_eth, 'ETH')}", color(y_eth['total']) if y_eth else '')}
  {kpi('BTC 30 日', fm(w30b['total']), f"{w30b['n']} 个交易日", color(w30b['total']))}
  {kpi('ETH 30 日', fm(w30e['total']), f"{w30e['n']} 个交易日", color(w30e['total']))}
</div>

<div class="grid2">
  <div class="card">
    <div class="lb2"><span class="dot" style="background:{ink(last['total'])}"></span>
      当日 BTC ETF · {last['date'][5:]} {badge(last)}</div>
    <div class="big {color(last['total'])}">{fm(last['total'])}</div>
    <div class="lb2" style="margin-bottom:10px">头号基金</div>
    <div class="chips" style="margin-bottom:14px"><span class="chip">{btc_lead}</span></div>
    <div class="lb2" style="margin-bottom:10px">各基金明细</div>
    <div class="chips">{chips(last, btc_names)}</div>
  </div>
  <div class="card">
    <div class="lb2"><span class="dot" style="background:{ink(y_eth['total']) if y_eth else ZERO}"></span>
      当日 ETH ETF · {y_eth['date'][5:] if y_eth else '—'} {badge(y_eth, 'ETH')}</div>
    <div class="big {color(y_eth['total']) if y_eth else ''}">{fm(y_eth['total']) if y_eth else '—'}</div>
    <div class="lb2" style="margin-bottom:10px">头号基金</div>
    <div class="chips" style="margin-bottom:14px"><span class="chip">{eth_lead}</span></div>
    <div class="lb2" style="margin-bottom:10px">各基金明细</div>
    <div class="chips">{chips(y_eth, eth_names)}</div>
  </div>
</div>

<div class="grid2">
  <div class="card">
    <div class="lb2">趋势判断</div>
    <div class="note">
      {btc_trend}<br>{eth_trend}
      {(f'<div class="warnline">⚠ {note_btc}</div>') if note_btc else ''}
      {(f'<div class="warnline">⚠ {note_eth}</div>') if note_eth else ''}
    </div>
  </div>
  <div class="card">
    <div class="lb2">市场温度</div>
    <div class="big" style="font-size:42px">BTC {fmt_price(a['px'].get('btc'))}</div>
    <div class="note">
      ETH {fmt_price(a['px'].get('eth'))}　·　恐慌贪婪 <strong>{fg if fg is not None else '—'}</strong>
      （{fg_band}）<br>
      <span style="color:#94a3b8;font-size:12px">价格口径 {a['px'].get('date', '—')} ·
      抓取失败时保留最近一次成功值</span>
    </div>
  </div>
</div>

<div class="sum">
  <div class="ico">💡</div>
  <div class="tx">
    7 日累计 <strong>BTC {fm(w7b['total'])}</strong>、<strong>ETH {fm(w7e['total'])}</strong>；
    30 日累计 BTC <strong>{fm(w30b['total'])}</strong>、ETH <strong>{fm(w30e['total'])}</strong>。
    当日 BTC <strong>{fm(last['total'])}</strong>（{btc_lead}），
    ETH <strong>{fm(y_eth['total']) if y_eth else '—'}</strong>（{eth_lead}）。
    <br>库内共 BTC {a['stats']['BTC']['days']} 个交易日、ETH {a['stats']['ETH']['days']} 个交易日。
  </div>
</div>

<div class="ft">ETF MONITOR · v3 · 仅供个人参考，不构成投资建议</div>
</div></body></html>'''


def render(conn, now=None, keep_html=True):
    """生成 HTML 并截图。返回 (html_path, png_path)。"""
    now = now or datetime.now()
    html = build_html(conn, now)
    ts = now.strftime('%Y%m%d_%H%M')
    html_path = OUT_DIR / f'etf_report_enhanced_{ts}.html'
    png_path = OUT_DIR / f'etf_report_enhanced_{ts}.png'
    html_path.write_text(html, encoding='utf-8')

    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(args=['--disable-features=ExternalProtocolDialog'])
        try:
            ctx = browser.new_context(viewport={'width': 1280, 'height': 900},
                                      device_scale_factor=2)
            page = ctx.new_page()
            page.goto(f'file://{html_path}', wait_until='load', timeout=15000)
            page.wait_for_timeout(250)
            page.screenshot(path=str(png_path), full_page=True)
        finally:
            browser.close()
    if not keep_html:
        html_path.unlink(missing_ok=True)
    return html_path, png_path


def main():
    import time
    t0 = time.perf_counter()
    conn = core.connect(readonly=True)
    try:
        html_path, png_path = render(conn)
    finally:
        conn.close()
    print(f'OK: {html_path}')
    print(f'OK: {png_path}')
    print(f'耗时 {time.perf_counter() - t0:.2f}s')


if __name__ == '__main__':
    sys.exit(main())