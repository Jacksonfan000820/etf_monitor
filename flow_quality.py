"""Farside 严格解析 + 美股真实交易日历（唯一实现，供全仓库复用）。

设计原则
--------
1. **fail-closed**：表头缺失、出现未知基金列、重复表头、行结构不完整、
   明细之和不等于 Total、同日数据冲突 —— 一律抛 ValueError，绝不"猜一格继续跑"。
   历史事故的根因就是按位置硬编码列名，Farside 调序后静默错位。
2. **'-' ≠ 0**：'-' 表示未报送（None），'0.0' 表示真实零流。
3. **Total 只累加已报送基金**：因此部分报送日的 Total 不能当最终值用，
   单独存进 ``published_total`` 供审计，而 ``total`` 仅在全部报送时才给值。
4. **交易日历用交易所真实会话**：不靠"工作日 − 硬编码假期"推，因为
   感恩节次日、平安夜、独立日前夜都是 13:00 ET 提前收盘，差 3 小时就会把
   "数据还没出"误判成"数据缺失"。
"""
from __future__ import annotations

import math
import re
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

BEIJING = ZoneInfo('Asia/Shanghai')

MONTHS = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()
_MONTH_INDEX = {name.upper(): i + 1 for i, name in enumerate(MONTHS)}

# Farside 表头里的装饰符号（※ † ‡ 之类）不影响语义，归一化时去掉。
_HEADER_NOISE = re.compile(r'[\s*†‡°]+')
# 表头里可能混进日期字符串，识别出来单独剔除。
_DATE_TOKEN = re.compile(r'\d{1,2}[A-Z]{3}\d{4}')
# 汇总/统计行，不是交易日数据。
_SUMMARY_ROWS = {'AVERAGE', 'MAXIMUM', 'MINIMUM', 'TOTAL', 'MEDIAN', 'SUM'}
_EMPTY_VALUES = {'', '-', '–', '—', 'N/A', 'NA', 'PENDING'}


class Tables(HTMLParser):
    """把 HTML 里所有 <table> 拆成 [[cell, cell, ...], ...]。

    colspan/rowspan > 1 的单元格记为哨兵 '__SPAN__'，让下游能明确拒绝
    而不是把合并单元格的错位当成正常数据。
    """

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self.table: list[list[str]] | None = None
        self.row: list[str] | None = None
        self.cell: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == 'table':
            self.table = []
        elif tag == 'tr' and self.table is not None:
            self.row = []
        elif tag in ('td', 'th') and self.row is not None:
            spanned = any(k in ('colspan', 'rowspan') and v != '1' for k, v in attrs)
            self.cell = ['__SPAN__'] if spanned else []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ('td', 'th') and self.cell is not None:
            self.row.append(''.join(self.cell).strip())
            self.cell = None
        elif tag == 'tr' and self.row is not None:
            self.table.append(self.row)
            self.row = None
        elif tag == 'table' and self.table is not None:
            self.tables.append(self.table)
            self.table = None


def normalize_cell(text: str) -> str:
    """表头归一化：去空白与装饰符号、转大写。"""
    return _HEADER_NOISE.sub('', text or '').upper()


def number(text: str) -> float | None:
    """Farside 数值单元格 → float 或 None。

    None 只表示"未报送"（'-' / '—' / 'N/A' / 空）。
    '(123.4)' 是负号写法；'1,234.5' 是千分位。
    真正的脏数据（'oops' / nan / inf）抛错，不静默当成 0 或 None。
    """
    cleaned = (text or '').strip().replace(',', '').replace('$', '')
    cleaned = cleaned.replace('\u2212', '-').replace('\u2013', '-').replace('\u2014', '-')
    if cleaned.upper() in _EMPTY_VALUES:
        return None
    if cleaned.startswith('(') and cleaned.endswith(')'):
        cleaned = '-' + cleaned[1:-1]
    value = float(cleaned)  # 脏数据在这里抛 ValueError，由调用方 fail-closed
    if not math.isfinite(value):
        raise ValueError(f'Non-finite flow: {text!r}')
    return value


def source_date(text: str) -> str | None:
    """'6 Nov 2026' / '06Nov2026' → '2026-11-06'；不是日期返回 None。"""
    compact = _HEADER_NOISE.sub('', text or '')
    match = re.fullmatch(r'(\d{1,2})([A-Za-z]{3})(\d{4})', compact)
    if not match:
        return None
    month = _MONTH_INDEX.get(match.group(2).upper())
    if month is None:
        return None
    try:
        return date(int(match.group(3)), month, int(match.group(1))).isoformat()
    except ValueError:  # 32 Jan 之类
        return None


