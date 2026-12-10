#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ETF 补全复核（轻量，纯本地，零网络）

每天 17:00 由 automation 调用。背景：上午 10:00 抓到的常是「初步版」——
IBIT / ETHA 等大机构晚报，字段为 '-'。历史上有过 BTC 初步 +1.3M → 补全 +137.3M
（105 倍）、方向翻转 16 次的记录。

本脚本只做一件事：查最新一个美股交易日是否已全部报送。
输出契约与 etf_health_check.py 一致：
  [SILENT] → 已补全（或非交易日），静默
  否则     → 一句人话（形如「12-09 还是初步版，缺 IBIT」），由 automation 决定后续动作
"""
import os
import sys
import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import etf_core as core

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, 'etf_flows.db')
LOG_PATH = os.path.join(BASE, 'completion_check.log')


def latest_trading_day(now):
    """此刻应当已入库的 US 交易日。

    直接复用 core 的推算（按北京时间 08:00 分界），不再自己写一套
    「昨天往前推」——那套逻辑一旦在 17:00 之外的时间被调用就会指错日子。
    """
    try:
        return core.expected_latest_trading_day(now)
    except Exception:  # noqa: BLE001
        return None


def check(now=None):
    now = now or datetime.datetime.now()
    t = latest_trading_day(now)
    if t is None:
        return '[SILENT]'
    t_str = t.isoformat()

    if not os.path.exists(DB_PATH):
        return f'ETF 数据库不见了（etf_flows.db），{t_str} 无法复核'

    conn = core.connect(readonly=True)
    try:
        parts = []
        for asset, head in (('BTC', 'IBIT'), ('ETH', 'ETHA')):
            row = conn.execute(
                'SELECT total, n_reported, n_active, complete FROM daily '
                'WHERE date=? AND asset=?', (t_str, asset)).fetchone()
            if row is None or not row['n_reported']:
                parts.append(f'{asset} 数据缺失')
            elif not row['complete']:
                missing = [r['ticker'] for r in conn.execute(
                    'SELECT ticker FROM flows WHERE date=? AND asset=? AND flow IS NULL',
                    (t_str, asset))]
                has_head = head in missing
                tail = f'缺头号基金 {head}，方向可能翻转' if has_head else f'缺 {len(missing)} 只'
                parts.append(f'{asset} 初步版（{row["n_reported"]}/{row["n_active"]}，{tail}）')
        verdict = '；'.join(parts) if parts else '[SILENT]'
    finally:
        conn.close()

    try:
        with open(LOG_PATH, 'a', encoding='utf-8') as f:
            f.write(f'{now:%Y-%m-%d %H:%M:%S} | T={t_str} | {verdict}\n')
    except Exception:  # noqa: BLE001
        pass
    return verdict


if __name__ == '__main__':
    print(check())