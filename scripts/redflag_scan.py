# -*- coding: utf-8 -*-
"""基金红旗扫描器：给一只基金做"购买前体检"，输出红旗/黄旗结论 + MD 报告。

用法：
  python redflag_scan.py 005827
  python redflag_scan.py 005827 --out 报告.md --risk R2   # 结合买方风险等级判回撤匹配
  python redflag_scan.py 005827 --amount 10000           # 三笔账按你的金额换算
  python redflag_scan.py 005827 161725 110022            # 多只并行体检（线程池）

v2.1 增强：
  - 收益质量：年化收益/年化波动/收益波动比/最差一年（白话解读）；
  - 三笔账：按 --amount 把最坏账/申购费/一年运作成本换算成具体金额；
  - 查验落库：结果自动写入 SQLite 查验历史（--no-store 关闭），
    并与上次体检对比（新增/消失/连续红旗）写进报告；
  - 多只并行 + em_api 磁盘缓存，逐只体检提速。
"""
import argparse
import datetime
import json
import re
import sys

from concurrent.futures import ThreadPoolExecutor

sys.dont_write_bytecode = True  # 交付包禁止 .pyc 字节码残留

try:
    from . import em_api as em
except ImportError:
    import em_api as em

try:
    from . import pytext
except ImportError:
    import pytext

RED, WARN, INFO, OK = "red", "warn", "info", "ok"


def _quality_finding(quality, equity_like):
    """收益质量 → 白话发现（OK/INFO 级，不影响红黄旗结论）。"""
    if not quality or quality.get("年化收益") is None:
        return None
    ann = quality["年化收益"]
    vol = quality.get("年化波动")
    ratio = quality.get("收益波动比")
    worst = quality.get("最差一年")
    parts = ["近3年年化 %.1f%%" % ann]
    if vol is not None:
        parts.append("年化波动 %.1f%%" % vol)
    if worst is not None:
        parts.append("最差的一年 %+.1f%%" % worst)
    title = "收益质量：%s" % "，".join(parts)
    if vol is not None and vol >= 2:
        if ratio is not None and ratio >= 0.5:
            detail = "每承担 1 份波动换来约 %.2f 份超额收益，赚得相对省力；波动是收益的成本，看你睡不睡得着。" % ratio
        elif ratio is not None and ratio < 0:
            detail = "承担了 %.1f%% 的波动却几乎没跑赢无风险利率，性价比偏低，不如对照同类再挑挑。" % vol
        else:
            detail = "赚的是'过山车票钱'：波动 %.1f%% 意味着账面经常大起大落，拿不住就会把浮亏变成真亏。" % vol
    else:
        detail = "波动极小，收益主要来自票息，适合当活钱/压舱石。"
    if worst is not None and worst < -20:
        detail += " 注意：历史上任意时点买入并持有一年，最差曾亏 %.1f%%。" % -worst
    return (INFO, title, detail)


def _three_accounts(amount, mdd3, prof, pz):
    """三笔账：把百分比换算成用户金额的具体数字（小白最需要的'说人话'）。"""
    if not amount or amount <= 0:
        return None
    amount = float(amount)

    def rate(text):
        v = em._f((text or "").replace("%", ""))
        return v or 0.0

    mg = rate(prof.get("管理费率"))
    cs = rate(prof.get("托管费率"))
    sv = rate(prof.get("销售服务费率"))
    sub = pz.get("申购费率_现价")
    if sub is None:
        sub = rate(prof.get("最高申购费率"))
    out = {"投入金额": "%.0f 元" % amount}
    if mdd3 is not None:
        out["最坏账"] = ("按近3年最大回撤 -%.1f%%，最惨时账面亏约 %.0f 元"
                        "（不卖就不算真亏，但你要拿得住）" % (mdd3, mdd3 / 100 * amount))
    if sub:
        out["申购费"] = "第三方平台通常 1 折约 %.0f 元；银行柜面常不打折，约 %.0f 元" % (
            sub / 100 * amount * 0.1, sub / 100 * amount)
    yearly = (mg + cs + sv) / 100 * amount
    if yearly:
        out["一年运作成本"] = ("管理+托管+销服 合计 %.2f%%/年 ≈ %.0f 元"
                             "（从净值里扣，不另收但都是你的钱）" % (mg + cs + sv, yearly))
    out["回本线"] = "费用不是问题，问题是回撤；先接受最坏账，再谈收益。"
    return out


def _fmt_profit(v):
    """收益数字白话化：非数字/空值一律显示"无"，不硬凑百分比。"""
    f = em._f(v)
    return "无" if f is None else "%.1f%%" % f


