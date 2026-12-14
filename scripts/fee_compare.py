# -*- coding: utf-8 -*-
"""fee_compare.py — 同一只基金 A/C 份额与申赎费用的真实成本对比（v2.2.0 新增，纯离线）

销售偏爱推 C 类（"当期不收申购费"），但 C 类的销售服务费是按天计提的：
拿满一年以上，C 往往反而比 A 贵。本模块把两边的**一次性费**（申购费、赎回费）
与**按天费的年费**（管理费+托管费+销售服务费合计）合成"持有 N 天的总成本"，
算出：

  1. 临界持有天数（A、C 累计成本相等的那一天）与临界月数；
  2. 30/90/180/365/730/1095 天的成本对比表（谁更省、差多少元）；
  3. 红旗：拿得过临界点还在用 C、银行柜面申购费不打折、赎回费档位缺失
     （7 天内通常 1.5% 惩罚性赎回费）等，全部换算成"按 1 万元算多花 X 元"。

所有数字来自用户/合同文件（基金法律文件、销售页面），模块不联网、无第三方依赖。

用法示例
--------
1) 标准写法：分别给 A、C 的申购费/年费/赎回费（都是百分比数字，0.15 即 0.15%）::

     python scripts/fee_compare.py --product "易方达蓝筹精选混合" --amount 10000 \\
         --a-sub 0.15 --a-yearly 1.50 --a-redeem 0.50 \\
         --c-sub 0 --c-yearly 2.00 --c-redeem 0 --hold-days 400

2) 简写：``--a 申购费/年费/赎回费``、``--c 申购费/年费/赎回费``（斜杠分隔）::

     python scripts/fee_compare.py --a 0.15/1.50/0.50 --c 0/0.50/0.20 --hold-days 200
     # 含义：A 申购费 0.15%、年费合计 1.50%、赎回费 0.50%；C 申购费 0、年费 0.50%、赎回费 0.20%
     # 也接受 "--a 0.15/1.5/0.5 --a-name 005827" 这种带份额代码的写法

3) 只想知道拿多久该换 A（不打算给持有期）::

     python scripts/fee_compare.py --product "沪深300指数A/C" --amount 50000 \\
         --a-sub 0.12 --a-yearly 1.0 --c-yearly 1.6 --json

导出 Markdown 报告：加 ``--out 报告.md``；不写查验历史库：加 ``--no-store``。
"""
import argparse
import datetime
import json
import os
import re
import sys

sys.dont_write_bytecode = True  # 交付包禁止 .pyc 字节码残留

try:
    from . import check_store
except ImportError:  # 直跑 python scripts/fee_compare.py 时没有包上下文
    import check_store

try:
    from . import pytext
except ImportError:
    import pytext

RED, WARN, INFO, OK = "red", "warn", "info", "ok"
LEVEL_ICON = {RED: "🔴", WARN: "🟡", INFO: "ℹ️", OK: "✅"}
DISCLAIMER = ("> 免责：本测算基于用户提供的合同数字，不构成投资建议；"
              "请以保险合同/基金法律文件为准。")
DAYS_GRID = [30, 90, 180, 365, 730, 1095]
KEY_SUB, KEY_YEARLY, KEY_REDEEM, KEY_NAME = '申购费%', '年费%', '赎回费%', '份额名'
DEFAULT_MIN_DAYS, DEFAULT_MAX_DAYS = 1, 3650


# ---------------------------------------------------------------- 小工具


def _f(v, default=0.0):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return default if f != f else f


def _money(v):
    if v is None:
        return '—'
    v = _f(v)
    if abs(v) >= 10000:
        return '%s 万元' % ('%g' % round(v / 10000.0, 4))
    return '%s 元' % ('%g' % round(v, 2))


def _pct(v, nd=2):
    return '—' if v is None else '%.*f%%' % (nd, _f(v))


def _days_phrase(d):
    """天数 → 白话：'45 天（约 1.5 个月）' / '约 1.2 年'。"""
    d = _f(d)
    if d <= 0:
        return '—'
    if d < 730:
        return '%g 天（约 %.1f 个月）' % (round(d), d / 30.44)
    return '%g 天（约 %.1f 年）' % (round(d), d / 365.0)