def _looks_like_header(normalized: list[str], columns, optional) -> bool:
    """判断这一行是不是表头：必须同时出现 TOTAL 和至少一个已知 ticker。"""
    if 'TOTAL' not in normalized:
        return False
    return any(c in normalized for c in columns) or any(c in normalized for c in optional)


def discover_columns(html: str, known, optional=()) -> list[str]:
    """从页面表头动态读出 ticker 顺序，并与已知集合核对。

    这是"列错位"的根治手段：列名永远来自页面自己，不来自代码里的位置假设。
    同时保留 fail-closed —— 出现未知 ticker 时抛错，而不是悄悄按位置读下去。
    ``known`` 是 ASSETS 里登记的基金集合，``optional`` 是允许缺席的历史列。
    """
    known = set(known)
    optional = set(optional)
    parser = Tables()
    parser.feed(html)
    for table in parser.tables:
        for row in table:
            normalized = [normalize_cell(c) for c in row]
            if not _looks_like_header(normalized, known, optional):
                continue
            found = [
                c for c in normalized
                if c and c not in ('TOTAL', 'DATE')
                and c not in _SUMMARY_ROWS
                and not _DATE_TOKEN.fullmatch(c)
            ]
            if not found:
                continue
            unknown = sorted(set(found) - known - optional)
            if unknown:
                raise ValueError(
                    'Farside 出现未登记的基金列：' + ', '.join(unknown)
                    + '。请先把它加进 ASSETS[资产]["names"]，确认中文名后再抓。')
            return found
    raise ValueError('找不到 ETF 表头；页面结构可能已变，拒绝写入任何数据')


def parse_table(html: str, columns, optional_columns=()):
    """解析 Farside 表格 → [{date, flows, total, published_total}, ...]（按日期升序）。

    ``columns``：必须出现的基金列。``optional_columns``：允许缺席的历史列。
    ``total``：仅在全部已出现基金都报送时才给值，否则 None —— 部分报送日的
    Total 只累加了已报送部分，拿来算净额会系统性偏离。
    ``published_total``：页面原样给出的 Total（哪怕只是部分合计），供审计与对账。
    """
    columns = list(columns)
    optional_columns = set(optional_columns)
    parser = Tables()
    parser.feed(html)

    days: dict[str, dict] = {}
    saw_header = False

    for table in parser.tables:
        header: list[str] | None = None
        previous: list[str] | None = None
        for row in table:
            normalized = [normalize_cell(c) for c in row]

            # Farside 的表头写法不统一，三种都要认：
            #   BTC 全量页：['DATE', IBIT, ..., 'TOTAL']          ← 首格已是 DATE
            #   ETH 全量页：['',     ETHA, ..., 'TOTAL']          ← 首格空串，补 DATE
            #   分页/fixture：TOTAL 单独在上行，ticker 在下一行  ← 合并两行
            if normalized and normalized[0] == '' and normalized[-1] == 'TOTAL':
                normalized[0] = 'DATE'
            elif (previous is not None and len(previous) == len(normalized)
                    and normalized and normalized[0] == '' and normalized[-1] == ''
                    and previous[-1] == 'TOTAL'
                    and any(c in normalized for c in columns)):
                normalized[0], normalized[-1] = 'DATE', 'TOTAL'
            previous = normalized

            if _looks_like_header(normalized, columns, optional_columns):
                if len(set(normalized)) != len(normalized):
                    raise ValueError('表头出现重复列：' + ', '.join(normalized))
                unknown = set(normalized) - set(columns) - optional_columns - {'DATE', 'TOTAL', ''}
                unknown = {c for c in unknown if not _DATE_TOKEN.fullmatch(c)}
                if unknown:
                    raise ValueError('出现未登记的基金列：' + ', '.join(sorted(unknown)))
                missing = set(columns) - optional_columns - set(normalized)
                if missing:
                    raise ValueError('缺少必需的基金列：' + ', '.join(sorted(missing)))
                header = normalized
                saw_header = True
                continue

            if header is None or not row:
                continue

            date_index = header.index('DATE')
            if len(row) <= date_index:
                continue
            day = source_date(row[date_index])
            if day is None:
                continue  # Fee / Average / 空行
            if len(row) != len(header):
                raise ValueError(f'{day} 这行列数 {len(row)} 与表头 {len(header)} 不一致')
            if '__SPAN__' in row:
                raise ValueError(f'{day} 用了合并单元格，无法可靠对齐')

            values = dict(zip(header, row))
            flows = {c: (number(values[c]) if c in values else None) for c in columns}
            published = number(values.get('TOTAL', ''))

            present = [flows[c] for c in columns if flows[c] is not None]
            complete = len(present) == len(columns)
            # 全部报送时，明细之和必须等于 Total，否则说明认错了列。
            if complete and published is not None:
                if abs(sum(present) - published) > 0.1 * (len(present) + 1):
                    raise ValueError(f'{day} 明细之和 {sum(present):.1f} 与 Total {published:.1f} 不符')

            record = {
                'date': day,
                'flows': flows,
                'total': published if complete else None,
                'published_total': published,
            }
            if day in days and days[day] != record:
                raise ValueError(f'{day} 出现两条互相冲突的数据')
            days[day] = record

    if not saw_header or not days:
        raise ValueError('没有解析出任何带日期的 ETF 数据；拒绝写入')

    return [days[d] for d in sorted(days)]