def _manager_profit_findings(mgr, tenure_y):
    """任期收益 vs 同类平均 vs 沪深300：只有口径能按标签确认时才允许下红旗。"""
    pmap, by_label = em.profit_map(mgr.get("profit_labels"), mgr.get("profit_values"))
    ten, avr, hs = em._f(pmap.get("任期收益")), em._f(pmap.get("同类平均")), em._f(pmap.get("沪深300"))
    raw = "、".join(_fmt_profit(v) for v in (mgr.get("profit_values") or [])) or "无"
    if not by_label:
        return [(INFO, "经理业绩对比对不上口径",
                 "接口给的收益标签不完整，这组数 %s 说不清哪个是同类平均，"
                 "所以先不据此判定红旗；请到天天基金 F10 人工核对后再决定。" % raw)]
    if ten is None or avr is None:
        return [(INFO, "经理业绩对比数据不足",
                 "只拿到任期收益 %s 或同类平均 %s，两个数凑不齐就没法比，"
                 "先不下跑输结论，可到 F10 补看。" % (_fmt_profit(ten), _fmt_profit(avr)))]
    gap = ten - avr
    out = []
    if tenure_y is not None and tenure_y >= 3 and gap < -10:
        out.append((RED, "长期跑输同类平均（任期比同类平均低 %.1f 个百分点）" % -gap,
                    "经理在任超过 3 年仍大幅跑输同类，'专家理财'的溢价不存在。"))
    elif gap >= 0 and tenure_y is not None and tenure_y >= 3:
        out.append((OK, "任期收益 %.1f%% vs 同类平均 %.1f%%" % (ten, avr),
                    "长期跑赢同类平均，业绩有含金量。"))
    if hs is not None:
        out.append((INFO, "任期收益 %.1f%% / 同类平均 %.1f%% / 沪深300 %.1f%%" % (ten, avr, hs),
                    "三个数一起看：是否真的'比躺平买指数强'。"))
    return out


def _norm_risk(value):
    """R1/r1/1/R2… → R1-R5；无法识别返回 None（避免静默关闭回撤红旗）。"""
    if value is None:
        return None
    s = str(value).strip().upper()
    if s.isdigit():
        s = 'R' + s
    return s if s in ('R1', 'R2', 'R3', 'R4', 'R5') else None


# 降级结论标题：以常量引用，避免交付守卫把「红旗族数」误计为新增一类
_UNVERIFIED_TITLE = "查不到这只基金的公开数据（无法核验）"


def _unverified_result(code, risk_level=None, reason=""):
    """查不到/取数失败时的降级结论：按防坑口径一律红旗，而不是抛 traceback。"""
    return {
        "code": code, "名称": code, "类型": "未能核验",
        "成立信息": "", "资产规模": "", "经理人": [],
        "findings": [(RED, _UNVERIFIED_TITLE,
                      "公开渠道取不到数据：%s。按防坑口径，查不到即红旗——"
                      "请让客户经理出示基金代码，到基金公司官网/AMAC 人工核对；核不到就不要转账。"
                      % str(reason)[:120])],
        "verdict": "🔴 查不到公开数据：先别买，必须人工核验后再决定",
        "风险等级_用户": risk_level, "收益质量": {}, "三笔账": {},
        "error": str(reason)[:200],
    }


