# -*- coding: utf-8 -*-
"""v2.2.0 离线测算工具测试（insurance_irr + fee_compare，全离线，不碰用户目录）。

覆盖：
1. insurance_irr  solve_irr 手工可核算例 + 无根返回 None / premium_flows 结构
2. insurance_irr  cash_value_table 容错解析（半角/全角、中文数字年份、整段粘贴、垃圾输入报错）
3. insurance_irr  analyze 回本年、IRR<参考利率红旗、演示≠保证黄旗、缺保证利率说明、
                  确实划算（IRR≥3%+合同保证利率）、缺表不崩
4. insurance_irr  render_md（结论/白话/免责）与 main CLI（--json/--out/--no-store）
5. fee_compare    total_cost / cost_table 精确算术、breakeven_days 交点与无交点、
                  recommend 短期选 C / 长期选 A、parse_rate_triple 简写
6. fee_compare    analyze 规则①-⑤、render_md、main CLI
7. 两者 store_result 落库可用 query_checks 取回 + 失败隔离（坏路径 / monkeypatch 报错）
"""
import json
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import check_store  # noqa: E402
import fee_compare as fc  # noqa: E402
import insurance_irr as ins  # noqa: E402

EMOJI = ("🔴", "🟡", "✅", "ℹ️")


def _first_json(text):
    """CLI 的 JSON 输出可能后跟提示行，取第一个完整对象。"""
    obj, _ = json.JSONDecoder().raw_decode(text.strip())
    return obj


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path, monkeypatch):
    """默认隔离：数据库与状态目录都指向临时目录，绝不写用户目录。"""
    monkeypatch.setenv("LICAI_DB_PATH", str(tmp_path / "history.db"))
    monkeypatch.setenv("LICAI_STATE_DIR", str(tmp_path / "state"))
    yield


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "calc_tools.db")


# ================================================================ 1. IRR 求解

def test_solve_irr_lump_sum_hand_checkable():
    """趸交 10 万、第 5 年现价 11 万 → (1.1)^(1/5)-1 ≈ 1.92%，误差 < 0.05pp。"""
    flows = ins.premium_flows(100000, 1, 5, 110000)
    assert flows == [-100000.0, 0.0, 0.0, 0.0, 0.0, 110000.0]
    irr = ins.solve_irr(flows)
    assert irr is not None
    assert abs(irr * 100.0 - 1.9246) < 0.05


def test_solve_irr_no_root_returns_none():
    assert ins.solve_irr([-10000, -10000, -10000]) is None      # 全流出
    assert ins.solve_irr([10000, 10000]) is None                 # 全流入
    assert ins.solve_irr([-100000]) is None                      # 只有一个点
    assert ins.solve_irr(None) is None
    assert ins.solve_irr(["x", "y"]) is None


def test_solve_irr_is_deterministic_and_multi_pay():
    flows = ins.premium_flows(20000, 5, 10, 130000)
    assert flows[:5] == [-20000.0] * 5 and flows[10] == 130000.0
    a = ins.solve_irr(flows)
    b = ins.solve_irr(flows)
    assert a == b and a is not None
    assert abs(a * 100 - 3.32) < 0.1  # 5 年共缴 10 万，第 10 年拿 13 万 → 约 3.3%


def test_premium_flows_clamps_payments_after_surrender():
    """第 3 年就退保时，只应计入已发生的 3 期保费（t=0,1,2）。"""
    flows = ins.premium_flows(10000, 5, 3, 25000)
    assert len(flows) == 4
    assert flows == [-10000.0, -10000.0, -10000.0, 25000.0]


# ================================================================ 2. 现金价值表解析

def test_cash_value_table_half_width_colon():
    assert ins.cash_value_table("1:12000, 3:36000") == {1: 12000.0, 3: 36000.0}


def test_cash_value_table_full_width_and_yuan():
    got = ins.cash_value_table("第3年　60,000元；第5年：75，000元")
    assert got == {3: 60000.0, 5: 75000.0}


def test_cash_value_table_chinese_numerals_and_wan():
    got = ins.cash_value_table("第三年 6万\n第十年 8.5万元")
    assert got == {3: 60000.0, 10: 85000.0}


