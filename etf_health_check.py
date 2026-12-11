#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ETF 数据健康巡检（看门狗）

每天 10:30 在抓数之后运行，检查链路是否正常：
  1. 最新一个应交差的美股交易日是否已入库
  2. 最新交易日的关键基金是否已补全（上午常是初步版）
  3. prices 表是否新鲜
  4. data/*.csv 快照是否与库同步（2026-12-11 起不再出图，改为查快照）

输出契约（定时任务据此决定是否打扰老板）：
  [SILENT]  → 全部正常，静默
  否则      → 一句人话说明问题

每次运行都往 health_check.log 追加一行痕迹，用于区分「静默正常」与「脚本根本没跑」
（历史上真实发生过连续 10 天无 run 且无人察觉）。
"""
import os
import sys
import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import etf_core as core

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, 'etf_flows.db')
LOG_PATH = os.path.join(BASE, 'health_check.log')


def check(now=None):
    """返回 (problems, checked)。problems 为空即全部正常。"""
    now = now or datetime.datetime.now()
    today = now.date()
    problems, checked = [], []

    if not os.path.exists(DB_PATH):
        return ['数据库文件找不到了（etf_flows.db）'], checked

    try:
        conn = core.connect(readonly=True)
    except Exception as e:  # noqa: BLE001
        return [f'数据库打不开：{e}'], checked

    try:
        # ---- 1. 抓数进度 ----
        latest_db = None
        try:
            row = conn.execute(
                "SELECT MAX(date) FROM daily WHERE asset='BTC' AND total IS NOT NULL"
            ).fetchone()
            latest_db = row[0]
            n_rows = conn.execute(
                "SELECT COUNT(*) FROM daily WHERE asset='BTC' AND total IS NOT NULL"
            ).fetchone()[0]
            checked.append(f'DB 最新交易日 {latest_db}（共 {n_rows} 行）')
        except Exception as e:  # noqa: BLE001
            problems.append(f'数据库读不出来：{e}')
            n_rows = 0

        if latest_db:
            exp = core.expected_latest_trading_day(now)
            latest_d = datetime.date.fromisoformat(latest_db)
            if latest_d < exp:
                problems.append(
                    f'抓数停在 {latest_db}，应已到 {exp.isoformat()}'
                    f'（滞后 {(exp - latest_d).days} 个自然日）')
            elif (today - latest_d).days > 6:
                problems.append(f'抓数已停在 {latest_db}，连续 {(today - latest_d).days} 天没有新数据')

        # ---- 2. 最新交易日是否补全 ----
        if latest_db:
            for asset, head in (('BTC', 'IBIT'), ('ETH', 'ETHA')):
                row = conn.execute(
                    'SELECT total, n_reported, n_active, complete FROM daily '
                    'WHERE date=? AND asset=?', (latest_db, asset)).fetchone()
                if row is None or not row['n_reported']:
                    problems.append(f'{asset} {latest_db} 没有任何基金报送')
                elif not row['complete']:
                    problems.append(
                        f'{asset} {latest_db} 仍是初步版'
                        f'（{row["n_reported"]}/{row["n_active"]} 已报，缺头号基金时合计会大幅变动）')
                else:
                    checked.append(f'{asset} {latest_db} 已补全')

        # ---- 3. 价格表 ----
        p = conn.execute(
            'SELECT date,btc_price,fear_greed FROM prices ORDER BY date DESC LIMIT 1').fetchone()
        if not p:
            problems.append('价格表是空的（从未入库）')
        else:
            checked.append(f'最新价格行 {p["date"]}（BTC {p["btc_price"]} / FG {p["fear_greed"]}）')
            gap = (today - datetime.date.fromisoformat(p['date'])).days
            if gap > 3:
                problems.append(f'价格已 {gap} 天未入库（最新 {p["date"]}）')
    finally:
        conn.close()

    # ---- 4. CSV 快照 ----
    snapshot = core.SNAPSHOT_DIR
    missing = [t for t in core.SNAPSHOT_COLUMNS
               if not os.path.exists(os.path.join(snapshot, f'{t}.csv'))]
    if missing:
        problems.append(f'CSV 快照缺失：{", ".join(missing)}.csv')
    elif latest_db and now.hour >= 10:
        snap_path = os.path.join(snapshot, 'daily.csv')
        try:
            import csv

            with open(snap_path, encoding='utf-8', newline='') as fh:
                dates = [row['date'] for row in csv.DictReader(fh)]
        except Exception as e:  # noqa: BLE001
            problems.append(f'CSV 快照读不出来：{e}')
        else:
            # daily.csv 按 asset,date 排序，最后一行不一定是全局最新日 ——
            # 必须取所有日期的最大值，否则 ETH 落后一天就会误报成「快照未同步」。
            last = max(dates) if dates else ''
            if not last:
                problems.append('CSV 快照是空的')
            elif last < latest_db:
                problems.append(f'CSV 快照停在 {last}，库里已到 {latest_db}（未提交？）')
            else:
                checked.append(f'CSV 快照已到 {last}')

    return problems, checked


def write_log(now, problems, checked):
    """append-only 运行痕迹；超 500 行裁剪到最近 200 行。"""
    try:
        status = 'OK' if not problems else 'WARN'
        summary = '；'.join(problems) if problems else '全部正常'
        latest = checked[0] if checked else '-'
        with open(LOG_PATH, 'a', encoding='utf-8') as f:
            f.write(f'{now:%Y-%m-%d %H:%M}\t{status}\t{latest}\t{summary}\n')
        with open(LOG_PATH, 'r', encoding='utf-8') as f:
            lines = f.readlines()
        if len(lines) > 500:
            with open(LOG_PATH, 'w', encoding='utf-8') as f:
                f.writelines(lines[-200:])
    except Exception:  # noqa: BLE001 - 记日志失败不影响巡检结论
        pass


def main():
    now = datetime.datetime.now()
    problems, checked = check(now)
    write_log(now, problems, checked)

    if not problems:
        print('[SILENT]')
        for c in checked:
            print('# ' + c, file=sys.stderr)
        return 0

    print('ETF 数据有点问题：')
    for p in problems:
        print('· ' + p)
    print('要修的话我可以重跑抓数（etf_db.py）。')
    for c in checked:
        print('# ' + c, file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())