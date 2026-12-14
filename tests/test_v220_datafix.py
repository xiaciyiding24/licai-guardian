# -*- coding: utf-8 -*-
"""v2.2.0 数据层错位缺陷回归闸门（全离线，网络层用假响应注入）。

三件事：
  1. em_api.rank_list 排行行字段错位必须显式丢行并可被调用方看到丢了几条；
  2. 经理业绩对比改按 profit_labels 文字对号入座，口径不明时只给说明不给红旗；
  3. fund_screener 校验 --sort 并如实交代"只扫了榜内前 N 条，非全市场排名"。
"""
import json
import os
import sys

import pytest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import em_api as em  # noqa: E402
import fund_screener as fs  # noqa: E402
import query_manager as qm  # noqa: E402
import redflag_scan as rs  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path, monkeypatch):
    """隔离：默认库/状态目录/缓存目录都指临时目录，测试绝不落进用户目录或技能树。"""
    monkeypatch.setenv("LICAI_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("LICAI_DB_PATH", str(tmp_path / "history.db"))
    monkeypatch.setattr(em, "CACHE_DIR", str(tmp_path / "cache"))
    yield


# ---------------------------------------------------------------- 假数据

_GOOD = ("000001,华夏测试债券,HXCSCZZ,2026-08-01,1.0680,3.6780,-0.28,-0.56,1.22,3.45,"
         "5.67,8.90,12.34,15.67,3.45,267.80,2015-12-18")
_TAIL = _GOOD + ",0,1,0"                          # 东财追加尾部列：左对齐仍能取对
_SHIFTED = _GOOD.replace("华夏测试债券", "华夏测试,债券")   # 名称内多逗号 → 整列右移
_TRUNCATED = ",".join(_GOOD.split(",")[:16])      # 行被截断


def _rank_text(datas, total=1500):
    body = ",".join('"%s"' % d for d in datas)
    return "var rankData = {datas:[%s],allRecords:%d,rankTotal:100,pageIndex:1};\n" % (body, total)


def _patch_rank(monkeypatch, datas, total=1500):
    monkeypatch.setattr(em, "fetch", lambda *a, **k: _rank_text(datas, total))


def _mgr(**kw):
    d = {"id": "1", "name": "张三", "star": 5, "workTime": "5年又0天",
         "fundSize": "10.00亿(1只基金)", "power": {}, "power_avr": None,
         "profit_labels": ["任期收益", "同类平均"], "profit_values": [5.0, 30.0]}
    d.update(kw)
    return d


def _scan_manager(monkeypatch, mgr, ftype="混合型-偏股"):
    pz = {"code": "000001", "name": "测试混合", "nav": [], "holder_raw": None,
          "scale_raw": None, "five_scores": {}, "managers": [mgr]}
    prof = {"类型": ftype, "成立日期_份额": "2015年09月05日/100.00亿份",
            "资产规模": "5.00亿元（2026-06-30）", "管理费率": "1.20%"}
    monkeypatch.setattr(rs.em, "load_pingzhongdata", lambda code: pz)
    monkeypatch.setattr(rs.em, "fund_profile", lambda code: prof)
    return rs.scan("000001")


def _titles(findings, level):
    return [f[1] for f in findings if f[0] == level]


def _patch_qm(monkeypatch, labels, values):
    pz = {"code": "000001", "name": "测试混合", "nav": [], "five_scores": {},
          "holder_raw": None, "scale_raw": None, "managers": [_mgr(
              profit_labels=labels, profit_values=values)]}
    monkeypatch.setattr(qm.em, "load_pingzhongdata", lambda code: pz)
    monkeypatch.setattr(qm.em, "manager_profile", lambda mid: {
        "id": mid, "任职时间": "5年又0天", "任职年限": 5.0, "起始日期": "2020-01-01",
        "简历": "张三先生:理学硕士", "基金列表": []})
    monkeypatch.setattr(sys, "argv", ["query_manager.py", "--code", "000001", "--no-store"])


# ================================================================ 1. 排行行字段错位

def test_rank_row_anchor_validation():
    assert em._rank_row(_GOOD)["近3年"] == "15.67"
    assert em._rank_row(_TAIL)["成立日期"] == "2015-12-18", "尾部多出的列不该影响左对齐取数"
    assert em._rank_row(_SHIFTED) is None, "名称内逗号把列挤歪必须判为错位行"
    assert em._rank_row(_TRUNCATED) is None, "截断行不能让 zip 静默少给成立日期"


def test_rank_list_drops_misaligned_rows_and_counts_them(monkeypatch):
    _patch_rank(monkeypatch, [_GOOD, _TAIL, _SHIFTED, _TRUNCATED], total=1500)
    rows, total = em.rank_list(ft="zq", sort="3nzf", pn=4)
    assert total == 1500 and len(rows) == 2, "(rows, total) 老签名不能被改"
    assert [r["近3年"] for r in rows] == ["15.67", "15.67"]
    meta = rows.meta
    assert meta["raw"] == 4 and meta["usable"] == 2 and meta["dropped"] == 2
    assert meta["dropped_samples"], "丢掉的行要能举证的"


def test_rank_list_all_misaligned_gives_no_numbers(monkeypatch):
    _patch_rank(monkeypatch, [_SHIFTED, _TRUNCATED])
    rows, total = em.rank_list(ft="zq", sort="3nzf", pn=2)
    assert rows == [] and total and rows.meta["dropped"] == 2


def test_rank_list_survives_null_row(monkeypatch):
    text = ('var rankData = {datas:["%s",null],allRecords:5,rankTotal:5};' % _GOOD)
    monkeypatch.setattr(em, "fetch", lambda *a, **k: text)
    rows, total = em.rank_list(ft="zq", sort="3nzf", pn=2)
    assert len(rows) == 1 and total == 5 and rows.meta["dropped"] == 1


def test_screen_carries_rank_meta(monkeypatch):
    _patch_rank(monkeypatch, [_GOOD, _TAIL, _SHIFTED, _TRUNCATED], total=1500)
    out, total = fs.screen("zq", sort="3nzf", min_years=3, pn=10)
    assert [r["code"] for r in out] == ["000001", "000001"]
    assert out.meta["dropped"] == 2 and out.meta["scanned"] == 4
    assert total == 1500


def test_screen_accepts_plain_list_stub(monkeypatch):
    """老 monkeypatch 风格（返回裸 list）不能被新 meta 机制搞崩。"""
    rows = [{"code": "A", "成立日期": "2020-01-01", "近3年": "10"},
            {"code": "B", "成立日期": "2021-01-01", "近3年": "20"}]
    monkeypatch.setattr(fs.em, "rank_list", lambda **kw: (rows, 99))
    out, total = fs.screen("zq", sort="3nzf", min_years=3, pn=10)
    assert [r["code"] for r in out] == ["B", "A"] and total == 99
    assert out.meta["scanned"] == 2 and out.meta["dropped"] == 0


# ================================================================ 2. 经理业绩按标签对号

def test_profit_map_rekeys_by_label():
    pmap, by_label = em.profit_map(["沪深300", "同类平均", "任期收益"], [40.0, 120.0, 52.0])
    assert by_label
    assert pmap == {"任期收益": 52.0, "同类平均": 120.0, "沪深300": 40.0}


def test_profit_map_positional_fallback_is_marked_unverified():
    pmap, by_label = em.profit_map([], [52.0, 120.0, 40.0])
    assert not by_label and pmap["同类平均"] == 120.0
    pmap2, by_label2 = em.profit_map(["任期收益"], [52.0, 120.0])  # 标签条数对不上
    assert not by_label2


def test_profit_map_partial_labels_leaves_needed_key_absent():
    pmap, by_label = em.profit_map(["任期收益", "夏普比率"], [50.0, 1.2])
    assert by_label and pmap["任期收益"] == 50.0 and "同类平均" not in pmap


def test_reversed_labels_do_not_fabricate_a_win(monkeypatch):
    """同类平均在前、任期收益在后：按位置读会把'跑输'算成'跑赢'。"""
    res = _scan_manager(monkeypatch, _mgr(profit_labels=["同类平均", "任期收益"],
                                         profit_values=[5.0, 30.0]))
    assert not _titles(res["findings"], rs.RED), "任期 30% vs 同类 5% 不该被读成跑输"
    assert any("任期收益 30.0% vs 同类平均 5.0%" in t
               for t in _titles(res["findings"], rs.OK))


def test_shuffled_three_labels_report_right_gap(monkeypatch):
    res = _scan_manager(monkeypatch, _mgr(profit_labels=["沪深300", "同类平均", "任期收益"],
                                         profit_values=[40.0, 120.0, 52.0]))
    reds = _titles(res["findings"], rs.RED)
    assert any("低 68.0 个百分点" in t for t in reds), "差额必须按标签算：52−120，不是 40−120"
    assert not any("80.0" in t for t in reds), "按位置读才会算出 80 这个错数"
    assert any("任期收益 52.0% / 同类平均 120.0% / 沪深300 40.0%" in t
               for t in _titles(res["findings"], rs.INFO))


def test_missing_labels_degrade_to_info_not_red(monkeypatch):
    res = _scan_manager(monkeypatch, _mgr(profit_labels=[], profit_values=[5.0, 30.0]))
    assert not _titles(res["findings"], rs.RED) and not _titles(res["findings"], rs.WARN)
    infos = _titles(res["findings"], rs.INFO)
    assert any("对不上口径" in t for t in infos)
    assert not res["verdict"].startswith("存在红旗")


def test_labels_without_peer_average_degrade_to_info(monkeypatch):
    res = _scan_manager(monkeypatch, _mgr(profit_labels=["任期收益", "夏普比率"],
                                         profit_values=[5.0, 1.2]))
    assert not _titles(res["findings"], rs.RED)
    assert any("数据不足" in t for t in _titles(res["findings"], rs.INFO))


def test_profit_values_as_strings_still_compare(monkeypatch):
    res = _scan_manager(monkeypatch, _mgr(profit_labels=["同类平均", "任期收益"],
                                         profit_values=["5", "30"]))
    assert any("任期收益 30.0% vs 同类平均 5.0%" in t for t in _titles(res["findings"], rs.OK))


def test_query_manager_labels_out_of_order_are_rekeyed(monkeypatch, capsys):
    _patch_qm(monkeypatch, ["同类平均", "任期收益"], [5.0, 30.0])
    assert qm.main() == 0
    out = capsys.readouterr().out
    assert "跑输同类平均" not in out, "同类平均排在前时，按位置读会把跑赢说成跑输"
    assert "任期收益 30.00%" in out and "同类平均 5.00%" in out

    _patch_qm(monkeypatch, ["沪深300", "同类平均", "任期收益"], [40.0, 120.0, 52.0])
    assert qm.main() == 0
    assert "任期收益跑输同类平均超过 10 个百分点" in capsys.readouterr().out


def test_query_manager_unattributed_numbers_are_disclosed(monkeypatch, capsys):
    _patch_qm(monkeypatch, [], [5.0, 30.0])
    assert qm.main() == 0
    out = capsys.readouterr().out
    assert "口径未确认" in out and "跑输同类平均" not in out


# ================================================================ 3. 初筛池排序与如实交代

def test_check_sort_accepts_known_keys():
    for key in fs.SORT_COL:
        assert fs.check_sort(key) == key
    assert fs.check_sort(" 3nzf ") == "3nzf"


def test_check_sort_rejects_typo_with_plain_words():
    with pytest.raises(ValueError) as ei:
        fs.check_sort("3nzFF")
    msg = str(ei.value)
    assert "3nzFF" in msg and "近3年" in msg and "可用的排序" in msg


def test_screen_rejects_bad_sort_before_calling_api(monkeypatch):
    calls = []
    monkeypatch.setattr(fs.em, "rank_list",
                        lambda **kw: (calls.append(kw) or ([], 0)))
    with pytest.raises(ValueError):
        fs.screen("zq", sort="rzf", min_years=3, pn=10)
    assert calls == [], "排序键不合法时连接口都不该请求，更不能出一张假榜"


def _argv(monkeypatch, extra):
    monkeypatch.setattr(sys, "argv", ["fund_screener.py"] + extra)


def test_main_header_discloses_partial_scan(monkeypatch, capsys):
    _patch_rank(monkeypatch, [_GOOD, _TAIL, _SHIFTED], total=1500)
    _argv(monkeypatch, ["--type", "zq", "--sort", "3nzf", "--pn", "10", "--no-store"])
    assert fs.main() == 0
    out = capsys.readouterr().out
    assert "按「近3年」排序" in out
    assert "只扫了排行榜前 3 条，非全市场排名" in out
    assert "1 条数据列对不上已跳过" in out
    assert "入选 ≠ 推荐" in out


def test_main_rejects_unknown_sort(monkeypatch, capsys):
    _argv(monkeypatch, ["--sort", "rzf", "--no-store"])
    assert fs.main() == 2
    out = capsys.readouterr().out
    assert "排序方式「rzf」不认识" in out and "初筛池" not in out


def test_main_stops_when_every_row_is_misaligned(monkeypatch, capsys):
    def _stub(**kw):
        return em.RankRows([], {"raw": 20, "usable": 0, "dropped": 20}), 1200

    monkeypatch.setattr(fs.em, "rank_list", _stub)
    _argv(monkeypatch, ["--sort", "3nzf", "--pn", "10", "--no-store"])
    assert fs.main() == 2
    out = capsys.readouterr().out
    assert "不可信" in out and "一条都没敢用" in out
    assert "代码" not in out, "数据不可信时不能摆出一张像模像样的表"


def test_main_json_shape_unchanged(monkeypatch, capsys):
    _patch_rank(monkeypatch, [_GOOD], total=10)
    _argv(monkeypatch, ["--sort", "3nzf", "--pn", "5", "--json", "--no-store"])
    assert fs.main() == 0
    data = json.loads(capsys.readouterr().out)
    assert isinstance(data, list) and data[0]["code"] == "000001"


def test_stored_verdict_tells_how_much_was_scanned(monkeypatch, tmp_path):
    from pathlib import Path
    db = str(tmp_path / "screen.db")
    _patch_rank(monkeypatch, [_GOOD, _SHIFTED], total=1500)
    _argv(monkeypatch, ["--sort", "3nzf", "--pn", "5", "--db", db])
    assert fs.main() == 0
    import check_store
    rows = check_store.query_checks(kind="screener", db_path=db)
    assert len(rows) == 1
    assert "只扫了榜内前 2 条" in rows[0]["verdict"] and "非全市场排名" in rows[0]["verdict"]
    assert os.path.exists(db), "库只落在临时目录"
    assert not list(Path(ROOT).rglob("*.db")), "技能树内不能出现 .db"
