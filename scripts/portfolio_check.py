# -*- coding: utf-8 -*-
"""持仓体检：把已经买下的组合拆开看——集中度、同一家/同一位经理、档位匹配、活钱缺口。

小白最常见的亏损起点不是"买到坏基金"，而是"看起来很分散，其实押在同一处"：
5 只基金同一家公司、同一位经理、同一类赛道，行情来的时候一起跌。
本模块只吃你贴的代码+金额，本地规则先跑（--offline 可完全离线），
联网只用来补齐名称/类型/管理人/经理/历史回撤——拿不到的一律写"未能核验"，绝不编数据。

用法：
  python scripts/portfolio_check.py --holdings "005827:20000,161725:10000" --risk R2
  python scripts/portfolio_check.py "005827 20000" "161725 1万" --monthly-expense 4000
  python scripts/portfolio_check.py --file 持仓.txt --risk R3 --out 持仓体检.md
  python scripts/portfolio_check.py --holdings "005827=2万" --offline --json

规则口径来自 references/portfolio-basics.md（三笔钱 + 单只 ≤20%）与
scripts/risk_profile.py 的 R1-R5 配置框架，数字与已展示给用户的配置框架同源。
"""
import argparse
import datetime
import json
import re
import sys

sys.dont_write_bytecode = True  # 交付包禁止 .pyc 字节码残留

RED, WARN, INFO, OK = "red", "warn", "info", "ok"
_ICON = {RED: "🔴 红旗", WARN: "🟡 黄旗", INFO: "ℹ️ 说明", OK: "✅ 通过"}
_TXT_ICON = {RED: "[红旗]", WARN: "[黄旗]", INFO: "[说明]", OK: "[通过]"}

DISCLAIMER = "> 免责：本体检基于公开数据与你提供的金额，不构成投资建议；历史回撤不代表未来表现。"

# 权益类占比上限（与 references/portfolio-basics.md 的档位映射一致）
RISK_EQUITY_CAP = {"R1": 10.0, "R2": 20.0, "R3": 50.0, "R4": 70.0, "R5": 100.0}

# 三笔钱目标配比（取 risk_profile.BANDS 与 portfolio-basics 档位表的中位/下沿，合计 100%）
TARGETS = {
    "R1": {"现金类": 60.0, "固收类": 30.0, "权益类": 10.0},
    "R2": {"现金类": 30.0, "固收类": 50.0, "权益类": 20.0},
    "R3": {"现金类": 20.0, "固收类": 40.0, "权益类": 40.0},
    "R4": {"现金类": 15.0, "固收类": 25.0, "权益类": 60.0},
    "R5": {"现金类": 10.0, "固收类": 20.0, "权益类": 70.0},
}

# 措辞对齐 scripts/risk_profile.py 的 BANDS 配置建议（同一档位说同一句话）
RISK_FRAME = {
    "R1": "以货币基金、存款、国债为主（80% 以上）；权益类不超过 10%。",
    "R2": "债券基金/固收+ 为主（60%-80%），指数基金定投不超过 20%。",
    "R3": "固收类 40%-60%，权益类（宽基指数/均衡混合）30%-50%。",
    "R4": "权益类 50%-70%，固收类 30%-40%。",
    "R5": "权益类 70% 以上，保留少量现金。",
}

UNKNOWN = "未能核验"

# 构成表对外字段（内部判定用的 _分类/_已核验 等不进 JSON 与报告）
_PUBLIC_KEYS = ("代码", "名称", "金额", "权重%", "类型", "管理人",
                "经理", "近3年最大回撤", "规模亿")


def _round1(v):
    try:
        return round(float(v), 1)
    except (TypeError, ValueError):
        return 0.0

# ---------------------------------------------------------------- 小工具


def _num(v, default=None):
    try:
        f = float(v)
        return default if f != f else f  # NaN != NaN
    except (TypeError, ValueError):
        return default


def _norm_risk(risk):
    """R2 / r2 / 2 / 'R2 稳健型' → 'R2'；识别不了返回 None（绝不猜档位）。"""
    if risk is None:
        return None
    s = str(risk).strip().upper()
    if s in RISK_EQUITY_CAP:
        return s
    m = re.search(r"R\s*([1-5])", s)
    if m:
        return "R%s" % m.group(1)
    m = re.fullmatch(r"([1-5])", s)
    return "R%s" % m.group(1) if m else None


def _classify(ftype):
    """基金类型 → 三笔钱桶。认不出/未核验返回 None（不猜）。"""
    t = (str(ftype or "")).strip()
    if not t or UNKNOWN in t:
        return None
    if any(k in t for k in ("货币", "现金", "余额")):
        return "现金类"
    if any(k in t for k in ("存单", "同业", "债券", "固收", "偏债", "纯债", "存款")):
        return "固收类"
    if any(k in t for k in ("股票", "偏股", "权益", "指数", "QDII", "混合",
                            "FOF", "成长", "行业", "主题")):
        return "权益类"
    return "其他类"


def _pct(part, total):
    return round(part / total * 100, 1) if total else 0.0


def _yuan(v):
    v = _num(v)
    return "-" if v is None else "{:,.0f} 元".format(v)


def _signed(v):
    """调整金额专用：带正负号和一句白话动作，免得小白把 + 当成"再等等"。"""
    v = _num(v)
    if v is None:
        return "-"
    if abs(v) < 0.5:
        return "0 元（先不动）"
    txt = "{:+,.0f} 元".format(v)
    return "%s（%s）" % (txt, "买入补上" if v > 0 else "赎回卖出")


def _money(v):
    v = _num(v)
    if v is None:
        return "-"
    if abs(v) >= 10000:
        return "%.1f 万" % (v / 10000.0)
    return "{:,.0f} 元".format(v)


def _finding(level, title, detail):
    return {"level": level, "title": str(title), "detail": str(detail)}


def _dd(v):
    """最大回撤统一按「亏了多少个百分点」的正数口径存：接口本身给正数，
    手工喂 -38.2 也照样算得对，不会出现 --38.2% 这种双重负号。"""
    n = _num(v)
    return abs(n) if n is not None else None


