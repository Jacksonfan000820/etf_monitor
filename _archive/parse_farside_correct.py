#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按 Farside 真实表头解析原始 HTML（绕开 etf_db.py 的历史列错位），
   输出正确标签的明细 + 写入 DB（total 保证正确）。"""
import re, sys, json, sqlite3
from datetime import datetime

DB = '/Users/a1/Documents/ai+探索/ETF监控/etf_flows.db'

BTC_HDR = ['IBIT','FBTC','BITB','ARKB','BTCO','EZBC','BRRR','HODL','BTCW','MSBT','GBTC','BTC']
ETH_HDR = ['ETHA','ETHB','FETH','ETHW','TETH','ETHV','QETH','EZET','MSSE','ETHE','ETH']

MON = {m:i+1 for i,m in enumerate(['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'])}
DATE_RE = re.compile(r'^(\d{1,2})\s*(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s*(\d{4})$')

def clean(s):
    s = re.sub(r'<[^>]+>', '', s)
    s = s.replace('&nbsp;', '').replace('&#160;', ' ').replace(',', '').replace('$', '').strip()
    return s

def num(s):
    if s in ('', '-', 'NA', 'N/A'):
        return None            # None = 未报（dash）
    if s.startswith('(') and s.endswith(')'):
        try: return -float(s[1:-1])
        except: return None
    try: return float(s)
    except: return None

def parse(path, hdr):
    html = open(path, encoding='utf-8', errors='ignore').read()
    trs = re.findall(r'<tr[^>]*>(.*?)</tr>', html, re.S)
    out = []
    for tr in trs:
        cells = [clean(c) for c in re.findall(r'<td[^>]*>(.*?)</td>', tr, re.S)]
        if not cells: continue
        m = DATE_RE.match(cells[0])
        if not m: continue
        vals = cells[1:]
        if len(vals) < len(hdr) + 1:   # 需 12/11 基金 + total
            continue
        rec = {'date': f'{m.group(3)}-{MON[m.group(2)]:02d}-{int(m.group(1)):02d}', 'raw': cells[0]}
        flows, dash = {}, 0
        for i, name in enumerate(hdr):
            v = num(vals[i])
            if v is None:
                dash += 1; flows[name] = 0.0
            else:
                flows[name] = v
        total = num(vals[len(hdr)])
        ssum = round(sum(flows.values()), 1)
        rec.update({'flows': flows, 'total': total, 'dash': dash, 'sum': ssum,
                    'match': (total is not None and abs(ssum - total) < 0.15)})
        out.append(rec)
    out.sort(key=lambda x: x['date'])
    return out

def main():
    btc = parse('/tmp/farside_btc.html', BTC_HDR)
    eth = parse('/tmp/farside_eth.html', ETH_HDR)
    print(f'BTC rows={len(btc)}  ETH rows={len(eth)}')
    print('\n=== BTC 最近 8 行 ===')
    for r in btc[-8:]:
        print(f"{r['date']} total={r['total']:>9} sum={r['sum']:>9} dash={r['dash']} match={r['match']}")
    print('\n=== ETH 最近 8 行 ===')
    for r in eth[-8:]:
        print(f"{r['date']} total={r['total']:>9} sum={r['sum']:>9} dash={r['dash']} match={r['match']}")

    # 校验：逐格核对
    bad = [r['date'] for r in btc[-12:] if not r['match']] + [r['date'] for r in eth[-12:] if not r['match']]
    print('\n12行校验不一致:', bad if bad else '无（全部零误差）')

    json.dump({'btc': btc, 'eth': eth}, open('/tmp/farside_parsed.json','w'), ensure_ascii=False)

    # 写入 DB（BTC 用真实列；DEFI 表已无该基金，置 0）
    conn = sqlite3.connect(DB); c = conn.cursor(); now = datetime.now().isoformat()
    for r in btc:
        f = r['flows']
        c.execute('''INSERT OR REPLACE INTO btc_flows
          (date,IBIT,FBTC,BTCW,BITB,ARKB,BTCO,EZBC,BRRR,HODL,GBTC,BTC,MSBT,DEFI,total,fetched_at)
          VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
          (r['date'], f['IBIT'], f['FBTC'], f['BTCW'], f['BITB'], f['ARKB'], f['BTCO'],
           f['EZBC'], f['BRRR'], f['HODL'], f['GBTC'], f['BTC'], f['MSBT'], 0.0, r['total'], now))
    for r in eth:
        f = r['flows']
        c.execute('''INSERT OR REPLACE INTO eth_flows
          (date,ETHA,ETHB,FETH,ETHW,TETH,ETHV,QETH,EZET,ETHE,ETH,MSSE,total,fetched_at)
          VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
          (r['date'], f['ETHA'], f['ETHB'], f['FETH'], f['ETHW'], f['TETH'], f['ETHV'],
           f['QETH'], f['EZET'], f['ETHE'], f['ETH'], f['MSSE'], r['total'], now))
    conn.commit()
    print('DB 已更新，BTC', c.execute('SELECT COUNT(*) FROM btc_flows').fetchone()[0],
          '/ ETH', c.execute('SELECT COUNT(*) FROM eth_flows').fetchone()[0])
    conn.close()

if __name__ == '__main__':
    main()
