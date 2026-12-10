#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ETF 资金流向抓数入口（唯一入口）

    /usr/bin/python3 etf_db.py            # 抓全量 → 入库 → 出报告截图
    /usr/bin/python3 etf_db.py --fetch    # 只抓数入库，不出图（巡检/补录用）
    /usr/bin/python3 etf_db.py --report   # 只用现有库出图，不联网
    /usr/bin/python3 etf_db.py --json     # 上面结果以 JSON 输出，供自动化解析

旧的宽表实现（btc_flows / eth_flows，列名按位置硬编码、与 Farside 表头错位，
且把未报送 '-' 写成 0.0）已于 v3 废弃。历史数据从 Farside 全量页重建，
旧表保留为 *_legacy 备查。数据层见 etf_core.py。
"""
import json
import sys

import etf_core as core


def main(argv: list[str]) -> int:
    as_json = '--json' in argv
    fetch_only = '--fetch' in argv
    report_only = '--report' in argv

    stats = {}
    if not report_only:
        if not as_json:
            print('抓取 Farside 全量历史 ...')
        stats.update(core.sync(verbose=not as_json))

    if not fetch_only:
        conn = core.connect(readonly=True)
        try:
            import enhanced_etf_report as report
            html_path, png_path = report.render(conn)
        finally:
            conn.close()
        stats['html'] = str(html_path)
        stats['png'] = str(png_path)
        if not as_json:
            print(f'  报告: {html_path}')
            print(f'  截图: {png_path}')

    if as_json:
        print(json.dumps(stats, ensure_ascii=False, indent=2, default=str))

    # 抓数失败时以非零退出，便于巡检判断
    for asset in ('BTC', 'ETH'):
        if stats.get(asset) and not stats[asset].get('rows'):
            print(f'ERROR: {asset} 没有抓到任何数据', file=sys.stderr)
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))