_ALIASES = {KEY_SUB: (KEY_SUB, '申购费', 'sub', 'subscription'),
            KEY_YEARLY: (KEY_YEARLY, '年费', 'yearly'),
            KEY_REDEEM: (KEY_REDEEM, '赎回费', 'redeem', 'exit')}


def norm_side(side, name=''):
    """把一侧份额的费率规整为 {'份额名','申购费%','年费%','赎回费%','_缺失'}。

    数值统一转 float（百分比数字本身，如 0.15=0.15%）；用户没给的档位记 0.0
    并把键名收进 `_缺失`，供"赎回费档位没给全"这类提醒与报告里的"—"显示使用。
    """
    side = side or {}
    out = {KEY_NAME: str(side.get(KEY_NAME) or side.get('name') or name or '')}
    missing = []
    for key, aliases in _ALIASES.items():
        raw = None
        for alias in aliases:
            if side.get(alias) is not None:
                raw = side.get(alias)
                break
        out[key] = _f(raw)
        if raw is None:
            missing.append(key)
    out['_缺失'] = missing
    return out


def _disp(side, key):
    """报告显示：用户没给的档位显示"—"，而不是假装是 0%。"""
    if key in (side or {}).get('_缺失', []):
        return '—'
    return _pct(side.get(key))


def parse_rate_triple(text, name=''):
    """解析简写 "申购费/年费/赎回费"（如 "0.15/1.50/0.50"）→ 份额 dict。

    缺项留空（0）；分隔符支持 / 、，, | ；可在末尾多写份额名："0.15/1.5/0.5/005827"。
    """
    parts = [p.strip() for p in re.split(r'[/|,，、:：]', str(text or '')) if p.strip() != '']
    sub = yearly = redeem = None
    if parts:
        sub = _f(re.sub(r'[%%折]', '', parts[0]))
    if len(parts) > 1:
        yearly = _f(re.sub(r'[%%折]', '', parts[1]))
    if len(parts) > 2:
        redeem = _f(re.sub(r'[%%折]', '', parts[2]))
    tail = parts[3] if len(parts) > 3 else ''
    return {KEY_NAME: tail or name, KEY_SUB: sub, KEY_YEARLY: yearly, KEY_REDEEM: redeem}


# ---------------------------------------------------------------- 成本模型


def total_cost(days, amount, entry_pct=0.0, yearly_pct=0.0, exit_pct=0.0):
    """持有 days 天、投入 amount 元时的费用总成本（元）。

    entry_pct/exit_pct 一次性费用率（%），yearly_pct 按年计提的费率合计（%）。
    """
    amt = _f(amount)
    d = max(0.0, _f(days))
    return (amt * _f(entry_pct) / 100.0
            + amt * _f(yearly_pct) / 100.0 * d / 365.0
            + amt * _f(exit_pct) / 100.0)


def _side_cost(days, amount, side):
    return total_cost(days, amount, side[KEY_SUB], side[KEY_YEARLY], side[KEY_REDEEM])


def cost_table(amount, a, c, days_list):
    """两侧份额在各持有天数的总成本对比（金额取整到元）。"""
    A, C = norm_side(a, 'A'), norm_side(c, 'C')
    rows = []
    for d in days_list or []:
        ca = _side_cost(d, amount, A)
        cc = _side_cost(d, amount, C)
        ra, rc = round(ca), round(cc)
        winner = 'A' if ra < rc else ('C' if rc < ra else '持平')
        rows.append({'持有天数': int(_f(d)), '持有年数': round(_f(d) / 365.0, 1),
                     'A成本': ra, 'C成本': rc, '更省': winner, '差额': abs(ra - rc)})
    return rows


