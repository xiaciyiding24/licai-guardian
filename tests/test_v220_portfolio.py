# -*- coding: utf-8 -*-
"""v2.2.0 持仓体检（scripts/portfolio_check.py）回归测试 —— 全程离线。

覆盖：
1. parse_holdings   逗号/分号/换行/中文单位（万/元/块）/表格粘贴/千分位/重复代码合并/白话报错
2. analyze          单只权重、同管理人、同经理共振、权益档位、活钱缺口、未能核验、
                    单一类型、只数过多、全通过；verdict 前缀与最差级别一致
3. 风险预算         两只持仓手算加权回撤 + 口径说明（相关性 → 真实更深）
4. rebalance_plan   目标配比与 risk_profile 档位同源、调整金额正负号
5. store_result     kind=portfolio 可查回；save_check 抛错时返回 {"error": ...}
6. render_md        结论/免责/下一步动作/金额换算；空 metrics 也能渲染
7. fetch_metrics    em_api 失败降级成 {"错误": ...}，异常不外逃
8. main             --offline / --json / --file / --out / --no-store；不联网、退出码 0
"""
import inspect
import json
import os
import re
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import em_api as em  # noqa: E402
import check_store  # noqa: E402
import portfolio_check as pc  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path, monkeypatch):
    """隔离：数据库/状态目录/缓存都进临时目录，且任何真实网络调用直接失败。"""
    monkeypatch.setenv("LICAI_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("LICAI_DB_PATH", str(tmp_path / "history.db"))
    monkeypatch.setenv("LICAI_CACHE_TTL", "0")
    monkeypatch.setattr(em, "CACHE_DIR", str(tmp_path / "cache"))

    def _no_network(*a, **kw):
        raise AssertionError("测试不许联网：%s" % (a[:1],))

    monkeypatch.setattr(em, "fetch", _no_network)
    yield


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "history.db")


# ---------------------------------------------------------------- 合成数据


def _metric(**kw):
    base = {"名称": "测试基金", "类型": "混合型-偏股", "管理人": "测试基金管理有限公司",
            "经理": ["张三"], "规模亿": 50.0, "近3年最大回撤": 25.0,
            "收益质量": {"年化收益": 5.0, "年化波动": 18.0}}
    base.update(kw)
    return base


def _metrics(**per_code):
    """_metrics(005827=dict(...), ...) 里传 None 表示这只没数据（模拟断网）。"""
    out = {}
    for code, kw in per_code.items():
        key = str(code)
        out[key] = {"错误": "网络不可用（测试合成）"} if kw is None else _metric(**kw)
    return out


def _hold(*pairs):
    return [{"code": c, "amount": float(a)} for c, a in pairs]


# ================================================================ 1. parse_holdings

def test_parse_holdings_comma_semicolon_newline():
    got = pc.parse_holdings("005827:20000,161725=10000；110022：30000\n000001 5000")
    assert got == [{"code": "005827", "amount": 20000.0},
                   {"code": "161725", "amount": 10000.0},
                   {"code": "110022", "amount": 30000.0},
                   {"code": "000001", "amount": 5000.0}]


def test_parse_holdings_chinese_units():
    assert pc.parse_holdings("005827=2万") == [{"code": "005827", "amount": 20000.0}]
    assert pc.parse_holdings("005827:1.5万元")[0]["amount"] == 15000.0
    assert pc.parse_holdings("005827 3000块")[0]["amount"] == 3000.0
    assert pc.parse_holdings("005827：800元")[0]["amount"] == 800.0


def test_parse_holdings_table_lines_skip_name():
    text = ("代码 名称 金额\n"
            "005827 易方达蓝筹精选 20000\n"
            "161725 招商中证白酒指数 10,000\n"
            "合计 30000")
    got = pc.parse_holdings(text)
    assert [(h["code"], h["amount"]) for h in got] == [("005827", 20000.0), ("161725", 10000.0)]


def test_parse_holdings_merges_duplicate_code():
    got = pc.parse_holdings("005827:20000\n005827:5000")
    assert got == [{"code": "005827", "amount": 25000.0}]


def test_parse_holdings_garbage_raises_plain_hint():
    with pytest.raises(ValueError) as e:
        pc.parse_holdings("我买了几只基金记不住名字")
    assert "005827:20000" in str(e.value) and "代码" in str(e.value)


