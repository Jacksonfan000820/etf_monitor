#!/usr/bin/env python3
"""生成 BTC/ETH 现货 ETF 资金流趋势看板（单文件 HTML，内嵌 ECharts + 数据，离线可用）。
数据源：etf_core（etf_flows.db 长表 flows / daily / prices）
复跑：python3 gen_dashboard.py  →  etf_trend_dashboard.html
"""
import json, datetime, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import etf_core as core

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'etf_trend_dashboard.html')
ECHARTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_vendor', 'echarts.min.js')
ECHARTS_URLS = (
    'https://unpkg.com/echarts@5.5.1/dist/echarts.min.js',
    'https://cdn.jsdelivr.net/npm/echarts@5.5.1/dist/echarts.min.js',
)

# ---- 数据：全部来自 etf_core 长表，ticker 即真实 ticker ----
conn = core.connect(readonly=True)
btc = core.load_series(conn, 'BTC')
eth = {d['date']: d for d in core.load_series(conn, 'ETH')}
conn.close()

# 按 BTC 的交易日对齐（ETH 早上线晚，早期没有 ETH 行）
rows = [(d['date'], d['total'], (eth.get(d['date']) or {}).get('total') or 0.0) for d in btc]

conn2 = core.connect(readonly=True)
prices = {r['date']: [r['btc_price'], r['eth_price'], r['fear_greed']]
          for r in conn2.execute('SELECT date,btc_price,eth_price,fear_greed FROM prices')}
conn2.close()


def week_key(d):
    dt = datetime.date.fromisoformat(d)
    return (dt - datetime.timedelta(days=dt.weekday())).isoformat()


def aggregate(level):
    agg = {}
    for d, b, e in rows:
        k = d if level == 'D' else (week_key(d) if level == 'W' else d[:7])
        a = agg.setdefault(k, [0.0, 0.0, 0])
        a[0] += b; a[1] += e; a[2] += 1
    ks = sorted(agg)
    return {'dates': ks, 'btc': [round(agg[k][0], 1) for k in ks],
            'eth': [round(agg[k][1], 1) for k in ks], 'days': [agg[k][2] for k in ks]}


def add_cum(d):
    cb, ce, sb, se = [], [], 0.0, 0.0
    for b, e in zip(d['btc'], d['eth']):
        sb += b; se += e; cb.append(round(sb, 1)); ce.append(round(se, 1))
    d['cum_btc'] = cb; d['cum_eth'] = ce
    return d


def ma(vals, n):
    out = []
    for i in range(len(vals)):
        w = vals[max(0, i - n + 1):i + 1]
        out.append(round(sum(w) / len(w), 1) if i >= n - 1 else None)
    return out


daily = add_cum(aggregate('D')); weekly = add_cum(aggregate('W')); monthly = add_cum(aggregate('M'))
daily['ma7'] = ma(daily['btc'], 7); daily['ma20'] = ma(daily['btc'], 20)
weekly['ma4'] = ma(weekly['btc'], 4); weekly['ma12'] = ma(weekly['btc'], 12)
def auto_phases(daily):
    """按自然月汇总，自动给每月贴一个标签（流入/流出/持平），不再硬编码日期。"""
    agg = {}
    for d, b, _e in rows:
        m = d[:7]
        a = agg.setdefault(m, [0.0, 0])
        a[0] += b
        a[1] += 1
    out = []
    for m in sorted(agg):
        total, ndays = agg[m]
        daily_avg = total / ndays if ndays else 0
        if daily_avg > 40:
            label, clr = '强势流入', '#3fbf7f'
        elif daily_avg > 0:
            label, clr = '温和流入', '#8bc98b'
        elif daily_avg > -40:
            label, clr = '温和流出', '#c98b8b'
        else:
            label, clr = '明显流出', '#ff6b6b'
        y, mo = m.split('-')
        last_day = max(d for d, _b, _e in rows if d[:7] == m)[8:]
        out.append([f'{m}-01', f'{m}-{last_day}', f'{y[2:]}年{int(mo)}月 {label}', clr])
    return out