def test_cash_value_table_pasted_multiline_table():
    pasted = ("年度  保证现金价值\n"
              "第1年 95,000元\n"
              "第3年 100,000元\n"
              "第5年 110,000元\n"
              "第20年 150,000元")
    assert ins.cash_value_table(pasted) == {1: 95000.0, 3: 100000.0,
                                            5: 110000.0, 20: 150000.0}


def test_cash_value_table_bare_pairs_and_dict_passthrough():
    assert ins.cash_value_table("1\t12000\n3\t36000") == {1: 12000.0, 3: 36000.0}
    assert ins.cash_value_table({"第5年": "110,000", 3: 100000}) == {3: 100000.0, 5: 110000.0}


def test_cash_value_table_garbage_raises_plain_language():
    for bad in ("完全没有数字的一张嘴", None, "现金价值以合同为准"):
        with pytest.raises(ValueError) as ei:
            ins.cash_value_table(bad)
        msg = str(ei.value)
        assert "现金价值表" in msg and "第3年 60000" in msg  # 白话：告诉用户怎么重抄


# ================================================================ 3. 保险分析

def test_analyze_payback_year_and_low_irr_red():
    """趸交 10 万、第 5 年现价 10.5 万 → 第 5 年回本，IRR≈0.97% < 参考 1.5% → 红旗。"""
    res = ins.analyze(product="XX增额终身寿", pay=100000, pay_years=1,
                      table={1: 95000, 5: 105000})
    assert res["回本年"] == 5
    assert res["缴费方式"] == "趸交 10 万元"
    assert res["累计保费"] == 100000
    worst = res["最差结论"]
    assert abs(worst["IRR%"] - 0.9744) < 0.05
    assert res["对比"]["与参考差"] < 0
    assert any(f["title"] == "实测年化低于参考存款利率" and f["level"] == "red"
               for f in res["findings"])
    assert res["verdict"].startswith("🔴")
    assert res["要问销售的问题"]


def test_analyze_never_payback_is_red_and_annual_way():
    res = ins.analyze(product="养老年金", pay=20000, pay_years=5,
                      table={1: 8000, 3: 30000, 5: 55000, 10: 66000, 20: 78000})
    assert res["缴费方式"] == "年缴 2 万元 × 5 年"
    assert res["回本年"] is None
    titles = [f["title"] for f in res["findings"]]
    assert "回本遥遥无期" in titles
    assert "前 5 年退保即亏本金" in titles          # 第 1 年现价只有已缴的 40%
    assert "合同保证利率还没核对" in titles          # ⑤ 未提供保证利率
    assert res["verdict"].startswith("🔴")
    assert "1 万元" in json.dumps(res["findings"], ensure_ascii=False)  # 换算成具体金额


def test_analyze_demo_gap_warn_and_missing_guaranteed_info():
    res = ins.analyze(product="教育金", pay=50000, pay_years=1,
                      table={1: 40000, 5: 61000, 10: 70000}, demo=5.0)
    assert res["回本年"] == 5
    assert any(f["level"] == "warn" and f["title"] == "演示≠保证" for f in res["findings"])
    assert any(f["level"] == "info" for f in res["findings"])
    assert res["verdict"][0] in EMOJI
    assert any("保证利率" in q for q in res["要问销售的问题"])


def test_analyze_ok_when_irr_ge_3_with_guaranteed():
    res = ins.analyze(product="好合同样本", pay=100000, pay_years=1,
                      table={5: 120000, 10: 150000}, guaranteed=2.5, ref=1.5)
    assert res["最差结论"]["IRR%"] > 3.0
    assert any(f["level"] == "ok" for f in res["findings"])
    assert not any(f["level"] == "red" for f in res["findings"])
    assert res["verdict"].startswith("✅")


def test_analyze_at_value_only():
    res = ins.analyze(product="口头数字", pay=50000, at=10, value=61000)
    assert len(res["测算"]) == 1
    assert res["测算"][0]["年"] == 10
    assert abs(res["测算"][0]["IRR%"] - 1.96) < 0.05


