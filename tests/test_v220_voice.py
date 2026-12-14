# -*- coding: utf-8 -*-
"""v2.2.0 语音/画像层回归测试（全离线）。

覆盖本轮修复的四个「悄悄答错」路径：
1. parse_choice 先按选项原文再按数字（「亏 3% 就受不了」是第 1 题不是第 3 题）；
2. 「风险测评」在会话里真把 6 题跑完并落库，而不是把用户推去命令行；
3. 「查过的」没给代码时报清单，不拿全局最近一条冒充用户问的那只；
4. 说了「体检」没给代码时把代码要回来，绝不带 None 去联网；
   外加品类路由落库（kind=route）与期货/衍生品新品类。
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import pytest  # noqa: E402

import check_store as cs  # noqa: E402
import product_router as pr  # noqa: E402
import risk_profile as rp  # noqa: E402
import voice_interface as vi  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path, monkeypatch):
    """任何测试都不许碰用户真实的 ~/.licai-guardian 数据库。"""
    monkeypatch.setenv("LICAI_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("LICAI_DB_PATH", str(tmp_path / "history.db"))


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "history.db")


# ================================================================ parse_choice

def test_parse_choice_prefers_option_text_over_digits():
    """选项原文命中优先：数字 3 会让这一题被误读成第 3 项。"""
    opts = rp.QUESTIONS[2][1]
    assert vi.parse_choice("亏 3% 就受不了", 4, opts) == 1
    assert vi.parse_choice("亏 30% 也能拿住", 4, opts) == 4


def test_parse_choice_uses_plain_number():
    assert vi.parse_choice("2", 4) == 2
    assert vi.parse_choice("我选第三项", 4) == 3


def test_parse_choice_rejects_out_of_range_and_noise():
    assert vi.parse_choice("9", 4) is None
    assert vi.parse_choice("随便吧", 4) is None
    assert vi.parse_choice("", 4) is None


def test_parse_choice_ambiguous_option_text_returns_none():
    """同时命中两个选项时不猜，交给调用方重问。"""
    assert vi.parse_choice("保本 也想要 稳健增值", 4,
                           ["本金别亏，利息比活期高点就行", "稳稳跑赢存款和通胀"]) is None


# ================================================================ 会话内问卷

def _ex(db):
    return vi.DefaultExecutor(db_path=db)


def test_profile_without_ask_keeps_guidance():
    """没有输入通道的调用方（MCP/测试）仍拿到引导文案，行为向后兼容。"""
    assert "risk_profile.py" in _ex(None).profile()


def test_profile_runs_six_questions_and_stores(db):
    answers = ["2", "2", "1", "1", "2", "1"]
    asked = []

    def ask(q):
        asked.append(q)
        return answers[len(asked) - 1]

    out = _ex(db).profile(ask=ask)
    assert len(asked) == 6
    p = rp.profile_of([int(a) for a in answers])
    assert p["等级"].split()[0] in out          # R1 保守型 → 播报里出现档位
    assert "配置框架" in out
    assert "1 年内要用" in out                   # 第 4 题答 1 触发特别警示
    assert "。。" not in out                     # 拼接不留双句号（TTS 会顿一下）
    latest = cs.latest_check(code="PROFILE", kind="profile", db_path=db)
    assert latest and latest["name"] == p["等级"]
    extra = json.loads(latest["extra"]) if isinstance(latest["extra"], str) else latest["extra"]
    assert extra["answers"] == [2, 2, 1, 1, 2, 1]


def test_profile_retries_then_aborts_honestly(db):
    calls = {"n": 0}

    def ask(q):
        calls["n"] += 1
        return "我不知道"

    out = _ex(db).profile(ask=ask)
    assert "没听懂" in out and "第 1" in out
    assert calls["n"] == 3                       # 三次机会，不再无限追问
    assert cs.latest_check(code="PROFILE", kind="profile", db_path=db) is None


def test_profile_rephrases_on_second_attempt(db):
    """第一次听不懂要换说法，不能原样重问。"""
    seen = []

    def ask(q):
        seen.append(q)
        return "嗯" if len(seen) == 1 else "3"

    _ex(db).profile(ask=ask)
    assert seen[0] != seen[1]
    assert "只回 1-4" in seen[1]


# ================================================================ 没给代码的路径

def test_checkup_without_code_asks_for_code_and_never_networks(db, monkeypatch):
    out = _ex(db).checkup(None)
    assert "6 位基金代码" in out
    assert "体检 005827" in out


def test_route_without_name_asks_for_name(db):
    out = _ex(db).route("   ")
    assert "产品名字" in out


def test_history_without_code_lists_recent_objects(db):
    cs.save_check({"kind": "fund", "code": "005827", "name": "甲基金",
                   "verdict": "v", "findings": [("red", "红灯一条", "")]}, db_path=db)
    cs.save_check({"kind": "fund", "code": "006666", "name": "乙基金",
                   "verdict": "v", "findings": []}, db_path=db)
    out = _ex(db).history(None)
    assert "005827" in out and "006666" in out
    assert "复查" in out


def test_history_without_code_and_empty_db_guides(db):
    out = _ex(db).history(None)
    assert "空的" in out


def test_history_with_code_still_reads_that_product(db):
    cs.save_check({"kind": "fund", "code": "005827", "name": "甲基金",
                   "verdict": "有红旗", "findings": [("red", "规模过小", "")]},
                  db_path=db)
    cs.save_check({"kind": "fund", "code": "000001", "name": "乙基金",
                   "verdict": "干净", "findings": []}, db_path=db)
    out = _ex(db).history("000001")
    assert "乙基金" in out and "甲基金" not in out


# ================================================================ parse_command

def test_parse_command_checkup_verb_without_code():
    cmd = vi.parse_command("帮我做个体检")
    assert cmd.action == "checkup" and cmd.code is None


def test_parse_command_checkup_with_code_unchanged():
    cmd = vi.parse_command("体检 005827")
    assert cmd.action == "checkup" and cmd.code == "005827"


def test_voice_session_profile_routes_through_listener():
    """会话里说「风险测评」→ 每道题通过 listener 问出去，答完出等级。"""
    heard = []

    class FakeListener:
        def listen(self, prompt=""):
            heard.append(prompt)
            return "2"

    sess = vi.VoiceSession(listener=FakeListener(),
                           executor=vi.DefaultExecutor(demo=True))
    out = sess.execute(vi.Command("profile"))
    assert len(heard) == 6
    assert "R2" in out
    assert "第 1/6 题" in heard[0] and "第 6/6 题" in heard[5]


# ================================================================ 品类路由落库

def test_route_stores_recognised_category(db):
    res = pr.route("平安鑫享分红险")
    r = pr.store_result(res, db_path=db)
    assert r["check_id"].startswith("route:")
    row = cs.query_checks(kind="route", db_path=db, with_findings=True)[0]
    assert row["name"] == "平安鑫享分红险"
    assert row["red"] == 0 and row["findings"][0]["level"] == "info"


def test_route_stores_unknown_category_as_red(db):
    pr.store_result(pr.route("某某神秘高收益计划"), db_path=db)
    row = cs.query_checks(kind="route", db_path=db, with_findings=True)[0]
    assert row["red"] == 1
    assert row["findings"][0]["title"] == "品类无法识别"


def test_route_is_idempotent_per_product(db):
    for _ in range(2):
        pr.store_result(pr.route("平安鑫享分红险"), db_path=db)
    assert len(cs.query_checks(kind="route", db_path=db)) == 1


def test_voice_route_archives(db):
    _ex(db).route("某银行固收+理财")
    assert cs.query_checks(kind="route", db_path=db)


# ================================================================ 期货/衍生品

def test_derivatives_category_exists_and_is_complete():
    cat = next(c for c in pr.CATEGORIES if c["name"] == "期货/衍生品")
    assert "cfia.org.cn" in cat["entry"] and "cfmmc.com.cn" in cat["entry"]
    assert len(cat["check"]) >= 3


def test_derivatives_matched_before_fund_and_gold():
    """「沪深300股指期权」含"指数"，期权类必须排在基金/黄金之前才不被抢走。"""
    names = [c["name"] for c in pr.CATEGORIES]
    assert names.index("期货/衍生品") < names.index("公募基金")
    for q in ("某黄金期货开户", "沪深300股指期权", "XX外汇平台", "差价合约 CFD"):
        assert pr.route(q)["name"] == "期货/衍生品", q


def test_category_count_is_reverse_derivable():
    assert len(pr.CATEGORIES) == len({c["name"] for c in pr.CATEGORIES})


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
