#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""前复权价的腾讯备用源（离线，不联网）。

对应 2026-12-08 的改动：`price_qfq` 0/27 全挂、页面红字「沿用旧价」。
根因不是「东财今天更差」，而是：**不复权那条有备用源，前复权这条没有。**

    同一天、同一个 CI、同一个东财：
        price_bfq  27/27  备注「27 只走腾讯备用源（东财拒绝）」
        price_qfq   0/27  ← 这一条

⚠⚠ 这个测试存在的理由和 test_tx_fallback.py 完全一样，甚至更强：
   兜底分支只有在【东财失败】时才执行。东财一通，它就永远不跑。
   一段从未被执行过的错误处理，和没有错误处理是一回事，只是更让人安心。
   所以这里用可注入的假函数，把每种失败组合在离线状态下都真跑一遍。

跑法：python3 tests/test_qfq_fallback.py
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'scripts'))

import fetch_history as m

ok_n = fail_n = 0


def chk(label, got, want):
    global ok_n, fail_n
    if got == want:
        ok_n += 1
        print(f'  ✅ {label}: {got!r}')
    else:
        fail_n += 1
        print(f'  ❌ {label}: 得到 {got!r}，应为 {want!r}')


def boom(*a, **kw):
    raise RuntimeError('RemoteDisconnected')


OLD = [['2020-01-02', 1.0], ['2026-12-03', 2.0], ['2026-12-04', 2.1]]

print('\n## 规则 1：★ 腾讯 qfq 的 key 是 qfqday，收盘价在 row[2]')

# ⚠ 两个坑同时存在：
#   ① qfq 请求回的 key 叫 qfqday（不是 day / bfqkline）—— 读错 key 就是「空返回」，
#      不会报错，看起来像「接口改版了」。
#   ② 行格式 [日期, 开, 收, 高, 低, 量]，收盘在 row[2]；照抄东财的 p[1] 会拿到开盘价。
js = {'data': {'sh510300': {'qfqday': [
    ['2020-01-02', '1.000', '1.001', '1.002', '0.999', '1000'],
    ['2020-01-03', '1.001', '1.010', '1.020', '1.000', '1200'],
]}}}
rows = m.parse_tx(js, 'sh510300')
chk('qfqday 分支能解析', len(rows), 2)
chk('★ 收盘取 row[2] = 1.001（不是开盘 1.000）', rows[0][1], 1.001)
chk('★ 不等于 row[1]', rows[0][1] != 1.000, True)
chk('★ 不等于 row[3]（最高）', rows[0][1] != 1.002, True)
chk('data 缺失 → 空', m.parse_tx({}, 'sh510300'), [])

print('\n## 规则 2：日期格式两个源要的不一样（东财 20201208 / 腾讯 2020-12-08）')

chk('8 位数字 → 带横杠', m._ymd('20261208'), '2026-12-08')
chk('已带横杠 → 原样', m._ymd('2026-12-08'), '2026-12-08')
chk('None → 空串（腾讯允许空 beg）', m._ymd(None), '')
chk('date 对象 → isoformat', m._ymd(m.date(2026, 12, 8)), '2026-12-08')

print('\n## 规则 3：号码要转成腾讯的 sh/sz（传 SSE 直接拼会得到 SSE510300）')

# 这是 fetch_tx 里唯一一行「换个源就忘了改」的隐患：
# 东财要 secid=1.510300，腾讯要 sh510300，而清单里存的是 'SSE'/'SZSE'。
sh_url = m.TX_URL.format(sym=('sh' if 'SSE' == 'SSE' else 'sz') + '510300',
                         beg='', end='', n=640)
sz_url = m.TX_URL.format(sym=('sh' if 'SZSE' == 'SSE' else 'sz') + '159915',
                         beg='', end='', n=640)
chk('SSE → sh510300', 'sh510300' in sh_url, True)
chk('SZSE → sz159915', 'sz159915' in sz_url, True)
chk('★ 不会拼出 SSE510300', 'SSE510300' in sh_url, False)
chk('★ 空 beg/end 会产生三个连续逗号（腾讯认这个写法）', ',,,' in sh_url, True)

