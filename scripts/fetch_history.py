#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
历史份额 + 价格 一次性回补

起始日由 START 控制（当前 2020-01-02，覆盖 2020 年至今）。
上交所 ETF 份额公示逐日可查，实测能回溯到 2017 年甚至更早（本次回补已验证：
2020-01-02 返回 169 只，7 只标的命中 6 只 —— 科创50 尚未上市）。
价格走东方财富，可达上市首日；腾讯做备用源（单次上限 640 根，用【翻页】补足全量）。
      注：价格用前复权，ETF 分红会导致价格断层，qfq 已做平滑，与份额曲线叠加才可比

⚠⚠ 2026-12-08：前复权价加上腾讯备用源。这是当天早上「0/27 · 沿用旧价」的修复。
   同一天、同一个东财、同一个 CI：
       price_bfq（不复权）27/27 全成，备注「27 只走腾讯备用源（东财拒绝）」
       price_qfq（前复权）0/27 全挂
   差别只有一个：**不复权那条有备用源，前复权这条没有。**
   回看 11-30 以来 8 次运行，qfq 有 4 次是 3~19/27 的残缺，bfq 8 次全 27/27。
   ⇒ 东财对 runner 出口 IP 基本是拒绝的，「有兜底的那条活下来了」。
      不是「今天东财更差」，是**没有兜底的那条永远在赌**。

⚠ 各标的上市时间不同，直接统一 START 会造成「组合成员数量变化」的假台阶：
     510050/510300/510500/512100/510880/515080  2020-01-02 即有
     588000 科创50   2020-11-16 上市
     159545 港股通红利低波  2024-04-15 上市
   compute_demo.py 必须显式标注每只的可用起点，不能静默拼接。
