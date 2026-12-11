#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ETF 资金流向抓数入口（唯一入口）

    /usr/bin/python3 etf_db.py            # 抓全量 → 入库 → 导 CSV 快照（默认）
    /usr/bin/python3 etf_db.py --report   # 只用现有库出图（不联网，可选功能）
    /usr/bin/python3 etf_db.py --import   # 从 data/*.csv 回灌库（不联网，CI 用）
    /usr/bin/python3 etf_db.py --json     # 上面结果以 JSON 输出，供自动化解析

**默认只抓数、不出图**（2026-12-11 主人定）。日报截图改为显式 `--report` 才产生，
因为数据的长期价值在库和 CSV 里，图片是一次性消费。

数据真相源是 `data/*.csv`（纯文本、可 diff、可提交 Git），本地 `etf_flows.db`
只是查询用的缓存。每次抓完自动导出 CSV，CI 里也可以从 CSV 反向建库。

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
    parser.add_argument('--fetch', action='store_true', help='抓数入库并导 CSV（默认行为）')
    parser.add_argument('--report', action='store_true', help='只用现有库出图（不联网）')
    parser.add_argument('--import', dest='do_import', action='store_true',
                        help='从 data/*.csv 回灌数据库（不联网）')
    parser.add_argument('--no-snapshot', action='store_true', help='抓数后不导 CSV')
    parser.add_argument('--json', action='store_true', help='输出机读摘要')
    parser.add_argument('--quiet', action='store_true', help='不打印过程')
    args = parser.parse_args(argv)

    verbose = not (args.json or args.quiet)
    result: dict = {}

    if args.do_import:
        conn = core.connect()
        try:
            result['imported'] = core.import_csv(conn)
        finally:
            conn.close()
        if verbose:
            for table, rows in result['imported'].items():
                print(f'  {table}: 回灌 {rows} 行')
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.report:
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
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    result.update(core.sync(verbose=verbose,
                            snapshot_dir=None if args.no_snapshot else core.SNAPSHOT_DIR))
    if args.no_snapshot:
        result.pop('snapshot', None)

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
    for key in ('html', 'png', 'snapshot', 'elapsed_fetch', 'elapsed_total', 'migrated'):
        if key in result:
            out[key] = result[key]
    return out


if __name__ == '__main__':
    sys.exit(main())