def _display(row):
    """有名称用名称；名称未能核验时用代码，免得报告里出现「未能核验 占 55.6%」这种话。"""
    name = str(row.get("名称") or "").strip()
    if name and name != UNKNOWN:
        return name
    return str(row.get("代码") or "") or UNKNOWN


def _who(row):
    """正文里的产品称呼：已知名称写「名称（代码）」，未核验只写代码，避免「005827（005827）」。"""
    disp, code = _display(row), str(row.get("代码") or "")
    return code if disp == code else "%s（%s）" % (disp, code)


# ---------------------------------------------------------------- 持仓解析

_SEP_RE = re.compile(r"[,，;；、\n\r\t|│]+")
_FIELD_RE = re.compile(r"[\s:：=＝\-—–~>+＋]+")
_CODE_RE = re.compile(r"^\d{6}$")
_AMOUNT_RE = re.compile(
    r"^[¥￥$]?\s*([0-9]+(?:\.[0-9]+)?)\s*"
    r"(万元|万块|万份|亿元|元|块|份|万|亿)?$", re.I)
_MULT = {"万": 10000.0, "万元": 10000.0, "万块": 10000.0, "万份": 10000.0,
         "亿": 100000000.0, "亿元": 100000000.0, "元": 1.0, "块": 1.0, "份": 1.0}


def _amount(text):
    s = (str(text or "")).strip().replace(",", "").replace("，", "")
    m = _AMOUNT_RE.fullmatch(s)
    if not m:
        return None
    v = _num(m.group(1))
    if v is None:
        return None
    unit = (m.group(2) or "").lower()
    return v * _MULT.get(unit, 1.0)


def _parse_chunk(chunk):
    """一行/一段 → (code, amount)；无 6 位代码返回 None，有代码无金额返回 (code, None)。"""
    parts = [p for p in _FIELD_RE.split(chunk) if p]
    if not parts:
        return None
    idx = None
    for i, p in enumerate(parts):
        if _CODE_RE.match(p):
            idx = i
            break
    if idx is None:
        return None
    code = parts[idx]
    for p in reversed(parts[idx + 1:]):
        amt = _amount(p)
        if amt is not None and amt > 0:
            return code, amt
    return code, None


def parse_holdings(text):
    """把贴过来的持仓文本解析成 [{"code": "005827", "amount": 20000.0}, ...]。

    支持的写法（可混用，逗号/分号/换行/顿号/竖线都能切）：
      005827:20000,161725:10000            冒号或等号 + 金额（元）
      005827=2万 / 005827：1.5万元 / 005827 3000块   中文单位 万/元/块
      005827 易方达蓝筹精选 20000           表格粘贴，中间的产品名自动跳过
      005827:20,000                        千分位
    同一代码重复出现 → 金额累加。什么都不解析出来时抛 ValueError 给白话提示。
    """
    raw = "" if text is None else str(text)
    # 先抹掉千分位逗号（后面 3 位且成词），避免 "20,000" 被当分隔符切开
    cleaned = re.sub(r"(?<=\d)[,，](?=\d{3}(?:\.[0-9]+)?(?!\d))", "", raw)
    out, order, dangling = [], {}, []
    for chunk in _SEP_RE.split(cleaned):
        got = _parse_chunk(chunk.strip())
        if not got:
            continue
        code, amount = got
        if amount is None:
            if code not in dangling:
                dangling.append(code)
            continue
        if code not in order:
            order[code] = {"code": code, "amount": 0.0}
            out.append(order[code])
        order[code]["amount"] = round(order[code]["amount"] + amount, 2)
    if not out:
        if dangling:
            raise ValueError(
                "只看到代码 %s，没看到金额。请写成「代码:金额」，比如 005827:20000"
                "（单位元，也可以写 2万）。没有金额就算不出占比。" % "、".join(dangling))
        raise ValueError(
            "没解析出任何持仓。请用「6 位代码:金额（元）」的格式，例如 "
            "005827:20000,161725=1万；直接从 APP 粘贴的表格（代码 名称 金额）也可以。")
    return out


def _holdings_rows(holdings):
    """兼容 {"code","amount"} 与 {"代码","金额"}，过滤脏条目。"""
    rows = []
    for h in holdings or []:
        if not isinstance(h, dict):
            continue
        code = str(h.get("code") or h.get("代码") or "").strip()
        amount = _num(h.get("amount", h.get("金额")), 0.0) or 0.0
        if not code or amount <= 0:
            continue
        rows.append((code, amount))
    return rows


# ---------------------------------------------------------------- 在线数据（懒加载 em_api）


def _one_metrics(code, em):
    """单只基金：pingzhongdata + fund_profile。任何一步失败都不外抛，只降级。"""
    try:
        pz = em.load_pingzhongdata(code) or {}
        prof = {}
        note = ""
        try:
            prof = em.fund_profile(code) or {}
        except Exception as e:  # noqa: BLE001 - 档案页失败仍有全景数据可用
            note = "档案页未取到：%s" % e
        nav = pz.get("nav") or []
        mdd = None
        quality = {}
        if nav:
            try:
                since = nav[-1][0] - int(3 * 365.25 * 86400 * 1000)
                mdd = em.max_drawdown(nav, since_ms=since)
            except Exception:  # noqa: BLE001
                mdd = None
            try:
                quality = em.return_quality(nav) or {}
            except Exception:  # noqa: BLE001
                quality = {}
        scale = None
        try:
            scale = (em.parse_scale_yi(prof.get("资产规模"))
                     or em.parse_scale_yi(prof.get("成立日期_份额")))
        except Exception:  # noqa: BLE001
            scale = None
        item = {
            "名称": str(pz.get("name") or prof.get("全称") or "").strip(),
            "类型": str(prof.get("类型") or "").strip(),
            "管理人": str(prof.get("管理人") or "").strip(),
            "经理": [str(m.get("name")).strip() for m in (pz.get("managers") or [])
                    if isinstance(m, dict) and m.get("name")],
            "规模亿": _num(scale),
            "近3年最大回撤": round(mdd, 1) if mdd is not None else None,
            "收益质量": quality,
        }
        if note:
            item["备注"] = note
        if not item["名称"]:
            return {"错误": "基金代码 %s 无数据（名称为空）" % code}
        return item
    except Exception as e:  # noqa: BLE001 - 逐只隔离：一只失败不影响其他
        return {"错误": str(e)}


