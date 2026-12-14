# -*- coding: utf-8 -*-
"""基金查询：搜索 + 单只基金档案卡。

用法：
  python query_fund.py --search 蓝筹精选      # 按名称/代码搜索
  python query_fund.py --code 005827          # 单只基金档案卡
"""
import argparse
import json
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


def fund_card(code):
    pz = em.load_pingzhongdata(code)
    prof = em.fund_profile(code)
    card = {
        "代码": code,
        "名称": pz["name"],
        "类型": prof["类型"],
        "管理人": prof["管理人"],
        "托管人": prof["托管人"],
        "成立信息": prof["成立日期_份额"],
        "资产规模": prof["资产规模"],
        "管理费率": prof["管理费率"],
        "托管费率": prof["托管费率"],
        "销售服务费率": prof["销售服务费率"],
        "申购费率(折后)": ("%s%%" % pz["申购费率_现价"]) if pz["申购费率_现价"] is not None else "",
        "区间收益(%)": {k: v for k, v in pz["syl"].items() if v is not None},
        "现任基金经理": [
            {"姓名": m["name"], "任职时间": m["workTime"], "管理规模": m["fundSize"]}
            for m in pz["managers"]
        ],
        "五维评分(百分制)": pz["five_scores"],
    }
    if pz["nav"]:
        mdd3 = em.max_drawdown(pz["nav"], since_ms=pz["nav"][-1][0] - int(3 * 365.25 * 86400 * 1000))
        card["近3年最大回撤(%)"] = round(mdd3, 1)
    return card


def main():
    pytext.setup()
    ap = argparse.ArgumentParser(description="基金查询")
    ap.add_argument("--search", help="按名称/代码搜索")
    ap.add_argument("--code", help="基金代码，输出档案卡")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if args.search:
        rows = em.search_fund(args.search)
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            print("找到 %d 条：" % len(rows))
            for r in rows:
                print("  %s  %s  (%s)" % (r["code"], r["name"], r["类型"]))
        return 0

    if args.code:
        card = fund_card(args.code)
        if args.json:
            print(json.dumps(card, ensure_ascii=False, indent=2))
        else:
            print("=" * 50)
            print("%s  %s（%s）" % (card["名称"], card["代码"], card["类型"] or "类型未知"))
            print("=" * 50)
            print("管理人：%s | 托管人：%s" % (card["管理人"], card["托管人"]))
            print("成立：%s" % card["成立信息"])
            print("规模：%s" % card["资产规模"])
            print("费率：管理 %s / 托管 %s / 销服 %s / 申购折后 %s"
                  % (card["管理费率"], card["托管费率"], card["销售服务费率"],
                     card["申购费率(折后)"]))
            print("收益(%%)：%s" % "  ".join("%s=%.2f" % (k, v) for k, v in card["区间收益(%)"].items()))
            if "近3年最大回撤(%)" in card:
                print("近3年最大回撤：-%s%%" % card["近3年最大回撤(%)"])
            for m in card["现任基金经理"]:
                print("经理：%s | 任职 %s | 总规模 %s" % (m["姓名"], m["任职时间"], m["管理规模"]))
            if card["五维评分(百分制)"]:
                print("五维评分：%s" % "  ".join("%s %s" % (k, v) for k, v in card["五维评分(百分制)"].items()))
        return 0

    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
