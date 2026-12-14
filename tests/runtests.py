# -*- coding: utf-8 -*-
"""licai-guardian 自测：离线逻辑（解析/计分/红旗判定）+ 可选在线接口冒烟。

用法：
  python tests/runtests.py             # 离线测试
  python tests/runtests.py --online    # 追加在线接口测试（需联网）
"""
import io
import json
import os
import sys

os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

PASS = []


def ok(name, cond, detail=""):
    PASS.append((name, bool(cond), detail))
    print(("✅" if cond else "❌") + " " + name + (("  " + str(detail)) if (detail and not cond) else ""))


def main():
    online = "--online" in sys.argv

    import em_api as em

    # --- pingzhongdata 切分与解析 ---
    sample = 'var fS_name = "测试混合";\nvar fS_code = "000001";\nvar syl_1n = "12.34";\n' \
             'var Data_currentFundManager =[{"id":"1","name":"张三","star":5,"workTime":"3年又10天",' \
             '"fundSize":"10.00亿(2只基金)","power":{"avr":"60","categories":["经验值"],"data":[80]},' \
             '"profit":{"categories":["任期收益","同类平均"],"series":[{"data":[{"n":"a","x":1,"y":25.5},' \
             '{"n":"b","x":2,"y":30.0}]},{"data":[{"x":2,"y":18.0}]}]}}];\n' \
             'var Data_performanceEvaluation = {"avr":"60","categories":["选证能力","收益率"],' \
             '"data":[70,65]};\nvar Data_netWorthTrend = [{"x":1600000000000,"y":1.0},' \
             '{"x":1610000000000,"y":1.5},{"x":1620000000000,"y":0.9}];\n'
    vs = em._split_js_vars(sample)
    ok("js变量切分", vs.get("fS_code") == '"000001"' and "fS_name" in vs, list(vs)[:3])
    ok("字符串解析", em._js_load(vs["fS_name"]) == "测试混合")
    ok("数字解析", em._js_load(vs["syl_1n"]) == "12.34")
    mgr = em._js_load(vs["Data_currentFundManager"])[0]
    ok("经理结构解析", mgr["name"] == "张三" and mgr["power"]["data"] == [80])
    labels = mgr["profit"]["categories"]
    values = [s["data"][-1]["y"] for s in mgr["profit"]["series"]]
    ok("任期收益序列", labels == ["任期收益", "同类平均"] and values == [30.0, 18.0])

    # --- 工具函数 ---
    nav = [(1600000000000, 1.0), (1610000000000, 1.5), (1620000000000, 0.9)]
    ok("最大回撤计算", abs(em.max_drawdown(nav) - 40.0) < 1e-6, em.max_drawdown(nav))
    ok("任职年限解析", abs(em.parse_tenure_years("13年又337天") - 13.92) < 0.01)
    ok("年化计算", abs(em.annualize("100", "6年") - 12.25) < 0.1, em.annualize("100", "6年"))
    ok("规模解析", em.parse_scale_yi("425.99亿元（2026-06-30）") == 425.99)

    # --- 风险画像计分（全 1 = 最保守 6 分 R1；全 4 = 24 分 R5）---
    import risk_profile as rp
    p = rp.profile_of([1, 1, 1, 1, 1, 1])
    ok("画像-保守档", p["等级"].startswith("R1"), (p["等级"], p["总分"]))
    # 第 1 题答 4=60 岁以上，v2.4 起覆盖为 R2；进取档用非高龄样本
    p2 = rp.profile_of([3, 4, 4, 4, 4, 4])
    ok("画像-进取档", p2["等级"].startswith("R5"), (p2["等级"], p2["总分"]))
    ok("画像-中间档", rp.profile_of([2, 2, 1, 2, 2, 1])["等级"].startswith("R2"))
    ok("画像-短期流动性警示", any("1 年内" in c for c in rp.profile_of([2, 1, 2, 1, 2, 2])["特别警示"]))
    try:
        rp.profile_of([1, 2, 3])
        ok("画像-非法输入拒绝", False)
    except ValueError:
        ok("画像-非法输入拒绝", True)

    # --- 银行理财编码校验（官方格式：Z + 13 位数字 = 14 位）---
    import check_wmp_code as cw
    ok("编码-合法", cw.validate("Z7002824000062")[0])
    ok("编码-短位非法", not cw.validate("Z7002820")[0])
    ok("编码-缺Z非法", not cw.validate("17002820240808")[0])
    ok("编码-超长非法", not cw.validate("Z7002820240080801")[0])

    # --- 红旗判定（注入伪造基金数据走纯逻辑层难以拆分，改在在线段验证）---

    # --- v2.2 测算三件套 + 话术/路由（纯离线）---
    import insurance_irr as ins
    r = ins.analyze(pay=100000, pay_years=3,
                    table={1: 60000, 5: 210000, 10: 300000, 20: 460000},
                    guaranteed=2.5, demo=3.5)
    ok("IRR-实测年化", r["最差结论"]["IRR%"] and 1.5 < r["最差结论"]["IRR%"] < 3.5,
       r["最差结论"].get("IRR%"))
    ok("IRR-回本年", r["回本年"] == 10, r.get("回本年"))
    ok("IRR-演示≠保证黄旗", any("演示" in f["title"] for f in r["findings"]))

    import fee_compare as fc
    r2 = fc.analyze(amount=20000,
                    a=fc.parse_rate_triple("0.15,1.5,0.5", "A 类"),
                    c=fc.parse_rate_triple("0,2.1,0.2", "C 类"), hold_days=365)
    ok("费率-临界天数", r2["临界天数"] and 200 < r2["临界天数"] < 350, r2.get("临界天数"))
    ok("费率-推荐 A", "A" in str(r2["推荐"]), r2.get("推荐"))

    import portfolio_check as pf
    r3 = pf.analyze(pf.parse_holdings("005827:7万,161725:3万"), risk="R2")
    ok("持仓-单只占比红旗", any(f["level"] == pf.RED for f in r3["findings"]),
       [f["title"] for f in r3["findings"]][:2])

    import talk_analyzer as ta
    import product_router as pr
    ok("话术-红线条数", ta.RULE_STATS["red"] == 15, ta.RULE_STATS)
    ok("话术-命中保本", ta.analyze("保本保息稳赚不赔")["verdict"].startswith("🔴"))
    ok("路由-期货衍生品", pr.route("某外盘原油期货平台")["name"] == "期货/衍生品",
       pr.route("某外盘原油期货平台")["name"])

    if online:
        try:
            pz = em.load_pingzhongdata("005827")
            ok("在线-基金全景", pz["name"] == "易方达蓝筹精选混合", pz["name"])
            ok("在线-经理字段", pz["managers"] and pz["managers"][0]["name"] == "张坤")
            import redflag_scan as rs
            res = rs.scan("005827", "R2")
            reds = [f for f in res["findings"] if f[0] == rs.RED]
            ok("在线-红旗扫描出报告", len(res["findings"]) >= 3 and res["verdict"],
               "findings=%d" % len(res["findings"]))
            md = rs.render_md(res)
            ok("在线-报告含回撤与免责", "最大回撤" in md and "免责" in md)
            prof = em.fund_profile("005827")
            ok("在线-F10档案", "易方达" in prof["管理人"] and prof["类型"], prof["管理人"])
            mp = em.manager_profile(pz["managers"][0]["id"])
            ok("在线-经理档案", mp["任职时间"] and mp["基金列表"], mp["任职时间"])
            rows, total = em.rank_list(ft="zq", sort="3nzf", pn=5)
            ok("在线-排行接口", len(rows) == 5 and total > 100, "total=%s" % total)
            hits = em.search_fund("蓝筹精选", limit=3)
            ok("在线-基金搜索", any(h["code"] == "005827" for h in hits) or hits, hits)
        except Exception as e:
            ok("在线-接口冒烟", False, repr(e))

    failed = [p for p in PASS if not p[1]]
    print("\n%d/%d 通过%s" % (len(PASS) - len(failed), len(PASS),
                             ("，失败：%s" % [p[0] for p in failed]) if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
