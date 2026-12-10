#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抓 Farside 原始 HTML（BTC/ETH）到 /tmp，curl_cffi + chrome131 指纹 + 重试。
Farside 已上 Cloudflare：curl / playwright 直访会被拦（页面标题 Just a moment...），
必须用 curl_cffi impersonate；首抓常被拦，需 sleep 后重试（单次失败不代表封 IP）。"""
import sys, time
from curl_cffi import requests

UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')
TARGETS = [('https://farside.co.uk/btc/', '/tmp/farside_btc.html'),
           ('https://farside.co.uk/eth/', '/tmp/farside_eth.html')]

ok_all = True
for url, out in TARGETS:
    ok = False
    for i in range(1, 7):
        try:
            r = requests.get(url, impersonate='chrome131', headers={'User-Agent': UA},
                             timeout=45)
            html = r.text
            if r.status_code == 200 and 'Just a moment' not in html and 'ETF' in html:
                open(out, 'w', encoding='utf-8').write(html)
                print(f'OK {url} -> {out} ({len(html)} bytes, try {i})')
                ok = True
                break
            print(f'  重试 {i}: {url} status={r.status_code} '
                  f'cf={"Just a moment" in html}')
        except Exception as e:
            print(f'  重试 {i}: {url} err={type(e).__name__}: {e}')
        time.sleep(8)
    if not ok:
        print(f'FAIL {url}')
        ok_all = False

sys.exit(0 if ok_all else 1)
