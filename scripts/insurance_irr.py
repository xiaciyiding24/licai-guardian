# -*- coding: utf-8 -*-
"""insurance_irr.py — 储蓄型保险"存单变保单"真实收益测算（v2.2.0 新增，纯离线）

增额终身寿 / 年金 / 教育金 / 养老年金在银行渠道是最高发的误导场景：销售说
"利息比存款高"，但保险的真实收益不看宣传页，只看合同里的**现金价值表**——
把每年交出去的保费和某一年能拿回的现金价值列成现金流，倒推出的年化利率
（IRR）才是你真正拿到的收益率。本模块做三件事：

  1. 实测年化（IRR）：表内每个年度点各算一次，给出"最差结论"（表内最长期限）；
  2. 回本年数：第几年现金价值 ≥ 累计已缴保费（回本前退保 = 亏本金）；
  3. 红旗判定：与保证利率 / 销售演示利率 / 参考存款利率的差距，全部换算成
     "按 1 万元算亏 X 元"的具体金额，并列出下一步该问销售什么。

不联网、不第三方依赖；所有数字来自用户抄送的合同数据。

用法示例
--------
1) 已知年缴保费 + 自己抄的现金价值表（"年份:金额"，逗号或换行都行）::

     python scripts/insurance_irr.py --product "XX增额终身寿" \\
         --pay 20000 --pay-years 5 \\
         --table "1:8000, 3:30000, 5:55000, 10:66000, 20:78000" \\
         --guaranteed 2.5 --demo 3.5

2) 把合同里的现金价值表整段粘贴（本模块认"第3年 60000""第三年 6万"
   "1：12000"、全角冒号/逗号、金额里的千分位和"元"）::

     python scripts/insurance_irr.py --pay 100000 --cash-value-file cv.txt
     # cv.txt 内容形如：
     #   第1年 95000元
     #   第3年 100,000
     #   第5年 110,000元

3) 销售只肯给某一年的退保金额（趸交 5 万、第 10 年拿 6.1 万）::

     python scripts/insurance_irr.py --product "教育金年金" \\
         --pay 50000 --at 10 --value 61000 --json

导出 Markdown 报告：加 ``--out 报告.md``；不写查验历史库：加 ``--no-store``。
"""
import argparse
import datetime
import json
import math
import os
import re
import sys

sys.dont_write_bytecode = True  # 交付包禁止 .pyc 字节码残留

try:
    from . import check_store
except ImportError:  # 直跑 python scripts/insurance_irr.py 时没有包上下文
    import check_store

try:
    from . import pytext
except ImportError:
    import pytext

RED, WARN, INFO, OK = "red", "warn", "info", "ok"
LEVEL_ICON = {RED: "🔴", WARN: "🟡", INFO: "ℹ️", OK: "✅"}
DISCLAIMER = ("> 免责：本测算基于用户提供的合同数字，不构成投资建议；"
              "请以保险合同/基金法律文件为准。")

# ---------------------------------------------------------------- 现金流与 IRR


def _npv(rate, flows):
    """按年折现的净现值；迭代折现避免大年份 pow 溢出（inf 会自然传播）。"""
    total = 0.0
    df = 1.0
    base = 1.0 + rate
    if base == 0.0:
        base = 1e-12
    for i, f in enumerate(flows):
        if i:
            df /= base
        total += f * df
    return total


def solve_irr(flows, lo=-0.995, hi=3.0, tol=1e-8, max_iter=200):
    """年度净现金流的真实年化（二分法，确定性）。

    flows[0] 在 t=0；负数=用户付出的钱，正数=拿回的钱。返回小数（0.0285=2.85%）；
    区间内无根（例如全是支出、没有回款）时返回 None。
    """
    try:
        fl = [float(f) for f in (flows or [])]
    except (TypeError, ValueError):
        return None
    if len(fl) < 2:
        return None
    if all(f >= 0 for f in fl) or all(f <= 0 for f in fl):
        return None  # 没有正负交替 → 无根（全支出 / 全收入）
    lo, hi = float(lo), float(hi)
    f_lo, f_hi = _npv(lo, fl), _npv(hi, fl)
    if f_lo == 0.0:
        return lo
    if f_hi == 0.0:
        return hi
    if not (math.isfinite(f_lo) and math.isfinite(f_hi)) or f_lo * f_hi > 0:
        return None
    for _ in range(int(max_iter)):
        mid = (lo + hi) / 2.0
        f_mid = _npv(mid, fl)
        if f_mid == 0.0 or (hi - lo) <= tol:
            return mid
        if f_lo * f_mid < 0:
            hi = mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2.0


