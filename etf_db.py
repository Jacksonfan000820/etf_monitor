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
from __future__ import annotations

import argparse
import json
import sys

import etf_core as core


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='BTC/ETH 现货 ETF 资金流向监控')
    parser.add_argument('--fetch', action='store_true', help='只抓数入库')
    parser.add_argument('--report', action='store_true', help='只出报告（不联网）')
    parser.add_argument('--json', action='store_true', help='输出机读摘要')
    parser.add_argument('--quiet', action='store_true', help='不打印过程')
    args = parser.parse_args(argv)

    # 两个都不指定 = 全流程
    do_fetch = args.fetch or not args.report
    do_report = args.report or not args.fetch

    result: dict = {}
    verbose = not (args.json or args.quiet)

    if do_fetch:
        result.update(core.sync(verbose=verbose))

    if do_report:
        import enhanced_etf_report as report

        conn = core.connect(readonly=True)
        try:
            html_path, png_path = report.render(conn)
        finally:
            conn.close()
        result['html'] = str(html_path)
        result['png'] = str(png_path) if png_path else None
        if verbose:
            print(f'  📸 {png_path or "(截图失败，HTML 已生成: " + str(html_path) + ")"}')

    if args.json:
        print(json.dumps(_summary(result), ensure_ascii=False, indent=2))
    return 0


def _summary(result: dict) -> dict:
    """把内部统计压成机读摘要 —— 只放下游真正要用的字段。"""
    out: dict = {}
    for asset in core.ASSETS:
        if asset in result:
            out[asset] = {
                'rows': result[asset]['rows'],
                'latest': result[asset]['latest'],
                'tickers': len(result[asset]['tickers']),
                'warnings': result[asset]['warnings'],
            }
    if 'prices' in result:
        out['prices'] = result['prices']
    for key in ('html', 'png', 'elapsed_fetch', 'elapsed_total', 'migrated'):
        if key in result:
            out[key] = result[key]
    return out


if __name__ == '__main__':
    sys.exit(main())