def test_parse_holdings_code_without_amount_hint():
    with pytest.raises(ValueError) as e:
        pc.parse_holdings("005827,161725")
    assert "金额" in str(e.value) and "005827" in str(e.value)


# ================================================================ 2. analyze 规则

def test_single_holding_over_30pct_is_red():
    res = pc.analyze(_hold(("005827", 70000), ("161725", 30000)),
                     metrics=_metrics(**{"005827": {}, "161725": {}}), risk="R5")
    reds = [f for f in res["findings"] if f["level"] == "red" and "单只" in f["title"]]
    assert reds and "70.0" in reds[0]["title"]
    assert res["集中度"]["最大单只"]["权重%"] == 70.0


def test_single_holding_20_to_30pct_is_warn_not_red():
    res = pc.analyze(_hold(("A1", 25000), ("A2", 25000), ("A3", 25000), ("A4", 25000)),
                     metrics=_metrics(**{"A1": {}, "A2": {}, "A3": {}, "A4": {}}), risk="R5")
    assert not [f for f in res["findings"] if f["level"] == "red" and "单只" in f["title"]]
    warns = [f for f in res["findings"] if "单只占比偏高" in f["title"]]
    assert len(warns) == 4 and all(f["level"] == "warn" for f in warns)


def test_same_manager_over_40pct_warn_with_white_talk():
    res = pc.analyze(_hold(("005827", 30000), ("110022", 30000), ("161725", 40000)),
                     metrics=_metrics(**{
                         "005827": {"管理人": "易方达基金", "经理": ["张坤"], "类型": "债券型"},
                         "110022": {"管理人": "易方达基金", "经理": ["胡某"], "类型": "债券型"},
                         "161725": {"管理人": "招商基金", "经理": ["侯昊"], "类型": "货币型"}}),
                     risk="R5", monthly_expense=1000)
    hit = [f for f in res["findings"] if "同一家公司" in f["title"]]
    assert hit and hit[0]["level"] == "warn"
    assert "看似分散、其实在同一家" in hit[0]["detail"]
    assert res["集中度"]["同管理人"]["易方达基金"] == 60.0
    assert res["集中度"]["同管理人最大占比%"] == 60.0


def test_same_manager_comes_from_metrics_field():
    """管理人只存在于 metrics["管理人"]，没有 metrics 时不得凭空出现同一家结论。"""
    res = pc.analyze(_hold(("005827", 50000), ("161725", 50000)), metrics={})
    assert res["集中度"]["同管理人"] == {}
    assert res["集中度"]["同管理人最大占比%"] == 0.0
    assert not [f for f in res["findings"] if "同一家公司" in f["title"]]


def test_two_funds_sharing_one_manager_person_triggers_resonance_warn():
    res = pc.analyze(_hold(("005827", 30000), ("110022", 30000), ("161725", 40000)),
                     metrics=_metrics(**{
                         "005827": {"经理": ["张坤"], "管理人": "易方达基金"},
                         "110022": {"经理": ["张坤", "某人"], "管理人": "别的基金"},
                         "161725": {"经理": ["侯昊"], "管理人": "招商基金"}}),
                     risk="R5", monthly_expense=1000)
    hit = [f for f in res["findings"] if "同一位经理" in f["title"]]
    assert hit and hit[0]["level"] == "warn"
    assert "一拖多共振，跌一起跌" in hit[0]["detail"]
    assert res["集中度"]["同经理多只"] == ["张坤"]


def test_equity_over_risk_cap_is_red_and_verdict_matches():
    res = pc.analyze(_hold(("005827", 60000), ("161725", 40000)),
                     metrics=_metrics(**{
                         "005827": {"类型": "混合型-偏股"}, "161725": {"类型": "股票型"}}),
                     risk="R2", monthly_expense=1000)
    hit = [f for f in res["findings"] if "超过你测评承受的档位" in f["detail"]]
    assert hit and hit[0]["level"] == "red"
    assert res["verdict"].startswith("🔴")
    assert res["合计"]["权益类占比%"] == 100.0