def premium_flows(pay, pay_years=1, upto_year=1, surrender_value=0.0):
    """构造年度现金流：t=0..pay_years-1 各交 pay（pay_years==1 即趸交），
    t=upto_year 拿回 surrender_value（退保/满期可取金额）。

    测到第 upto_year 年时，只计入那一刻之前已经交掉的期数（退保当年那一期不必再交），
    与 analyze() 里的"累计已缴 = 每期保费 × min(年度, 缴费年数)"保持同一口径。
    """
    pay_years = max(1, int(pay_years or 1))
    upto = max(1, int(upto_year or 1))
    flows = [0.0] * (upto + 1)
    for t in range(min(pay_years, upto)):
        flows[t] -= float(pay or 0.0)
    if surrender_value:
        flows[upto] += float(surrender_value)
    return flows


# ---------------------------------------------------------------- 现金价值表解析

_FW = {'０': '0', '１': '1', '２': '2', '３': '3', '４': '4', '５': '5', '６': '6',
       '７': '7', '８': '8', '９': '9', '：': ':', '，': ',', '　': ' ', '（': '(',
       '）': ')', '、': ',', '；': ';', '％': '%', '．': '.', '＝': '=', '－': '-'}
_CN_DIGIT = {'零': 0, '〇': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5,
             '六': 6, '七': 7, '八': 8, '九': 9}
_CN_NUM_RE = '[零〇一二两三四五六七八九十百]{1,5}'
# 金额：支持千分位（60,000 / 1,000,000）与小数，并可带 元/万/万元/亿 单位
_AMOUNT_BODY = (r'((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(万元|亿|万|千|元)?')
# 年度锚点："第3年" / "第三年度" / "5 保单年度末" / "第 10 年末"
_YEAR_RE = re.compile(r'(?:第\s*)?(\d{1,3}|%s)\s*(?:个)?(?:保单)?年(?:度)?'
                      r'(?:初|末|中)?' % _CN_NUM_RE)
_COLON_RE = re.compile(r'(?<![\d.])(\d{1,3}|%s)\s*[:=]\s*%s' % (_CN_NUM_RE, _AMOUNT_BODY))
_BARE_RE = re.compile(r'(?<![\d.])(\d{1,3})[ \t]+%s' % _AMOUNT_BODY)
_MULTI = {'万': 1e4, '万元': 1e4, '亿': 1e8, '千': 1e3, '元': 1.0, '': 1.0, None: 1.0}
PARSE_FAIL = ('现金价值表没读懂：请照合同里的《现金价值表》把它写成一行一条的'
              '「年份 金额」再发给我，例如「第3年 60000」或「3:60000」'
              '（也认「第三年 6万」、全角冒号、金额里的逗号和"元"字）。'
              '只想测一年的话，用 --at 第N年 --value 那年能拿多少钱。')


def _cn_num(text):
    """中文数字 → int（支持到百位：三十五=35、一百二十=120）。失败返回 None。"""
    s = str(text or '').strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    total, cur = 0, 0
    for ch in s:
        if ch in _CN_DIGIT:
            cur = _CN_DIGIT[ch]
        elif ch == '十':
            total += (cur or 1) * 10
            cur = 0
        elif ch == '百':
            total += (cur or 1) * 100
            cur = 0
        else:
            return None
    return total + cur


def _year_int(token):
    v = _cn_num(token)
    return v if v is not None else None


def _amount(num, unit):
    try:
        val = float(str(num).replace(',', ''))
    except (TypeError, ValueError):
        return None
    return val * (_MULTI.get(unit) or 1.0)


def _normalize(spec):
    text = str(spec).replace('\r\n', '\n').replace('\r', '\n')
    return ''.join(_FW.get(ch, ch) for ch in text)


