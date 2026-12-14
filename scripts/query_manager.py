# -*- coding: utf-8 -*-
"""基金经理背景调查：任职年限、简历、在管基金业绩、投资风格画像。

用法：
  python query_manager.py --code 005827        # 通过基金代码找现任经理
  python query_manager.py --mid 30189744       # 直接查经理档案
  python query_manager.py --code 005827 --out report.md
"""
import argparse
import json
import re
import sys

sys.dont_write_bytecode = True  # 交付包禁止 .pyc 字节码残留

try:
    from . import em_api as em
except ImportError:
    import em_api as em

try:
    from . import pytext
except ImportError:
    import pytext

POWER_DESC = [
    (85, "很出色"), (70, "偏上"), (55, "中等"), (0, "偏弱"),
]


def desc_score(v):
    if v is None:
        return "无数据"
    for th, w in POWER_DESC:
        if v >= th:
            return "%s(%s分)" % (w, v)
    return "偏弱(%s分)" % v


def score_map(five):
    """五维 dict -> 白话评分；非法数值静默跳过而非崩溃。"""
    out = {}
    for k, v in (five or {}).items():
        if not str(v).strip():
            continue
        try:
            out[k] = desc_score(float(v))
        except (TypeError, ValueError):
            continue
    return out


def extract_name(bio, fallback):
    """从经理简历 meta 描述提取姓名：页面实际用半角冒号（'张坤先生:理学硕士...'），
    全/半角冒号与逗号都要切，并去掉敬称后缀。"""
    if not bio:
        return fallback
    seg = re.split(r"[：:]", bio)[0]
    seg = re.split(r"[，,]", seg)[0].strip()
    seg = re.sub(r"(先生|女士)$", "", seg).strip()
    return seg or fallback


def style_summary(mgr, five):
    """从五维评分 + 在管基金推断投资风格，输出小白能懂的话。"""
    parts = []
    if five:
        risk = five.get("抗风险")
        stab = five.get("稳定性")
        timing = five.get("择时能力")
        ret = five.get("收益率")
        pick = five.get("选证能力")
        if risk is not None and risk >= 75:
            parts.append("回撤控制相对好，跌市里比同类抗跌")
        elif risk is not None and risk < 50:
            parts.append("回撤控制偏弱，跌市里可能跌得比同类狠")
        if stab is not None and stab >= 75:
            parts.append("业绩波动小，持有体验相对平稳")
        elif stab is not None and stab < 50:
            parts.append("业绩大起大落，拿不住容易割在低点")
        if pick is not None and pick >= 70:
            parts.append("选股能力是其主要长板，属于'靠选股赚钱'的类型")
        if timing is not None and timing < 45:
            parts.append("基本不做短线择时，风格偏长期持有")
        if ret is not None:
            parts.append("阶段收益率评分 %s" % desc_score(ret))
    if mgr["基金列表"]:
        cur = [f for f in mgr["基金列表"] if f["任期区间"].endswith("至今")]
        if cur:
            types = sorted(set(f["类型"] for f in cur))
            parts.append("在管 %d 只（%s）" % (len(cur), "、".join(types)))
    return "；".join(parts) if parts else "数据不足，暂无法判断风格"