def test_equity_near_cap_is_warn():
    res = pc.analyze(_hold(("005827", 45000), ("161725", 55000)),
                     metrics=_metrics(**{
                         "005827": {"类型": "混合型-偏股"},
                         "161725": {"类型": "债券型-纯债"}}),
                     risk="R3", monthly_expense=1000)
    hit = [f for f in res["findings"] if "贴着" in f["title"]]
    assert hit and hit[0]["level"] == "warn"


def test_risk_missing_yields_info_pointing_to_risk_profile():
    res = pc.analyze(_hold(("005827", 5000), ("161725", 5000)),
                     metrics=_metrics(**{"005827": {}, "161725": {}}))
    infos = [f for f in res["findings"] if f["level"] == "info"]
    assert any("risk_profile" in f["detail"] for f in infos)
    assert res["风险等级"] is None


def test_missing_metrics_degrade_to_info_without_crash():
    res = pc.analyze(_hold(("005827", 60000), ("161725", 40000)), metrics=None)
    assert res["合计"]["未能核验数"] == 2
    hit = [f for f in res["findings"] if "没拿到公开数据" in f["title"]]
    assert hit and hit[0]["level"] == "info"
    assert "005827" in hit[0]["detail"] and "联网" in hit[0]["detail"]
    assert res["构成"][0]["类型"] == "未能核验"
    assert res["构成"][0]["名称"] == "未能核验"
    for key in ("构成", "合计", "集中度", "风险预算", "findings", "verdict", "要问自己的问题"):
        assert key in res


def test_partial_metrics_count_only_missing():
    res = pc.analyze(_hold(("005827", 50000), ("161725", 50000)),
                     metrics={"005827": _metric()}, risk="R5", monthly_expense=1000)
    assert res["合计"]["未能核验数"] == 1
    assert res["未能核验代码"] == ["161725"]
    assert res["构成"][0]["名称"] == "测试基金"


def test_cash_gap_rules():
    hold = _hold(("005827", 80000), ("161725", 20000))
    mm = _metrics(**{"005827": {"类型": "混合型-偏股"}, "161725": {"类型": "货币型"}})
    # 现金 2 万 < 3×1 万 → warn 先补活钱
    warn = pc.analyze(hold, metrics=mm, risk="R5", monthly_expense=10000)
    hit = [f for f in warn["findings"] if "应急钱" in f["title"]]
    assert hit and hit[0]["level"] == "warn"
    assert "活钱" in hit[0]["detail"]
    # 3-6 个月之间 → info
    info = pc.analyze(hold, metrics=mm, risk="R5", monthly_expense=5000)
    assert [f for f in info["findings"] if f["level"] == "info" and "活钱" in f["title"]]
    # 月开支没给 → info 提示 3-6 个月
    none = pc.analyze(hold, metrics=mm, risk="R5")
    assert any("3-6 个月" in f["detail"] for f in none["findings"])
    # --cash 组合外现金计入活钱
    with_cash = pc.analyze(hold, metrics=mm, risk="R5", monthly_expense=10000,
                           cash_amount=20000)
    assert not [f for f in with_cash["findings"] if "应急钱" in f["title"]]
    assert with_cash["合计"]["活钱合计"] == 40000.0


def test_all_one_type_is_warn():
    res = pc.analyze(_hold(("A1", 25000), ("A2", 25000), ("A3", 25000), ("A4", 25000)),
                     metrics={c: _metric(类型="混合型-偏股", 管理人="公司%s" % i,
                                         经理=["经理%s" % i])
                              for i, c in enumerate(("A1", "A2", "A3", "A4"))},
                     risk="R5", monthly_expense=1000)
    hit = [f for f in res["findings"] if "同涨同跌" in f["title"]]
    assert hit and hit[0]["level"] == "warn"


def test_too_many_holdings_is_info():
    codes = ["%06d" % i for i in range(9)]
    res = pc.analyze(_hold(*[(c, 10000) for c in codes]),
                     metrics={c: _metric(管理人="公司%s" % i, 经理=["经理%s" % i])
                              for i, c in enumerate(codes)},
                     risk="R5", monthly_expense=1000)
    assert any("管不过来" in f["detail"] and f["level"] == "info" for f in res["findings"])
    assert res["合计"]["只数"] == 9