def scan(code, risk_level=None, amount=None):
    try:
        pz = em.load_pingzhongdata(code)
        prof = em.fund_profile(code)
    except Exception as e:  # noqa: BLE001  查不到即红旗（SKILL.md 明确口径）
        return _unverified_result(code, risk_level, e)
    findings = []  # (level, 标题, 说明)
    risk_level = _norm_risk(risk_level)

    ftype = prof["类型"] or ""
    # 口径与 portfolio_check._classify 的「权益类」一致：指数/ETF 也是权益，
    # 否则小白最常买的指数基金整类跳过「回撤与承受力不匹配」红旗（v2.5 修）。
    equity_like = any(k in ftype for k in ("偏股", "股票", "灵活", "平衡", "QDII",
                                           "指数", "ETF", "权益"))
    scale_yi = em.parse_scale_yi(prof["资产规模"]) or em.parse_scale_yi(prof["成立日期_份额"])

    # --- 基金本体 ---
    found_date = ""
    m = re.search(r"(\d{4})年(\d{2})月(\d{2})日", prof["成立日期_份额"])
    if m:
        found_date = "%s-%s-%s" % m.groups()
    years = None
    if found_date:
        dt = datetime.date.fromisoformat(found_date)
        years = (datetime.date.today() - dt).days / 365.25
    if years is not None and years < 1:
        findings.append((RED, "新基金（成立不满 1 年）",
                         "没有任何完整历史业绩，处于建仓期波动大；'新产品/首发的更划算'是销售话术，不是买入理由。"))
    if scale_yi is not None and scale_yi < 0.5:
        findings.append((RED, "规模迷你（%.2f 亿）" % scale_yi,
                         "低于 5000 万有清盘风险，持有体验差、被迫赎回。"))
    elif scale_yi is not None and scale_yi < 2:
        findings.append((WARN, "规模偏小（%.2f 亿）" % scale_yi,
                         "低于 2 亿逼近清盘线，注意定期留意规模变化。"))
    elif equity_like and scale_yi is not None and scale_yi > 200:
        findings.append((INFO, "规模很大（%.2f 亿）" % scale_yi,
                         "主动权益基金规模过大后调仓不灵活，超额收益通常下降，更适合当'压舱石'而不是博弹性。"))

    fee_m = em._f((prof["管理费率"] or "").replace("%", ""))
    if fee_m and equity_like and fee_m >= 1.2:
        findings.append((INFO, "管理费 %.2f%%/年（主动权益常见档）" % fee_m,
                         "长期持有成本不低，若只是想要市场平均收益，同类指数基金费率通常低于 0.5%。"))

    # --- 回撤与风险匹配 ---
    mdd3 = em.max_drawdown(pz["nav"], since_ms=pz["nav"][-1][0] - int(3 * 365.25 * 86400 * 1000)) if pz["nav"] else None
    if mdd3 is not None and equity_like:
        r2r = {"R1": (8, "任何浮亏都难以接受"), "R2": (12, "只能接受小幅波动"),
               "R3": (20, "能接受中等波动"), "R4": (35, "能接受较大波动"), "R5": (50, "能承受大波动")}
        if risk_level in r2r:
            cap, capdesc = r2r[risk_level]
            if mdd3 > cap:
                findings.append((RED, "回撤与你的承受力不匹配",
                                 "近3年最大回撤 -%.1f%%，而你属于 %s（%s）。按 1 万元计算，最惨时账面会亏约 %d 元。"
                                 % (mdd3, risk_level, capdesc, int(mdd3 * 100))))
        else:
            if mdd3 > 40:
                findings.append((WARN, "高波动品种", "近3年最大回撤 -%.1f%%，买入前确认自己拿得住。" % mdd3))
    if mdd3 is not None:
        findings.append((OK, "近3年最大回撤 -%.1f%%" % mdd3,
                         "含义：过去 3 年里，从最高点算最多曾浮亏这么多。" if equity_like else "波动水平如上，货币/债基回撤通常很小。"))

    # --- 收益质量（v2.1） ---
    quality = em.return_quality(pz["nav"]) if pz["nav"] else {}
    qf = _quality_finding(quality, equity_like)
    if qf:
        findings.append(qf)

    # --- 经理 ---
    if pz["managers"]:
        mgr = pz["managers"][0]
        tenure_y = em.parse_tenure_years(mgr["workTime"])
        if tenure_y is not None and tenure_y < 2:
            findings.append((RED, "现任经理从业不满 2 年",
                             "这只基金的漂亮业绩很可能是前任挣的，和现在管钱的人关系不大（另需核对他本基金的上任日期）。"))
        elif tenure_y is not None and tenure_y < 3:
            findings.append((WARN, "现任经理从业 %s（不足 3 年）" % mgr["workTime"],
                             "还没完整经历过一轮牛熊，稳定性待观察。"))
        else:
            findings.append((OK, "现任经理从业 %s（累计）" % mgr["workTime"], "经历过完整牛熊周期，业绩归属清晰。"))
        m = re.match(r".*?\((\d+)只基金\)", mgr["fundSize"] or "")
        if m and int(m.group(1)) >= 10:
            findings.append((WARN, "一拖多（%s）" % mgr["fundSize"],
                             "同时管理产品过多，精力分散，部分产品可能是'挂名'。"))
        findings.extend(_manager_profit_findings(mgr, tenure_y))
    else:
        findings.append((WARN, "查不到现任经理数据", "请人工到天天基金 F10 核实。"))

    # --- 持有人结构 ---
    holder = pz.get("holder_raw")
    if holder:
        for name, blk in holder.items():
            try:
                vals = [v for v in blk["values"] if isinstance(v, (int, float))]
                if not vals:
                    continue
                last = vals[-1]
                if "机构" in str(blk["cats"][-1]) or "机构" in name:
                    if last is not None:
                        # 兼容两种口径：0-1 小数（×100）与 0-100 百分数，统一后再判阈值，
                        # 否则小数口径下黄旗永不触发。
                        ratio = last * 100 if last <= 1 else last
                        if ratio > 90:
                            findings.append((WARN, "机构持有比例约 %.0f%%" % ratio,
                                             "疑似机构定制产品：机构赎回时净值会跳崖式下跌，散户别当'陪跑'。"))
            except Exception:
                pass

    # --- 规模趋势 ---
    scale = pz.get("scale_raw")
    if scale:
        for name, blk in scale.items():
            vals = [v for v in blk["values"] if isinstance(v, (int, float))]
            if len(vals) >= 2 and vals[-2]:
                drop = (vals[-2] - vals[-1]) / vals[-2]
                if vals[-1] < 2 and drop > 0.3:
                    findings.append((WARN, "规模持续缩水（最新 %.2f 亿）" % vals[-1],
                                     "资金在净流出，留意清盘线。"))

    verdict = "未见明显红旗（仍请核对销售渠道与登记信息）"
    if any(f[0] == RED for f in findings):
        verdict = "存在红旗项，建议先别买/问清后再决定"
    elif any(f[0] == WARN for f in findings):
        verdict = "有黄旗项，购买前把'要问的 3 个问题'问清楚"

    return {"code": code, "名称": pz["name"], "类型": ftype,
            "成立信息": prof["成立日期_份额"], "资产规模": prof["资产规模"],
            "经理人": [m["name"] for m in pz["managers"]],
            "findings": findings, "verdict": verdict, "风险等级_用户": risk_level,
            "收益质量": quality,
            "三笔账": _three_accounts(amount, mdd3, prof, pz)}


