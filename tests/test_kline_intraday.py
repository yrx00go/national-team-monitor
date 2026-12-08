#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""K 线不许收「还没定稿的那根」＋ 体检栏不许把「更新」报成「故障」。

对应 2026-12-08 线上的一次假警报（12:13 那次运行之后）：

    K 线（上证 / 黄金ETF）  停在 2026-12-08，需重跑 fetch_kline.py

而 12-08 根本不是「停在」，恰恰相反 —— 它比基准 asof=12-07 还新一天。
根因链：
  ① 那次是 12:07（盘中）跑的，腾讯把当天半根也返回了，fetch_kline 照收，
     于是 kline.json 的 to 变成 12-08 —— **图上就多了一根画到一半的蜡烛**；
  ② compute_demo 的判据只有「等于 asof / 不等于」，于是「更新」被判成 stale。

两处都修了，这个测试盯住它们不许退回去。

跑法：python3 tests/test_kline_intraday.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), 'scripts')
sys.path.insert(0, SCRIPTS)

import fetch_kline as K

ok_n = fail_n = 0


def chk(label, got, want):
    global ok_n, fail_n
    if got == want:
        ok_n += 1
        print(f'  ✅ {label}: {got!r}')
    else:
        fail_n += 1
        print(f'  ❌ {label}: 得到 {got!r}，应为 {want!r}')


def row(d, o='1.0', c='1.1', h='1.2', lo='0.9', v='100'):
    """腾讯行格式：[日期, 开, 收, 高, 低, 量]"""
    return [d, o, c, h, lo, v]


print('\n## 规则 1：未来日期必须丢掉（接口偶尔给脏数据，画上去就多一根）')

js = {'data': {'sh000001': {'day': [row('2026-12-07'), row('2099-01-01')]}}}
got = [r['d'] for r in K.parse_tx_kline(js, 'sh000001')]
chk('★ 只留已定稿的 2026-12-07', got, ['2026-12-07'])

print('\n## 规则 2：结构自检照旧（高 < 收 这种解错列序的行必须丢）')

bad_row = ['2026-12-07', '1.0', '1.30', '1.10', '0.90', '100']   # 高 1.10 < 收 1.30
js = {'data': {'sh000001': {'day': [bad_row, row('2026-12-04')]}}}
got = [r['d'] for r in K.parse_tx_kline(js, 'sh000001')]
chk('★ 畸形蜡烛被丢掉', got, ['2026-12-04'])

print('\n## 规则 3：缺列 / 非法的行不许让整段崩')

js = {'data': {'sh000001': {'day': [
    ['2026-12-04', '1.0'],                       # 列数不够
    ['2026-12-03', 'x', '1', '1', '1', '1'],     # 非数字
    row('2026-12-02'),
]}}}
got = [r['d'] for r in K.parse_tx_kline(js, 'sh000001')]
chk('只剩合法那一条', got, ['2026-12-02'])

print('\n## 回归：两处修复都还在代码里')

k_src = open(os.path.join(SCRIPTS, 'fetch_kline.py'), encoding='utf-8').read()
c_src = open(os.path.join(SCRIPTS, 'compute_demo.py'), encoding='utf-8').read()

chk('★ fetch_kline 用了 accept_day 过滤', '_td.accept_day(d)' in k_src, True)
# ⚠ 反向断言：不许退回「今天一律丢掉」那种写法 ——
#   收盘后跑必须能把当天那根收进来，否则 K 线永远少最新一根。
chk('★ 没有「日期 >= 今天 就跳过」的老写法', 'if d >= ' in k_src, False)
chk("★ 体检栏按三档判（没日期/落后/齐平或更新）", "'fail' if not _kd" in c_src
    or 'if not _kd:' in c_src, True)
chk('★ 「比基准新」不再算 stale', '_kd >= asof' in c_src, True)
chk('★ 说清了「比基准新」的那句话', '比基准' in c_src, True)

print(f'\n{"=" * 50}\n通过 {ok_n} 项，失败 {fail_n} 项')
sys.exit(0 if fail_n == 0 else 1)