def test_all_checks_pass_yields_ok_and_green_verdict():
    pairs = (("005827", 15000), ("110022", 15000), ("161725", 15000),
             ("000001", 18000), ("217022", 18000), ("000198", 19000))
    types = ("混合型-偏股", "指数型-股票", "QDII", "债券型", "债券型-混合一级", "货币型")
    mm = {code: _metric(类型=t, 管理人="公司%d" % i, 经理=["经理%d" % i])
          for i, ((code, _), t) in enumerate(zip(pairs, types))}
    res = pc.analyze(_hold(*pairs), metrics=mm, risk="R4", monthly_expense=3000)
    levels = {f["level"] for f in res["findings"]}
    assert levels == {"ok"}, res["findings"]
    assert res["verdict"].startswith("✅")
    assert "不构成投资建议" in res["findings"][0]["title"]
    assert res["要问自己的问题"]


def test_empty_holdings_raises_with_hint():
    with pytest.raises(ValueError):
        pc.analyze([])
    with pytest.raises(ValueError):
        pc.analyze(None)


def test_analyze_accepts_chinese_keys_and_label_and_risk_alias():
    res = pc.analyze([{"代码": "005827", "金额": 10000}], metrics={}, label="教育金",
                     risk="r3")
    assert res["组合名称"] == "教育金"
    assert res["风险等级"] == "R3"
    assert res["配置框架"]  # 与 risk_profile.py 的措辞同源


# ================================================================ 3. 风险预算

def test_weighted_drawdown_math_by_hand():
    # 6 万 × 30% + 4 万 × 10% = 220 万·% → /10 万 = 22.0%，最坏亏 22,000 元
    res = pc.analyze(_hold(("005827", 60000), ("161725", 40000)),
                    metrics=_metrics(**{"005827": {"近3年最大回撤": 30.0},
                                         "161725": {"近3年最大回撤": 10.0}}),
                    risk="R5", monthly_expense=1000)
    预算 = res["风险预算"]
    assert 预算["加权最大回撤估算%"] == 22.0
    assert 预算["最坏亏金额"] == 22000
    说明 = 预算["口径说明"]
    assert 说明 and "最大回撤" in 说明
    # 相关性让真实回撤比加权平均更深 —— 必须说白
    assert "相关性" in 说明 and "更深" in 说明


def test_drawdown_coverage_gap_is_disclosed():
    res = pc.analyze(_hold(("005827", 50000), ("161725", 50000)),
                     metrics=_metrics(**{"005827": {"近3年最大回撤": 20.0},
                                         "161725": None}),
                     risk="R5", monthly_expense=1000)
    assert res["风险预算"]["加权最大回撤估算%"] == 10.0
    assert "没有历史回撤数据" in res["风险预算"]["口径说明"]


def test_negative_drawdown_input_is_normalized():
    """接口给的是正数，但手工喂 -30 也必须算对：不出现双重负号，也不把亏损算成收益。"""
    res = pc.analyze(_hold(("005827", 60000), ("161725", 40000)),
                     metrics=_metrics(**{"005827": {"近3年最大回撤": -30.0},
                                         "161725": {"近3年最大回撤": -10.0}}),
                     risk="R5", monthly_expense=1000)
    assert res["构成"][0]["近3年最大回撤"] == 30.0
    assert res["风险预算"]["加权最大回撤估算%"] == 22.0
    assert res["风险预算"]["最坏亏金额"] == 22000
    md = pc.render_md(res)
    assert "-30.0%" in md and "--3" not in md  # 表头的 |---| 不算


def test_unverified_name_falls_back_to_code_in_findings():
    """名称未能核验时用代码说话，别写成「未能核验 占 55.6%」，也别出现 005827（005827）。"""
    res = pc.analyze(_hold(("005827", 20000), ("161725", 6000)), metrics={}, risk="R3")
    titles = "；".join(f["title"] for f in res["findings"])
    details = "；".join(f["detail"] for f in res["findings"])
    assert "单只占比过高：005827 占" in titles
    assert "未能核验 占" not in titles
    assert "005827（005827）" not in details
    # 名称已知时照旧用名称 + 代码，方便对账
    res2 = pc.analyze(_hold(("005827", 20000)),
                      metrics=_metrics(**{"005827": {"名称": "易方达蓝筹精选混合"}}))
    assert "单只占比过高：易方达蓝筹精选混合 占" in res2["findings"][0]["title"]
    assert "易方达蓝筹精选混合（005827）" in res2["findings"][0]["detail"]