def test_render_md_sections_and_empty_table_no_crash():
    res = ins.analyze(product="XX增额终身寿", pay=100000,
                      table={1: 95000, 5: 105000}, guaranteed=2.5)
    md = ins.render_md(res)
    assert "## 结论：" in md and "白话" in md
    assert "逐年实测" in md and "第 5 年" in md
    assert md.rstrip().endswith(ins.DISCLAIMER.rstrip())
    assert "不构成投资建议" in md

    empty = ins.analyze(product="", pay=0)
    md2 = ins.render_md(empty)
    assert "结论" in md2 and "免责" in md2
    assert empty["测算"] == [] and empty["最差结论"] is None
    assert any(f["level"] == "info" for f in empty["findings"])


# ================================================================ 4. 保险 CLI

def test_insurance_main_json_and_out(tmp_path, capsys):
    out = str(tmp_path / "reports" / "irr.md")
    rc = ins.main(["--product", "XX增额终身寿", "--pay", "100000",
                   "--table", "1:95000,5:105000", "--guaranteed", "2.5",
                   "--json", "--out", out, "--no-store"])
    assert rc == 0
    payload = _first_json(capsys.readouterr().out)
    assert payload["产品"] == "XX增额终身寿"
    assert payload["回本年"] == 5
    assert payload["verdict"].startswith("🔴")
    with open(out, encoding="utf-8") as fp:
        assert "免责" in fp.read()


def test_insurance_main_cash_value_file_and_bad_file(tmp_path, capsys):
    cv = tmp_path / "cv.txt"
    cv.write_text("第1年 95,000元\n第5年 105,000元\n", encoding="utf-8")
    rc = ins.main(["--pay", "100000", "--cash-value-file", str(cv),
                   "--json", "--no-store"])
    assert rc == 0
    payload = _first_json(capsys.readouterr().out)
    assert payload["回本年"] == 5 and len(payload["测算"]) == 2
    assert ins.main(["--pay", "1", "--cash-value-file",
                     str(tmp_path / "nope.txt"), "--no-store"]) == 2


# ================================================================ 5. 费率模型

def test_total_cost_exact():
    assert fc.total_cost(365, 10000, entry_pct=0.15, yearly_pct=1.0, exit_pct=0.5) == 165.0
    assert fc.total_cost(0, 10000, entry_pct=0.15) == 15.0
    assert fc.total_cost(730, 20000, yearly_pct=0.5) == pytest.approx(200.0)


def test_cost_table_arithmetic_exact():
    a = {"申购费%": 0.15, "年费%": 1.0, "赎回费%": 0.5}
    c = {"申购费%": 0, "年费%": 1.5, "赎回费%": 0}
    rows = fc.cost_table(10000, a, c, [30, 365])
    assert rows[0]["A成本"] == round(15 + 10000 * 0.01 * 30 / 365 + 50)
    assert rows[0]["C成本"] == round(10000 * 0.015 * 30 / 365)
    assert rows[0]["更省"] == "C"
    assert rows[0]["差额"] == rows[0]["A成本"] - rows[0]["C成本"]
    # 365 天：A=15+100+50=165，C=150 → 仍 C 省 15 元
    assert rows[1] == {"持有天数": 365, "持有年数": 1.0, "A成本": 165,
                       "C成本": 150, "更省": "C", "差额": 15}


def test_breakeven_days_positive_crossing():
    """A 申购费 0.15%（1 折后）+ 年费 1.30%，C 年费高 0.5 个百分点 → 交点 109.5 天。"""
    a = {"申购费%": 0.15, "年费%": 1.30, "赎回费%": 0}
    c = {"申购费%": 0, "年费%": 1.80, "赎回费%": 0}
    be = fc.breakeven_days(a, c, amount=10000)
    assert be is not None and 100 < be < 120
    assert abs(be - 109.5) < 1.0
    assert fc._side_cost(be + 5, 10000, fc.norm_side(a)) < \
        fc._side_cost(be + 5, 10000, fc.norm_side(c))   # 越过临界点 A 更省