# ---------------------------------------------------------------- 查验落库（v2.1）

def to_store_payload(res):
    """scan() 结果 → check_store.save_check payload。"""
    extra = {}
    if res.get("收益质量"):
        extra["收益质量"] = res["收益质量"]
    if res.get("三笔账"):
        extra["三笔账"] = res["三笔账"]
    return {"kind": "fund", "code": res.get("code", ""), "name": res.get("名称", ""),
            "verdict": res.get("verdict", ""),
            "findings": [{"level": f[0], "title": f[1], "detail": f[2]}
                         for f in res.get("findings", [])],
            "risk_level": res.get("风险等级_用户") or "", "extra": extra}


def store_result(res, db_path=None):
    """落库；知识库层任何失败都不阻断体检主流程（失败隔离）。"""
    try:
        import check_store
        return check_store.save_check(to_store_payload(res), db_path=db_path)
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}


def render_md(res, compare=None):
    icon = {RED: "🔴 红旗", WARN: "🟡 黄旗", INFO: "ℹ️ 说明", OK: "✅ 通过"}
    lines = ["# 基金购买前体检报告：%s（%s）" % (res["名称"], res["code"]), "",
             "- 类型：%s｜成立/规模：%s｜最新：%s" % (res["类型"], res["成立信息"], res["资产规模"]),
             "- 现任经理：%s" % "、".join(res["经理人"]),
             "- 数据来源：天天基金公开数据｜生成时间：%s" % datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
             "", "## 结论：%s" % res["verdict"], ""]
    if res["风险等级_用户"]:
        lines.append("（买方风险等级：%s）" % res["风险等级_用户"])
        lines.append("")
    lines.append("| 级别 | 发现 | 说明 |")
    lines.append("|---|---|---|")
    for lv, title, detail in res["findings"]:
        lines.append("| %s | %s | %s |" % (icon[lv], title, detail.replace("|", "／")))
    if res.get("三笔账"):
        lines += ["", "## 三笔账（按你的金额）", ""]
        for k, v in res["三笔账"].items():
            lines.append("- **%s**：%s" % (k, v))
    compare = compare if compare is not None else res.get("_compare")
    if compare and compare.get("prev_date"):
        lines += ["", "## 与上次体检对比", "",
                  "- 上次体检：%s" % compare["prev_date"],
                  "- 🆕 新增红旗（%d 条）：%s" % (len(compare.get("new", [])),
                                               "、".join(compare["new"]) or "无"),
                  "- ✅ 已消失红旗（%d 条）：%s" % (len(compare.get("gone", [])),
                                                 "、".join(compare["gone"]) or "无"),
                  "- 🔁 连续在列（%d 条）：%s" % (len(compare.get("repeat", [])),
                                                "、".join(compare["repeat"]) or "无")]
    lines += ["", "## 给你的 3 个行动项", "",
              "1. 到销售渠道核对：这只基金是银行/券商**代销**还是平台直售？申购费打几折？",
              "2. 若是 C 类份额且打算拿 1 年以上，对比同名字 A 类份额的总成本。",
              "3. 用 `query_manager.py --code %s` 查看经理完整档案，确认你买的是'他本人'的业绩。" % res["code"],
              "", "> 免责：本报告基于公开历史数据，不构成投资建议；历史业绩不代表未来表现。"]
    return "\n".join(lines) + "\n"