def cash_value_table(spec):
    """把用户抄写/粘贴的现金价值表容错解析成 {年份:int → 金额:float}。

    支持："1:12000, 3:36000"、"第3年 60000"、"第三年 6万"、按换行粘贴的整表、
    全角冒号/逗号、金额内千分位与"元/万元"后缀；传入 dict 时直接规整。
    什么都没解析出来 → ValueError（白话提示怎么重抄）。
    """
    if spec is None:
        raise ValueError(PARSE_FAIL)
    if isinstance(spec, dict):
        out = {}
        for k, v in spec.items():
            y = _year_int(re.sub(r'[^0-9零〇一二两三四五六七八九十百]', '', str(k)))
            try:
                amt = float(str(v).replace(',', '').replace('元', ''))
            except (TypeError, ValueError):
                continue
            if y is not None and y >= 0 and amt >= 0:
                out[int(y)] = amt
        if not out:
            raise ValueError(PARSE_FAIL)
        return out

    text = _normalize(spec)
    out = {}
    # 第 1 轮：以"年"字锚定（最可靠，按行处理避免跨行误配）
    for line in text.split('\n'):
        for m in _YEAR_RE.finditer(line):
            y = _year_int(m.group(1))
            if y is None or y < 0 or y > 300:
                continue
            tail = line[m.end():]
            am = re.search(_AMOUNT_BODY, tail)
            if not am:
                continue
            amt = _amount(am.group(1), am.group(2))
            if amt is not None:
                out.setdefault(y, amt)
    # 第 2 轮：年份:金额 的冒号/等号写法
    if len(out) < 2:
        for m in _COLON_RE.finditer(text):
            y = _year_int(m.group(1))
            amt = _amount(m.group(2), m.group(3))
            if y is not None and 0 <= y <= 300 and amt is not None:
                out.setdefault(y, amt)
    # 第 3 轮：制表符/空格分隔的裸数字对（粘贴表格常见）
    if not out:
        for m in _BARE_RE.finditer(text):
            y = _year_int(m.group(1))
            amt = _amount(m.group(2), m.group(3))
            if y is not None and 1 <= y <= 300 and amt is not None:
                out.setdefault(y, amt)
    if not out:
        raise ValueError(PARSE_FAIL)
    return {int(k): float(v) for k, v in sorted(out.items())}


# ---------------------------------------------------------------- 小工具


def _money(v):
    if v is None:
        return '—'
    try:
        v = float(v)
    except (TypeError, ValueError):
        return '—'
    if abs(v) >= 10000:
        return '%s 万元' % ('%g' % round(v / 10000.0, 4))
    return '%s 元' % ('%g' % round(v, 2))


def _pct(v, nd=2):
    return '—' if v is None else '%.*f%%' % (nd, float(v))


def _find(findings, level, word=None):
    """按级别挑发现（可选再按标题包含的词过滤）。"""
    return [f for f in findings if f.get('level') == level
            and (word is None or word in str(f.get('title', '')))]


# ---------------------------------------------------------------- 主分析