def main():
    pytext.setup()
    ap = argparse.ArgumentParser(description="基金经理背景调查")
    ap.add_argument("--code", help="基金代码（取现任经理）")
    ap.add_argument("--mid", help="经理 ID（天天基金 manager id）")
    ap.add_argument("--out", help="输出 Markdown 报告路径")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-store", action="store_true", help="不写入查验历史数据库")
    ap.add_argument("--db", help="查验历史数据库路径（默认 ~/.licai-guardian/db）")
    args = ap.parse_args()
    if not args.code and not args.mid:
        ap.error("需要 --code 或 --mid 之一")

    five = {}
    five_src = ""
    fund_name = ""
    if args.code:
        pz = em.load_pingzhongdata(args.code)
        fund_name = pz["name"]
        five = pz["five_scores"]
        five_src = "基金五维"
        if pz["managers"]:
            # 经理本人的五维（经验值/收益率/抗风险/稳定性/择时能力）优先于基金口径
            mp = pz["managers"][0].get("power") or {}
            if mp:
                five = mp
                five_src = "经理五维"
        if not pz["managers"]:
            print("该基金无现任经理数据")
            return 2
        mid = pz["managers"][0]["id"]
    else:
        mid = args.mid

    mgr = em.manager_profile(mid)
    if not mgr["任职时间"]:
        print("经理 %s 档案解析失败" % mid)
        return 2

    # 业绩对比：现任经理（首只在管基金）的任期收益 vs 同类平均 vs 沪深300
    vs = []
    pmap, by_label = {}, False
    if args.code and pz["managers"]:
        pmap, by_label = em.profit_map(pz["managers"][0].get("profit_labels"),
                                       pz["managers"][0].get("profit_values"))
        # 只列口径明确的三项：标签对不上时宁可少给，也不给错名
        vs = [(k, pmap.get(k)) for k in em.PROFIT_KEYS if k in pmap]
    active = [f for f in mgr["基金列表"] if f["任期区间"].endswith("至今")]
    total_active_scale = sum(f["规模亿"] or 0 for f in active)

    out = {
        "经理": extract_name(mgr["简历"], mid),
        "累计任职": mgr["任职时间"],
        "起始日期": mgr["起始日期"],
        "简历": mgr["简历"][:220],
        "五维评分": score_map(five),
        "在管基金数": len(active),
        "在管总规模(亿)": round(total_active_scale, 2),
        "任期收益对比": {"基金": fund_name or "代表基金", **{str(k): v for k, v in vs}},
        "业绩对比口径": ("已按接口标签对上号" if by_label else
                       "标签缺失/条数不符：以下是接口默认顺序，口径未确认，不据此判红旗"),
        "在管基金明细": active,
        "风格画像": style_summary({"基金列表": mgr["基金列表"]}, five),
    }

    flags = []
    if mgr["任职年限"] is not None and mgr["任职年限"] < 3:
        flags.append("⚠ 从业不满 3 年：完整牛熊周期都没经历过，'业绩'参考价值有限。")
    if len(active) > 8:
        flags.append("⚠ 一拖多（在管 %d 只）：精力分散，可能存在挂名产品。" % len(active))
    if active and total_active_scale and max(
            (f["规模亿"] or 0) for f in active) / total_active_scale > 0.7 and len(active) > 1:
        flags.append("⚠ 业绩高度依赖单一产品：买之前先确认你看中的是不是那只'代表作'。")
    if by_label:  # 口径确认过才敢比，否则只是两个来源不明的数在打架
        ten = em._f(pmap.get("任期收益"))
        avr = em._f(pmap.get("同类平均"))
        if ten is not None and avr is not None and ten < avr - 10:
            flags.append("⚠ 任期收益跑输同类平均超过 10 个百分点。")
    out["红旗提示"] = flags or ["✓ 未见明显红旗（历史业绩仍不代表未来）"]

    if not args.no_store:
        try:
            import check_store
            findings = [{"level": "warn" if f.startswith("⚠") else "ok",
                         "title": f[:200], "detail": ""} for f in out["红旗提示"]]
            verdict = ("存在红旗提示，背调后再决定" if any(f.startswith("⚠") for f in out["红旗提示"])
                       else "未见明显红旗（历史业绩仍不代表未来）")
            check_store.save_check({
                "kind": "manager", "code": args.code or mid, "name": out["经理"],
                "verdict": verdict, "findings": findings,
                "extra": {"风格画像": out["风格画像"], "累计任职": out["累计任职"],
                          "五维评分": out["五维评分"],
                          "在管基金数": out["在管基金数"],
                          "在管总规模(亿)": out["在管总规模(亿)"]}},
                db_path=args.db)
        except Exception as e:  # noqa: BLE001 - 落库失败不阻断背调主流程
            print("（查验历史落库跳过：%s）" % e)

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print("=" * 52)
        print("基金经理档案：%s（累计任职 %s）" % (out["经理"], out["累计任职"]))
        print("=" * 52)
        print("简历：%s..." % out["简历"][:120])
        if out["五维评分"]:
            print("能力五维：%s" % "  ".join("%s=%s" % (k, v) for k, v in out["五维评分"].items()))
        print("任期收益对比：%s" % "  ".join("%s %.2f%%" % (k, v) for k, v in out["任期收益对比"].items()
                                           if isinstance(v, (int, float))))
        if vs and not by_label:
            print("注意：%s" % out["业绩对比口径"])
        print("在管：共 %d 只，合计 %.1f 亿" % (out["在管基金数"], out["在管总规模(亿)"]))
        for f in active[:8]:
            ann = em.annualize(f["任期回报"], f["任职天数"])
            print("  %s %s | 规模 %s亿 | 任期 %s | 回报 %s%% | 年化约 %s%%"
                  % (f["code"], f["name"], f["规模亿"], f["任职天数"], f["任期回报"], ann))
        print("风格画像：%s" % out["风格画像"])
        for fl in out["红旗提示"]:
            print(fl)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fp:
            fp.write("# 基金经理背景调查：%s\n\n" % out["经理"])
            fp.write("- 累计任职：%s（起始 %s）\n" % (out["累计任职"], out["起始日期"]))
            fp.write("- 简历：%s\n\n" % out["简历"])
            fp.write("- 五维评分：%s\n\n" % json.dumps(out["五维评分"], ensure_ascii=False))
            fp.write("- 任期收益对比（%s）：%s\n\n" % (
                out["任期收益对比"].get("基金", ""),
                "，".join("%s %.2f%%" % (k, v) for k, v in out["任期收益对比"].items()
                          if k != "基金" and v is not None)))
            if vs and not by_label:
                fp.write("> ⚠️ 对比口径未确认：%s\n\n" % out["业绩对比口径"])
            fp.write("## 在管基金\n\n| 代码 | 名称 | 类型 | 规模(亿) | 任职 | 回报(%) | 年化(%) |\n|---|---|---|---|---|---|---|\n")
            for f in active:
                fp.write("| %s | %s | %s | %s | %s | %s | %s |\n" % (
                    f["code"], f["name"], f["类型"], f["规模亿"], f["任职天数"],
                    f["任期回报"], em.annualize(f["任期回报"], f["任职天数"])))
            fp.write("\n## 风格画像\n\n%s\n\n" % out["风格画像"])
            fp.write("## 红旗提示\n\n" + "\n".join("- " + f for f in out["红旗提示"]) + "\n")
        print("\n报告已写入 %s" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