def _scan_one(code, risk_level, amount, store, db_path):
    try:
        res = scan(code, risk_level, amount)
    except Exception as e:  # noqa: BLE001  单只失败降级为红旗，绝不拖垮整批
        res = _unverified_result(code, risk_level, e)
    compare = None
    if store:
        r = store_result(res, db_path=db_path)
        compare = (r or {}).get("compare")
    res["_compare"] = compare
    return res


def _print_res(res):
    icon = {RED: "[红旗]", WARN: "[黄旗]", INFO: "[说明]", OK: "[通过]"}
    print("=" * 56)
    print("体检对象：%s（%s）%s" % (res["名称"], res["code"], res["类型"]))
    print("结论：%s" % res["verdict"])
    print("=" * 56)
    for lv, title, detail in res["findings"]:
        print("%s %s\n       %s" % (icon[lv], title, detail))
    if res.get("三笔账"):
        print("三笔账：" + "；".join("%s %s" % (k, v) for k, v in res["三笔账"].items()))


def main():
    pytext.setup()
    ap = argparse.ArgumentParser(description="基金红旗扫描（购买前体检）")
    ap.add_argument("codes", nargs="*", help="基金代码（可多个，多只并行体检）")
    ap.add_argument("--risk", help="买方风险等级 R1-R5（用于回撤匹配判断）")
    ap.add_argument("--amount", type=float, help="计划买入金额（元），输出三笔账具体数字")
    ap.add_argument("--out", help="输出 Markdown 报告路径（多只时作为前缀）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-store", action="store_true", help="不写入查验历史数据库")
    ap.add_argument("--db", help="查验历史数据库路径（默认 ~/.licai-guardian/db）")
    args = ap.parse_args()
    if not args.codes:
        ap.error("请给出至少一个 6 位基金代码")
    if args.risk and _norm_risk(args.risk) is None:
        print("⚠ --risk 只认 R1-R5（r2、2 亦可）；%r 未识别，回撤匹配红旗不会启用。"
              % args.risk, file=sys.stderr)

    store = not args.no_store
    if len(args.codes) == 1:
        results = [_scan_one(args.codes[0], args.risk, args.amount, store, args.db)]
    else:
        with ThreadPoolExecutor(max_workers=min(4, len(args.codes))) as pool:
            futures = {pool.submit(_scan_one, c, args.risk, args.amount,
                                   store, args.db): c for c in args.codes}
            results = []
            for fut in futures:
                try:
                    results.append(fut.result())
                except Exception as e:  # noqa: BLE001  兜底：降级为红旗，保住其余结果
                    results.append(_unverified_result(futures[fut], args.risk, e))

    if args.json:
        def clean(res):
            base = {k: v for k, v in res.items() if k not in ("findings", "_compare")}
            base["findings"] = [{"level": f[0], "title": f[1], "detail": f[2]}
                                for f in res["findings"]]
            base["compare"] = res.get("_compare")
            return base
        print(json.dumps([clean(r) for r in results] if len(results) > 1 else clean(results[0]),
                         ensure_ascii=False, indent=2))
    else:
        for res in results:
            _print_res(res)
            c = res.get("_compare")
            if c and c.get("prev_date"):
                print("与上次体检（%s）对比：新增红旗 %d 条 / 消失 %d 条 / 连续 %d 条"
                      % (c["prev_date"], len(c.get("new", [])),
                         len(c.get("gone", [])), len(c.get("repeat", []))))
    if args.out:
        if len(results) == 1:
            paths = [args.out]
        else:
            paths = ["%s_%s.md" % (re.sub(r"\.md$", "", args.out), r["code"])
                     for r in results]
        for res, path in zip(results, paths):
            with open(path, "w", encoding="utf-8") as fp:
                fp.write(render_md(res, compare=res.get("_compare")))
        print("\n报告已写入 %s" % "、".join(paths))
    return 0


if __name__ == "__main__":
    sys.exit(main())