"""
import json, os, re, sys, time, urllib.request
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _fh          # 数据源健康上报，见 _fh.py 开头的说明
import _td          # 交易日历 + 北京时钟，见 _td.py 开头的说明
import _net         # 请求节流 + 账单，见 _net.py 开头的说明
import _universe    # 全站唯一的标的清单，见 _universe.py 开头的说明

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(BASE, 'data')
os.makedirs(DATA, exist_ok=True)

START = date(2020, 1, 2)

# 增量窗口：覆盖约 26 个交易日，足够容错节假日。
# ⚠ 2026-12-08 从 main() 提到模块级：overlap_check / fetch_tx_full 都要用同一个数，
#   而原先它写在函数里，模块级的函数拿不到 —— 两个「40」早晚有一天不一致。
NEAR_DAYS = 40

# ⚠ 2026-11-17：名单统一到 _universe.py（原来这里手写 10 只，与 4 个脚本各一份）
#                →  (指数, 代码, 简称, 交易所)
WATCH = [(u[1], u[0], u[2], u[3]) for u in _universe.UNIVERSE]

UA = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36'}


def _get(url, referer, timeout=20, retries=5):
    """带退避重试的 GET。

    ⚠ 2026-11-12 实测踩到：这次 CI 里 `fetch_price_bfq.py` 抓到 8/10，
       而这里同一批标的、同一个接口、同样参数，**0/10**。
       对比两边代码，URL 参数一模一样，差别只有一个：
         fetch_price_bfq 重试 4 次（0.8 / 2 / 4 秒）
         这里重试 3 次（1 / 2 秒）
       东财对境外 IP 的掐断是**间歇性**的（不是按 URL 大小区分，实测同一请求
       有时通有时不通，前后差不到 1 秒），所以「多试一次」直接决定成败。
       3 次成功概率约 70%，5 次约 90% —— 这就是 8/10 和 0/10 的全部原因。

       现在统一到 5 次，退避 1/2/4/8 秒（最长约 15 秒 + 5×timeout）。
       `--refresh-prices` 是每天全量重抓，等于每天赌一次，必须把胜率拉高。
    """
    last = None
    for i in range(retries):
        _net.throttle(url)      # 见 _net.py：每次重试前都过闸门，不只是第一次
        try:
            r = urllib.request.urlopen(
                urllib.request.Request(url, headers={**UA, 'Referer': referer}),
                timeout=timeout).read()
            _net.mark(url)
            return r
        except Exception as e:
            last = e
            if i < retries - 1:
                time.sleep(min(1.0 * (2 ** i), 8.0))
    raise last


def fetch_sse(d):
    url = ('http://query.sse.com.cn/commonQuery.do?'
           f'sqlId=COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L&STAT_DATE={d}')
    js = json.loads(_get(url, 'http://www.sse.com.cn/').decode('utf-8', 'ignore'))
    out = {}
    for x in js.get('result') or []:
        if x.get('STAT_DATE') == d:
            out[x['SEC_CODE']] = float(x['TOT_VOL'])
    return out


def fetch_szse_snapshot():
    url = 'http://www.szse.cn/api/report/ShowReport?SHOWTYPE=xlsx&CATALOGID=1945&TABKEY=tab1'
    raw = _get(url, 'http://www.szse.cn/')
    if b'PK' not in raw[:4]:
        return {}
    import io, zipfile
    z = zipfile.ZipFile(io.BytesIO(raw))
    sh = z.read([n for n in z.namelist() if 'worksheets' in n][0]).decode('utf-8')
    out = {}
    for rm in re.finditer(r'<row[^>]*>(.*?)</row>', sh, re.S):
        cells = []
        for cm in re.finditer(r'<c[^>]*>(.*?)</c>', rm.group(1), re.S):
            t = re.search(r'<t[^>]*>(.*?)</t>', cm.group(1), re.S)
            v = re.search(r'<v>(.*?)</v>', cm.group(1), re.S)
            cells.append(t.group(1) if t else (v.group(1) if v else ''))
        if len(cells) < 4 or not cells[0].strip().isdigit():
            continue
        try:
            out[cells[0].strip()] = float(cells[3].replace(',', '')) / 10000.0
        except ValueError:
            continue
    return out


def fetch_price(code, market, fqt='qfq', beg='20190101'):
    """东方财富日线。fqt='qfq' 前复权 / 'bfq' 不复权。

    ⚠ 原来用腾讯 web.ifzq.gtimg.cn，但它硬上限 640 根（传 2500 直接返回空），
    只能回溯到 2024-03，撑不住 2020 年起的区间。换东财后可达上市首日。
    已验证：510880 前复权序列与腾讯重叠 751 天，中位差 0.0000%、最大差 0.177%。

    beg 参数是 2026-11-12 下午加的：日常增量只需要近 40 天，
    传一个近的起点能把响应体从 1900 根降到 ~30 根，境外 IP 被掐断的概率明显下降。
    不传时仍是 20190101（回补 / 强制全量走这条）。
    """
    secid = ('1.' if market == 'SSE' else '0.') + code
    fq = 1 if fqt == 'qfq' else 0
    url = ('https://push2his.eastmoney.com/api/qt/stock/kline/get?'
           f'secid={secid}&fields1=f1,f2&fields2=f51,f53&klt=101&fqt={fq}'
           f'&beg={beg}&end={_td.bj_today():%Y%m%d}')
    js = json.loads(_get(url, 'https://quote.eastmoney.com/').decode('utf-8', 'ignore'))
    kl = (js.get('data') or {}).get('klines') or []
    # ⚠ 原来这里是 `if p[0] >= today: continue` —— 无条件丢弃当日。
    #   本意是防盘中半日价（对），但把「今天已收盘」和「今天正在盘中」
    #   当成同一件事，于是收盘后跑也照样扔。
    #   实测后果：CI 在**北京 18:38** 跑，收盘价已定稿 3 小时 38 分，
    #   末日期仍然永远停在 T-1 → 页面天天「落后 1 天」，且永远修不好。
    #   改由 _td.accept_day() 判断「这一根定稿了没有」，而不是「是不是今天」。
    out = []
    for s in kl:
        p = s.split(',')
        if len(p) < 2 or not _td.accept_day(p[0]):
            continue
        out.append((p[0], float(p[1])))
    return out


# ══════════════════════════════════════════════════════════════════════════
# 备用源：腾讯 fqkline（只在东财失败时兜底，不替换主力）
# ══════════════════════════════════════════════════════════════════════════
#
# ⚠ 为什么不直接换成腾讯：单次硬上限 640 根（实测请求 640/641/1000 都只回 641、
#   且返回的是窗口内【最后】640 根），1900 根要翻 3 页。日常增量只需要近 40 天，
#   一页够；但全量回补/除权重算就必须翻页，翻页成功率和一致性都不如东财一次给全。
#   所以分工是：东财 = 主力（能全量、能回补）；腾讯 = 兜底（近端增量 + 必要时翻页全量）。
#
# ⚠⚠ 口径：老注释写「前复权两个源会差一个分红额，所以 qfq 不能混源」——**错的，已改**。
#   2026-12-08 实测 27 只、每只近 60 个交易日逐日比对（含 159545 / 510880 这两只
#   真分过红的）：
#       27/27 全部「最大差 0.000000」
#   全序列再抽查两只（510300 1923 根 / 159545 643 根，用翻页拼出来的）：
#       最大差 0.001 —— 来源是腾讯只给 3 位小数，东财给到更多位，是【取整差】不是【口径差】。
#   这就是 TX_TOL = 0.002 的来历：上界 0.0005 的 4 倍，既容得下取整，
#   又挡得住真正的除权重算（一次分红至少是 0.01 量级）。
#
# ⚠ 但兜底也不能闭眼接：**前复权会因分红整体重算**，所以腾讯给的近端尾巴必须
#   和旧序列在重叠区对得上才允许接。对不上（=分红）就转全量重抓，而不是硬拼。
#   这条检查本来就有（重叠校验），这里只是让它对「混源」也生效。
TX_URL = ('https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?'
          'param={sym},day,{beg},{end},{n},qfq')
TX_MAX_BARS = 640          # 实测硬上限 641，取 640 留一格余量
TX_TOL = 0.002             # 腾讯 3 位小数、东财更多位 → 取整差上界 0.0005，留 4 倍
TX_MAX_PAGES = 6           # 6×640 = 3840 根，够覆盖 2020 年至今（最长 510300 的 1923 根）


def _ymd(s):
    """日期统一成腾讯要的 2026-12-08 形式。

    东财要 20261208，腾讯要 2026-12-08 —— 同一个 beg 变量两边格式不同，
    传错不会报错，只会得到一段「起点不对」的空数据，极难发现。所以统一在这里转。
    """
    if not s:
        return ''
    if not isinstance(s, str):
        return s.isoformat()
    t = s.replace('-', '')
    return f'{t[0:4]}-{t[4:6]}-{t[6:8]}' if len(t) >= 8 else s


def parse_tx(js, sym):
    """腾讯 fqkline → [(date, close), ...]。

    ⚠⚠ 行格式是 [日期, 开, 收, 高, 低, 量]，收盘在 **row[2]**；
       东财是字符串 "日期,收盘,量"，收盘在 split(',')[1]。列位置不同，
       照抄东财的 p[1] 会拿到开盘价 —— 不会报错、开收通常只差千分之几，
       但价格曲线会整体偏差一点点。所以解析单独成函数、单独被测。
    ⚠ key 有两个：qfq 请求回 qfqday，bfq 请求回 day（腾讯两套命名）。
    """
    node = (js.get('data') or {}).get(sym) or {}
    k = node.get('qfqday') or node.get('day') or []
    out = []
    for row in k:
        if len(row) < 3:
            continue
        if not _td.accept_day(row[0]):
            continue
        out.append((row[0], float(row[2])))
    return out


def fetch_tx(code, market, beg=None, end=None, n=TX_MAX_BARS):
    """从腾讯拉一段前复权日线。返回 [(date, close), ...]。

    ⚠ 只试 2 次。兜底源的定位是「快速失败、立刻交回」，不是「在原源上耗时间」：
       东财已经失败过一次了，再在腾讯上耗 5 次重试，只是把整轮拖长。
    """
    sym = ('sh' if market == 'SSE' else 'sz') + code
    url = TX_URL.format(sym=sym, beg=_ymd(beg), end=_ymd(end), n=n)
    last = None
    for i in range(2):
        _net.throttle(url)
        try:
            raw = urllib.request.urlopen(
                urllib.request.Request(url, headers={**UA, 'Referer': 'https://gu.qq.com/'}),
                timeout=25).read()
            _net.mark(url)
            return parse_tx(json.loads(raw.decode('utf-8', 'ignore')), sym)
        except Exception as e:
            last = e
            if i == 0:
                time.sleep(1.0)
    raise last


def fetch_tx_full(code, market, start=None, end=None):
    """腾讯翻页拼全量。返回 [(date, close), ...]。

    ⚠ 翻页方向必须是【从近往远】，不能反过来。
      实测 param=...,2020-01-01,2022-12-31,640,qfq 返回的是窗口内【最后】640 根
      （起点 2020-05-19，不是 2020-01-01）。也就是说「给区间 + 640」拿到的是区间尾部，
      想拿更早的必须把 end 往前推 —— 而不是把 start 往后推。
      按 start 往后推的话，第一次就会拿到 2022 年的尾巴，永远回不到 2020。

    ⚠ 前复权值会随分红整体重算，所以翻页必须在【同一次运行内】、
      各页之间只隔几秒完成 —— 隔天拼出来的序列可能一页一个复权因子，
      接缝处会出现一个假的跳空。这也是它只做兜底、不做主力的原因之一。
    """
    s = _ymd(start) if start else _ymd(START)
    e = _ymd(end) if end else _ymd(_td.bj_today())
    out, pages = [], 0
    while pages < TX_MAX_PAGES:
        pages += 1
        part = fetch_tx(code, market, beg=s, end=e)
        if not part:
            break
        out = part + out
        if part[0][0] <= s:
            break
        e = (date.fromisoformat(part[0][0]) - timedelta(days=1)).isoformat()
        time.sleep(1.2)
    if not out:
        return []
    dedup = {d: c for d, c in out}          # 翻页边界可能重叠一天
    return [[d, dedup[d]] for d in sorted(dedup)]


def overlap_check(pairs, have, src, near=NEAR_DAYS):
    """重叠校验：返回 (overlap, diff)。

    ⚠ 容差按来源分（来历见上面 TX_TOL）：
      东财 vs 东财 → 1e-6：同一个接口、同一次复权算法，同一天必须【完全相等】。
                     这是「有没有除权」最灵敏的判据，放松一点就漏分红。
      腾讯 vs 东财 → TX_TOL：腾讯只给 3 位小数，全序列实测最大差 0.001（纯取整）。
    ⚠ 抽成函数是为了能离线测 —— 容差写死在循环里就只能靠跑真接口验，
      而真接口一天只让试几次。
    """
    old = {d: c for d, c in have[-near:]}
    overlap = [(d, c, old[d]) for d, c in pairs if d in old]
    tol = 1e-6 if src == '东财' else TX_TOL
    diff = [x for x in overlap if abs(x[1] - x[2]) > tol]
    return overlap, diff


def _grab(code, mk, beg, full=False, em_first=True,
          em_fn=None, tx_tail_fn=None, tx_full_fn=None):
    """抓一只标的的前复权收盘价：东财优先，失败走腾讯。

    返回 (pairs, src, err, em_err)：
        pairs  = [(date, close), ...] 或 None
        src    = '东财' / '腾讯' / None
        err    = 两个源都失败时的原因
        em_err = 东财这次失败的原因（成功了就是 None）—— 用来数「连续几只挂」，
                 连续 3 只挂就说明不是个别问题，后面的直接走腾讯，别把 27×15 秒
                 的退避睡在一条已经断掉的路上。

    ⚠ 抽成函数、把三个源做成可注入参数，理由和 fetch_price_bfq.acquire 一样：
      兜底分支的触发条件是「东财失败」。东财一通，这段代码就永远不执行 ——
      一段从未被跑过的错误处理，和没有错误处理是一回事，只是更让人安心。
    """
    em_fn = em_fn or fetch_price
    tx_tail_fn = tx_tail_fn or fetch_tx
    tx_full_fn = tx_full_fn or fetch_tx_full

    em_err = None
    if em_first:
        try:
            p = em_fn(code, mk) if full else em_fn(code, mk, beg=beg)
            if not p:
                raise RuntimeError('空返回')
            return p, '东财', None, None
        except Exception as e:
            em_err = f'{type(e).__name__}: {e}'

    try:
        p = tx_full_fn(code, mk) if full else tx_tail_fn(code, mk, beg=beg)
        if not p:
            raise RuntimeError('空返回')
        return p, '腾讯', None, em_err
    except Exception as e2:
        if em_err:
            return None, None, f'东财 {em_err} / 腾讯 {type(e2).__name__}: {e2}', em_err
        return None, None, f'腾讯 {type(e2).__name__}: {e2}（东财本轮已放弃）', em_err


def main():
    start = START
    end = _td.bj_today()

    # ---- 调度：价格段 / 份额段各自可单独跑 ----
    #
    # ⚠⚠ 2026-11-12 晚：这两段被拆开，因为【共用同一个出口 IP 的配额】。
    #   它们读写的文件本来就不重叠（prices.json / shares.json），
    #   唯一的问题是：价格段打东财 push2his（该域名大约容忍十几次请求），
    #   份额段打上交所（另一个域名，不抢东财配额）。放在同一个 job 里，
    #   价格段永远排在后面、永远抢不到配额 —— 实测 1/10。
    #
    #   拆开之后各拿一份 IP，互不影响。
    #   不带任何开关时仍然是「两段都跑」，所以本地手动回补的行为不变。
    shares_only = '--shares-only' in sys.argv
    prices_only = '--prices-only' in sys.argv
    if shares_only and prices_only:
        raise SystemExit('✗ --shares-only 和 --prices-only 不能同时用')

    if not shares_only:
        _fetch_prices(start, end)
    else:
        print('\n价格：跳过（--shares-only）')

    if not prices_only:
        _fetch_shares(start, end)
    else:
        print('\n份额：跳过（--prices-only）')


def _fetch_prices(start, end):
    """价格段：前复权收盘价（画曲线用）。

    ⚠ 2026-11-12 晚从 main() 抽出来，为的是能单独跑。
    """
    px_fp = os.path.join(DATA, 'prices.json')
    prices = json.load(open(px_fp, encoding='utf-8')) if os.path.exists(px_fp) else {}

    # ---- 价格 ----
    #
    # ⚠⚠ 2026-11-12 晚：这两段（价格 / 份额）的先后顺序被【调换过】。
    #   原来是「份额 → 价格」。当时看着合理（份额是主数据），实际是个陷阱：
    #   份额段按日历天算缺口，要打 846 次上交所请求；
    #   等它打完，同一个 IP 紧接着去打东财，就是 0/10。
    #
    #   而份额段根本没必要排在前面 —— 它和价格段读写的文件完全不重叠
    #   （shares.json / prices.json），谁先谁后不影响结果。
    #   既然不互相依赖，就该让【请求数少的那个先跑】：
    #   价格段 10 次（增量模式），份额段最多几百次。
    #   先跑 10 次的，它面对的是一个干净 IP；跑完再让份额段去消耗配额。
    #
    #   一句话：**互不依赖的两步，顺序不该按「谁重要」排，该按「谁会污染谁」排。**
    #   这条同时解释了为什么 fetch_price_bfq（第 2 位跑）7/10、
    #   而这里（第 6 位跑）0/10 —— 当时我以为是重试次数问题，其实一半是排队位置。
    #
    # ⚠ 2026-11-12 发现的问题：这段原来是「起点够早就跳过」，
    #   于是回补一次成功后，它【永远不会再更新】—— prices.json 会永久停在回补那天。
    #   而这正是页面画价格曲线用的数据（前复权），停更了却没有任何提示。
    #   修法一（当天上午）：加 --refresh-prices 无条件全量重抓。
    #   修法二（当天下午，就是下面这段）：不再无条件全量。
    #
    # ⚠⚠ 为什么放弃了「每天全量」：
    #   实测当天 CI 里 fetch_price_bfq 抓到 8/10、这里 0/10。两边 URL 参数一模一样，
    #   差别只有重试次数。而 --refresh-prices 是【每天】赌一次 10 只 × 1900 根，
    #   任何一次全挂，价格曲线就停一天。**把「偶发失败」变成了「每天一次风险」。**
    #
    # 新做法，分两步：
    #   第一步：只抓最近 40 天（数据量减少约 95%，掐断概率大幅下降）。
    #   第二步：拿这 40 天和旧数据【重叠区逐日比对】——
    #           数值对得上 → 说明没分红除权，把新的接上去就行（增量，够用）；
    #           数值对不上 → 说明发生过除权重算，必须【全量重抓整段】。
    #
    # 为什么这个判据是对的：前复权序列一旦某只分红，历史值会整体重算，
    # 同一天会出现两个价。所以「重叠区是否吻合」正是除权的直接指纹 ——
    # 不需要猜哪天分红，让数据自己说。
    refresh = '--refresh-prices' in sys.argv

    print('\n价格：' + ('（强制全量刷新）' if refresh else '（增量 + 重叠校验）'))
    ok_codes, bad_codes, full_codes = [], [], []   # 本次抓到的 / 失败的 / 被迫全量的

    # ⚠ 上市日基线，和 fetch_price_bfq.py 共用同一个文件。
    #   为什么不各自维护一份：这两条链路说的是同一个事实（这只哪天上市），
    #   分两处存必然有一天不一致，而不一致的表现是「一条链路正常、另一条天天失败」，
    #   极难和二为一 —— 这正是当下这个 bug 的样子。
    try:
        _LISTING = json.load(open(os.path.join(DATA, 'listing_first.json'),
                                  encoding='utf-8')) or {}
    except Exception:
        _LISTING = {}

    # ── 备用源状态（2026-12-08 新增）────────────────────────────────────
    #
    # ⚠ em_streak：东财连续失败几只。到 EM_GIVE_UP 就【这只之后的全部改走腾讯】。
    #   为什么要有它：东财拒绝 runner 时是「一拒到底」（27 只 × 5 重试 ×
    #   1/2/4/8 秒退避 ≈ 每只 15 秒 → 全轮 6~7 分钟全在睡一条已经断掉的路）。
    #   而实测这种时候腾讯是通的（bfq 那天就是 27/27 全走腾讯过来的）。
    #   所以不是「再努力一下」，是「早点承认，换路」。
    #   只按连续失败计数、不按单只判断：单只失败是真故障（该走兜底），
    #   连续 3 只失败才是「这个出口的整体问题」。
    em_streak, em_gave_up = 0, False
    EM_GIVE_UP = 3
    tx_codes, escalated = [], []

    for idx, code, name, mk in WATCH:
        need = start.isoformat()
        have = prices.get(code) or []

        # 没有旧数据、或旧数据起点不够早 → 只能全量（这是回补，不是日常）
        #
        # ⚠⚠⚠ 2026-11-12 深夜：这个判据和对面的 fetch_price_bfq.need_full
        #   犯了【同一个错】，而且是同一个错在两条链路上各写了一遍（7.26 的母题）。
        #
        #   原判据：have[0][0] > need（起点晚于 2020-01-02 → 全量重抓）。
        #   但 588000 上市 2020-11-16、159545 上市 2024-04-15 ——
        #   **起点天生就晚，不可能更早**。于是这两只每天被判「需全量」，
        #   每天重抓 1900 根，每天失败。日志里它们一直显示「失败」，
        #   而我此前一直以为是东财掐断 —— 其实掐断只是让它必然失败，
        #   根因是我们在要求一件拿不到的事。
        #
        #   修法和 bfq 那边共用同一个 listing_first.json：
        #     起点晚且已到达它自己最早可得的那天 → 是上市晚，走增量；
        #     起点比已知上市日还晚 → 是真缺数据，才全量。
        _first = _LISTING.get(code)
        _is_late_listing = bool(_first) and have and have[0][0] <= _first
        full = (not have or refresh
                or (have[0][0] > need and not _is_late_listing))
        beg = (_td.bj_today() - timedelta(days=NEAR_DAYS * 2)).strftime('%Y%m%d')

        em_first = em_streak < EM_GIVE_UP
        p, src, err, em_err = _grab(code, mk, beg, full=full, em_first=em_first)
        if em_first:
            em_streak = em_streak + 1 if em_err else 0
            if em_streak >= EM_GIVE_UP and not em_gave_up:
                em_gave_up = True
                print(f'  ⚠ 东财已连续 {em_streak} 只失败 → 本轮剩余标的直接走腾讯备用源')

        if err:
            bad_codes.append(code)
            print(f'  {code} {name} 失败：{err}（旧数据保留，不做任何写入）')
            time.sleep(0.3)
            continue

        if src == '腾讯':
            tx_codes.append(code)

        if full:
            prices[code] = [[d, c] for d, c in p]
            ok_codes.append(code)
            full_codes.append(code)
            print(f'  {code} {name} {"全量刷新" if refresh else "全量"} {len(p)} 根'
                  f'  {p[0][0]} → {p[-1][0]}  [{src}]')
            time.sleep(0.3)
            continue

        # 日常路径：重叠校验（同一个日期，两边的前复权价应该相等）
        overlap, diff = overlap_check(p, have, src)

        if not overlap or diff:
            # ★ 没重叠 / 重叠区对不上 = 停机太久或发生过除权，历史必须整段重算
            why = ('无重叠（停机太久）' if not overlap else
                   f'⚠ 重叠区 {len(diff)}/{len(overlap)} 天不一致'
                   f'（示例 {diff[0][0]}: {diff[0][2]} → {diff[0][1]}）')
            print(f'  {code} {name} {why} → 全量重抓')
            # ⚠ 东财给的尾巴对不上 → 用东财全量重算（它才是主力，复权因子以它为准）；
            #   腾讯给的尾巴对不上 → 用腾讯翻页全量重算（此刻东财还在拒）。
            p2, src2, err2, _ = _grab(code, mk, beg, full=True, em_first=(src == '东财'))
            if err2:
                bad_codes.append(code)
                print(f'  {code} 全量失败 {err2}（⚠ 旧序列可能已过期，未做任何写入）')
            else:
                prices[code] = [[d, c] for d, c in p2]
                ok_codes.append(code)
                full_codes.append(code)
                escalated.append(code)
                if src2 == '腾讯' and code not in tx_codes:
                    tx_codes.append(code)
                print(f'  {code} {name} 全量 {len(p2)} 根  {p2[0][0]} → {p2[-1][0]}  [{src2}]')
            time.sleep(0.3)
            continue

        # 重叠区完全吻合 → 只把新日期接上去
        merged = [list(x) for x in have]
        have_last = merged[-1][0] if merged else ''
        added = [[d, c] for d, c in p if d > have_last]
        prices[code] = merged + added
        ok_codes.append(code)
        print(f'  {code} {name} 增量 +{len(added)} 天（重叠 {len(overlap)} 天吻合）'
              f' → 末 {prices[code][-1][0]}  [{src}]')
        time.sleep(0.3)

    json.dump(prices, open(px_fp, 'w', encoding='utf-8'), ensure_ascii=False)
    print(f'价格完成 → {px_fp}'
          + (f'（其中 {len(full_codes)} 只走了全量：{" ".join(full_codes)}）' if full_codes else ''))

    # 上报。这里必须报 —— 因为 prices.json 曾经完全不在这条链上，
    # 页面上的价格曲线会一天天变旧而没人知道（这就是 ⑤ 号静默失败）。
    #
    # ⚠⚠ 2026-11-12 当天踩的坑，务必记住：
    #   我第一次写的是 _got = len([k for k,v in prices.items() if v]) ——
    #   而 prices 是【先把旧文件读进来】的字典，失败的代码保留旧值，
    #   所以就算 10 只全失败，_got 仍然是 10，上报「ok 10/10 正常」。
    #   同一次运行里，日志写着 10 行「失败」，体检栏却显示「全部正常」。
    #   这跟我在 fetch_price_bfq.py 里专门写注释防的是同一个错误，还是又犯了一遍。
    #   **判据必须是「本次抓取的结果」，不是「合并后字典的长度」。**
    #
    # ⚠⚠ 2026-11-12 晚再修一次，因为「本次抓取的结果」这个说法还是不够细：
    #   那天日志写的是「1 只走了全量（510050）」，上报 got=1/want=10，看着对；
    #   但 last 用的是 max() ——
    #       _last = max(v[-1][0] for v in prices.values() if v)
    #   510050 一只前进到 11-12，就把整项的 last 拉到 11-12 → lag=0 →
    #   页面显示「2026-11-12 · 当日 · 1/10」，读起来像「今天更新了，只是慢半拍」。
    #   **实际是 9 只停更，体检栏报「落后 0 天」。**
    #   这比「全失败」更危险：全失败至少是 ❌，这个是好听的假话。
    #
    #   所以 last 不能用 max。改用 _fh.majority_last()：取「多数资产所在的那一天」，
    #   并且把「比这天更晚的有几只」单独报出来（那几只是特例，不能拿来给整项贴金）。
    _last, _ahead, _behind, _tail_n = _fh.majority_last(
        [prices.get(w[1]) or [] for w in WATCH])
    # 全失败时，仍要从旧文件里读出「曲线停在哪一天」——
    # 报「停在 11-11」比报「没有日期」有用得多，因为前者能直接算出落后几天。
    # 这和 fetch_price_bfq.py 的处理保持一致（那边也是读旧文件的末日期）。
    if _last is None:
        _last, _ahead, _behind, _tail_n = _fh.majority_last(list(prices.values()))
    _want = len(WATCH)
    _got = len(ok_codes)
    # ⚠ 两个方向都要写进 note：
    #   更晚的（个别标的提前一天）说明「这个日期不是全体的成绩」；
    #   更早的（真停更）说明「还有几只没跟上」。只写前者会美化，只写后者会漏特例。
    _lead = ''
    if _ahead:
        _lead += f'；{_ahead} 只已到更晚一天'
    if _behind:
        _lead += f'；{_behind} 只仍停在更早的日期'
    if not ok_codes:
        _fh.report('price_qfq', '价格（前复权，画曲线用）', 'fail',
                   last=_last, got=0, want=_want,
                   note=f'本次 0/{_want} 只，沿用旧价，价格曲线不会前进'
                        f'（东财与腾讯备用源均失败）')
    else:
        # ⚠ 混源必须上屏。口径已逐日验过（27 只 × 60 天，差 0.000000），
        #   但读页面的人有权知道今天有哪几只不是主力源给的。
        #   这和 bfq 那边「N 只走腾讯备用源（东财拒绝）」是同一句话，别改着改着两个说法。
        if tx_codes:
            _lead += f'；{len(tx_codes)} 只走腾讯备用源（东财拒绝）'
        _fh.report('price_qfq', '价格（前复权，画曲线用）',
                   'ok' if not bad_codes else 'partial',
                   last=_last, got=_got, want=_want,
                   note=(('全量刷新' if refresh else '') +
                         (f'；{len(bad_codes)} 只失败 {" ".join(bad_codes[:4])}'
                          f'{"…" if len(bad_codes) > 4 else ""}' if bad_codes else '') +
                         _lead).strip('；'))


def _fetch_shares(start, end):
    """份额段：只补真正缺的交易日。

    ⚠ 2026-11-12 晚从 main() 抽出来，为的是能单独跑（--shares-only）。
    打的是上交所 / 深交所，和价格段的东财不是同一个域名，配额互不影响 ——
    但也正因如此，它和价格段拆到两个 job 后，两边都能拿到干净 IP。
    """
    fp = os.path.join(DATA, 'shares.json')
    hist = json.load(open(fp, encoding='utf-8')) if os.path.exists(fp) else {}

    # ---- 份额：只补真正缺的交易日 ----
    #
    # ⚠⚠ 2026-11-12 晚改。原来这里写的是：
    #       days = [start + i 天 for i in range((end-start).days + 1)]
    #       todo = [d for d in days if d not in hist]
    #   也就是【按日历天】算缺口。实测得到 846 天「待补」，
    #   而其中 716 天是周末、其余是春节/国庆 —— 真正的缺口是 0 天。
    #
    #   代价不是「多打几次请求」那么简单，是一条完整的因果链：
    #     多打 846 次（每次还带 5 重试）→ 上交所限流 →
    #     同一进程后面的东财价格段 0/10 → 「落后 1 天 → 曲线不前进」
    #   一个 bug 喂出另一个 bug，日志上看起来是两件事。
    #
    #   现在的判据：从本地价格文件反推真实交易日（交易所真实开市日，自带节假日），
    #   再和已有日期做差。**已有 1661 天 = 真实交易日 1661 天，缺 0 天。**
    todo = _td.missing_trading_days(hist.keys(), start.isoformat())
    if todo is None:
        # 价格文件读不到（首次部署）→ 降级成「只补最近 5 个日历天」，
        # 绝不再退回「全区间日历天」那种打法。
        todo = [(end - timedelta(days=i)).isoformat() for i in range(5)][::-1]
        print('  ⚠ 无价格文件可反推交易日，降级为只补最近 5 个日历天')
    print(f'份额：需回补 {len(todo)} 个交易日（已有 {len(hist)} 天）')
    sse_codes = {w[1] for w in WATCH if w[3] == 'SSE'}
    ok = 0
    for i, d in enumerate(todo):
        try:
            sse = fetch_sse(d)
        except Exception:
            sse = {}
        if not sse:
            continue
        rec = {c: round(v, 2) for c, v in sse.items() if c in sse_codes}
        if rec:
            hist.setdefault(d, {}).update(rec)
            ok += 1
        if i and i % 20 == 0:
            print(f'  {d}  已补 {ok} 天', flush=True)
    # 深市只有快照
    try:
        snap = fetch_szse_snapshot()
        last = sorted(k for k, v in hist.items() if '510300' in v)[-1]
        got = {c: round(v, 2) for c, v in snap.items() if c in {w[1] for w in WATCH if w[3] == 'SZSE'}}
        hist.setdefault(last, {}).update(got)
        print(f'  深市快照写入 {last}：{len(got)} 只')
    except Exception as e:
        print('  深市失败', e)

    json.dump(dict(sorted(hist.items())), open(fp, 'w', encoding='utf-8'), ensure_ascii=False)
    print(f'份额完成：{len(hist)} 天 → {fp}')

    # ── 上报 ────────────────────────────────────────────────────────────
    # ⚠⚠⚠ 2026-11-30 深夜补。这是「数据明明更新了、页面却说没更新」的根因。
    #
    #   现场：11-30 晚上
    #     22:03  fetch_etf.py 跑 → 上交所还没发布 → 记一笔
    #            「ok / last=2026-11-27 / 今日无新数据」
    #     22:1x  fetch_history.py --shares-only 跑 → 上交所发布了
    #            → 把 11-30 的份额**写进了 shares.json**
    #            → **但它一行状态都没上报**
    #
    #   于是 shares.json 里明明白白有 11-30，体检栏却还读着 22:03 那条
    #   「停在 11-27」。**同一个提交里，数据和自述互相矛盾。**
    #   用户看到的就是「11.30 号没更新吗」—— 而净流入其实已经算对了
    #   （flows 里 11-30 是 −145.76 亿，确实用了当天份额）。
    #
    #   为什么之前没发现：两条写入路径只有一条上报。
    #   份额有【两个入口】（fetch_etf 的日常抓取、fetch_history 的回补），
    #   而「数据改了要记账」这件事只写在了其中一个入口里 ——
    #   和「改一处忘一处」是同一个病的第 N 次。
    #
    #   ⇒ 记账的责任属于**文件**，不属于**某个脚本**：
    #     谁最后写了 shares.json，谁就要把 shares 的当前状态说清楚。
    #     这里按「落地后的事实」上报，而不是按「本次抓到了几只」上报，
    #     所以即使本次一只没补（todo 为空），也不会把状态说错。
    _sse_days = sorted(k for k, v in hist.items() if '510300' in v)
    _last = _sse_days[-1] if _sse_days else None
    _core = [u[0] for u in _universe.UNIVERSE if u[3] == 'SSE' and u[5] == 'core']
    _got = len([c for c in _core if c in (hist.get(_last) or {})])
    _today = _td.bj_today_str()
    if not _last:
        _fh.report('shares', 'ETF 份额（上交所，全站唯一事实层）', 'fail',
                   last=None, got=_got, want=len(_core),
                   note='shares.json 里没有任何交易日')
    elif _last != _today:
        # 和 fetch_etf 的措辞保持一致：非交易日/未发布不是错误，只是数据没前进。
        _fh.report('shares', 'ETF 份额（上交所，全站唯一事实层）', 'ok',
                   last=_last, got=_got, want=len(_core),
                   note='今日无新数据（非交易日或尚未发布）')
    else:
        _added = len([d for d in todo if d in (_sse_days or [])]) if todo else 0
        _fh.report('shares', 'ETF 份额（上交所，全站唯一事实层）', 'ok',
                   last=_last, got=_got, want=len(_core),
                   note=f'本次新增 {_added} 天' if _added else '本次无新增（回补）')


if __name__ == '__main__':
    main()
