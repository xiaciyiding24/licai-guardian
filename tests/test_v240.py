# -*- coding: utf-8 -*-
"""v2.4.0 回归测试：结论可信度、计算口径、档案完整性。全离线、tmp_path 隔离。"""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
sys.dont_write_bytecode = True


class TestTalkVerdict:
    def test_highest_promised_rate_wins(self):
        import talk_analyzer as ta
        r = ta.analyze("承诺年化7%，另外承诺10%")
        rates = [h for h in r["findings"] if h.get("id") == "RATE"]
        assert len(rates) == 1
        assert rates[0]["级别"] == ta.RED and "10%" in rates[0]["命中"]
        assert r["verdict"].startswith("🔴")

    def test_single_lower_rate_stays_warn(self):
        import talk_analyzer as ta
        r = ta.analyze("承诺年化7%")
        rates = [h for h in r["findings"] if h.get("id") == "RATE"]
        assert rates and rates[0]["级别"] == ta.WARN

    def test_file_gbk_fallback(self, tmp_path, monkeypatch, capsys):
        import talk_analyzer as ta
        p = tmp_path / "chat.txt"
        p.write_bytes("经理说保本保息稳赚不赔".encode("gbk"))
        monkeypatch.setattr(sys, "argv", ["talk_analyzer.py", "--file", str(p), "--json"])
        assert ta.main() == 0
        out = capsys.readouterr().out
        assert "🔴" in out or "red" in out.lower()


class TestRiskProfileOverride:
    def test_short_horizon_overrides_band(self):
        import risk_profile as rp
        p = rp.profile_of([4, 1, 4, 1, 4, 4])
        assert p["等级"].startswith("R1")
        assert p["原始等级"].startswith("R4")
        assert "权益类不超过" in p["配置建议"]

    def test_senior_overrides_band(self):
        import risk_profile as rp
        p = rp.profile_of([4, 1, 3, 4, 3, 3])
        assert p["等级"].startswith("R2")
        assert p["原始等级"].startswith("R4")


class TestUnverifiableIsRed:
    def test_fetch_failure_degrades_to_red_flag(self, monkeypatch):
        import redflag_scan as rs

        def boom(code):
            raise RuntimeError("无数据")

        monkeypatch.setattr(rs.em, "load_pingzhongdata", boom)
        r = rs.scan("999999")
        assert r["verdict"].startswith("🔴")
        assert r["findings"][0][0] == rs.RED
        assert "查不到" in r["findings"][0][1]

    def test_scan_one_isolates_failure(self, monkeypatch):
        import redflag_scan as rs

        def fake_scan(code, risk, amount):
            if code == "999999":
                raise RuntimeError("boom")
            return {"code": code, "findings": []}

        monkeypatch.setattr(rs, "scan", fake_scan)
        r = rs._scan_one("999999", None, None, False, None)
        assert r["findings"][0][0] == rs.RED

    def test_risk_normalization(self):
        import redflag_scan as rs
        assert rs._norm_risk("r2") == "R2"
        assert rs._norm_risk(" 2 ") == "R2"
        assert rs._norm_risk("R9") is None


class TestCalcConsistency:
    def test_identical_fees_have_no_breakeven(self):
        import fee_compare as fc
        side = {"申购费%": 0, "年费%": 1.0, "赎回费%": 0}
        assert fc.breakeven_days(side, side) is None
        assert "重合" in fc.recommend(side, side)["结论"]

    def test_irr_exposes_worst_year(self):
        import insurance_irr as ins
        r = ins.analyze(pay=100000, pay_years=3,
                        table={1: 60000, 5: 210000, 10: 300000, 20: 460000})
        w = r["最差结论"]
        assert w["年"] == 20                      # 长期结论口径不变
        assert w["最差一年"]["年"] == 1           # 补齐真正最差的一年
        assert w["最差一年"]["IRR%"] < w["IRR%"]

    def test_total_premium_override_is_consistent(self):
        import insurance_irr as ins
        r = ins.analyze(pay=10000, pay_years=3, table={1: 8000, 3: 35000},
                        total_premium=36000)
        assert r["累计保费"] == 36000
        assert r["测算"][0]["累计已缴"] == 12000
        assert "1.2 万元" in r["缴费方式"]

    def test_rebalance_is_conservative_with_unverified(self):
        import portfolio_check as pc
        res = {"合计": {"总金额": 100000.0},
               "构成": [{"类型": "混合型-偏股", "金额": 60000.0},
                        {"类型": "未核验", "金额": 40000.0}],
               "风险等级": "R3"}
        plan = pc.rebalance_plan(res)
        assert abs(sum(p["调整金额"] for p in plan)) < 0.01   # 不凭空净买入
        other = next(p for p in plan if p["类别"] == "其他/未核验")
        assert "不参与再平衡" in other["说明"]


class TestMcpAutosave:
    def test_analysis_tools_write_check_history(self, tmp_path, monkeypatch):
        db = tmp_path / "db" / "check_history.db"
        monkeypatch.setenv("LICAI_DB_PATH", str(db))
        import mcp_server
        mcp_server._tool_talk_analyze({"text": "承诺年化10%"})
        assert db.exists()
        con = sqlite3.connect(str(db))
        try:
            assert con.execute("SELECT COUNT(*) FROM check_runs").fetchone()[0] >= 1
        finally:
            con.close()


def test_version_chain():
    import json
    import mcp_server
    assert mcp_server.SERVER_VERSION == "2.6.0"
    meta = json.loads((ROOT / "_meta.json").read_text(encoding="utf-8"))
    assert meta["version"] == "2.6.0"
    assert "v2.6" in (SCRIPTS / "__init__.py").read_text(encoding="utf-8")
    assert "version: 2.6.0" in (ROOT / "SKILL.md").read_text(encoding="utf-8")