def breakeven_days(a, c, amount=10000.0, min_days=DEFAULT_MIN_DAYS, max_days=DEFAULT_MAX_DAYS):
    """A、C 累计成本相等（相等→临界）的持有天数；一侧全程更便宜时返回 None。

    对成本差做二分（对线性/近线性费用曲线都稳）。返回值保留 1 位小数。
    """
    A, C = norm_side(a, 'A'), norm_side(c, 'C')

    def diff(d):
        return _side_cost(d, amount, A) - _side_cost(d, amount, C)

    lo, hi = max(0.0, _f(min_days, DEFAULT_MIN_DAYS)), _f(max_days, DEFAULT_MAX_DAYS)
    if hi <= lo:
        return None
    f_lo, f_hi = diff(lo), diff(hi)
    if abs(f_lo) < 1e-9 and abs(f_hi) < 1e-9:
        return None  # 两侧费用曲线重合：没有临界点（由 always_cheaper 给出「按流动性选」）
    if abs(f_lo) < 1e-9:
        return round(lo, 1)
    if abs(f_hi) < 1e-9:
        return round(hi, 1)
    if f_lo * f_hi > 0:
        return None  # 区间内没有交点：一侧始终更省
    for _ in range(200):
        mid = (lo + hi) / 2.0
        f_mid = diff(mid)
        if f_mid == 0.0 or (hi - lo) <= 0.05:
            return round(mid, 1)
        if f_lo * f_mid < 0:
            hi = mid
        else:
            lo, f_lo = mid, f_mid
    return round((lo + hi) / 2.0, 1)


def always_cheaper(a, c, amount=10000.0, min_days=DEFAULT_MIN_DAYS, max_days=DEFAULT_MAX_DAYS):
    """无交点时说明哪一侧在区间内始终更省，返回 (份额字母, 一年省多少元) 或 None。"""
    A, C = norm_side(a, 'A'), norm_side(c, 'C')
    if _side_cost(min_days, amount, A) < _side_cost(min_days, amount, C):
        cheap, dear = A, C
    elif _side_cost(min_days, amount, C) < _side_cost(min_days, amount, A):
        cheap, dear = C, A
    else:
        return None
    if _side_cost(max_days, amount, cheap) > _side_cost(max_days, amount, dear):
        return None
    gap = _side_cost(365, amount, dear) - _side_cost(365, amount, cheap)
    if gap <= 0:
        return None
    return ('A' if cheap is A else 'C', round(gap))


def recommend(a, c, hold_days=None, amount=10000.0):
    """白话结论：拿不满多久选 C、拿到多久选 A，并给出按你金额的具体金额差。"""
    A, C = norm_side(a, 'A'), norm_side(c, 'C')
    be = breakeven_days(A, C, amount=amount)
    yearly_gap = abs(A[KEY_YEARLY] - C[KEY_YEARLY]) * _f(amount, 10000.0) / 100.0
    res = {'临界天数': be, '结论': '', '建议': ''}

    if be is None:
        info = always_cheaper(A, C, amount=amount)
        if info is None:
            res['结论'] = ('两类份额的费用曲线在 1 天～10 年区间里基本重合（差额不足 1 元）：'
                          '按流动性选就行，别被"免申购费"这句话影响判断。')
            res['建议'] = ('优先看赎回费档期和持有惩罚（7 天内一般收 1.5%）；'
                          '其余按你打算拿多久决定。')
            return res
        letter, gap = info
        res['结论'] = ('没有交点：同样拿 %s，%s 类全程更省，一年省约 %g 元。'
                       % (_money(amount), letter, gap))
        res['建议'] = ('直接选 %s 类；让销售说明为什么给你的是另一类（佣金差别通常在销售方，'
                       '不在你的收益里）。' % letter)
        return res

    shorter = 'C' if _side_cost(be / 2.0, amount, C) < _side_cost(be / 2.0, amount, A) else 'A'
    longer = 'A' if shorter == 'C' else 'C'
    res['结论'] = ('打算拿不满 %s就选 %s 类；超过 %s 后 %s 更省，'
                  '按 %s算一年多花 %g 元。'
                  % (_days_phrase(be), shorter, _days_phrase(be), longer,
                     _money(amount), yearly_gap))
    if hold_days:
        hd = _f(hold_days)
        ca, cc = _side_cost(hd, amount, A), _side_cost(hd, amount, C)
        pick = 'A' if round(ca) < round(cc) else ('C' if round(cc) < round(ca) else None)
        saving = abs(round(ca) - round(cc))
        if pick:
            res['建议'] = ('按你打算持有 %s算：选 %s 类，比另一类省约 %g 元'
                          '（临界点是 %s，你%s临界点）。'
                          % (_days_phrase(hd), pick, saving, _days_phrase(be),
                             '超过' if hd > be else '还没到'))
        else:
            res['建议'] = ('按你打算持有 %s算：两类成本一样（差不足 1 元），'
                          '按赎回便利性和 7 天惩罚费选。' % _days_phrase(hd))
    else:
        res['建议'] = ('先决定"这笔钱最快什么时候要用"：可能在 %s 内要用就选 %s 类；'
                      '能放 %s 以上就选 %s 类，并要求把申购费打折（第三方平台常见 1 折）。'
                      % (_days_phrase(be), shorter, _days_phrase(be), longer))
    return res


