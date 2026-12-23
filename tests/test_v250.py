# -*- coding: utf-8 -*-
"""v2.5.0 回归测试：审计发现的 10 项真实缺陷（全离线，tmp_path 隔离）。

覆盖：
1. MCP 持仓体检自动落库（含再平衡方案）+ 落库失败写 stderr
2. 指数/ETF 基金的回撤红旗口径与 portfolio_check 的权益类一致
3. 保险实测 IRR 低于合同保证利率时不再给 ✅ 绿灯
4. MCP risk_profile_score 的 show_questions 不再被 answers 校验挡住
5. 固定 code 的 profile/portfolio 同日多对象不再互相覆盖，且不做跨对象复查对比
6. 再平衡报告文案与"按已核验资金算"的代码口径一致
7. Windows 非法文件名字符不再让 markdown 目标整体写入失败
8. W06 不再把"分红险/基金分红"当中性术语误判为返佣
9. 语音会话的编码核验落库 + "体检 代码"真的带上测出的风险档位
10. `write --what moc` 单独补推 MOC 不再是死命令
"""
import json
import os
import re
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import check_store  # noqa: E402
import em_api as em  # noqa: E402
import insurance_irr as ins  # noqa: E402
import kb_adapters  # noqa: E402
import kb_render  # noqa: E402
import kb_sync  # noqa: E402
import mcp_server as M  # noqa: E402
import portfolio_check as pc  # noqa: E402
import redflag_scan as rs  # noqa: E402
import risk_profile as rp  # noqa: E402
import talk_analyzer as ta  # noqa: E402
import voice_interface as vi  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path, monkeypatch):
    """数据库/状态目录/缓存全进临时目录；任何真实网络调用直接失败。"""
    monkeypatch.setenv("LICAI_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("LICAI_DB_PATH", str(tmp_path / "history.db"))
    monkeypatch.setenv("LICAI_CACHE_TTL", "0")
    monkeypatch.setattr(em, "CACHE_DIR", str(tmp_path / "cache"))

    def _no_network(*a, **kw):
        raise AssertionError("测试不许联网：%s" % (a[:1],))

    monkeypatch.setattr(em, "fetch", _no_network)


@pytest.fixture
def db():
    return os.environ["LICAI_DB_PATH"]


# ================================================================ 1. MCP 落库

class TestMcpAutosave:
    def test_portfolio_check_analyze_writes_history_with_plan(self, db):
        text = M.call_tool("portfolio_check_analyze", {
            "holdings": "005827:20000,161725:1万", "risk": "R2", "with_plan": True})
        assert "调整方案" in text
        rows = check_store.query_checks(kind="portfolio", db_path=db, with_findings=True)
        assert len(rows) == 1
        assert rows[0]["code"] == "PORTFOLIO" and rows[0]["risk_level"] == "R2"
        extra = json.loads(rows[0]["extra"])
        assert extra.get("再平衡计划"), "再平衡方案应随档案一起落库"

    def test_autosave_reports_silent_error_dict(self, capsys):
        got = M._autosave(lambda: {"error": "库被锁住了"})
        assert got == {"error": "库被锁住了"}
        assert "自动落库失败：库被锁住了" in capsys.readouterr().err

    def test_store_result_accepts_plan_keyword(self, db):
        res = pc.analyze(pc.parse_holdings("005827:20000"), risk="R2")
        plan = pc.rebalance_plan(res)
        r = pc.store_result(res, plan=plan, db_path=db)
        assert "error" not in r
        extra = json.loads(check_store.query_checks(kind="portfolio", db_path=db)[0]["extra"])
        assert extra["再平衡计划"]


# ================================================================ 2. 权益口径

def test_index_fund_drawdown_mismatch_is_red(monkeypatch):
    pz = {"code": "510300", "name": "测试沪深300ETF", "managers": [],
          "nav": [(1600000000000, 1.0)], "holder_raw": None,
          "scale_raw": None, "five_scores": {}}
    prof = {"类型": "指数型-股票ETF", "成立日期_份额": "2018年09月05日/100.00亿份",
            "资产规模": "50.00亿元（2026-06-30）", "管理费率": "0.50%"}
    monkeypatch.setattr(rs.em, "load_pingzhongdata", lambda code: pz)
    monkeypatch.setattr(rs.em, "fund_profile", lambda code: prof)
    monkeypatch.setattr(rs.em, "max_drawdown", lambda nav, since_ms=None: 45.0)
    monkeypatch.setattr(rs.em, "return_quality", lambda nav: {})
    r = rs.scan("510300", "R2")
    assert r["类型"] == prof["类型"]
    assert "回撤与你的承受力不匹配" in [t for lvl, t, _ in r["findings"] if lvl == rs.RED]
    assert r["verdict"].startswith("存在红旗项")
    assert pc._classify(prof["类型"]) == "权益类"


# ================================================================ 3. 保险绿灯

class TestInsuranceGuaranteedRate:
    def test_irr_below_guaranteed_is_red(self):
        r = ins.analyze(pay=10000, pay_years=1, table={10: 14000}, guaranteed=4.0)
        assert r["verdict"].startswith("🔴")
        assert any(f["level"] == "red" and f["title"] == "实测年化低于合同保证利率"
                   for f in r["findings"])
        assert "保证现金价值" in json.dumps(r["要问销售的问题"], ensure_ascii=False)

    def test_irr_above_guaranteed_stays_ok(self):
        r = ins.analyze(product="好合同样本", pay=100000, pay_years=1,
                        table={5: 120000, 10: 150000}, guaranteed=2.5, ref=1.5)
        assert r["verdict"].startswith("✅")
        assert not any(f["level"] == "red" for f in r["findings"])


# ================================================================ 4. MCP 参数

def test_risk_profile_show_questions_without_answers():
    text = M.call_tool("risk_profile_score", {"show_questions": True})
    body = json.loads(text)
    assert len(body["题目"]) == 6 and "填法" in body


# ================================================================ 5. 档案撞键

class TestSingletonKinds:
    def test_two_portfolios_same_day_keep_both(self, db):
        a = check_store.save_check(pc.to_store_payload(
            pc.analyze(pc.parse_holdings("005827:20000"), risk="R2", label="养老账户")),
            db_path=db)
        b = check_store.save_check(pc.to_store_payload(
            pc.analyze(pc.parse_holdings("161725:30000"), risk="R3", label="教育金账户")),
            db_path=db)
        assert a["check_id"] != b["check_id"]
        assert len(check_store.query_checks(kind="portfolio", db_path=db)) == 2

    def test_two_profiles_same_day_keep_both_and_same_profile_is_idempotent(self, db):
        p1, p2 = rp.profile_of([2, 2, 1, 1, 2, 1]), rp.profile_of([3, 4, 4, 4, 4, 4])
        rp.store_result(p1, [2, 2, 1, 1, 2, 1], db_path=db)
        rp.store_result(p2, [3, 4, 4, 4, 4, 4], db_path=db)
        rp.store_result(p1, [2, 2, 1, 1, 2, 1], db_path=db)   # 同对象重跑
        assert len(check_store.query_checks(kind="profile", db_path=db)) == 2

    def test_portfolio_is_not_cross_object_compared(self):
        assert "portfolio" not in check_store.COMPARE_KINDS
        assert set(check_store.SINGLETON_KINDS) == {"profile", "portfolio"}


# ================================================================ 6. 再平衡文案

def test_rebalance_report_wording_matches_verified_base():
    res = pc.analyze(pc.parse_holdings("005827:7万,161725:3万"), risk="R2")
    plan = pc.rebalance_plan(res)
    assert any(p["类别"] == "其他/未核验" for p in plan)
    md = pc.render_md(res, plan)
    assert "已核验资金" in md                       # 报告口径提醒与代码一致
    assert "**上限**" not in md and "买入金额是按全部资金算的上限" not in md


# ================================================================ 7. 文件名

class TestSafeFilenames:
    def test_safe_filename_scrubs_windows_illegal_chars(self):
        assert kb_render.safe_filename('话术分析 经理说:这个能买吗?保本"高息"') == \
               '话术分析 经理说-这个能买吗-保本-高息-'
        assert len(kb_render.safe_filename("A" * 200)) == 80
        assert kb_render.safe_filename("") == "查验卡"

    def test_markdown_target_survives_punctuation_title(self, tmp_path):
        title = "话术分析 经理说:这个产品能买吗?保本保息"
        bundle = {"checks": [{"key": "talk:x", "title": title, "md": "# 卡"}],
                  "meta": {"check_date": "2026-12-22"}}
        written = kb_adapters.sync_markdown({"name": "本地库", "path": str(tmp_path / "kb")}, bundle)
        assert len(written) == 1 and os.path.isfile(written[0])
        assert kb_render.safe_filename(title) in written[0]


# ================================================================ 8. W06

def test_w06_does_not_flag_neutral_dividend_terms():
    assert "提及返佣/好处费" not in [h["话术"] for h in
                                     ta.analyze("这款分红险的年度分红怎么计算？")["findings"]]
    assert "提及返佣/好处费" not in [h["话术"] for h in
                                     ta.analyze("合同写的是分红险，犹豫期15天")["findings"]]
    for text in ("买了给你返佣", "私下给你分红返利", "有回扣"):
        assert "提及返佣/好处费" in [h["话术"] for h in ta.analyze(text)["findings"]]
    assert {k: ta.RULE_STATS[k] for k in ("total", "red", "warn")} == \
           {"total": 27, "red": 15, "warn": 12}


# ================================================================ 9. 语音会话

class TestVoiceCommitments:
    def test_wmp_verification_is_archived(self, db):
        ex = vi.DefaultExecutor(db_path=db)
        assert "格式正确" in ex.wmp("Z7002824000062")
        row = check_store.latest_check(code="Z7002824000062", kind="wmp", db_path=db)
        assert row and row["name"] == ""

    def test_demo_mode_still_does_not_store(self, db):
        vi.DefaultExecutor(demo=True, db_path=db).wmp("Z7002824000062")
        assert check_store.stats(db_path=db)["total_checks"] == 0

    def test_session_passes_measured_risk_to_checkup(self):
        calls = []
        ex = vi.DefaultExecutor(demo=True)
        ex.checkup = lambda code, risk=None: calls.append((code, risk)) or "体检完成"
        session = vi.VoiceSession(listener=type("L", (), {"listen": lambda self, prompt="": "2"})(),
                                  executor=ex)
        assert "R2" in session.execute(vi.Command("profile"))
        session.execute(vi.Command("checkup", code="005827"))
        assert calls == [("005827", "R2")]


# ================================================================ 10. MOC

def test_write_moc_only_is_not_a_dead_command(tmp_path, db):
    kb_dir = tmp_path / "kb"
    kb_dir.mkdir()
    assert kb_sync.add_target("本地库", "markdown", path=str(kb_dir))["success"]
    check_store.save_check({"kind": "wmp", "code": "Z1000123456789",
                            "name": "某银行理财", "verdict": "🟡 待核验",
                            "findings": []}, db_path=db)
    r = kb_sync.sync(what=["moc"], db_path=db)
    assert r["success"] is True, r
    assert r["checks"] == 0
    assert (kb_dir / "理财查验档案MOC.md").is_file()


# ================================================================ 版本链

def test_version_chain_is_2_6_0():
    skill = open(os.path.join(ROOT, "SKILL.md"), encoding="utf-8").read()
    ver = re.search(r"^version:\s*([0-9.]+)", skill, re.M).group(1)
    assert ver == "2.6.0" == M.SERVER_VERSION
    assert json.load(open(os.path.join(ROOT, "_meta.json"), encoding="utf-8"))["version"] == ver
    assert "licai-guardian v2.6" in open(
        os.path.join(ROOT, "scripts", "__init__.py"), encoding="utf-8").read()