phases = auto_phases(daily)

px_dates = sorted(prices)

data = {
    'updated': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
    'lastTrade': rows[-1][0], 'nDays': len(rows),
    'daily': daily, 'weekly': weekly, 'monthly': monthly,
    'prices': {'dates': px_dates, 'btc': [prices[d][0] for d in px_dates],
               'eth': [prices[d][1] for d in px_dates], 'fg': [prices[d][2] for d in px_dates]},
    'phases': phases,
}



if not os.path.exists(ECHARTS):
    # 下载 echarts：本机 urllib 直连 jsdelivr 会 SSL 失败，改用 curl_cffi 多源兜底
    os.makedirs(os.path.dirname(ECHARTS), exist_ok=True)
    from curl_cffi import requests as _cf
    for _url in ECHARTS_URLS:
        try:
            _r = _cf.get(_url, impersonate='chrome131', timeout=30)
            if _r.status_code == 200 and len(_r.text) > 200_000:
                open(ECHARTS, 'w', encoding='utf-8').write(_r.text)
                print(f'下载 echarts → {ECHARTS} ({len(_r.text)} B)')
                break
        except Exception as _e:  # noqa: BLE001
            print(f'  echarts 源失败 {_url}: {type(_e).__name__}')
    else:
        raise SystemExit('echarts 下载失败，趋势看板无法生成（把 echarts.min.js 放进 _vendor/ 即可）')

echarts_src = open(ECHARTS, encoding='utf-8').read()
payload = json.dumps(data, ensure_ascii=False)

HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>BTC / ETH 现货 ETF 资金流 · 趋势看板</title>
<style>
:root{
  --bg:#070a11; --card:rgba(255,255,255,.035); --card2:rgba(255,255,255,.05);
  --bd:rgba(255,255,255,.08); --tx:#e9eef5; --dim:#8b97a8; --dim2:#5d6b7d;
  --up:#3fbf7f; --dn:#ff6b6b; --btc:#f7931a; --eth:#8c8cff; --acc:#58a6ff; --gold:#f0c674;
}
*{margin:0;padding:0;box-sizing:border-box}
body{
  background:
    radial-gradient(1200px 600px at 12% -10%, rgba(247,147,26,.10), transparent 60%),
    radial-gradient(900px 500px at 90% 0%, rgba(140,140,255,.10), transparent 55%),
    var(--bg);
  color:var(--tx);font:14px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
  padding:26px 22px 48px;min-height:100vh;-webkit-font-smoothing:antialiased;
}
.wrap{max-width:1280px;margin:0 auto}