# ---------------------------------------------------------------- 主分析


def analyze(product='', amount=10000.0, a=None, c=None, hold_days=None,
            a_code='', c_code=''):
    """A/C 份额真实总成本对比 + 申赎费红旗清单。

    a/c 为 {'申购费%','年费%','赎回费%','份额名'}；年费 = 管理费+托管费+销售服务费合计。
    """
    amt = _f(amount, 10000.0) or 10000.0
    A = norm_side(a, a_code or 'A 类')
    C = norm_side(c, c_code or 'C 类')
    be = breakeven_days(A, C, amount=amt)
    rec = recommend(A, C, hold_days=hold_days, amount=amt)
    table = cost_table(amt, A, C, DAYS_GRID)

    findings = []
    questions = []

    # ① C 年费更高且预计持有超过临界天数
    if (C[KEY_YEARLY] > A[KEY_YEARLY] and be is not None and hold_days is not None
            and _f(hold_days) > be):
        hd = _f(hold_days)
        over = _side_cost(hd, amt, C) - _side_cost(hd, amt, A)
        findings.append({
            'level': WARN, 'title': '拿得比临界点久，C 的销售服务费会反超',
            'detail': ('C 类年费 %s 比 A 类 %s 高，临界点是 %s；你打算拿 %s，'
                       '已经越过临界点，选 C 要多花约 %g 元。'
                       % (_pct(C[KEY_YEARLY]), _pct(A[KEY_YEARLY]), _days_phrase(be),
                          _days_phrase(hd), max(0.0, round(over))))})
        questions.append('为什么给我的是 C 类？换成同基金 A 类（申购费打折后）总成本谁低？')
    # ② 申购费不打折
    heavy = [(label, side[KEY_SUB]) for label, side in (('A', A), ('C', C))
             if side[KEY_SUB] > 1.0]
    if heavy:
        label, pct = heavy[0]
        extra = (pct - 0.15) * amt / 100.0
        findings.append({
            'level': WARN, 'title': '申购费没打折',
            'detail': ('银行柜面不打折，第三方平台通常 1 折（%s 类申购费 %s）。'
                       '按 %s算，打折能省下约 %g 元（省 %g 元/1 万元）。'
                       % (label, _pct(pct), _money(amt), max(0.0, round(extra)),
                          round((pct - 0.15) * 100)))})
        questions.append('这只基金在你们渠道申购费打几折？不打折的话我在直销/第三方买是否更划算？')
    # ③ 赎回费档位缺失
    if KEY_REDEEM in A['_缺失'] or KEY_REDEEM in C['_缺失']:
        missing = '、'.join([n for n, side in (('A', A), ('C', C))
                            if KEY_REDEEM in side['_缺失']])
        penalty = amt * 1.5 / 100.0
        findings.append({
            'level': INFO, 'title': '赎回费档位没给全',
            'detail': ('%s 类的赎回费率没提供。7 天内通常收 1.5%% 惩罚性赎回费，'
                       '短期进出会吃掉收益：按 %s算，7 天内赎回一次就要交约 %g 元。'
                       % (missing or '一侧', _money(amt), round(penalty, 0)))})
        questions.append('请给出赎回费率表：持有 <7 天、<30 天、<1 年 各档分别收多少？')
    # ④ 临界天数很短
    if be is not None and be <= 90:
        findings.append({
            'level': INFO, 'title': '两类份额差别不大，按流动性选',
            'detail': ('临界点只有 %s，说明 A/C 的费用差在你关心的持有期内很小；'
                       '按 %s算一年差 %g 元，重点看赎回便利与惩罚费即可。'
                       % (_days_phrase(be), _money(amt),
                          round(abs(A[KEY_YEARLY] - C[KEY_YEARLY]) * amt / 100.0)))})
    # ⑤ 明确更省的份额与年度节省
    gap365 = round(abs(_side_cost(365, amt, A) - _side_cost(365, amt, C)))
    if hold_days is not None and be is not None:
        ca, cc = _side_cost(_f(hold_days), amt, A), _side_cost(_f(hold_days), amt, C)
        if round(ca) != round(cc):
            winner = 'A' if round(ca) < round(cc) else 'C'
            findings.append({
                'level': OK, 'title': '%s 类在你这个持有期更省' % winner,
                'detail': ('按持有 %s、%s 计，选 %s 类比另一类省 %g 元；'
                           '若拿满一年，两类差 %g 元。'
                           % (_days_phrase(_f(hold_days)), _money(amt), winner,
                              abs(round(ca) - round(cc)), gap365))})
    elif be is not None:
        findings.append({
            'level': OK, 'title': '记住这个切换点：%s' % _days_phrase(be),
            'detail': ('拿不满 %s选 %s 类，拿得更久选 %s 类；按 %s算，'
                       '满一年两类总费用差 %g 元。'
                       % (_days_phrase(be),
                          'C' if _side_cost(be / 2.0, amt, C) < _side_cost(be / 2.0, amt, A) else 'A',
                          'A' if _side_cost(be, amt, A) <= _side_cost(be, amt, C) else 'C',
                          _money(amt), gap365))})

    if any(f['level'] == RED for f in findings):
        verdict = '🔴 费用结构有问题：先别签字，按下面的问题逐项问清。'
    elif any(f['level'] == WARN for f in findings):
        verdict = ('🟡 %s' % rec['结论'])
    else:
        verdict = '✅ %s' % rec['结论']

    questions.append('两只份额的管理费/托管费/销售服务费分别是多少？请指到基金法律文件（'
                     '《招募说明书》费用章节）的页码。')
    questions.append('我打算持有 %s，你按这个期限给我算一遍两边的到手收益差多少？'
                     % (_days_phrase(_f(hold_days)) if hold_days else '多久（先说清）'))

    return {
        '名称': str(product or '').strip(),
        '金额': round(amt, 2),
        'A类': A,
        'C类': C,
        '临界天数': be,
        '临界月数': None if be is None else round(be / 30.44, 1),
        '成本对比': table,
        '预计持有天数': None if hold_days is None else _f(hold_days),
        '推荐': rec,
        'findings': findings,
        'verdict': verdict,
        '要问销售的问题': questions,
    }


