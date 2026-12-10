#!/usr/bin/env python3
"""Print a historical fixture preview, without HTTP, DB writes, or messaging."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import etf_core as core
from flow_quality import parse_table

# 基金列直接取自 etf_core.ASSETS —— 单一真相源，避免这里跟抓数逻辑各写一份。
# DEFI 已清盘，只在历史里有；fixture 里没有它，所以按 optional 放过。
OPTIONAL = {'DEFI'}


def build_preview():
    report = {'mode': 'historical_fixture_only', 'live_data': False,
              'notice': 'Historical parser demonstration. '
                        'Not current market data or investment advice.',
              'unit': 'USD million', 'assets': {}}
    for asset in core.ASSETS:
        columns = list(core.ASSETS[asset]['names'])
        fixture = ROOT / 'fixtures' / f'farside_{asset.lower()}_2026-11-06.html'
        rows = parse_table(fixture.read_text(encoding='utf-8'), columns,
                           optional_columns=OPTIONAL)
        report['assets'][asset] = {
            'fixture': fixture.name,
            'row_count': len(rows),
            # total 为 NULL 表示当日有基金未报送；published_total 是页面原样值。
            'latest_fixture_row': rows[-1],
        }
    return report


def main():
    print(json.dumps(build_preview(), indent=2, ensure_ascii=False, allow_nan=False))


if __name__ == '__main__':
    main()