def analyze(product='', pay=0.0, pay_years=1, table=None, at=None, value=None,
            guaranteed=None, demo=None, ref=1.5, total_premium=None):
    """保费现金流 + 现金价值表 → 实测 IRR、回本年、红旗清单。

    参数（百分比一律用"数字本身"，如 2.5 表示 2.5%）：
      product      产品名（用于结论与归档 code）
      pay          每期（每年）缴纳金额；pay_years=1 即趸交金额
      pay_years    缴费年数（默认 1=趸交）
      table        {年份: 现金价值}，一般来自 cash_value_table()
      at / value   额外的测算点：第 at 年可拿 value 元（销售口头给的那一年）
      guaranteed   合同载明的保证利率（%，未知就别传，会触发 info 提醒）
      demo         销售演示/预期利率（%）
      ref          参考年化（默认 1.5%，银行定期存款档）
      total_premium 累计总保费（用户提供时可覆盖 pay×pay_years）
    """
    pay = float(pay or 0.0)
    pay_years = max(1, int(pay_years or 1))
    ref = 1.5 if ref is None else float(ref)
    tbl = {}
    for k, v in (table or {}).items():
        try:
            y, amt = int(k), float(v)
        except (TypeError, ValueError):
            continue
        tbl[y] = amt
    if at is not None and value is not None:
        try:
            tbl[int(at)] = float(value)
        except (TypeError, ValueError):
            pass

    total = float(total_premium) if total_premium else pay * pay_years
    # total_premium 是用户对总保费的覆盖值：逐年「累计已缴」与 IRR 现金流
    # 必须同步用它摊回每年，否则顶部总额与逐年口径对不上。
    eff_pay = total / pay_years if pay_years else total
    points = sorted(y for y in tbl if y >= 0)

    rows = []
    for y in points:
        sv = tbl[y]
        paid = eff_pay * min(y, pay_years) if y else 0.0
        irr = solve_irr(premium_flows(eff_pay, pay_years, y, sv))
        rows.append({'年': y, '现价': round(sv, 2), '累计已缴': round(paid, 2),
                     'IRR%': None if irr is None else round(irr * 100.0, 4),
                     '已回本': bool(paid > 0 and sv >= paid)})
    payback = next((r['年'] for r in rows if r['已回本']), None)
    worst = None
    if rows:
        # 「最差结论」按设计定义取表内最长期限（见模块 docstring）：长期 IRR 才用于
        # 判断收益是否达标；前几年退保亏损另有红旗，不用长期 IRR 掩盖，也不拿来误判。
        w = max(rows, key=lambda r: r['年'])
        gap = None if w['IRR%'] is None else round(w['IRR%'] - ref, 2)
        worst = {'年': w['年'], 'IRR%': w['IRR%'], '现价': w['现价'],
                 '累计已缴': w['累计已缴'],
                 '白话': ('按合同这张表，第 %d 年退保能拿 %s，那时你已缴 %s；'
                          % (w['年'], _money(w['现价']), _money(w['累计已缴']))
                          + ('实测年化 %s（这几年净赚 %s）'
                             % (_pct(w['IRR%']),
                                _money(max(0.0, w['现价'] - w['累计已缴'])))
                             if w['IRR%'] is not None else
                             '只有交出去的钱、拿不回来，算不出年化'))}
        # 单列「最差一年」（IRR 最低、通常是第 1 年退保）：与长期结论并列展示，
        # 避免只看最长期限的漂亮 IRR 而忽略前期退保损失。
        low = min(rows, key=lambda r: (r['IRR%'] if r['IRR%'] is not None else -1e9))
        worst['最差一年'] = {
            '年': low['年'], 'IRR%': low['IRR%'], '现价': low['现价'],
            '累计已缴': low['累计已缴'],
            '白话': ('第 %d 年退保只能拿 %s，当时已缴 %s%s；这是表上最难看的一年，'
                     '但储蓄险通常越拿越久越好，别拿它否定整份合同。'
                     % (low['年'], _money(low['现价']), _money(low['累计已缴']),
                        '（亏 %s）' % _money(low['累计已缴'] - low['现价'])
                        if low['现价'] < low['累计已缴'] else '')),
        }

    irr_worst = worst['IRR%'] if worst else None
    compare = {'保证利率': None if guaranteed is None else float(guaranteed),
               '演示利率': None if demo is None else float(demo),
               '参考利率': ref,
               '与参考差': None if irr_worst is None else round(irr_worst - ref, 2)}

    findings = []
    questions = []
    irr_w = irr_worst
    years_w = worst['年'] if worst else None

    if not rows:
        findings.append({
            'level': INFO, 'title': '缺现金价值表，算不出真实收益',
            'detail': ('没有表里的数字，只能按销售口头说的算，等于没算。'
                       '请让销售把合同里《现金价值表》那一页拍照发你，'
                       '只看"保证现金价值"那一列。')})
        questions.append('请把合同《现金价值表》整页拍照发我（要"保证现金价值"列，'
                         '不是"中档/高档演示"列）。')
    else:
        # ① 表内最长期限仍未回本
        if payback is None:
            last = max(rows, key=lambda r: r['年'])
            loss = max(0.0, last['累计已缴'] - last['现价'])
            per_wan = (loss / last['累计已缴'] * 10000.0) if last['累计已缴'] else 0.0
            findings.append({
                'level': RED, 'title': '回本遥遥无期',
                'detail': ('按这张表，一直到第 %d 年（表内最长）现价 %s 仍低于你已缴的 %s，'
                           '退保还亏 %s；按 1 万元保费算，那时只能拿回约 %s 元。'
                           % (last['年'], _money(last['现价']), _money(last['累计已缴']),
                              _money(loss), '%g' % round(10000 - per_wan, 0)))})
            questions.append('现金价值表里第几年才追上已交保费？把那一行指给我看。')
        # ② 实测 IRR 低于参考存款利率
        if irr_w is not None and irr_w < ref:
            n = max(1, years_w or 1)
            ref_amt = 10000 * (1 + ref / 100.0) ** n
            ins_amt = 10000 * (1 + irr_w / 100.0) ** n
            findings.append({
                'level': RED, 'title': '实测年化低于参考存款利率',
                'detail': ('第 %d 年的实测 IRR 只有 %s，低于参考的 %s。白话：同样 1 万元、'
                           '同样拿 %d 年，按参考利率能变 %s 元，这份保单只给你 %s 元，'
                           '少 %s 元——它不是"利息更高的存款"。'
                           % (n, _pct(irr_w), _pct(ref), n, '%.0f' % ref_amt,
                              '%.0f' % ins_amt, '%.0f' % (ref_amt - ins_amt)))})
            questions.append('你说比存款高，那合同保证利率是多少？第几页第几条写的？')
        # ③ 实测比演示低 1 个百分点以上
        if irr_w is not None and compare['演示利率'] is not None and \
                (compare['演示利率'] - irr_w) >= 1.0:
            d = compare['演示利率']
            n = max(1, years_w or 1)
            diff_amt = 10000 * ((1 + d / 100.0) ** n - (1 + irr_w / 100.0) ** n)
            findings.append({
                'level': WARN, 'title': '演示≠保证',
                'detail': ('销售演示 %s，实测到第 %d 年只有 %s，差 %.2f 个百分点。'
                           '演示利率不等于保证利率，按 1 万元 %d 年算，两档差 %s。'
                           % (_pct(d), n, _pct(irr_w), d - irr_w, n,
                              _money(max(0.0, diff_amt))))})
            questions.append('你给的 %s 是低/中/高档演示中的哪一档？能写进合同吗？' % _pct(d))
        # ④ 前 5 年退保即亏本金
        early = [r for r in rows if 0 < r['年'] <= 5 and r['累计已缴'] > 0
                 and r['现价'] < 0.8 * r['累计已缴']]
        if early:
            e = max(early, key=lambda r: r['年'])
            back = e['现价'] / e['累计已缴'] * 10000.0 if e['累计已缴'] else 0.0
            findings.append({
                'level': WARN, 'title': '前 5 年退保即亏本金',
                'detail': ('第 %d 年现价 %s 只有已缴 %s 的 %.0f%%；这期间急用钱退保，'
                           '按 1 万元保费只拿回约 %g 元。这笔钱必须按"锁 %d 年以上"来安排。'
                           % (e['年'], _money(e['现价']), _money(e['累计已缴']),
                              e['现价'] / e['累计已缴'] * 100.0, round(back, 0),
                              payback if payback else (max(rows, key=lambda r: r['年'])['年'])))})
            questions.append('如果第 1/3/5 年急用钱要退保，我实际能拿回多少（现金价值）？')
        # ⑤ 未提供保证利率
        if compare['保证利率'] is None:
            findings.append({
                'level': INFO, 'title': '合同保证利率还没核对',
                'detail': ('只有写进合同的"保证利率/保证现金价值"才算数，'
                           '"演示/预期/计划利率"都不保证。请让销售指出条款中"保证"二字'
                           '所在的页码，抄下来再测一次。')})
            questions.append('合同的保证利率是多少？请指出条款页码（不要拿利益演示表代替）。')
        # ⑥ 确实划算（IRR≥3% 且不低于合同保证利率）
        if irr_w is not None and irr_w >= 3.0 and compare['保证利率'] is not None \
                and irr_w >= compare['保证利率']:
            findings.append({
                'level': OK, 'title': '这份合同确实划算（仍要看流动性）',
                'detail': ('第 %d 年实测 IRR %s，不低于合同保证利率 %s，也跑赢参考的 %s；'
                           '代价是前几年退保会亏本金（回本前流动性≈0），'
                           '只能用 %s 以内不动的钱买。'
                           % (years_w, _pct(irr_w), _pct(compare['保证利率']),
                              _pct(ref), ('第 %d 年回本' % payback) if payback else '很多年'))})
        # ⑥b 实测低于合同保证利率：数字与条款对不上，不能给绿灯（v2.5 修）
        elif irr_w is not None and compare['保证利率'] is not None \
                and irr_w < compare['保证利率']:
            findings.append({
                'level': RED, 'title': '实测年化低于合同保证利率',
                'detail': ('第 %d 年实测 IRR 只有 %s，低于合同保证利率 %s。'
                           '写进合同的保证现金价值不该算出更低的收益：'
                           '多半是抄了「中/高档演示」列，或保证利率被口头说高了。'
                           % (years_w, _pct(irr_w), _pct(compare['保证利率'])))})
            questions.append('请指出合同里"保证"二字的页码，并把《现金价值表》'
                             '"保证现金价值"那一列整页拍照发我，别用利益演示表。')
        elif irr_w is not None and irr_w >= ref and not _find(findings, RED):
            findings.append({
                'level': OK, 'title': '实测年化不低于参考利率',
                'detail': ('第 %d 年实测 IRR %s，高于参考 %s；但它换的是"锁定期"，'
                           '回本前（%s）退保仍可能亏本金，请按长期不动的钱来配置。'
                           % (years_w, _pct(irr_w), _pct(ref),
                              ('第 %d 年回本' % payback) if payback else '未回本'))})

    if not _find(findings, RED) and not _find(findings, WARN):
        if _find(findings, OK):
            verdict = ('✅ 第 %s 年实测年化 %s（保证利率 %s），收益说得过去，'
                       '但回本前不能提前取，钱要按长期闲置来安排。'
                       % (years_w, _pct(irr_w),
                          _pct(compare['保证利率']) if compare['保证利率'] is not None else '未提供'))
        else:
            verdict = ('🟡 数据不够，先补齐现金价值表'
                       '（第 1/5/10/20 年的保证现金价值）和合同保证利率再做判断。')
    elif _find(findings, RED, '低于合同保证利率'):
        verdict = ('🔴 实测年化 %s 低于合同保证利率 %s：数字和条款对不上，'
                   '先核对是不是抄了演示列，签字前把"要问销售的问题"逐条问清。'
                   % (_pct(irr_w) if irr_w is not None else '算不出',
                      _pct(compare['保证利率'])))
    elif _find(findings, RED):
        verdict = ('🔴 实测年化 %s、参考 %s：这份保单的收益并不比存款高，'
                   '别把它当存款买，签字前先把"要问销售的问题"逐条问清。'
                   % (_pct(irr_w) if irr_w is not None else '算不出', _pct(ref)))
    else:
        verdict = ('🟡 有 %d 项黄旗要先问清楚：演示利率不等于保证利率，'
                   '而且这份合同%s，在那之前退保就是亏本金。'
                   % (len(_find(findings, WARN)),
                      ('第 %d 年才回本' % payback) if payback else '到表内最长期限仍未回本'))

    questions.append('这笔钱我最早哪一年取出来不亏本金？犹豫期（银保渠道通常 15 天）'
                     '内退保能全额退吗？')
    pay_way = ('趸交 %s' % _money(eff_pay)) if pay_years == 1 else \
              ('年缴 %s × %d 年' % (_money(eff_pay), pay_years))

    return {
        '产品': str(product or '').strip(),
        '缴费方式': pay_way if eff_pay else '—（未提供缴费额）',
        '累计保费': round(total, 2) if total else None,
        '测算': rows,
        '回本年': payback,
        '最差结论': worst,
        '对比': compare,
        'findings': findings,
        'verdict': verdict,
        '要问销售的问题': questions,
    }


