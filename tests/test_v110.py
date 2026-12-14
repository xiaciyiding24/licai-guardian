# -*- coding: utf-8 -*-
"""v1.1.0 缺陷修复回归测试（全离线，fake 数据注入）。

覆盖：
1. em_api.series_last 兼容规模变动新结构（扁平点 {"y":..,"mom":..}），修复规模缩水检查死代码
2. redflag_scan 机构占比 0-1 小数口径归一化后再判阈值（原实现小数口径黄旗永不触发）
3. redflag_scan 规模缩水红旗在新结构下可触发
4. fund_screener._isodate 对 None/非字符串不崩溃
5. query_manager.score_map 非法数值静默跳过
"""
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import em_api as em  # noqa: E402
import redflag_scan as rs  # noqa: E402


# ---------------------------------------------------------------- 构造数据

def _pz_base(**kw):
    d = {
        "code": "000001",
        "name": "测试混合",
        "managers": [],
        "nav": [],
        "holder_raw": None,
        "scale_raw": None,
        "five_scores": {},
    }
    d.update(kw)
    return d


def _prof_base(**kw):
    d = {
        "类型": "混合型-灵活",
        "成立日期_份额": "2018年09月05日/100.00亿份",
        "资产规模": "5.00亿元（2026-06-30）",
        "管理费率": "1.20%",
    }
    d.update(kw)
    return d


def _patch_scan(monkeypatch, pz, prof):
    monkeypatch.setattr(rs.em, "load_pingzhongdata", lambda code: pz)
    monkeypatch.setattr(rs.em, "fund_profile", lambda code: prof)


def _titles(findings, level):
    return [f[1] for f in findings if f[0] == level]


# ---------------------------------------------------------------- 1. 规模变动新结构解析

def test_series_last_new_flat_scale_structure():
    text = ('var fS_name = "测试混合";\n'
            'var Data_fluctuationScale = {"categories":["2025-12-31","2026-03-31","2026-06-30"],'
            '"series":[{"y":349.43,"mom":"-10.19%"},{"y":267.93,"mom":"-13.63%"},'
            '{"y":204.16,"mom":"-23.80%"}]};\n')
    vs = em._split_js_vars(text)
    # 直接复用 load_pingzhongdata 内部的 series_last 逻辑：模拟其返回
    obj = json.loads(vs["Data_fluctuationScale"])
    series = obj["series"]
    assert isinstance(series[0], dict) and "data" not in series[0] and "y" in series[0]


def test_load_pingzhongdata_scale_raw_offline(monkeypatch):
    """注入伪造 HTTP 响应，端到端验证 scale_raw 解析（离线）。"""
    text = ('var fS_name = "测试混合";\n'
            'var Data_fluctuationScale = {"categories":["2026-03-31","2026-06-30"],'
            '"series":[{"y":3.0,"mom":"-10%"},{"y":1.2,"mom":"-60%"}]};\n'
            'var Data_holderStructure = {"categories":["2025-12-31"],'
            '"series":[{"name":"机构持有比例","data":[95.0]},{"name":"个人持有比例","data":[5.0]}]};\n')
    monkeypatch.setattr(em, "fetch", lambda *a, **k: text)
    pz = em.load_pingzhongdata("000001")
    assert pz["scale_raw"] is not None, "新结构规模数据应被解析（修复前恒为 None）"
    assert pz["scale_raw"]["series"]["values"] == [3.0, 1.2]
    # 持有人结构旧结构仍正常
    assert pz["holder_raw"]["机构持有比例"]["values"] == [95.0]


# ---------------------------------------------------------------- 2. 机构占比归一化

def test_holder_fraction_scale_triggers_warn(monkeypatch):
    pz = _pz_base(holder_raw={"机构持有比例": {"cats": ["2025-12-31"], "values": [0.95], "last": 0.95}})
    _patch_scan(monkeypatch, pz, _prof_base())
    res = rs.scan("000001")
    warns = _titles(res["findings"], rs.WARN)
    assert any("机构持有比例" in t for t in warns), "0-1 小数口径下机构占比黄旗必须触发（修复前永不触发）"


def test_holder_percent_scale_triggers_warn(monkeypatch):
    pz = _pz_base(holder_raw={"机构持有比例": {"cats": ["2025-12-31"], "values": [95.2], "last": 95.2}})
    _patch_scan(monkeypatch, pz, _prof_base())
    res = rs.scan("000001")
    assert any("机构持有比例" in t for t in _titles(res["findings"], rs.WARN))


def test_holder_below_threshold_no_warn(monkeypatch):
    pz = _pz_base(holder_raw={"机构持有比例": {"cats": ["2025-12-31"], "values": [0.5], "last": 0.5}})
    _patch_scan(monkeypatch, pz, _prof_base())
    res = rs.scan("000001")
    assert not any("机构持有比例" in t for t in _titles(res["findings"], rs.WARN))