# ================================================================ 4. rebalance_plan

def test_rebalance_plan_r3_full_equity_signs():
    res = pc.analyze(_hold(("005827", 60000), ("161725", 40000)),
                     metrics=_metrics(**{"005827": {"类型": "混合型-偏股"},
                                         "161725": {"类型": "股票型"}}),
                     risk="R3", monthly_expense=1000)
    plan = pc.rebalance_plan(res)
    rows = {p["类别"]: p for p in plan}
    assert rows["权益类"]["目标占比%"] <= 50.0
    assert rows["权益类"]["当前占比%"] == 100.0
    assert rows["权益类"]["调整金额"] < 0, "超配的权益类必须是负数（卖）"
    assert rows["固收类"]["调整金额"] > 0, "低配的固收类必须是正数（买）"
    assert rows["现金类"]["调整金额"] > 0
    assert abs(sum(p["调整金额"] for p in plan)) < 0.01, "加减仓要自平"
    assert rows["权益类"]["目标金额"] == 40000.0


def test_rebalance_plan_without_risk_is_empty_and_keeps_other_types_bucket():
    res = pc.analyze(_hold(("005827", 50000), ("161725", 50000)), metrics={})
    assert pc.rebalance_plan(res) == []
    # 未能核验的那部分不能被当成某一类去买卖
    plan = pc.rebalance_plan(res, risk="R3")
    bucket = [p for p in plan if p["类别"] == "其他/未核验"]
    assert bucket and bucket[0]["调整金额"] == 0.0


def test_rebalance_plan_targets_match_documented_caps():
    for risk, cap in (("R1", 10.0), ("R2", 20.0), ("R3", 50.0), ("R4", 70.0), ("R5", 100.0)):
        res = {"合计": {"总金额": 100000.0}, "构成": [], "风险等级": risk}
        rows = {p["类别"]: p for p in pc.rebalance_plan(res)}
        assert rows["权益类"]["目标占比%"] <= cap, risk
        want = sum(p["目标占比%"] for p in rows.values() if p["目标占比%"] is not None)
        assert abs(want - 100.0) < 0.01, risk


# ================================================================ 5. 归档

def test_store_result_writes_retrievable_portfolio_row(db):
    res = pc.analyze(_hold(("005827", 70000), ("161725", 30000)),
                    metrics=_metrics(**{"005827": {}, "161725": {}}),
                    risk="R2", label="我的组合")
    res["再平衡计划"] = pc.rebalance_plan(res)
    got = pc.store_result(res, db_path=db)
    assert "error" not in got and got["check_id"].startswith("portfolio:PORTFOLIO")
    rows = check_store.query_checks(kind="portfolio", db_path=db, with_findings=True)
    assert len(rows) == 1
    assert rows[0]["code"] == "PORTFOLIO"
    assert rows[0]["name"] == "我的组合"
    assert rows[0]["risk_level"] == "R2"
    assert rows[0]["red"] >= 1 and len(rows[0]["findings"]) == len(res["findings"])
    extra = json.loads(rows[0]["extra"])
    assert extra["风险预算"]["加权最大回撤估算%"] == res["风险预算"]["加权最大回撤估算%"]
    assert extra["再平衡计划"]


def test_store_result_never_breaks_analysis(monkeypatch, db):
    def boom(payload, db_path=None):
        raise RuntimeError("库被锁住了")

    monkeypatch.setattr(check_store, "save_check", boom)
    res = pc.analyze(_hold(("005827", 10000)), metrics={}, risk="R3")
    out = pc.store_result(res, db_path=db)
    assert out == {"error": "库被锁住了"}


# ================================================================ 6. render_md