# ---------------------------------------------------------------- 落库


def to_store_payload(res):
    """analyze() 结果 → check_store.save_check payload（kind='insurance'）。"""
    extra = {k: res.get(k) for k in
             ('缴费方式', '累计保费', '回本年', '最差结论', '对比', '测算')}
    extra['要问销售的问题'] = res.get('要问销售的问题') or []
    return {'kind': 'insurance', 'code': archive_code(res.get('产品', '')),
            'name': res.get('产品') or '保险IRR测算',
            'verdict': res.get('verdict', ''),
            'findings': [{'level': f.get('level', INFO), 'title': f.get('title', ''),
                          'detail': f.get('detail', '')} for f in res.get('findings', [])],
            'extra': extra}


def archive_code(product):
    """归档 code：产品名去空格大写；产品名为空则 ''（走内容散列主键）。"""
    name = re.sub(r'\s+', '', str(product or '')).upper()
    return name


def store_result(res, db_path=None):
    """落库查验历史；归档环节任何失败都不阻断测算主流程。"""
    try:
        return check_store.save_check(to_store_payload(res), db_path=db_path)
    except Exception as e:  # noqa: BLE001
        return {'error': str(e)}


# ---------------------------------------------------------------- 报告


def render_md(res):
    lines = ['# 储蓄型保险真实收益测算：%s' % (res.get('产品') or '未命名产品'), '']
    lines.append('- 缴费方式：%s｜累计保费：%s' % (res.get('缴费方式'), _money(res.get('累计保费'))))
    lines.append('- 数据来源：用户提供的合同现金价值表（离线计算，不联网）｜生成时间：%s'
                  % datetime.datetime.now().strftime('%Y-%m-%d %H:%M'))
    lines += ['', '## 结论：%s' % res.get('verdict', ''), '',
              '### 白话解释两个词', '',
              '- **现金价值**：现在退保能真正拿回的钱（写在合同的《现金价值表》里），'
              '不是"已交保费 + 利息"。',
              '- **IRR（实测年化）**：把你交的钱和能拿回的钱排成现金流，倒推出的真实年利率；'
              '销售说的"复利 3.5%"通常是保额增速或演示上限，不是 IRR。', '']

    rows = res.get('测算') or []
    if rows:
        lines += ['## 逐年实测', '',
                  '| 年度 | 现价（能拿回） | 累计已缴 | 实测 IRR | 是否回本 |',
                  '|---|---|---|---|---|']
        for r in rows:
            lines.append('| 第 %d 年 | %s | %s | %s | %s |' % (
                r['年'], _money(r['现价']), _money(r['累计已缴']),
                _pct(r['IRR%']) if r['IRR%'] is not None else '—',
                '✅ 已回本' if r['已回本'] else '❌ 未回本'))
        lines.append('')
        payback = res.get('回本年')
        lines.append('- 回本年：%s' % ('第 %d 年' % payback if payback
                                     else '表内最长年限仍未回本（红旗）'))
        w = res.get('最差结论')
        if w:
            lines.append('- 期限结论（表内最长第 %d 年）：%s' % (w['年'], w.get('白话', '')))
            low = w.get('最差一年')
            if low:
                lines.append('- 最差一年（第 %d 年）：%s' % (low['年'], low.get('白话', '')))
        lines.append('')
    else:
        lines += ['## 逐年实测', '', '（没有可用的现金价值数据：本次只给了口头数字或表没读懂，'
                  '请把合同《现金价值表》按「第N年 金额」逐行抄进来再测。）', '']

    cmp_ = res.get('对比') or {}
    lines += ['## 三个利率放在一起看', '',
              '| 合同保证利率 | 销售演示利率 | 参考存款利率 | 实测与参考差 |',
              '|---|---|---|---|',
              '| %s | %s | %s | %s |' % (
                  _pct(cmp_.get('保证利率')) if cmp_.get('保证利率') is not None else '未提供',
                  _pct(cmp_.get('演示利率')) if cmp_.get('演示利率') is not None else '未提供',
                  _pct(cmp_.get('参考利率')),
                  ('%+.2f 个百分点' % cmp_['与参考差']) if cmp_.get('与参考差') is not None else '—'),
              '']

    findings = res.get('findings') or []
    if findings:
        lines += ['## 红旗与说明', '', '| 级别 | 发现 | 说明（含该问什么） |', '|---|---|---|']
        for f in findings:
            icon = LEVEL_ICON.get(f.get('level', INFO), 'ℹ️')
            lines.append('| %s | %s | %s |' % (icon, f.get('title', ''),
                                               str(f.get('detail', '')).replace('|', '／')))
        lines.append('')

    qs = res.get('要问销售的问题') or []
    if qs:
        lines += ['## 拿着这几条去问销售', '']
        lines += ['%d. %s' % (i, q) for i, q in enumerate(qs, 1)]
        lines.append('')
    lines += ['回答含糊、不肯指出条款页码、或催你"今天不买就没了"，'
              '就当场停止签字；犹豫期（银保渠道通常 15 天）内退保可全额退。', '',
              DISCLAIMER]
    return '\n'.join(lines) + '\n'


