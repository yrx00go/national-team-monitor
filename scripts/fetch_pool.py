#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全池 35 只（第 10 个页签）的行情抓取。

═══ 它和 fetch_watchlist.py 是什么关系 ═══

两张表**不是同一件事**，所以谁也不替代谁：

  fetch_watchlist.py  10 只 · 「观察池」页
      自选里逐只写过「它在争什么 + 三个数」的那一层，页面带气泡图和卡片。
      这一页是 2026-11-30 定稿的版本，OO 说「不要同步」——保持原样。

  fetch_pool.py       35 只 · 「全池 35」页
      自选 9 只 + 大摩名单 26 只（有 1 只重叠，去重后 35）。
      这一页回答的是另一个问题：「按行业摆开，哪些格子是空的、哪些格子挤了 10 家」。
      所以它有行业维度、有行内展开，没有气泡图、没有卡片。

  两页都有平安/太保/宁德等，但**口径相同**（都是腾讯 qt 快照、不复权现价、
  股息率用数据源「最近一年」），所以同一只两页的数应该一致 —— 若不一致，
  说明两次抓取跨了收盘，属正常，别去对齐。

═══ 数据分两层：研究内容 / 行情 ═══

  data/pool_meta.json  静态：名称、行业、组、状态、下次核、why/note、观察点
  data/pool.json       本脚本产出：meta + 行情，一次合并

为什么拆开：研究内容是人写的、季度才改一次；行情是每日变的。
塞在一起的话，每天重跑都会把人工写的那部分覆盖掉一次，早晚出错。

═══ 字段位置 ═══

与 fetch_watchlist.py 同一套（2026-12-01 实测交叉验证，判据写在那边顶部）：
  3 现价 / 32 当日涨跌 / 39 PE-TTM / 45 总市值亿 / 46 PB / 62 年初至今 / 64 股息率
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _net

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
META = os.path.join(BASE, 'data', 'pool_meta.json')
OUT = os.path.join(BASE, 'data', 'pool.json')
CST = timezone(timedelta(hours=8))

QT = 'https://qt.gtimg.cn/q='
F = {'p': 3, 'chg': 32, 'pe': 39, 'mc': 45, 'pb': 46, 'ytd': 62, 'dy': 64}


def mkt(code):
    """市场前缀。6 开头沪市，0/3 开头深市 —— 池内没有北交所、没有港股。"""
    return 'sh' if code.startswith('6') else 'sz'


def _num(f, i):
    try:
        v = f[i].strip()
        return None if v in ('', '-') else float(v)
    except (IndexError, ValueError):
        return None


def fetch_quotes(codes):
    url = QT + ','.join(mkt(c) + c for c in codes)
    h = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)',
         'Referer': 'https://gu.qq.com/'}
    _net.throttle(url)
    raw = urllib.request.urlopen(
        urllib.request.Request(url, headers=h), timeout=30).read()
    _net.mark(url)
    txt = raw.decode('gbk', 'ignore')

    out, stamp = {}, None
    for line in txt.strip().split('\n'):
        if '="' not in line:
            continue
        body = line.split('="', 1)[1].rstrip('";\r\n')
        f = body.split('~')
        if len(f) < 70:
            continue
        code = f[2]
        if stamp is None and len(f) > 30 and len(f[30]) == 14:
            s = f[30]
            stamp = f'{s[:4]}-{s[4:6]}-{s[6:8]} {s[8:10]}:{s[10:12]}'
        out[code] = {k: _num(f, i) for k, i in F.items()}
    return out, stamp


def main():
    meta = json.load(open(META, encoding='utf-8'))
    src_rows = meta['rows']
    codes = [r['c'] for r in src_rows]

    quotes, stamp = fetch_quotes(codes)

    rows, missing = [], []
    for r in src_rows:
        q = quotes.get(r['c'], {})
        if q.get('p') is None:
            missing.append(f"{r['n']}({r['c']})")
        row = dict(r)
        row.update({
            'mkt': mkt(r['c']),
            'p': q.get('p'), 'chg': q.get('chg'), 'ytd': q.get('ytd'),
            'pe': q.get('pe'), 'pb': q.get('pb'),
            'mc': q.get('mc'), 'dy': q.get('dy'),
        })
        rows.append(row)

    now = datetime.now(CST)
    data = {
        'updated_at': now.strftime('%Y-%m-%d %H:%M'),
        # ⚠ 15:00 前拿到的都是盘中快照，页面上必须照实说，不能写「收盘」。
        'price_time': stamp or now.strftime('%Y-%m-%d %H:%M'),
        'intraday': bool(stamp) and stamp[11:16] < '15:00',
        'src': '腾讯行情 qt.gtimg.cn（不复权现价，股息率为数据源最近一年口径）',
        'rows': rows,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, 'w', encoding='utf-8') as fp:
        json.dump(data, fp, ensure_ascii=False, separators=(',', ':'))

    got = len(rows) - len(missing)
    print(f'  写入 data/pool.json  {got}/{len(rows)} 只  行情时刻 {stamp}')
    if missing:
        # 缺几只不硬停：页面缺的那几行显示「—」，其余照常。
        # 硬停的代价是整页消失，缺几行的代价是可接受的。
        print(f'  ⚠ 未取到：{", ".join(missing)}')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