def fetch_metrics(codes):
    """逐只拉公开数据（联网）。绝不抛异常：失败的那只返回 {"错误": "..."}。

    返回 {code: {"名称","类型","管理人","经理":[...],"规模亿","近3年最大回撤","收益质量":{...}}}
    没装 requests / 断网时，全部条目变成 {"错误": ...}，本地规则照常能跑。
    """
    if isinstance(codes, str):
        try:
            codes = (parse_holdings(codes) if re.search(r"[:=＝万元块]", codes)
                     else re.findall(r"\d{6}", codes) or [codes])
        except ValueError:
            codes = re.findall(r"\d{6}", codes)
    norm = []
    for c in codes or []:
        code = str(c.get("code") if isinstance(c, dict) else c).strip()
        if code and code not in norm:
            norm.append(code)
    try:
        try:
            from . import em_api as em  # 懒加载：本模块导入时不碰网络、不要求 requests
        except ImportError:
            import em_api as em
    except Exception as e:  # noqa: BLE001 - 缺依赖/环境异常也要降级成未能核验
        return {c: {"错误": "em_api 不可用（没装 requests 或包环境异常）：%s" % e} for c in norm}
    return {c: _one_metrics(c, em) for c in norm}


# ---------------------------------------------------------------- 核心分析（纯函数）