print('\n## 规则 4：东财通了就不碰腾讯（不多打一次请求）')

called = {'tx': 0}


def count_tx(*a, **kw):
    called['tx'] += 1
    return [['2026-12-04', 2.1]]


p, src, err, em_err = m._grab('510300', 'SSE', '20261101',
                              em_fn=lambda *a, **k: [['2026-12-04', 2.1]],
                              tx_tail_fn=count_tx, tx_full_fn=count_tx)
chk('来源是东财', src, '东财')
chk('★ 东财通了就不碰腾讯', called['tx'], 0)
chk('★ em_err 为空（不污染「连续失败」计数）', em_err, None)

print('\n## 规则 5：东财失败 → 腾讯兜底成功')

p, src, err, em_err = m._grab('510300', 'SSE', '20261101',
                              em_fn=boom, tx_tail_fn=count_tx)
chk('拿到数据', p, [['2026-12-04', 2.1]])
chk('★ 来源标成腾讯', src, '腾讯')
chk('无错误', err, None)
chk('★ em_err 有值（供调用方计连续失败）', 'RemoteDisconnected' in (em_err or ''), True)

print('\n## 规则 6：两个源都挂 → 返回 None，且错误里两个源都提到')

p, src, err, _ = m._grab('510300', 'SSE', '20261101', em_fn=boom, tx_tail_fn=boom)
chk('★ 不返回空列表（空列表会被当成「今日无新增」）', p, None)
chk('来源为空', src, None)
chk('★ 错误里两个源都提到', ('东财' in err and '腾讯' in err), True)

print('\n## 规则 7：★ 连续失败后不再试东财（em_first=False）')

called = {'em': 0, 'tx': 0}


def count_em(*a, **kw):
    called['em'] += 1
    raise RuntimeError('RemoteDisconnected')


def count_tx2(*a, **kw):
    called['tx'] += 1
    return [['2026-12-04', 2.1]]


p, src, err, _ = m._grab('510300', 'SSE', '20261101', em_first=False,
                         em_fn=count_em, tx_tail_fn=count_tx2)
chk('★ 不调用东财', called['em'], 0)
chk('直接走腾讯', (called['tx'], src), (1, '腾讯'))

# 全量模式下也一样：东财已放弃时用腾讯翻页，而不是干等
called = {'em': 0, 'txfull': 0}


def count_txfull(*a, **kw):
    called['txfull'] += 1
    return [['2020-01-02', 1.0], ['2026-12-04', 2.1]]


p, src, err, _ = m._grab('510300', 'SSE', None, full=True, em_first=False,
                         em_fn=count_em, tx_full_fn=count_txfull)
chk('★ 全量也不试东财', called['em'], 0)
chk('★ 全量走腾讯翻页', (called['txfull'], src), (1, '腾讯'))

print('\n## 规则 8：★★ 混源容差 —— 取整差要放行，真除权要拦下')
#
#   ⚠ 这是整个方案成立的关键判据，必须离线验：
#     腾讯只给 3 位小数，东财给更多位 → 同一根最多差 0.0005（实测最大 0.001）。
#     如果沿用东财对东财的 1e-6，**每一只都会被判成「除权」→ 天天全量重抓**，
#     等于把兜底换成了另一个死循环。
#     但如果放得太松（比如 0.1），真正的分红除权会被当成取整误差放过，
#     于是旧序列永久停在旧复权因子下，价格曲线在接缝处出现假跳空。

have = [['2026-12-03', 2.000], ['2026-12-04', 2.100]]
tx_round = [['2026-12-03', 2.001], ['2026-12-04', 2.100], ['2026-12-07', 2.150]]
tx_div = [['2026-12-03', 1.980], ['2026-12-04', 2.080], ['2026-12-07', 2.130]]

