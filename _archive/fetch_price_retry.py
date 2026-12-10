#!/usr/bin/env python3
"""临时重试价格抓取：多源 fallback，成功后写回 prices 表"""
import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from datetime import datetime
from curl_cffi import requests
import etf_db

btc = eth = None
s = requests.Session()
s.headers.update({'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36'})

sources = [
    ('coinbase', 'https://api.coinbase.com/v2/prices/BTC-USD/spot', 'https://api.coinbase.com/v2/prices/ETH-USD/spot'),
    ('kraken', 'https://api.kraken.com/0/public/Ticker?pair=XBTUSD', 'https://api.kraken.com/0/public/Ticker?pair=ETHUSD'),
]
for name, burl, eurl in sources:
    try:
        rb = s.get(burl, impersonate='chrome131', timeout=15)
        re_ = s.get(eurl, impersonate='chrome131', timeout=15)
        if name == 'coinbase':
            btc = float(rb.json()['data']['amount'])
            eth = float(re_.json()['data']['amount'])
        elif name == 'kraken':
            bd = rb.json()['result']; ed = re_.json()['result']
            btc = float(list(bd.values())[0]['c'][0])
            eth = float(list(ed.values())[0]['c'][0])
        print(name, 'OK: btc=', btc, 'eth=', eth)
        break
    except Exception as e:
        print(name, 'fail:', e)
        time.sleep(1)

fg = 25
if btc and eth:
    today = datetime.now().strftime('%Y-%m-%d')
    etf_db.upsert_price(today, btc, eth, fg)
    print('saved:', today, btc, eth, fg)
else:
    print('ALL SOURCES FAILED')