def analyze(holdings, metrics=None, risk=None, monthly_expense=None, label='',
            cash_amount=None):
    """纯函数：本地规则体检，不联网、不落库。metrics 可缺（缺 → 未能核验，不崩）。

    holdings：parse_holdings() 的结果；
    risk：R1-R5（None 时只提示先测档位）；
    monthly_expense：每月开支（元），用于算活钱缺口（3-6 个月）；
    cash_amount：组合外的现金/货币基金（元），计入活钱但不计入组合权重。
    """
    risk = _norm_risk(risk)
    mmap = {}
    for k, v in (metrics or {}).items():
        mmap[str(k).strip()] = v if isinstance(v, dict) else {"错误": str(v)}
    rows_in = _holdings_rows(holdings)
    if not rows_in:
        raise ValueError("没有带金额的持仓，算不出占比。请写成 005827:20000（代码:金额，单位元）。")

    total = round(sum(a for _, a in rows_in), 2)
    rows = []
    for code, amount in rows_in:
        m = mmap.get(code) or {}
        err = str(m.get("错误") or "")
        known = bool(m) and not err
        ftype = str(m.get("类型") or "").strip()
        mgrs = m.get("经理") or []
        if isinstance(mgrs, str):
            mgrs = [mgrs]
        rows.append({
            "代码": code,
            "金额": amount,
            "权重%": _pct(amount, total),
            "名称": str(m.get("名称") or "").strip() or UNKNOWN,
            "类型": ftype or UNKNOWN,
            "管理人": str(m.get("管理人") or "").strip() or UNKNOWN,
            "经理": [str(x).strip() for x in mgrs if str(x).strip()],
            "近3年最大回撤": _dd(m.get("近3年最大回撤")),
            "规模亿": _num(m.get("规模亿")),
            "_分类": _classify(ftype),
            "_已核验": known,
            "_错误": err,
        })

    构成 = [dict((k, r[k]) for k in _PUBLIC_KEYS) for r in rows]

    def _bucket(cat):
        return round(float(sum(r["金额"] for r in rows if r["_分类"] == cat)), 2)

    eq_amt = _bucket("权益类")
    bond_amt = _bucket("固收类")
    cash_amt = _bucket("现金类")
    other_amt = round(float(sum(r["金额"] for r in rows
                                if r["_分类"] not in ("权益类", "固收类", "现金类"))), 2)
    unverified = [r["代码"] for r in rows if not r["_已核验"]]
    extra_cash = _num(cash_amount, 0.0) or 0.0
    合计 = {
        "总金额": total,
        "只数": len(rows),
        "权益类金额": eq_amt,
        "权益类占比%": _pct(eq_amt, total),
        "固收类金额": bond_amt,
        "固收类占比%": _pct(bond_amt, total),
        "现金类金额": cash_amt,
        "现金类占比%": _pct(cash_amt, total),
        "其他/未核验金额": other_amt,
        "未能核验数": len(unverified),
        "组合外现金": round(extra_cash, 2),
        "活钱合计": round(cash_amt + extra_cash, 2),
    }

    # ---- 集中度 ----
    top_item = max(构成, key=lambda r: r["金额"])
    by_mgr_company = {}
    for r in rows:
        if r["管理人"] != UNKNOWN:
            by_mgr_company[r["管理人"]] = by_mgr_company.get(r["管理人"], 0.0) + r["金额"]
    同管理人 = {k: _pct(v, total) for k, v in sorted(
        by_mgr_company.items(), key=lambda kv: kv[1], reverse=True)}
    同管理人最大 = max(同管理人.values()) if 同管理人 else 0.0
    person_codes = {}
    for r in rows:
        for p in r["经理"]:
            person_codes.setdefault(p, set()).add(r["代码"])
    同经理多只 = sorted([p for p, cs in person_codes.items() if len(cs) >= 2])

    # ---- 风险预算（按金额加权，只算有历史回撤数据的）----
    dd_amt = sum(r["金额"] for r in rows if r["近3年最大回撤"] is not None)
    dd_weighted = sum(r["金额"] * r["近3年最大回撤"] for r in rows
                      if r["近3年最大回撤"] is not None)
    weighted = _round1(dd_weighted / total) if total else 0.0
    worst_loss = int(round(dd_weighted / 100.0)) if total else 0
    口径 = ("最大回撤 = 过去跌得最惨的时候，账面亏过百分之几（不是保证未来只亏这么多）。"
            "这里的 %.1f%% 是按金额把每只基金各自的历史回撤加权平均出来的，"
            "只能当乐观估计：真跌的时候这些基金大多同涨同跌（相关性高），"
            "组合真实回撤通常比这个加权平均更深、更快；而且它假设你全程保持现在的配比没动过。"
            % weighted)
    if dd_amt < total:
        口径 += " 另有 %s 的金额没有历史回撤数据（按 0 计入），所以真实数字只会更高不会更低。" % _yuan(total - dd_amt)
    风险预算 = {
        "加权最大回撤估算%": weighted,
        "最坏亏金额": worst_loss,
        "口径说明": 口径,
        "有回撤数据的金额": round(dd_amt, 2),
    }

    # ---- 规则 → findings ----
    findings, questions = [], []

    big = [r for r in rows if r["金额"] / total * 100 > 30]
    mid = [r for r in rows if 20 <= r["金额"] / total * 100 <= 30]
    for r in big:
        w = _pct(r["金额"], total)
        disp = _display(r)
        findings.append(_finding(
            RED, "单只占比过高：%s 占 %.1f%%" % (disp, w),
            "%s 你放了 %s，占组合 %.1f%%，超过 30%% 的红线。"
            "三笔钱框架的建议线是单只 ≤20%%：一旦这只踩雷，整个组合伤筋动骨，"
            "而且你很难在它跌的时候保持冷静。"
            % (_who(r), _yuan(r["金额"]), w)))
        questions.append("「%s」如果明年账面腰斩，我会不会睡不着、半夜卖掉？" % disp)
    for r in mid:
        w = _pct(r["金额"], total)
        disp = _display(r)
        findings.append(_finding(
            WARN, "单只占比偏高：%s 占 %.1f%%" % (disp, w),
            "%s 你放了 %s，占 %.1f%%，落在 20%%-30%% 的偏高区间（三笔钱框架建议单只控制在 20%% 以内）。"
            "不用慌，但下一笔钱别再往它加了。"
            % (_who(r), _yuan(r["金额"]), w))
        )
        questions.append("下一笔加仓我是不是还在买同一只？能不能换成一类不同的资产？")

    for name, pct in sorted(同管理人.items(), key=lambda kv: -kv[1]):
        if pct > 40:
            codes = "、".join(r["代码"] for r in rows if r["管理人"] == name)
            findings.append(_finding(
                WARN, "同一家公司占 %.1f%%：%s" % (pct, name),
                "你在「%s」名下有 %s，合计 %s（占组合 %.1f%%）——看似分散、其实在同一家："
                "同一批研究员、同一套风控、同一批流动性安排，出事往往一起出事。"
                % (name, codes, _yuan(by_mgr_company[name]), pct)))
            questions.append("这 %d 只同公司的基金，底层持仓重叠有多少？换成别家会差很多吗？"
                             % sum(1 for r in rows if r["管理人"] == name))

    if 同经理多只:
        detail, hit_codes = [], set()
        for p in 同经理多只:
            cs = sorted(person_codes[p])
            hit_codes.update(cs)
            detail.append("%s 管着 %s（%d 只）" % (p, "、".join(cs), len(cs)))
        findings.append(_finding(
            WARN, "同一位经理管着组合里 %d 只（%s）" % (len(hit_codes), "、".join(同经理多只)),
            "；".join(detail) + "——一拖多共振，跌一起跌：一个人、一套打法，"
            "几只产品的持仓和思路高度相似，等于把分散变成了错觉。"
            "（一拖多本身不是错，精力分散才是。）"))
        questions.append("同一位经理的这几只，我是在分散风险，还是只是多买了几个名字？")

    eq_ratio = eq_amt / total * 100 if total else 0.0
    if risk:
        cap = RISK_EQUITY_CAP[risk]
        if eq_ratio > cap:
            over_amt = (eq_amt - total * cap / 100.0)
            findings.append(_finding(
                RED, "权益类 %.1f%%，超过你测评承受的档位 %s" % (eq_ratio, risk),
                "风险等级 %s 的权益上限是 %.0f%%，你的权益类（股票型/偏股混合/指数/QDII）"
                "已经占 %.1f%%（%s），超了约 %s——超过你测评承受的档位。"
                "参考框架：%s" % (risk, cap, eq_ratio, _yuan(eq_amt), _yuan(over_amt),
                                RISK_FRAME[risk])))
            questions.append("我测出的档位是 %s（权益上限 %.0f%%），现在多出来的 %s，"
                             "我准备好用账面浮亏去换了吗？" % (risk, cap, _yuan(over_amt)))
        elif cap > 0 and eq_ratio >= cap * 0.9:
            findings.append(_finding(
                WARN, "权益类 %.1f%%，贴着 %s 的上限" % (eq_ratio, risk),
                "%s 档权益上限 %.0f%%，你现在 %.1f%%——贴着上限走：涨的时候还行，"
                "一轮回调就容易越过自己能忍的线。要么先减一点，要么确认这笔钱 3 年以上不用。"
                % (risk, cap, eq_ratio)))
            questions.append("这笔钱真的能 3-5 年不动用吗？中途要用时我只能卖权益类。")
    else:
        findings.append(_finding(
            INFO, "还不知道你的风险档位",
            "没给 --risk，所以没法判断权益类占比超没超。先跑 risk_profile 测等级："
            "`python scripts/risk_profile.py`（6 道题，输出 R1-R5 + 配置框架），"
            "再带 --risk R3 重跑本体检。当前权益类占 %.1f%%。" % eq_ratio))
        questions.append("我能接受账面最多亏百分之几就睡不着？先做一遍 risk_profile 问卷。")

    me = _num(monthly_expense)
    liquid = cash_amt + extra_cash
    if me and me > 0:
        need3, need6 = 3 * me, 6 * me
        if liquid < need3:
            findings.append(_finding(
                WARN, "应急钱不足：%s < 3 个月开支 %s" % (_yuan(liquid), _yuan(need3)),
                "现金类（货币基金/现金 + 你给的组合外现金）合计 %s，不到 3 个月开支（月开支 %s）。"
                "应急钱不足先补活钱：活钱没留够之前，任何增值产品都别再加仓——"
                "急用钱时被迫在低点赎回，是小白最常见的真亏钱路径。"
                % (_yuan(liquid), _yuan(me))))
            questions.append("这个月突然要用钱，我需要赎回基金吗（卖出 T+1 到账、可能有赎回费）？")
        elif liquid < need6:
            findings.append(_finding(
                INFO, "活钱只够 3-6 个月：%s" % _yuan(liquid),
                "现金类合计 %s，够 3 个月（%s）但不够 6 个月（%s）。已经及格，"
                "想把心放到肚子里就补到 6 个月开支，超出部分再谈增值。"
                % (_yuan(liquid), _yuan(need3), _yuan(need6))))
            questions.append("我留的活钱是按最坏情况（失业+生病同时来）算的吗？")
    else:
        findings.append(_finding(
            INFO, "没给月开支，活钱够不够先按下",
            "三笔钱的第一笔是活钱：先留 3-6 个月开支（随时能取、波动几乎为零的货币基金/存款），"
            "再谈稳健和增值。加上 --monthly-expense 4000 就能自动核对；"
            "组合外还有现金的话用 --cash 金额 告诉本工具。当前现金类合计 %s。" % _yuan(liquid)))
        questions.append("我这几个月的生活费，是放在能随时取的地方，还是压在基金里？")

    if unverified:
        findings.append(_finding(
            INFO, "%d 只未能核验（没拿到公开数据）" % len(unverified),
            "代码 %s 的名称/类型/管理人/回撤数据未能核验（离线或接口失败），"
            "所以下面这些是按金额算的、按类型/同一家/同一位经理的核对暂时是盲区。"
            "联网重跑一次就能补齐（去掉 --offline）："
            "`python scripts/portfolio_check.py --holdings \"%s\" --risk %s`。"
            % ("、".join(unverified),
               ",".join("%s:%s" % (r["代码"], int(r["金额"])) for r in rows),
               risk or "R3")))
        questions.append("这几只我买的时候，知道它到底是股票型、债券型还是货币型吗？")

    cats = {r["_分类"] for r in rows if r["_分类"]}
    if len(rows) >= 2 and len(cats) == 1:
        only = list(cats)[0]
        if only in ("权益类", "固收类", "现金类"):
            findings.append(_finding(
                WARN, "全组合都是%s：同涨同跌，不是分散" % only,
                "%d 只全部落在「%s」这一类里。买得多不等于分散："
                "同类资产会被同一件事（比如 A 股下跌、比如利率上行）一起带走。"
                "真分散是三类都有：活钱（货币/存款）+ 稳健钱（债基/理财）+ 增值钱（宽基指数）。"
                % (len(rows), only)))
            questions.append("我这几只是分散在不同资产上，还是同一个方向上加了几个仓位？")

    if len(rows) > 8:
        findings.append(_finding(
            INFO, "持仓 %d 只，有点多了" % len(rows),
            "买太多管不过来，5-8 只足够：你现在有 %d 只。小白要盯的是"
            "「大类配比 + 单只别超 20%%」，10 只以上通常只是把同一个判断重复下了 N 遍，"
            "还多了 N 份持有成本和注意力开销。" % len(rows)))
        questions.append("这几只里，我能说出哪只买的是什么方向、什么时候该卖吗？说不上来的先减。")

    levels = {f["level"] for f in findings}
    if not (levels & {RED, WARN, INFO}):
        findings.append(_finding(
            OK, "集中度与档位匹配（仍不构成投资建议）",
            "单只没超线、没有明显堆在同一家/同一位经理、权益类与 %s 上限对得上、"
            "活钱也够。接下来的功课只剩两件事：一年看一次做再平衡，以及新买入前逐只体检。"
            % (risk or "你的档位")))
        questions.append("既然都没触发，那我能不能忍住不天天看盘、不频繁操作？")

    reds = sum(1 for f in findings if f["level"] == RED)
    warns = sum(1 for f in findings if f["level"] == WARN)
    infos = sum(1 for f in findings if f["level"] == INFO)
    first_bad = next((f["title"] for f in findings if f["level"] == RED), None) \
        or next((f["title"] for f in findings if f["level"] == WARN), None) or ""
    if reds:
        verdict = "🔴 组合体检：%d 项红旗（%s）——先处理红旗，再谈收益" % (reds, first_bad)
    elif warns:
        verdict = "🟡 组合体检：%d 项黄旗（%s）——动作之前先把问题问清楚" % (warns, first_bad)
    elif infos:
        verdict = "✅ 组合体检：无红黄旗，%d 条提示待补充（仍不构成投资建议）" % infos
    else:
        verdict = "✅ 组合体检：集中度与档位匹配，未见红旗黄旗（仍不构成投资建议）"

    return {
        "组合名称": (str(label or "").strip() or "我的持仓"),
        "风险等级": risk,
        "配置框架": RISK_FRAME.get(risk or "", ""),
        "月开支": me,
        "构成": 构成,
        "合计": 合计,
        "集中度": {
            "最大单只": {k: top_item.get(k)
                         for k in ("代码", "名称", "金额", "权重%", "类型", "管理人")},
            "同管理人最大占比%": 同管理人最大,
            "同管理人": 同管理人,
            "同经理多只": 同经理多只,
        },
        "风险预算": 风险预算,
        "findings": findings,
        "verdict": verdict,
        "要问自己的问题": questions or ["这笔钱多久不用？先回答这个，再谈产品。"],
        "未能核验代码": unverified,
        "生成时间": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
    }