# ---------------------------------------------------------------- 落库


def archive_code(res):
    """归档 code：FEE:{产品名 or A 份额名}，大写；两者都没有 → ''。"""
    name = str(res.get('名称') or '').strip()
    a_name = str((res.get('A类') or {}).get(KEY_NAME) or '').strip()
    base = name or a_name
    if not base or base in ('A 类', 'A'):
        if not name:
            return ''
    return ('FEE:%s' % base).strip().upper()


def to_store_payload(res):
    """analyze() 结果 → check_store.save_check payload（kind='fee'）。"""
    extra = {'金额': res.get('金额'), '临界天数': res.get('临界天数'),
             '临界月数': res.get('临界月数'), 'A类': res.get('A类'), 'C类': res.get('C类'),
             '成本对比': res.get('成本对比'), '推荐': res.get('推荐'),
             '要问销售的问题': res.get('要问销售的问题') or []}
    return {'kind': 'fee', 'code': archive_code(res),
            'name': res.get('名称') or 'A/C 份额费率对比',
            'verdict': res.get('verdict', ''),
            'findings': [{'level': f.get('level', INFO), 'title': f.get('title', ''),
                          'detail': f.get('detail', '')} for f in res.get('findings', [])],
            'extra': extra}


def store_result(res, db_path=None):
    """落库查验历史；归档环节任何失败都不阻断测算主流程。"""
    try:
        return check_store.save_check(to_store_payload(res), db_path=db_path)
    except Exception as e:  # noqa: BLE001
        return {'error': str(e)}