def test_breakeven_days_none_when_one_side_always_cheaper():
    """A、C 申购费都免、A 年费更低 → 成本差始终同号：无交点，A 全程更省。"""
    a = {"申购费%": 0, "年费%": 1.20, "赎回费%": 0}
    c = {"申购费%": 0, "年费%": 1.80, "赎回费%": 0}
    assert fc.breakeven_days(a, c, amount=10000) is None
    assert fc.always_cheaper(a, c, amount=10000)[0] == "A"


def test_recommend_picks_c_short_and_a_long():
    a = {"申购费%": 0.15, "年费%": 1.50, "赎回费%": 0.50}
    c = {"申购费%": 0, "年费%": 2.00, "赎回费%": 0}
    short = fc.recommend(a, c, hold_days=30, amount=10000)
    long_ = fc.recommend(a, c, hold_days=900, amount=10000)
    assert "选 C 类" in short["建议"]
    assert "选 A 类" in long_["建议"]
    assert short["临界天数"] == long_["临界天数"] is not None
    assert "打算拿不满" in long_["结论"] and "年多花" in long_["结论"]


def test_recommend_without_crossing_says_which_side():
    a = {"申购费%": 0, "年费%": 1.20, "赎回费%": 0}
    c = {"申购费%": 0, "年费%": 1.80, "赎回费%": 0}
    rec = fc.recommend(a, c, amount=10000)
    assert rec["临界天数"] is None and "全程更省" in rec["结论"]


def test_parse_rate_triple_shorthand():
    got = fc.parse_rate_triple("0.15/1.50/0.50")
    assert (got["申购费%"], got["年费%"], got["赎回费%"]) == (0.15, 1.5, 0.5)
    assert fc.parse_rate_triple("0|0.5|0.2|005828")["份额名"] == "005828"
    assert fc.parse_rate_triple("0.15%，1.5%，0.5%")["年费%"] == 1.5


# ================================================================ 6. 费率分析

def test_fee_analyze_keys_and_rules():
    a = {"申购费%": 1.5, "年费%": 1.30, "赎回费%": 0.5}
    c = {"申购费%": 0, "年费%": 1.80}          # 故意不给赎回费
    res = fc.analyze(product="易方达蓝筹精选混合", amount=10000, a=a, c=c,
                     hold_days=1825, a_code="005827")
    for key in ("名称", "金额", "A类", "C类", "临界天数", "临界月数",
                "成本对比", "findings", "verdict", "要问销售的问题"):
        assert key in res, key
    assert res["临界天数"] and res["临界月数"]
    titles = [f["title"] for f in res["findings"]]
    assert any("销售服务费会反超" in t for t in titles)      # ① 持有越过临界点仍拿 C
    assert "申购费没打折" in titles                            # ② 1.5% 未打折
    assert "赎回费档位没给全" in titles                        # ③ 缺赎回费
    assert res["verdict"][0] in EMOJI
    assert [r["持有天数"] for r in res["成本对比"]] == [30, 90, 180, 365, 730, 1095]
    blob = json.dumps(res["findings"], ensure_ascii=False)
    assert "1 折" in blob and "1.5%" in blob                   # 白话 + 具体金额
    assert "元" in blob


def test_fee_analyze_ok_and_short_holding_info():
    a = {"申购费%": 0.15, "年费%": 1.50, "赎回费%": 0.50}
    c = {"申购费%": 0, "年费%": 2.00}          # 缺赎回费档位 → info
    res = fc.analyze(product="沪深300联接A/C", amount=10000, a=a, c=c, hold_days=30)
    assert not any(f["level"] == "warn" for f in res["findings"])
    assert any(f["level"] == "ok" for f in res["findings"])
    assert res["verdict"].startswith("✅")
    assert any("7 天内" in f["detail"] for f in res["findings"])


def test_fee_analyze_breakeven_under_90_days_info():
    a = {"申购费%": 0.1, "年费%": 1.0, "赎回费%": 0}
    c = {"申购费%": 0, "年费%": 1.6, "赎回费%": 0}
    res = fc.analyze(product="债券基金A/C", amount=10000, a=a, c=c)
    assert res["临界天数"] is not None and res["临界天数"] <= 90
    assert any(f["title"] == "两类份额差别不大，按流动性选" and f["level"] == "info"
               for f in res["findings"])