# ---------------------------------------------------------------- 再平衡计划


def rebalance_plan(res, risk=None):
    """当前三类占比 → 目标占比（与 risk_profile.py 的档位框架同源）→ 调整金额。

    返回 [{"类别","当前金额","当前占比%","目标占比%","目标金额","调整金额"}, ...]；
    调整金额为负 = 赎回卖出，为正 = 买入补上。档位未知/总金额为 0 时返回 []。
    """
    risk = _norm_risk(risk) or _norm_risk((res or {}).get("风险等级"))
    合计 = (res or {}).get("合计") or {}
    total = _num(合计.get("总金额"), 0.0) or 0.0
    if not risk or risk not in TARGETS or total <= 0:
        return []
    buckets = {"现金类": 0.0, "固收类": 0.0, "权益类": 0.0, "其他/未核验": 0.0}
    for item in (res or {}).get("构成") or []:
        cat = _classify(item.get("类型"))
        amount = _num(item.get("金额"), 0.0) or 0.0
        buckets[cat if cat in buckets else "其他/未核验"] += amount
    targets = TARGETS[risk]
    leftover = round(total - sum(buckets[c] for c in ("现金类", "固收类", "权益类")), 2)
    # 目标金额只按「已核验资金」分配：未核验部分先不动、不参与再平衡。
    # 旧逻辑按全部资金算目标，三类调整额之和会等于未核验金额，等于凭空净买入。
    base = round(total - max(0.0, leftover), 2)
    plan = []
    for cat in ("现金类", "固收类", "权益类"):
        cur = round(buckets[cat], 2)
        tgt_pct = targets[cat]
        tgt = round(base * tgt_pct / 100.0, 2) if base > 0 else 0.0
        plan.append({"类别": cat, "当前金额": cur, "当前占比%": _pct(cur, total),
                     "目标占比%": tgt_pct, "目标金额": tgt,
                     "调整金额": round(tgt - cur, 2)})
    if leftover > 0:
        plan.append({"类别": "其他/未核验", "当前金额": leftover,
                     "当前占比%": _pct(leftover, total), "目标占比%": None,
                     "目标金额": None, "调整金额": 0.0,
                     "说明": "未核验部分先不动，不参与再平衡（目标金额按已核验资金计算）"})
    return plan