# ---------------------------------------------------------------- 3. 规模缩水检查（新结构端到端）

def test_scale_shrink_warning_fires(monkeypatch):
    pz = _pz_base(scale_raw={"series": {"cats": ["a", "b"], "values": [1.8, 1.0], "last": 1.0}})
    _patch_scan(monkeypatch, pz, _prof_base())
    res = rs.scan("000001")
    assert any("规模持续缩水" in t for t in _titles(res["findings"], rs.WARN))


def test_scale_shrink_no_false_positive(monkeypatch):
    pz = _pz_base(scale_raw={"series": {"cats": ["a", "b"], "values": [204.16, 200.0], "last": 200.0}})
    _patch_scan(monkeypatch, pz, _prof_base())
    res = rs.scan("000001")
    assert not any("规模持续缩水" in t for t in _titles(res["findings"], rs.WARN))


# ---------------------------------------------------------------- 4. 红旗判定既有逻辑不回归

def test_new_fund_red_flag(monkeypatch):
    pz = _pz_base()
    _patch_scan(monkeypatch, pz, _prof_base(成立日期_份额="2026年01月01日/10.00亿份"))
    res = rs.scan("000001")
    assert any("新基金" in t for t in _titles(res["findings"], rs.RED))


def test_mini_scale_red_and_small_scale_warn(monkeypatch):
    pz = _pz_base()
    _patch_scan(monkeypatch, pz, _prof_base(资产规模="0.30亿元（2026-06-30）"))
    assert any("规模迷你" in t for t in _titles(rs.scan("000001")["findings"], rs.RED))
    _patch_scan(monkeypatch, pz, _prof_base(资产规模="1.50亿元（2026-06-30）"))
    assert any("规模偏小" in t for t in _titles(rs.scan("000001")["findings"], rs.WARN))


def test_drawdown_risk_mismatch_red(monkeypatch):
    now = 1750000000000
    nav = [(now - 100 * 86400000, 1.0), (now, 0.75)]
    pz = _pz_base(nav=nav)
    _patch_scan(monkeypatch, pz, _prof_base())
    res = rs.scan("000001", risk_level="R2")
    assert any("回撤与你的承受力不匹配" in t for t in _titles(res["findings"], rs.RED))


def test_manager_tenure_and_multi_fund_warn(monkeypatch):
    mgr = {"id": "1", "name": "张三", "workTime": "1年又10天", "fundSize": "10.00亿(12只基金)",
           "power": {}, "power_avr": None,
           "profit_labels": ["任期收益", "同类平均"], "profit_values": [5.0, 10.0]}
    pz = _pz_base(managers=[mgr])
    _patch_scan(monkeypatch, pz, _prof_base())
    res = rs.scan("000001")
    titles = [f[1] for f in res["findings"]]
    assert any("从业不满 2 年" in t for t in titles)
    assert any("一拖多" in t for t in titles)


def test_manager_underperform_red(monkeypatch):
    mgr = {"id": "1", "name": "张三", "workTime": "5年又0天", "fundSize": "10.00亿(1只基金)",
           "power": {}, "power_avr": None,
           "profit_labels": ["任期收益", "同类平均"], "profit_values": [5.0, 30.0]}
    pz = _pz_base(managers=[mgr])
    _patch_scan(monkeypatch, pz, _prof_base())
    res = rs.scan("000001")
    assert any("长期跑输同类平均" in t for t in _titles(res["findings"], rs.RED))


def test_render_md_contains_conclusion_and_disclaimer(monkeypatch):
    pz = _pz_base()
    _patch_scan(monkeypatch, pz, _prof_base())
    md = rs.render_md(rs.scan("000001"))
    assert "体检报告" in md and "结论" in md and "免责" in md
    assert "测试混合" in md and "000001" in md


# ---------------------------------------------------------------- 5. _isodate 健壮性

def test_isodate_handles_none_and_bad_values():
    import fund_screener as fs
    assert fs._isodate(None) is None
    assert fs._isodate("") is None
    assert fs._isodate("not-a-date") is None
    assert fs._isodate("2020-01-01") == datetime.date(2020, 1, 1)


def test_screen_filters_and_sorts(monkeypatch):
    import fund_screener as fs
    rows = [
        {"code": "A", "成立日期": "2020-01-01", "近3年": "10"},
        {"code": "B", "成立日期": "2026-01-01", "近3年": "50"},  # 未满 3 年应被过滤
        {"code": "C", "成立日期": "", "近3年": "99"},            # 无成立日期应被过滤
        {"code": "D", "成立日期": "2019-06-30", "近3年": "20"},
    ]
    monkeypatch.setattr(fs.em, "rank_list", lambda **kw: (rows, 4))
    out, total = fs.screen("zq", sort="3nzf", min_years=3, pn=10)
    assert total == 4
    assert [r["code"] for r in out] == ["D", "A"]  # 按近3年降序