def test_fee_render_md_sections():
    res = fc.analyze(product="易方达蓝筹精选混合", amount=10000,
                     a={"申购费%": 0.15, "年费%": 1.3, "赎回费%": 0.5},
                     c={"申购费%": 0, "年费%": 1.8, "赎回费%": 0}, hold_days=730)
    md = fc.render_md(res)
    assert "## 结论：" in md and "白话" in md and "临界" in md
    assert "| 365 天 |" in md.replace("| 365 天", "| 365 天") or "365" in md
    assert md.rstrip().endswith(fc.DISCLAIMER.rstrip())
    empty = fc.analyze(product="", amount=10000, a={}, c={})
    assert "免责" in fc.render_md(empty)


def test_fee_main_cli_json_and_out(tmp_path, capsys):
    out = str(tmp_path / "fee.md")
    rc = fc.main(["--product", "某基金", "--amount", "10000",
                  "--a", "0.15/1.50/0.50", "--c", "0/0.50/0.20",
                  "--hold-days", "400", "--json", "--out", out, "--no-store"])
    assert rc == 0
    payload = _first_json(capsys.readouterr().out)
    assert payload["名称"] == "某基金"
    assert payload["A类"]["年费%"] == 1.5 and payload["C类"]["申购费%"] == 0.0
    assert payload["预计持有天数"] == 400
    with open(out, encoding="utf-8") as fp:
        assert "临界" in fp.read()
    assert fc.main(["--no-store"]) == 2      # 一个费率都没给


# ================================================================ 7. 落库与失败隔离

def test_store_result_insurance_writes_retrievable_row(db):
    res = ins.analyze(product="XX增额终身寿", pay=100000,
                      table={1: 95000, 5: 105000}, guaranteed=2.5)
    r = ins.store_result(res, db_path=db)
    assert "check_id" in r and r["red"] >= 1
    rows = check_store.query_checks(kind="insurance", db_path=db, with_findings=True)
    assert len(rows) == 1
    assert rows[0]["code"] == "XX增额终身寿" and rows[0]["name"] == "XX增额终身寿"
    assert len(rows[0]["findings"]) == len(res["findings"])
    assert json.loads(rows[0]["extra"])["回本年"] == 5


def test_store_result_fee_writes_retrievable_row(db):
    res = fc.analyze(product="某基金", amount=10000,
                     a={"申购费%": 0.15, "年费%": 1.3, "赎回费%": 0.5},
                     c={"申购费%": 0, "年费%": 1.8, "赎回费%": 0}, hold_days=730)
    r = fc.store_result(res, db_path=db)
    assert "check_id" in r
    rows = check_store.query_checks(kind="fee", db_path=db)
    assert len(rows) == 1 and rows[0]["code"] == "FEE:某基金"


def test_store_result_code_fallbacks():
    assert ins.archive_code("  平安 鑫享 ") == "平安鑫享"
    assert ins.archive_code("") == ""
    assert fc.archive_code({"名称": "", "A类": {"份额名": ""}}) == ""
    assert fc.archive_code({"名称": "", "A类": {"份额名": "005827"}}) == "FEE:005827"


def test_store_result_failure_isolation(tmp_path, monkeypatch):
    """归档失败绝不冒泡：坏路径 → {"error":...}；save_check 抛错 → {"error":...}。"""
    bad_db = str(tmp_path / "bad\x00path.db")
    res_i = ins.analyze(product="X", pay=100000, table={5: 105000})
    out = ins.store_result(res_i, db_path=bad_db)
    assert "error" in out

    res_f = fc.analyze(product="Y", a={"申购费%": 0.15, "年费%": 1.3, "赎回费%": 0.5},
                       c={"申购费%": 0, "年费%": 1.8, "赎回费%": 0})

    def boom(*a, **kw):
        raise RuntimeError("库被锁了")

    monkeypatch.setattr(check_store, "save_check", boom)
    out2 = fc.store_result(res_f, db_path=str(tmp_path / "ok.db"))
    assert out2 == {"error": "库被锁了"}

    # 主流程不受影响：analyze 照常给出结论
    assert res_f["verdict"][0] in EMOJI and res_f["成本对比"]