# ---------------------------------------------------------------- 落库


def to_store_payload(res, plan=None):
    """analyze() 结果 → check_store.save_check payload（kind='portfolio'）。"""
    res = res or {}
    extra = {
        "合计": res.get("合计"),
        "集中度": res.get("集中度"),
        "风险预算": res.get("风险预算"),
        "构成": res.get("构成"),
        "配置框架": res.get("配置框架"),
        "要问自己的问题": res.get("要问自己的问题"),
        "未能核验代码": res.get("未能核验代码"),
    }
    plan = plan if plan is not None else res.get("再平衡计划")
    if plan:
        extra["再平衡计划"] = plan
    return {
        "kind": "portfolio",
        "code": "PORTFOLIO",
        "name": res.get("组合名称") or "我的持仓",
        "verdict": res.get("verdict") or "",
        "risk_level": res.get("风险等级") or "",
        "findings": [{"level": f.get("level"), "title": f.get("title"),
                      "detail": f.get("detail")} for f in res.get("findings") or []],
        "extra": extra,
    }


def store_result(res, plan=None, db_path=None):
    """体检结果归档；存档失败绝不阻断分析主流程（返回 {"error": ...}）。

    plan 是再平衡方案（MCP 工具会单独算好后传进来）；旧签名把 plan 当 db_path
    收下，abspath(list) 报错后被吞掉，工具出结果却一条档案都没有（v2.5 修）。
    """
    try:
        try:
            from . import check_store
        except ImportError:
            import check_store
        return check_store.save_check(to_store_payload(res, plan), db_path=db_path)
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}


# ---------------------------------------------------------------- 渲染