def test_render_md_contains_conclusion_disclaimer_and_amounts():
    res = pc.analyze(_hold(("005827", 90000), ("161725", 30000)),
                     metrics=_metrics(**{"005827": {"近3年最大回撤": 40.0},
                                         "161725": {"近3年最大回撤": 10.0}}),
                     risk="R2", monthly_expense=5000, label="张三的组合")
    md = pc.render_md(res, pc.rebalance_plan(res))
    assert "结论" in md and "免责" in md
    assert "> 免责：本体检基于公开数据与你提供的金额，不构成投资建议；" \
           "历史回撤不代表未来表现。" in md
    assert md.splitlines()[0].startswith("# 持仓体检报告：张三的组合")
    assert "按你的 12.0 万，最惨时账面约亏 **39,000 元**" in md  # 金额换算成具体数字
    assert "下一步动作" in md
    assert "最大回撤 = 过去跌得最惨" in md
    assert "相关性" in md
    for col in ("| 代码 | 名称 | 金额 |", "| 类别 | 当前金额 |", "| 级别 | 发现 | 说明 |"):
        assert col in md
    assert "+60,000 元（买入补上）" in md and "-96,000 元（赎回卖出）" in md


def test_render_md_works_with_empty_metrics():
    res = pc.analyze(_hold(("005827", 120000)), metrics={})
    md = pc.render_md(res)
    assert "未能核验" in md
    assert pc.DISCLAIMER in md
    assert "## 结论" in md and md.count("## ") >= 5


# ================================================================ 7. fetch_metrics

def test_fetch_metrics_offline_failure_becomes_error_entry(monkeypatch):
    def boom(code):
        raise AssertionError("模拟断网")

    monkeypatch.setattr(em, "load_pingzhongdata", boom)
    out = pc.fetch_metrics(["005827", "161725"])
    assert set(out) == {"005827", "161725"}
    assert "断网" in out["005827"]["错误"]
    assert "断网" in out["161725"]["错误"]


def test_fetch_metrics_accepts_pasted_text_and_survives_profile_failure(monkeypatch):
    nav = [(0, 2.0), (1000, 1.0), (2000, 1.5)]
    monkeypatch.setattr(em, "load_pingzhongdata",
                        lambda code: {"name": "某基金", "nav": nav,
                                      "managers": [{"name": "张三"}]})
    monkeypatch.setattr(em, "fund_profile",
                        lambda code: (_ for _ in ()).throw(RuntimeError("F10 挂了")))
    out = pc.fetch_metrics("005827:20000")
    assert list(out) == ["005827"]
    assert out["005827"]["名称"] == "某基金"
    assert out["005827"]["经理"] == ["张三"]
    assert out["005827"]["近3年最大回撤"] == 50.0
    assert out["005827"]["类型"] == ""  # 档案没取到 → 留给 analyze 变成未能核验的输入
    assert "F10" in out["005827"]["备注"]


def test_fetch_metrics_success_shape(monkeypatch):
    nav = [(0, 2.0), (1000, 1.0), (2000, 1.5)]
    monkeypatch.setattr(em, "load_pingzhongdata",
                        lambda code: {"name": "某基金", "nav": nav,
                                      "managers": [{"name": "张三"}, {"name": "李四"}]})
    monkeypatch.setattr(em, "fund_profile",
                        lambda code: {"类型": "混合型-偏股", "管理人": "某基金管理有限公司",
                                      "资产规模": "425.99亿元（2026-06-30）"})
    out = pc.fetch_metrics(["005827"])
    m = out["005827"]
    assert set(("名称", "类型", "管理人", "经理", "规模亿", "近3年最大回撤", "收益质量")) <= set(m)
    assert m["规模亿"] == 425.99 and m["经理"] == ["张三", "李四"]
    assert m["类型"] == "混合型-偏股" and m["近3年最大回撤"] == 50.0
    assert "错误" not in m


# ================================================================ 8. CLI

def test_main_offline_json_and_exit_code(capsys, db):
    rc = pc.main(["--holdings", "005827:70000,161725:30000", "--risk", "R2",
                  "--monthly-expense", "4000", "--label", "组合A",
                  "--offline", "--json", "--db", db])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["组合名称"] == "组合A"
    assert data["合计"]["总金额"] == 100000.0
    assert data["verdict"].startswith("🔴")
    assert data["合计"]["未能核验数"] == 2  # --offline 不联网
    assert data["再平衡计划"]


