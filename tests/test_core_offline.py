# -*- coding: utf-8 -*-
"""核心离线逻辑测试：解析工具 / 风险画像 / 银行理财编码 / 经理评分。"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import em_api as em  # noqa: E402
import check_wmp_code as cw  # noqa: E402
import query_manager as qm  # noqa: E402
import risk_profile as rp  # noqa: E402


SAMPLE = ('var fS_name = "测试混合";\nvar fS_code = "000001";\nvar syl_1n = "12.34";\n'
          'var Data_currentFundManager =[{"id":"1","name":"张三","star":5,"workTime":"3年又10天",'
          '"fundSize":"10.00亿(2只基金)","power":{"avr":"60","categories":["经验值"],"data":[80]},'
          '"profit":{"categories":["任期收益","同类平均"],"series":[{"data":[{"n":"a","x":1,"y":25.5},'
          '{"n":"b","x":2,"y":30.0}]},{"data":[{"x":2,"y":18.0}]}]}}];\n'
          'var Data_performanceEvaluation = {"avr":"60","categories":["选证能力","收益率"],'
          '"data":[70,65]};\nvar Data_netWorthTrend = [{"x":1600000000000,"y":1.0},'
          '{"x":1610000000000,"y":1.5},{"x":1620000000000,"y":0.9}];\n')


# ---------------------------------------------------------------- em_api 解析工具

class TestEmApiParsing:
    def test_split_js_vars(self):
        vs = em._split_js_vars(SAMPLE)
        assert vs.get("fS_code") == '"000001"'
        assert "fS_name" in vs

    def test_js_load_string_and_number(self):
        vs = em._split_js_vars(SAMPLE)
        assert em._js_load(vs["fS_name"]) == "测试混合"
        assert em._js_load(vs["syl_1n"]) == "12.34"

    def test_manager_structure(self):
        vs = em._split_js_vars(SAMPLE)
        mgr = em._js_load(vs["Data_currentFundManager"])[0]
        assert mgr["name"] == "张三"
        assert mgr["power"]["data"] == [80]
        assert mgr["profit"]["categories"] == ["任期收益", "同类平均"]

    def test_max_drawdown(self):
        nav = [(1600000000000, 1.0), (1610000000000, 1.5), (1620000000000, 0.9)]
        assert abs(em.max_drawdown(nav) - 40.0) < 1e-6
        assert em.max_drawdown([]) == 0.0

    def test_max_drawdown_since(self):
        nav = [(100, 1.0), (200, 0.5), (300, 1.0), (400, 0.9)]
        # 起点过滤后从 (300,1.0) 开始，回撤 10%
        assert abs(em.max_drawdown(nav, since_ms=300) - 10.0) < 1e-6

    def test_parse_tenure_years(self):
        assert abs(em.parse_tenure_years("13年又337天") - 13.92) < 0.01
        assert em.parse_tenure_years("") is None
        assert em.parse_tenure_years(None) is None
        assert em.parse_tenure_years("365天") == 1.0

    def test_parse_scale_yi(self):
        assert em.parse_scale_yi("425.99亿元（2026-06-30）") == 425.99
        assert em.parse_scale_yi("26.142亿份") == 26.142
        assert em.parse_scale_yi("7,066.33万份") is None  # 万份不匹配"亿"
        assert em.parse_scale_yi("") is None

    def test_annualize(self):
        assert abs(em.annualize("100", "6年") - 12.25) < 0.1
        assert em.annualize("-100", "3年") is None      # 亏光无法年化
        assert em.annualize("10", "0天") is None         # 任期为 0
        assert em.annualize("abc", "3年") is None

    def test_f_helper(self):
        assert em._f("1.5") == 1.5
        assert em._f(None) is None
        assert em._f("x") is None


# ---------------------------------------------------------------- 风险画像

class TestRiskProfile:
    def test_bands_cover_full_range(self):
        # 最小 6 分（全1）、最大 24 分（全4），且中间无空洞
        assert rp.profile_of([1] * 6)["等级"].startswith("R1")
        # 第 1 题答 4=60 岁以上，v2.4 起会覆盖为 R2；改用第 1 题非 4 的满分样本测 R5
        assert rp.profile_of([3, 4, 4, 4, 4, 4])["等级"].startswith("R5")
        for total in range(6, 25):
            answers = [4, 4, 4, 4, 4, 4]
            excess = total - 24
            for i in range(6):
                cut = max(0, min(3, -excess))
                answers[i] -= cut
                excess += cut
            assert sum(answers) == total
            assert rp.profile_of(answers)["等级"]

    def test_middle_band(self):
        assert rp.profile_of([2, 2, 1, 2, 2, 1])["等级"].startswith("R2")

    def test_liquidity_caution(self):
        p = rp.profile_of([2, 1, 2, 1, 2, 2])
        assert any("1 年内" in c for c in p["特别警示"])

    def test_large_ratio_caution(self):
        p = rp.profile_of([2, 4, 2, 2, 2, 2])
        assert any("占比超过 30%" in c for c in p["特别警示"])

    def test_senior_caution(self):
        p = rp.profile_of([4, 1, 3, 3, 3, 3])
        assert any("60 岁以上" in c for c in p["特别警示"])

    def test_invalid_input_rejected(self):
        import pytest
        with pytest.raises(ValueError):
            rp.profile_of([1, 2, 3])
        with pytest.raises(ValueError):
            rp.profile_of([0, 2, 2, 2, 2, 2])
        with pytest.raises(ValueError):
            rp.profile_of([5, 2, 2, 2, 2, 2])

    def test_questions_all_simplified_chinese(self):
        """修复回归：问卷不得含繁体字（原 Q5 误用'結果'）。"""
        blob = json.dumps(rp.QUESTIONS, ensure_ascii=False)
        assert "結果" not in blob
        assert "结果" in blob


# ---------------------------------------------------------------- 银行理财编码

class TestWmpCode:
    def test_valid(self):
        ok, msg = cw.validate("Z7002824000062")
        assert ok and "格式正确" in msg

    def test_lowercase_normalized(self):
        assert cw.validate("  z7002824000062  ")[0]

    def test_invalid_cases(self):
        for bad in ["Z7002820", "17002820240808", "Z7002820240080801", "", "Z700282400006A"]:
            assert not cw.validate(bad)[0], bad

    def test_signs_cover_core_scams(self):
        blob = " ".join(s for s, _ in cw.SIGNS)
        assert "保本" in blob and "登记编码" in blob and "个人账户" in blob


# ---------------------------------------------------------------- 经理评分

class TestManagerScoring:
    def test_desc_score_thresholds(self):
        assert qm.desc_score(90).startswith("很出色")
        assert qm.desc_score(75).startswith("偏上")
        assert qm.desc_score(60).startswith("中等")
        assert qm.desc_score(30).startswith("偏弱")
        assert qm.desc_score(None) == "无数据"

    def test_score_map_skips_invalid_values(self):
        """修复回归：非法数值不再抛 ValueError。"""
        out = qm.score_map({"选证能力": "70", "收益率": "", "抗风险": "N/A", "稳定性": 80})
        assert set(out) == {"选证能力", "稳定性"}
        assert qm.score_map(None) == {}

    def test_style_summary_insufficient(self):
        assert "数据不足" in qm.style_summary({"基金列表": []}, {})

    def test_style_summary_uses_five(self):
        s = qm.style_summary({"基金列表": []}, {"抗风险": 80, "择时能力": 40})
        assert "抗跌" in s and "不做短线择时" in s

    def test_extract_name(self):
        """修复回归：页面实际用半角冒号，原实现只切全角导致姓名带出整句简历。"""
        assert qm.extract_name("张坤先生:理学硕士。现任易方达基金管理有限公司基金经理。", "x") == "张坤"
        assert qm.extract_name("李四女士：经济学博士，曾任研究员。", "x") == "李四"
        assert qm.extract_name("", "fb123") == "fb123"
        assert qm.extract_name(None, "fb123") == "fb123"