def render_md(res, plan=None):
    """Markdown 报告：结论先行 → 构成 → 集中度 → 风险预算 → 发现 → 再平衡 → 下一步动作。"""
    res = res or {}
    合计 = res.get("合计") or {}
    集中 = res.get("集中度") or {}
    预算 = res.get("风险预算") or {}
    total = _num(合计.get("总金额"), 0.0) or 0.0
    plan = plan if plan is not None else res.get("再平衡计划")
    risk = res.get("风险等级")
    unverified = res.get("未能核验代码") or []

    lines = ["# 持仓体检报告：%s" % (res.get("组合名称") or "我的持仓"), ""]
    lines.append("- 体检范围：%s 只 / 合计 %s；风险等级：%s；月开支：%s"
                 % (合计.get("只数") or 0, _money(total), risk or "未测",
                    _yuan(res.get("月开支")) if res.get("月开支") else "未提供"))
    if 合计.get("组合外现金"):
        lines.append("- 组合外现金：%s（计入活钱核对，不计入组合权重）"
                     % _yuan(合计.get("组合外现金")))
    lines.append("- 数据来源：%s｜生成时间：%s"
                 % (res.get("数据来源") or "天天基金公开数据（本地规则不依赖网络）",
                    res.get("生成时间", "")))
    if unverified:
        lines.append("- 数据状态：%d 只未能核验（%s），去掉 `--offline` 联网重跑可补齐"
                     % (len(unverified), "、".join(unverified)))
    lines += ["", "## 结论（先看这一行）", "", "> %s" % res.get("verdict", ""), ""]

    lines += ["## 一、你的组合长什么样", "",
              "| 代码 | 名称 | 金额 | 权重% | 类型 | 管理人 | 经理 | 近3年最大回撤 | 规模亿 |",
              "|---|---|---|---|---|---|---|---|---|"]
    for it in res.get("构成") or []:
        dd = it.get("近3年最大回撤")
        lines.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            it.get("代码", ""), str(it.get("名称", ""))[:24], _yuan(it.get("金额")),
            it.get("权重%"), it.get("类型", ""),
            str(it.get("管理人", ""))[:20],
            "、".join(it.get("经理") or []) or UNKNOWN,
            ("-%s%%" % dd) if dd is not None else UNKNOWN,
            ("%.2f 亿" % it["规模亿"]) if _num(it.get("规模亿")) is not None else UNKNOWN))
    lines += ["", "配比一览：权益类 %s%%（%s）｜固收类 %s%%（%s）｜现金类 %s%%（%s）｜未能核验/其他 %s 只"
              % (合计.get("权益类占比%"), _yuan(合计.get("权益类金额")),
                 合计.get("固收类占比%"), _yuan(合计.get("固收类金额")),
                 合计.get("现金类占比%"), _yuan(合计.get("现金类金额")),
                 合计.get("未能核验数")),
              ""]

    top = 集中.get("最大单只") or {}
    lines += ["## 二、集中度：是不是「看似分散、其实在同处」", "",
              "- 最大单只：%s 占 **%s%%**，%s —— 建议线：单只 ≤20%%"
              % (_who(top), top.get("权重%"),
                 _yuan(top.get("金额"))),
              "- 同管理人最高占比：**%s%%**%s" % (
                  集中.get("同管理人最大占比%"),
                  "（%s）" % "、".join("%s %s%%" % (k, v) for k, v in
                                    list((集中.get("同管理人") or {}).items())[:5])
                  if 集中.get("同管理人") else ""),
              "- 同一位经理管着多只：%s" % ("、".join(集中.get("同经理多只") or []) or "未发现"),
              ""]

    lines += ["## 三、风险预算（先算最坏，再谈收益）", "",
              "- 加权最大回撤估算：**%s%%**（按金额加权，只用有历史数据的持仓）" % 预算.get("加权最大回撤估算%"),
              "- 按你的 %s，最惨时账面约亏 **%s**" % (_money(total), _yuan(_num(预算.get("最坏亏金额"), 0.0) or 0)),
              "- 口径说明：%s" % 预算.get("口径说明", ""),
              ""]

    if res.get("findings"):
        lines += ["## 四、逐条发现", "", "| 级别 | 发现 | 说明 |", "|---|---|---|"]
        for f in res["findings"]:
            detail = str(f.get("detail", "")).replace("|", "／").replace("\n", " ")
            lines.append("| %s | %s | %s |" % (_ICON.get(f.get("level"), "ℹ️ 说明"),
                                               str(f.get("title", "")).replace("|", "／"), detail))
        lines.append("")

    if plan:
        lines += ["## 五、再平衡：往目标配比挪多少钱", "",
                  "目标口径（%s，与 risk_profile.py 同源）：%s" % (
                      risk or "未测档", res.get("配置框架") or RISK_FRAME.get(risk or "", "—")),
                  "", "| 类别 | 当前金额 | 当前占比% | 目标占比% | 目标金额 | 调整金额 |",
                  "|---|---|---|---|---|---|"]
        for p in plan:
            lines.append("| %s | %s | %s | %s | %s | %s |" % (
                p.get("类别"), _yuan(p.get("当前金额")),
                "-" if p.get("当前占比%") is None else "%s%%" % p.get("当前占比%"),
                "-" if p.get("目标占比%") is None else "%s%%" % p.get("目标占比%"),
                "-" if p.get("目标金额") is None else _yuan(p.get("目标金额")),
                _signed(p.get("调整金额"))))
        lines += ["", "调整金额带 + 的是买入补上、带 - 的是赎回卖出（表里已写明动作）。"
                      "一次挪一档就够了，别一天做完；分 2-3 周走，顺便看清赎回费率和持有天数。", ""]
        if any(p.get("类别") == "其他/未核验" for p in plan):
            # 与 rebalance_plan 的口径一致：目标金额按已核验资金分配，未核验部分不参与
            unverified = _num(next((p.get("当前金额") for p in plan
                                    if p.get("类别") == "其他/未核验"), 0), 0.0) or 0.0
            verified = max(0.0, total - max(0.0, unverified))
            lines += ["", "> 口径提醒：三类目标金额按**已核验资金**（%s）分配，"
                          "「其他/未核验」那部分先不动、不参与再平衡。"
                          "先联网补齐数据（去掉 `--offline`）再重算，别按这张表立刻下单。"
                          % _money(verified), ""]
    else:
        lines += ["## 五、再平衡", "",
                  "- 没给出风险档位（或组合总金额为 0），暂不生成目标配比。"
                  "先跑 `python scripts/risk_profile.py` 测出 R1-R5，再回来带 `--risk` 重跑。", ""]

    if res.get("要问自己的问题"):
        lines += ["## 六、要问自己的问题（比问客户经理更重要）", ""]
        lines += ["%d. %s" % (i, q) for i, q in enumerate(res["要问自己的问题"], 1)]
        lines.append("")

    lines += ["## 下一步动作", ""]
    lines += ["%d. %s" % (i, a) for i, a in enumerate(_next_actions(res, risk), 1)]
    lines += ["", DISCLAIMER, ""]
    return "\n".join(lines)


def _next_actions(res, risk=None):
    """报告收尾的具体动作，按最严重的问题排前面。"""
    合计 = res.get("合计") or {}
    acts = []
    reds = [f for f in res.get("findings") or [] if f.get("level") == RED]
    warns = [f for f in res.get("findings") or [] if f.get("level") == WARN]
    if reds:
        acts.append("先处理红旗（%d 项）：%s。做法是把超配部分赎回，钱先进货币基金，别当场换另一只热门基。"
                    % (len(reds), "；".join(f["title"] for f in reds)))
    if warns:
        acts.append("再消化黄旗（%d 项）：%s。" % (len(warns), "；".join(f["title"] for f in warns)))
    if not res.get("风险等级"):
        acts.append("测档位：`python scripts/risk_profile.py`（6 题，出 R1-R5 + 配置框架），"
                    "然后 `python scripts/portfolio_check.py --file 持仓.txt --risk R3` 重跑。")
    if res.get("未能核验代码"):
        acts.append("联网补齐数据（去掉 --offline 重跑）：%s 现在是未能核验。"
                    % "、".join(res["未能核验代码"]))
    if not risk:
        risk = res.get("风险等级")
    acts.append("逐只体检你手上占比最高的 2-3 只："
                "`python scripts/redflag_scan.py 代码 --risk %s --amount 金额`（看规模/经理/回撤红旗）。"
                % (risk or "R2"))
    acts.append("活钱核对：按 3-6 个月开支留货币基金/存款，先满活钱再谈增值。")
    acts.append("做完上面这些，就把 App 关掉：一年做一次再平衡（偏离目标 ±10pct 才动手），其余时间不看盘。")
    return acts