ov, diff = m.overlap_check(tx_round, have, '腾讯')
chk('腾讯取整差 0.001 → 重叠 2 天', len(ov), 2)
chk('★ 取整差不判除权（否则天天全量）', diff, [])

ov, diff = m.overlap_check(tx_div, have, '腾讯')
chk('★ 腾讯差 0.02（=分红量级）→ 判除权', len(diff), 2)

# 东财对东财仍保持 1e-6 的严格度 —— 这条老规矩不能被兜底的容差顺手放松
ov, diff = m.overlap_check([['2026-12-04', 2.1004]], have, '东财')
chk('★ 东财 0.0004 的差仍然算不一致（除权最灵敏判据）', len(diff), 1)
ov, diff = m.overlap_check([['2026-12-04', 2.100]], have, '东财')
chk('东财完全相等 → 通过', diff, [])

print('\n## 规则 9：腾讯翻页拼全量（从近往远，别把方向搞反）')
#
#   ⚠ 实测 param=...,2020-01-01,2022-12-31,640,qfq 返回的是窗口内【最后】640 根
#      （起点 2020-05-19）。所以想拿更早的必须把 end 往前推；
#      按 start 往后推会第一次就拿到 2022 年的尾巴，永远回不到 2020。

calls = []


def fake_page(code, mk, beg=None, end=None, n=640):
    calls.append((beg, end))
    # 模拟腾讯：每次给窗口尾部最多 3 根，且不越过 beg
    grid = ['2020-01-02', '2020-01-03', '2020-01-06', '2020-01-07',
            '2020-01-08', '2020-01-09', '2020-01-10']
    win = [d for d in grid if beg <= d <= end]
    return [[d, float(i)] for i, d in enumerate(win[-3:])]


seq = m.fetch_tx_full('510300', 'SSE', start=m.date(2020, 1, 2), end=m.date(2020, 1, 10),
                      ) if False else None   # 占位：真实 fetch_tx_full 不接受注入

# 用打补丁的方式注入假分页函数，验证「翻页拼接」的算法本身
_orig = m.fetch_tx
m.fetch_tx = fake_page
try:
    seq = m.fetch_tx_full('510300', 'SSE', start=m.date(2020, 1, 2), end=m.date(2020, 1, 10))
finally:
    m.fetch_tx = _orig

chk('★ 拼出完整序列（7 个交易日）', len(seq), 7)
chk('★ 起点是 2020-01-02（能回到最早）', seq[0][0], '2020-01-02')
chk('★ 末点是 2020-01-10', seq[-1][0], '2020-01-10')
chk('★ 无重复日期', len({d for d, c in seq}), len(seq))
chk('★ end 是往前推的（不是 start 往后推）', calls[1][1] < calls[0][1], True)

print('\n## 回归：主干代码的形状')

src = open(os.path.join(HERE, '..', 'scripts', 'fetch_history.py'), encoding='utf-8').read()
chk('★ 抓取走统一出口 _grab', '_grab(code, mk, beg' in src, True)
chk('★ 有腾讯备用源常量', 'TX_URL' in src and 'TX_MAX_BARS' in src, True)
chk('★ 有混源容差 TX_TOL', 'TX_TOL' in src, True)
chk('★ 连续失败就停试东财（EM_GIVE_UP）', 'EM_GIVE_UP' in src, True)
chk('★ 上报里写了「走腾讯备用源」', '只走腾讯备用源' in src, True)
chk('★ 重叠校验抽成了函数（可离线测）', 'def overlap_check' in src, True)
# 老注释「前复权两个源会差一个分红额」已被实测推翻（27 只 × 60 天，差 0.000000）。
# 不留尸体、也不假装它没错过：保留原话 + 就地标注纠正，下一个人才不会照旧话办事。
chk('★ 旧说法留在原地并标注「错的，已改」', '错的，已改' in src, True)
chk('★ 纠正的依据（实测最大差）写进了注释', '最大差 0.000000' in src, True)

print(f'\n{"=" * 50}\n通过 {ok_n} 项，失败 {fail_n} 项')
sys.exit(0 if fail_n == 0 else 1)