/* header */
header{display:flex;align-items:flex-end;justify-content:space-between;gap:18px;flex-wrap:wrap;margin-bottom:20px}
.brand{display:flex;align-items:center;gap:12px}
.logo{width:38px;height:38px;border-radius:11px;display:grid;place-items:center;font-size:19px;font-weight:800;
  background:linear-gradient(145deg,#f7931a,#ffb84d);color:#1a1205;box-shadow:0 6px 18px rgba(247,147,26,.35)}
h1{font-size:19px;font-weight:700;letter-spacing:.2px}
.sub{font-size:12px;color:var(--dim);margin-top:1px}
.pill{display:inline-flex;align-items:center;gap:6px;background:var(--card);border:1px solid var(--bd);
  border-radius:999px;padding:6px 13px;font-size:12px;color:var(--dim)}
.dot{width:7px;height:7px;border-radius:50%;background:var(--up);box-shadow:0 0 8px var(--up)}

/* kpi */
.kpis{display:grid;grid-template-columns:repeat(5,1fr);gap:12px;margin-bottom:16px}
@media(max-width:1080px){.kpis{grid-template-columns:repeat(2,1fr)}}
.kpi{background:var(--card);border:1px solid var(--bd);border-radius:14px;padding:13px 15px 10px;
  position:relative;overflow:hidden;backdrop-filter:blur(6px)}
.kpi::after{content:"";position:absolute;inset:0 0 auto 0;height:1px;
  background:linear-gradient(90deg,transparent,rgba(255,255,255,.14),transparent)}
.kpi .l{font-size:11px;color:var(--dim2);letter-spacing:.4px}
.kpi .v{font-size:22px;font-weight:700;font-variant-numeric:tabular-nums;line-height:1.25;margin-top:2px}
.kpi .s{font-size:11.5px;color:var(--dim);margin-top:1px}
.spark{margin-top:7px;height:26px}
.pos{color:var(--up)}.neg{color:var(--dn)}.neu{color:var(--tx)}

/* panels */
.panel{background:var(--card);border:1px solid var(--bd);border-radius:16px;padding:16px 18px 14px;margin-bottom:16px}
.ph{display:flex;align-items:center;gap:10px;margin-bottom:10px;flex-wrap:wrap}
.ph h2{font-size:14.5px;font-weight:650;letter-spacing:.3px}
.ph .hint{font-size:11.5px;color:var(--dim2)}
.seg{display:flex;background:rgba(255,255,255,.05);border:1px solid var(--bd);border-radius:10px;padding:3px;margin-left:auto}
.seg button{background:transparent;border:0;color:var(--dim);font-size:12px;padding:5px 16px;border-radius:8px;
  cursor:pointer;transition:.18s;font-weight:600}
.seg button.on{background:linear-gradient(145deg,#58a6ff,#3b82f6);color:#fff;box-shadow:0 3px 10px rgba(88,166,255,.3)}
.chart{width:100%;height:460px}
.chart.sm{height:250px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:16px}
@media(max-width:1080px){.grid2{grid-template-columns:1fr}}

/* stats strip */
.stats{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:16px}
.stat{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:8px 14px;font-size:12px;color:var(--dim)}
.stat b{color:var(--tx);font-size:14px;font-variant-numeric:tabular-nums}

/* month table */
table{width:100%;border-collapse:collapse;font-size:12.5px}
th,td{padding:8px 6px;text-align:right;border-bottom:1px solid rgba(255,255,255,.05)}
th{color:var(--dim2);font-weight:500;font-size:11.5px}
th:first-child,td:first-child{text-align:left}
td.bar{position:relative}
td.bar .bg{position:absolute;left:0;top:50%;transform:translateY(-50%);height:16px;border-radius:3px;opacity:.22}
td.bar span{position:relative;font-variant-numeric:tabular-nums}
footer{text-align:center;color:var(--dim2);font-size:11px;margin-top:22px}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <div class="logo">₿</div>
      <div>
        <h1>BTC / ETH 现货 ETF 资金流 · 趋势看板</h1>
        <div class="sub">Farside Investors 数据 · 日 / 周 / 月 三档结构</div>
      </div>
    </div>
    <div class="pill"><span class="dot"></span><span id="meta"></span></div>
  </header>

  <div class="kpis" id="kpis"></div>
  <div class="stats" id="stats"></div>

  <div class="panel">
    <div class="ph">
      <h2>净流入趋势</h2>
      <span class="hint">柱=净流（左轴 $M） · 蓝线=均线 · 绿面=累计净流（右轴） · 顶部色带=阶段</span>
      <div class="seg" id="seg">
        <button data-l="D" class="on">日</button>
        <button data-l="W">周</button>
        <button data-l="M">月</button>
      </div>
    </div>
    <div id="main" class="chart"></div>
  </div>

  <div class="grid2">
    <div class="panel">
      <div class="ph"><h2>价格 与 情绪</h2><span class="hint">BTC / ETH 价格 · 恐慌贪婪指数</span></div>
      <div id="px" class="chart sm"></div>
    </div>
    <div class="panel">
      <div class="ph"><h2>阶段结构</h2><span class="hint">按关键转折分段统计</span></div>
      <div id="phases" style="margin-top:4px"></div>
    </div>
  </div>

  <div class="panel">
    <div class="ph"><h2>月度汇总</h2><span class="hint">条形长度按绝对值比例</span></div>
    <div id="mtbl"></div>
  </div>

  <footer>单位：百万美元（$M） · 数据源 Farside Investors · 由 WorkBuddy 每日自动抓取并生成</footer>
</div>

<script>__ECHARTS__</script>
<script>
const D = __DATA__;
const $ = s => document.querySelector(s);
const fmt = v => (v > 0 ? '+' : '') + v.toLocaleString('en-US',{maximumFractionDigits:1});
const cls = v => v > 0 ? 'pos' : (v < 0 ? 'neg' : 'neu');
const sum = a => a.reduce((x,y) => x+y, 0);
const d = D.daily, n = d.btc.length, L = n - 1;

$('#meta').textContent = `数据截至美东 ${D.lastTrade} · ${D.nDays} 个交易日 · 更新于 ${D.updated}`;

/* ---------- 迷你走势图（SVG） ---------- */
function spark(arr, color){
  const mx = Math.max(...arr.map(Math.abs)) || 1, w = 120, h = 26;
  const bw = w / arr.length;
  let s = '';
  arr.forEach((v,i) => {
    const bh = Math.max(1.2, Math.abs(v)/mx*(h-4));
    const y = v >= 0 ? (h/2 - bh) : h/2;
    s += `<rect x="${(i*bw).toFixed(1)}" y="${y.toFixed(1)}" width="${(bw*0.62).toFixed(1)}" height="${bh.toFixed(1)}" rx="1" fill="${v>=0?color:'#ff6b6b'}" opacity="${0.35+0.65*Math.abs(v)/mx}"/>`;
  });
  return `<svg class="spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" width="100%" height="${h}">${s}</svg>`;
}

/* ---------- KPI ---------- */
(function(){
  const w7 = d.btc.slice(-7), w30 = d.btc.slice(-30), px = D.prices;
  const pLast = px.btc[px.btc.length-1], fg = px.fg[px.fg.length-1];
  const prev = px.btc[px.btc.length-2] || pLast;
  const chg = (pLast - prev) / prev * 100;
  const cards = [
    ['最新交易日 ' + d.dates[L].slice(5), fmt(d.btc[L]), 'ETH ' + fmt(d.eth[L]), cls(d.btc[L]), spark(d.btc.slice(-14), '#f7931a')],
    ['近 7 日', fmt(sum(w7)), '日均 ' + fmt(sum(w7)/w7.length), cls(sum(w7)), spark(w7, '#3fbf7f')],
    ['近 30 日', fmt(sum(w30)), '日均 ' + fmt(sum(w30)/w30.length), cls(sum(w30)), spark(w30, '#3fbf7f')],
    ['累计净流', fmt(d.cum_btc[L]), 'ETH ' + fmt(d.cum_eth[L]), cls(d.cum_btc[L]), spark(d.cum_btc.slice(-14), '#3fbf7f')],
    ['BTC 价格', '$' + pLast.toLocaleString(), (chg>=0?'▲ ':'▼ ') + Math.abs(chg).toFixed(2) + '% · FG ' + fg, chg>=0?'pos':'neg', spark(px.btc.slice(-14).map(v=>v-Math.min(...px.btc)), '#f0c674')],
  ];
  $('#kpis').innerHTML = cards.map(c =>
    `<div class="kpi"><div class="l">${c[0]}</div><div class="v ${c[3]}">${c[1]}</div><div class="s">${c[2]}</div>${c[4]}</div>`).join('');
})();

/* ---------- 统计条 ---------- */
(function(){
  let streak = 0;
  for(let i=L;i>=0;i--){ if(d.btc[i]>0) streak++; else break; }
  const maxIn = Math.max(...d.btc), maxOut = Math.min(...d.btc);
  const posDays = d.btc.filter(v=>v>0).length;
  const items = [
    ['连续净流入', streak + ' 天', streak>0?'pos':'neu'],
    ['最大单日流入', fmt(maxIn), 'pos'],
    ['最大单日流出', fmt(maxOut), 'neg'],
    ['流入天数占比', (posDays/n*100).toFixed(0) + '%', posDays/n>0.5?'pos':'neg'],
    ['全库交易日', n + ' 天', 'neu'],
    ['近 7 日 ETH', fmt(sum(d.eth.slice(-7))), cls(sum(d.eth.slice(-7)))],
  ];
  $('#stats').innerHTML = items.map(i =>
    `<div class="stat">${i[0]} <b class="${i[2]}">${i[1]}</b></div>`).join('');
})();

/* ---------- 主图 ---------- */
const grad = (a,b) => new echarts.graphic.LinearGradient(0,0,0,1,[{offset:0,color:a},{offset:1,color:b}]);
const chart = echarts.init($('#main'));
const phaseArea = D.phases.map(p => ([
  {xAxis:p[0], itemStyle:{color: p[3] === '#3fbf7f' ? 'rgba(63,191,127,.07)' : (p[3]==='#ff6b6b' ? 'rgba(255,107,107,.07)' : 'rgba(255,255,255,.03)')},
   label:{show:true, formatter:p[2], position:'insideTop', color:p[3], fontSize:11, fontWeight:600, distance:6}},
  {xAxis:p[1]}
]));
const AX = {axisLine:{lineStyle:{color:'rgba(255,255,255,.12)'}}, axisLabel:{color:'#8b97a8',fontSize:11},
  nameTextStyle:{color:'#5d6b7d',fontSize:11}, splitLine:{lineStyle:{color:'rgba(255,255,255,.045)'}}};
const TT = {backgroundColor:'rgba(20,26,36,.96)', borderColor:'rgba(255,255,255,.12)', borderWidth:1,
  padding:[9,12], textStyle:{color:'#e9eef5',fontSize:12},
  extraCssText:'border-radius:10px;box-shadow:0 8px 24px rgba(0,0,0,.45);backdrop-filter:blur(8px)'};

function render(level){
  const s = D[{D:'daily',W:'weekly',M:'monthly'}[level]];
  const isD = level === 'D';
  const mas = isD ? [['MA7','ma7','solid'],['MA20','ma20','dashed']]
            : level === 'W' ? [['MA4','ma4','solid'],['MA12','ma12','dashed']] : [];
  chart.setOption({
    backgroundColor:'transparent', animationDuration:520,
    tooltip:Object.assign({trigger:'axis', axisPointer:{type:'shadow',
      shadowStyle:{color:'rgba(255,255,255,.04)'}},
      formatter:ps=>{
        let t = `<div style="font-weight:600;margin-bottom:4px">${ps[0].axisValue}${s.days?`（${s.days[ps[0].dataIndex]} 个交易日）`:''}</div>`;
        ps.forEach(p=>{ if(p.value==null) return;
          t += `<div style="display:flex;justify-content:space-between;gap:18px"><span>${p.marker}${p.seriesName}</span><b>${fmt(p.value)}</b></div>`; });
        return t;
      }}, TT),
    legend:{top:0, right:0, textStyle:{color:'#8b97a8',fontSize:11.5}, itemWidth:14, itemHeight:8, itemGap:14},
    grid:{left:58, right:62, top:44, bottom:58},
    xAxis:Object.assign({type:'category', data:s.dates, boundaryGap:true,
      axisLabel:{formatter:v=>v.slice(2).replace('-','/'), color:'#8b97a8', fontSize:11}}, AX, {splitLine:{show:false}}),
    yAxis:[
      Object.assign({type:'value', name:'净流 $M'}, AX),
      Object.assign({type:'value', name:'累计 $M', splitLine:{show:false}}, AX)
    ],
    dataZoom:[{type:'inside', throttle:40},
      {type:'slider', height:16, bottom:12, borderColor:'transparent',
       backgroundColor:'rgba(255,255,255,.04)', fillerColor:'rgba(88,166,255,.16)',
       handleStyle:{color:'#58a6ff', borderColor:'#58a6ff'}, moveHandleSize:0,
       textStyle:{color:'#5d6b7d', fontSize:10}}],
    series:[
      {name:'BTC 净流', type:'bar', data:s.btc, barMaxWidth:isD?10:28, barGap:'12%',
        itemStyle:{borderRadius:[2,2,0,0], color:p=>p.value>=0?grad('#ffb456','#e07f0c'):grad('#ff7b7b','#c93b3b')},
        markArea:{silent:true, data:phaseArea}},
      {name:'ETH 净流', type:'bar', data:s.eth, barMaxWidth:isD?10:28,
        itemStyle:{borderRadius:[2,2,0,0], color:p=>p.value>=0?grad('#a5a5ff','#6f6fd8'):grad('#8f8fb8','#4a4a6a')}},
      ...mas.map(([nm,key,ty])=>({name:nm, type:'line', data:s[key], smooth:true, symbol:'none', z:6,
        lineStyle:{width:1.6, color:'#58a6ff', type:ty, shadowBlur:8, shadowColor:'rgba(88,166,255,.5)'}})),
      {name:'BTC 累计净流', type:'line', yAxisIndex:1, data:s.cum_btc, smooth:true, symbol:'none', z:5,
        lineStyle:{width:2.2, color:'#3fbf7f', shadowBlur:10, shadowColor:'rgba(63,191,127,.5)'},
        areaStyle:{color:new echarts.graphic.LinearGradient(0,0,0,1,[
          {offset:0,color:'rgba(63,191,127,.28)'},{offset:1,color:'rgba(63,191,127,0)'}])}},
    ]
  }, true);
}

/* ---------- 价格 / 情绪 ---------- */
(function(){
  const p = D.prices;
  echarts.init($('#px')).setOption({
    backgroundColor:'transparent',
    tooltip:Object.assign({trigger:'axis'}, TT),
    legend:{top:0, right:0, textStyle:{color:'#8b97a8',fontSize:11.5}, itemWidth:14, itemHeight:8},
    grid:{left:62, right:52, top:36, bottom:26},
    xAxis:Object.assign({type:'category', data:p.dates, boundaryGap:false,
      axisLabel:{formatter:v=>v.slice(5).replace('-','/'), color:'#8b97a8', fontSize:10}}, AX, {splitLine:{show:false}}),
    yAxis:[
      Object.assign({type:'value', scale:true, axisLabel:{formatter:v=>'$'+(v/1000).toFixed(0)+'k', color:'#8b97a8', fontSize:11}}, AX),
      Object.assign({type:'value', min:0, max:100, splitLine:{show:false},
        axisLabel:{formatter:'{value}', color:'#8b97a8', fontSize:11}}, AX)
    ],
    series:[
      {name:'BTC 价格', type:'line', data:p.btc, smooth:true, symbol:'circle', symbolSize:4,
        lineStyle:{width:2.2, color:'#f0c674', shadowBlur:8, shadowColor:'rgba(240,198,116,.45)'},
        itemStyle:{color:'#f0c674'},
        areaStyle:{color:new echarts.graphic.LinearGradient(0,0,0,1,[
          {offset:0,color:'rgba(240,198,116,.18)'},{offset:1,color:'rgba(240,198,116,0)'}])}},
      {name:'ETH 价格', type:'line', data:p.eth, smooth:true, symbol:'none',
        lineStyle:{width:1.3, color:'#8c8cff', type:'dashed'}},
      {name:'恐慌贪婪', type:'line', yAxisIndex:1, data:p.fg, smooth:true, symbol:'none',
        lineStyle:{width:1.3, color:'#3fbf7f', type:'dotted'},
        markLine:{silent:true, symbol:'none',
          data:[{yAxis:50, lineStyle:{color:'rgba(255,255,255,.25)', type:'dashed'},
                 label:{formatter:'中性 50', color:'#5d6b7d', fontSize:10}}]}}
    ]
  });
})();

/* ---------- 阶段结构 ---------- */
(function(){
  const idx = {}; d.dates.forEach((x,i)=>idx[x]=i);
  const rowsHtml = D.phases.map(p=>{
    const a = idx[p[0]] ?? 0, b = idx[p[1]] ?? (n-1);
    const seg = d.btc.slice(a, b+1);
    const tot = sum(seg), days = seg.length;
    const mx = Math.max(...D.phases.map(pp=>{
      const aa = idx[pp[0]] ?? 0, bb = idx[pp[1]] ?? (n-1);
      return Math.abs(sum(d.btc.slice(aa, bb+1)));
    })) || 1;
    const w = Math.abs(tot)/mx*100;
    return `<tr>
      <td><span style="color:${p[3]};font-weight:600">${p[2]}</span> <span style="color:var(--dim2);font-size:11px">${p[0].slice(5)}→${p[1].slice(5)}</span></td>
      <td>${days}</td>
      <td class="bar"><div class="bg" style="width:${w}%;background:${tot>=0?'#3fbf7f':'#ff6b6b'}"></div><span class="${cls(tot)}">${fmt(tot)}</span></td>
      <td class="${cls(tot)}">${fmt(tot/days)}</td></tr>`;
  }).join('');
  $('#phases').innerHTML = `<table><thead><tr><th>阶段</th><th>交易日</th><th>净流 $M</th><th>日均</th></tr></thead><tbody>${rowsHtml}</tbody></table>
    <div style="color:var(--dim2);font-size:11.5px;margin-top:8px">6 月失血 −3.1B → 7 月筑底 → 8 月下半爆发 +3.1B → 9 月上半回吐 → <b style="color:var(--up)">9/17 起加速（三个月最强段）</b>。资金回流以 BTC 为主，ETH 9 月日均仅为 8 月的一半。</div>`;
})();

/* ---------- 月度汇总 ---------- */
(function(){
  const m = D.monthly, mx = Math.max(...m.btc.map(Math.abs)) || 1;
  const body = m.dates.map((k,i)=>{
    const w = Math.abs(m.btc[i])/mx*100;
    return `<tr><td>${k.replace('-','年')}月 <span style="color:var(--dim2);font-size:11px">${m.days[i]}日</span></td>
      <td class="bar"><div class="bg" style="width:${w}%;background:${m.btc[i]>=0?'#f7931a':'#ff6b6b'}"></div><span class="${cls(m.btc[i])}">${fmt(m.btc[i])}</span></td>
      <td class="${cls(m.btc[i])}">${fmt(m.btc[i]/m.days[i])}</td>
      <td class="${cls(m.eth[i])}">${fmt(m.eth[i])}</td>
      <td class="${cls(m.eth[i])}">${fmt(m.eth[i]/m.days[i])}</td></tr>`;
  }).join('');
  $('#mtbl').innerHTML = `<table><thead><tr><th>月份</th><th>BTC 净流</th><th>BTC 日均</th><th>ETH 净流</th><th>ETH 日均</th></tr></thead><tbody>${body}</tbody></table>`;
})();

/* ---------- 交互 ---------- */
document.querySelectorAll('#seg button').forEach(b=>b.addEventListener('click',()=>{
  document.querySelectorAll('#seg button').forEach(x=>x.classList.remove('on'));
  b.classList.add('on'); render(b.dataset.l);
}));
render('D');
window.addEventListener('resize',()=>chart.resize());
</script>
</body>
</html>
"""

html = HTML.replace('__ECHARTS__', echarts_src).replace('__DATA__', payload)
open(OUT, 'w', encoding='utf-8').write(html)
print('written', OUT, '%.2f MB' % (os.path.getsize(OUT) / 1e6))