# ---------------------------------------------------------------- 控制台输出


def _print_summary(res, plan=None):
    合计 = res.get("合计") or {}
    预算 = res.get("风险预算") or {}
    print("=" * 60)
    print("持仓体检：%s｜%d 只｜合计 %s｜档位 %s"
          % (res.get("组合名称"), 合计.get("只数"), _money(合计.get("总金额")),
             res.get("风险等级") or "未测"))
    print("结论：%s" % res.get("verdict"))
    print("=" * 60)
    print("配比：权益 %s%%｜固收 %s%%｜现金 %s%%｜未能核验 %d 只"
          % (合计.get("权益类占比%"), 合计.get("固收类占比%"),
             合计.get("现金类占比%"), 合计.get("未能核验数")))
    print("风险预算：加权最大回撤约 %s%% → 按你的 %s，最惨时账面约亏 %s"
          % (预算.get("加权最大回撤估算%"), _money(合计.get("总金额")),
             _yuan(预算.get("最坏亏金额"))))
    print("-" * 60)
    for f in res.get("findings") or []:
        print("%s %s\n        %s" % (_TXT_ICON.get(f["level"], "[说明]"),
                                     f["title"], f["detail"]))
    if plan:
        print("-" * 60)
        print("再平衡（%s，目标口径：%s）" % (res.get("风险等级") or "未测档",
                                          res.get("配置框架") or "—"))
        for p in plan:
            print("  %-8s 当前 %s（%s%%）→ 目标 %s ：%s"
                  % (p["类别"], _yuan(p["当前金额"]), p["当前占比%"],
                     "待核验" if p["目标占比%"] is None else "%s%%" % p["目标占比%"],
                     _signed(p["调整金额"])))
        if any(p["类别"] == "其他/未核验" for p in plan):
            print("  口径提醒：目标金额按已核验资金计算，未核验部分先不动；"
                  "联网补齐数据后再重算缺口。")
    print("-" * 60)
    print("下一步动作：")
    for i, a in enumerate(_next_actions(res), 1):
        print("  %d. %s" % (i, a))


def _read_text_file(path):
    last = None
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            with open(path, "r", encoding=enc) as fp:
                return fp.read()
        except UnicodeDecodeError as e:
            last = e
            continue
    raise ValueError("读不到 %s（编码不对：%s）；请存成 UTF-8 文本" % (path, last))


# ---------------------------------------------------------------- CLI


def main(argv=None) -> int:
    try:
        from . import pytext
    except ImportError:
        import pytext
    pytext.setup()

    ap = argparse.ArgumentParser(
        description="持仓体检：集中度 / 同一家公司 / 同一位经理 / 风险档位 / 活钱缺口")
    ap.add_argument("holdings", nargs="*",
                    help="直接贴持仓，如 \"005827:20000\" \"161725:1万\"（等价于 --holdings）")
    ap.add_argument("--holdings", dest="holdings_text",
                    help="持仓文本：005827:20000,161725=1万（支持换行/表格粘贴）")
    ap.add_argument("--file", help="持仓文本文件路径（每行一条，UTF-8/GBK 自动识别）")
    ap.add_argument("--risk", help="你的风险等级 R1-R5（risk_profile.py 的输出）")
    ap.add_argument("--monthly-expense", dest="monthly_expense", type=float,
                    help="每月开支（元），用于核对 3-6 个月活钱")
    ap.add_argument("--cash", type=float, help="组合外的现金/货币基金金额（元）")
    ap.add_argument("--label", default="", help="这份组合的名字（如「教育金」）")
    ap.add_argument("--offline", action="store_true", help="跳过联网补数据，只用本地规则")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--out", help="把 Markdown 报告写到这个路径")
    ap.add_argument("--no-store", action="store_true", help="不写入查验历史数据库")
    ap.add_argument("--db", help="查验历史数据库路径（默认 ~/.licai-guardian/db）")
    args = ap.parse_args(argv)

    risk = _norm_risk(args.risk)
    if args.risk and not risk:
        print("（风险等级只认 R1-R5，已忽略「%s」；不填则只做本地规则体检）" % args.risk)

    text = args.holdings_text or ""
    if args.file:
        try:
            text = (_read_text_file(args.file) + ("\n" + text if text else "")).strip()
        except (OSError, ValueError) as e:
            print("读不到持仓文件：%s" % e)
            return 0
    if not text and args.holdings:
        text = ",".join(args.holdings)
    try:
        holdings = parse_holdings(text)
    except ValueError as e:
        print("没读到持仓：%s" % e)
        return 0

    metrics = {}
    if not args.offline:
        codes = [h["code"] for h in holdings]
        try:
            metrics = fetch_metrics(codes)
        except Exception as e:  # noqa: BLE001 - 联网层任何意外都不阻断体检
            metrics = {c: {"错误": str(e)} for c in codes}

    try:
        res = analyze(holdings, metrics=metrics, risk=risk,
                      monthly_expense=args.monthly_expense,
                      label=args.label, cash_amount=args.cash)
    except ValueError as e:
        print("没读到持仓：%s" % e)
        return 0
    plan = rebalance_plan(res, risk=risk)
    res["再平衡计划"] = plan
    if args.offline:
        res["数据来源"] = "离线（仅本地规则，未联网补数据）"

    if not args.no_store:
        r = store_result(res, db_path=args.db)
        res["存档"] = r

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        _print_summary(res, plan)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fp:
            fp.write(render_md(res, plan))
        print("\n报告已写入 %s" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