# ---------------------------------------------------------------- 交易日历

_SESSION_CACHE: dict = {}


def _xnys_sessions() -> list[tuple[str, object]]:
    """NYSE 会话表 [(ISO 日期, UTC 收盘时间), ...]。

    统一用 exchange_calendars：它在 Python 3.9 上可用，而且 market-digest
    本来就在用它。pandas_market_calendars 4.4+ 要求 Python 3.10，
    曾导致本机 /usr/bin/python3 (3.9) 直接崩溃 —— 不再引入它。
    同时兼容 4.5（schedule 是属性）与 4.6+（schedule 需要区间参数）。
    """
    cached = _SESSION_CACHE.get('sessions')
    if cached is not None:
        return cached

    import exchange_calendars as xcals

    calendar = xcals.get_calendar('XNYS')
    frame = getattr(calendar, 'schedule', None)
    if frame is None or not hasattr(frame, 'columns'):
        frame = calendar.schedule(start_date='2019-01-01', end_date='2030-12-31')

    close_column = next(
        (name for name in ('close', 'market_close') if name in frame.columns), None)
    if close_column is None:
        raise ValueError('交易所日历缺少收盘时间列：' + ', '.join(map(str, frame.columns)))

    sessions = []
    for session_date, close in zip(frame.index, frame[close_column]):
        if close is None or close != close:  # 跳过 NaT
            continue
        sessions.append((session_date.date().isoformat(), close.tz_convert('UTC')))

    if not sessions:
        raise ValueError('交易所日历为空')
    _SESSION_CACHE['sessions'] = sessions
    return sessions


def completed_sessions(now: datetime, count: int = 30) -> list[str]:
    """返回截至 ``now`` 已经**收盘**的最近 ``count`` 个 NYSE 交易日（ISO 字符串，升序）。

    ``now`` 必须带时区；不传时区会抛错，避免把本地时间当 UTC 用。
    提前收盘（感恩节次日 18:00 UTC、7 月 3 日前夜 20:00 UTC 等）由交易所
    日历本身给出，不靠人工记假期表。
    """
    if now.tzinfo is None:
        raise ValueError('查询时间必须带时区')
    reference = now.astimezone(timezone.utc)
    done = [day for day, close in _xnys_sessions() if close <= reference]
    if not done:
        raise ValueError('交易所日历范围内没有已收盘的交易日')
    return done[-count:] if count else done


def summary(rows, total_index: int, sessions) -> dict:
    """最近 5 个应已收盘交易日的净流汇总；缺任何一天就整体判为待更新。

    ``rows``：``r[0]`` 是日期、``r[total_index]`` 是当日 Total 的序列。
    """
    by_date = {r[0]: r[total_index] for r in rows}
    window = list(sessions[-5:])
    values = [by_date.get(d) for d in window]
    complete = len(window) == 5 and all(v is not None for v in values)
    return {
        'dates': window,
        'net': sum(values) if complete else None,
        'inflow_days': sum(v > 0 for v in values) if complete else None,
        'outflow_days': sum(v < 0 for v in values) if complete else None,
        'missing_dates': [d for d, v in zip(window, values) if v is None],
        'latest_source_date': max(by_date) if by_date else None,
        'expected_trade_date': sessions[-1] if sessions else None,
        'status': 'current' if complete else 'pending_or_stale',
    }