def test_main_writes_markdown_and_stores(tmp_path, capsys, db):
    out = tmp_path / "持仓体检.md"
    rc = pc.main(["--holdings", "005827:20000,161725:10000", "--risk", "R3",
                  "--offline", "--out", str(out), "--db", db])
    assert rc == 0
    text = out.read_text(encoding="utf-8")
    assert pc.DISCLAIMER in text and "结论" in text
    rows = check_store.query_checks(kind="portfolio", db_path=db)
    assert len(rows) == 1


def test_main_reads_file_and_positional_args(tmp_path, capsys, db):
    src = tmp_path / "持仓.txt"
    src.write_text("005827 易方达蓝筹精选 60000\n161725 白酒 40000\n", encoding="utf-8")
    assert pc.main(["--file", str(src), "--risk", "R4", "--cash", "9000",
                    "--monthly-expense", "1000", "--offline", "--json",
                    "--no-store", "--db", db]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["合计"]["组合外现金"] == 9000.0
    capsys.readouterr()
    assert pc.main(["005827:1万", "161725:2万", "--offline", "--no-store"]) == 0
    assert "结论" in capsys.readouterr().out


def test_main_unparsable_text_exits_zero_with_hint(capsys):
    assert pc.main(["--holdings", "我买了好几只记不得代码", "--no-store"]) == 0
    assert "没读到持仓" in capsys.readouterr().out


def test_main_bad_risk_and_online_branch_are_safe(capsys, monkeypatch, db):
    def boom(code):
        raise RuntimeError("离线环境")

    monkeypatch.setattr(em, "load_pingzhongdata", boom)
    rc = pc.main(["--holdings", "005827:10000", "--risk", "R9", "--json",
                  "--monthly-expense", "1000", "--db", db])
    assert rc == 0
    out = capsys.readouterr().out
    assert "R1-R5" in out  # 认不出的档位要说白话，不猜
    data = json.loads(out[out.index("{"):])
    assert data["风险等级"] is None
    assert data["合计"]["未能核验数"] == 1
    assert any("没拿到公开数据" in f["title"] for f in data["findings"])
    assert check_store.query_checks(kind="portfolio", db_path=db)


# ================================================================ 9. 对外契约

def test_public_api_signatures_for_mcp_server():
    sig = {name: str(inspect.signature(getattr(pc, name)))
           for name in ("parse_holdings", "fetch_metrics", "analyze",
                        "rebalance_plan", "render_md", "store_result", "main")}
    assert sig["parse_holdings"] == "(text)"
    assert sig["fetch_metrics"] == "(codes)"
    assert (sig["analyze"] == "(holdings, metrics=None, risk=None, "
                             "monthly_expense=None, label='', cash_amount=None)")
    assert sig["rebalance_plan"] == "(res, risk=None)"
    assert sig["render_md"] == "(res, plan=None)"
    # v2.5 起 MCP 用关键字传再平衡方案：store_result(res, plan=None, db_path=None)
    assert sig["store_result"] == "(res, plan=None, db_path=None)"
    assert sig["main"] == "(argv=None) -> int"


def test_em_api_import_is_lazy_not_module_level():
    """顶层不许 import em_api/requests：没网或没装 requests 时脚本本身也要能打开。"""
    src = open(os.path.join(ROOT, "scripts", "portfolio_check.py"),
               encoding="utf-8").read()
    top = [ln for ln in src.splitlines() if re.match(r"^(import|from)\s", ln)]
    assert not any("em_api" in ln or "requests" in ln for ln in top), top
    assert "sys.dont_write_bytecode = True" in src
    assert "import em_api as em" in src  # 只出现在函数体里（懒加载）


def test_findings_shape_and_levels():
    res = pc.analyze(_hold(("005827", 10000)), metrics={}, risk="R1")
    assert all(set(f) == {"level", "title", "detail"} for f in res["findings"])
    assert all(f["level"] in check_store.LEVELS for f in res["findings"])
    assert all(isinstance(q, str) and q for q in res["要问自己的问题"])
    for item in res["构成"]:
        assert set(item) == set(pc._PUBLIC_KEYS)
    assert set(res["集中度"]) == {"最大单只", "同管理人最大占比%", "同管理人", "同经理多只"}
    assert set(res["风险预算"]) >= {"加权最大回撤估算%", "最坏亏金额", "口径说明"}