# ---------------------------------------------------------------- 报告


def render_md(res):
    A, C = res.get('A类') or {}, res.get('C类') or {}
    lines = ['# A/C 份额与申赎费用真实成本对比：%s' % (res.get('名称') or '未命名基金'), '',
             '- 投入金额：%s' % _money(res.get('金额')),
             '- A｜%s：申购 %s / 年费 %s / 赎回 %s'
             % (A.get(KEY_NAME) or 'A 类', _disp(A, KEY_SUB), _disp(A, KEY_YEARLY),
                _disp(A, KEY_REDEEM)),
             '- C｜%s：申购 %s / 年费 %s / 赎回 %s'
             % (C.get(KEY_NAME) or 'C 类', _disp(C, KEY_SUB), _disp(C, KEY_YEARLY),
                _disp(C, KEY_REDEEM)),
             '- 数据来源：用户提供的法律文件/销售页面数字（离线计算，不联网）｜生成时间：%s'
             % datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
             '', '## 结论：%s' % res.get('verdict', ''), '',
             '### 白话解释三个词', '',
             '- **申购费**：买入时一次性扣的钱（"1 折"就是原价的十分之一）。',
             '- **销售服务费**：C 类特有的按天计提费用，藏在净值里看不见但每天都在扣；'
             '本表的"年费"= 管理费 + 托管费 + 销售服务费合计。',
             '- **临界天数**：A 的一次性费用和 C 的按天费用刚好打平的那一天，'
             '拿不过它选 C，拿得过选 A。', '']

    be = res.get('临界天数')
    lines += ['## 临界点', '',
              '- 临界持有：%s' % (_days_phrase(be) if be is not None else
                               '区间内没有交点（一侧全程更省，见结论）'),
              '- 临界月数：%s' % (('约 %.1f 个月' % res['临界月数'])
                                if res.get('临界月数') is not None else '—'),
              '- 推荐：%s' % (res.get('推荐') or {}).get('建议', ''), '']

    table = res.get('成本对比') or []
    if table:
        lines += ['## 持有期成本对比（按 %s）' % _money(res.get('金额')), '',
                  '| 持有 | 年数 | A 成本 | C 成本 | 更省 | 差额 |',
                  '|---|---|---|---|---|---|']
        for r in table:
            lines.append('| %d 天 | %s | %s | %s | %s | %s |' % (
                r['持有天数'], r['持有年数'], r['A成本'], r['C成本'], r['更省'],
                ('%d 元' % r['差额']) if r['差额'] else '持平'))
        lines.append('')
    else:
        lines += ['## 持有期成本对比', '', '（未提供费率，算不出对比表：'
                  '请把《招募说明书》费用表里的申购费/管理费/托管费/销售服务费/赎回费抄给我。）', '']

    findings = res.get('findings') or []
    if findings:
        lines += ['## 费用红旗与说明', '', '| 级别 | 发现 | 说明（含该问什么） |', '|---|---|---|']
        for f in findings:
            lines.append('| %s | %s | %s |' % (LEVEL_ICON.get(f.get('level', INFO), 'ℹ️'),
                                               f.get('title', ''),
                                               str(f.get('detail', '')).replace('|', '／')))
        lines.append('')

    qs = res.get('要问销售的问题') or []
    if qs:
        lines += ['## 拿着这几条去问销售', '']
        lines += ['%d. %s' % (i, q) for i, q in enumerate(qs, 1)]
        lines.append('')
    lines += ['注意：C 类"当期不收申购费"不等于"更便宜"，它只是把费用改成按天收；'
              '另外持有不满 7 天的惩罚性赎回费（通常 1.5%）会直接吃掉短期收益。', '',
              DISCLAIMER]
    return '\n'.join(lines) + '\n'


# ---------------------------------------------------------------- CLI