# ---------------------------------------------------------------- CLI


def main(argv=None) -> int:
    try:
        from . import pytext  # noqa: F401  （已在顶部导入，这里确保入口一致）
    except ImportError:
        import pytext
    pytext.setup()

    ap = argparse.ArgumentParser(
        description='储蓄型保险（增额终身寿/年金/教育金/养老年金）真实收益 IRR 测算')
    ap.add_argument('--product', default='', help='产品名称')
    ap.add_argument('--pay', type=float, default=0.0, help='每期（每年）缴纳金额（元）')
    ap.add_argument('--pay-years', type=int, default=1, help='缴费年数，1=趸交（默认 1）')
    ap.add_argument('--table', default=None,
                    help='现金价值表，如 "1:12000,5:60000" 或 "第3年 60000 第5年 75000"')
    ap.add_argument('--cash-value-file', default=None, help='现金价值表文本文件路径（可整段粘贴）')
    ap.add_argument('--at', type=int, default=None, help='额外测算点：第 N 年')
    ap.add_argument('--value', type=float, default=None, help='第 at 年可拿回的金额（元）')
    ap.add_argument('--guaranteed', type=float, default=None, help='合同保证利率（%%）')
    ap.add_argument('--demo', type=float, default=None, help='销售演示/预期利率（%%）')
    ap.add_argument('--ref', type=float, default=1.5, help='参考年化利率（%%，默认 1.5=存款档）')
    ap.add_argument('--total-premium', type=float, default=None, help='累计总保费（可选覆盖）')
    ap.add_argument('--json', action='store_true', help='输出 JSON')
    ap.add_argument('--out', default=None, help='写出 Markdown 报告的路径')
    ap.add_argument('--no-store', action='store_true', help='不写入查验历史数据库')
    ap.add_argument('--db', default=None, help='查验历史数据库路径')
    args = ap.parse_args(argv)

    table = {}
    spec = None
    if args.cash_value_file:
        if not os.path.isfile(args.cash_value_file):
            print('❌ 找不到现金价值表文件：%s' % args.cash_value_file)
            return 2
        with open(args.cash_value_file, encoding='utf-8', errors='ignore') as fp:
            spec = fp.read()
    elif args.table:
        spec = args.table
    if spec:
        try:
            table = cash_value_table(spec)
        except ValueError as e:
            print('⚠ %s' % e)
            table = {}

    res = analyze(product=args.product, pay=args.pay, pay_years=args.pay_years,
                  table=table, at=args.at, value=args.value, guaranteed=args.guaranteed,
                  demo=args.demo, ref=args.ref, total_premium=args.total_premium)

    if not args.no_store:
        r = store_result(res, db_path=args.db)
        if r.get('error'):
            print('ℹ️ 历史库未写入（不影响测算）：%s' % r['error'])
        else:
            print('ℹ️ 已写入查验历史库：%s' % r.get('check_id'))

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print('=' * 56)
        print(res['verdict'])
        print('=' * 56)
        print('缴费方式：%s｜累计保费：%s｜回本年：%s'
              % (res['缴费方式'], _money(res['累计保费']),
                 ('第 %d 年' % res['回本年']) if res['回本年'] else '表内未回本'))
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