def main(argv=None) -> int:
    try:
        from . import pytext  # noqa: F401
    except ImportError:
        import pytext
    pytext.setup()

    ap = argparse.ArgumentParser(
        description='同一只基金 A/C 份额与申赎费用的真实总成本对比')
    ap.add_argument('--product', default='', help='基金/产品名称')
    ap.add_argument('--amount', type=float, default=10000.0, help='投入金额（元，默认 1 万）')
    ap.add_argument('--a-sub', type=float, default=None, help='A 类申购费（%%）')
    ap.add_argument('--a-yearly', type=float, default=None,
                    help='A 类年费合计（%%，管理费+托管费+销售服务费）')
    ap.add_argument('--a-redeem', type=float, default=None, help='A 类赎回费（%%）')
    ap.add_argument('--c-sub', type=float, default=None, help='C 类申购费（%%）')
    ap.add_argument('--c-yearly', type=float, default=None, help='C 类年费合计（%%）')
    ap.add_argument('--c-redeem', type=float, default=None, help='C 类赎回费（%%）')
    ap.add_argument('--a', default=None, help='A 类简写：申购费/年费/赎回费，如 0.15/1.50/0.50')
    ap.add_argument('--c', default=None, help='C 类简写：申购费/年费/赎回费，如 0/0.50/0.20')
    ap.add_argument('--a-name', default='', help='A 类份额代码/名称（用于归档 code）')
    ap.add_argument('--c-name', default='', help='C 类份额代码/名称')
    ap.add_argument('--hold-days', type=int, default=None, help='预计持有天数')
    ap.add_argument('--json', action='store_true', help='输出 JSON')
    ap.add_argument('--out', default=None, help='写出 Markdown 报告的路径')
    ap.add_argument('--no-store', action='store_true', help='不写入查验历史数据库')
    ap.add_argument('--db', default=None, help='查验历史数据库路径')
    args = ap.parse_args(argv)

    a = parse_rate_triple(args.a, args.a_name) if args.a else {}
    c = parse_rate_triple(args.c, args.c_name) if args.c else {}
    if args.a_sub is not None:
        a[KEY_SUB] = args.a_sub
    if args.a_yearly is not None:
        a[KEY_YEARLY] = args.a_yearly
    if args.a_redeem is not None:
        a[KEY_REDEEM] = args.a_redeem
    if args.c_sub is not None:
        c[KEY_SUB] = args.c_sub
    if args.c_yearly is not None:
        c[KEY_YEARLY] = args.c_yearly
    if args.c_redeem is not None:
        c[KEY_REDEEM] = args.c_redeem
    if args.a_name:
        a[KEY_NAME] = args.a_name
    if args.c_name:
        c[KEY_NAME] = args.c_name

    if not a and not c:
        print('⚠ 没给任何费率：用 --a-sub/--a-yearly/--a-redeem（或简写 --a 0.15/1.50/0.50）'
              '和 --c… 至少各给一侧。')
        return 2

    res = analyze(product=args.product, amount=args.amount, a=a, c=c,
                  hold_days=args.hold_days, a_code=args.a_name, c_code=args.c_name)

    if not args.no_store:
        r = store_result(res, db_path=args.db)
        if r.get('error'):
            print('ℹ️ 历史库未写入（不影响测算）：%s' % r['error'])
        else:
            print('ℹ️ 已写入查验历史库：%s' % r.get('check_id'))

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
    else:
        print('=' * 56)
        print(res['verdict'])
        print('=' * 56)
        be = res['临界天数']
        print('临界持有：%s' % (_days_phrase(be) if be is not None else '区间内无交点（见结论）'))
        print('推荐：%s' % res['推荐']['建议'])
        print('')
        for r_ in res['成本对比']:
            print('  持有 %4d 天：A %5s 元｜C %5s 元｜更省 %s（差 %s 元）'
                  % (r_['持有天数'], r_['A成本'], r_['C成本'], r_['更省'], r_['差额']))
        for f in res['findings']:
            print('%s %s\n   %s' % (LEVEL_ICON.get(f['level'], 'ℹ️'), f['title'], f['detail']))
        if res['要问销售的问题']:
            print('\n该问销售的：')
            for i, q in enumerate(res['要问销售的问题'], 1):
                print('  %d. %s' % (i, q))
    if args.out:
        parent = os.path.dirname(os.path.abspath(args.out))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(args.out, 'w', encoding='utf-8') as fp:
            fp.write(render_md(res))
        print('报告已写入 %s' % args.out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
