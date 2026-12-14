# -*- coding: utf-8 -*-
"""v2.0.0 新功能回归测试（全离线，无网络/无音频设备）。

覆盖：
1. talk_analyzer 话术红旗规则引擎（红线/误导/数字嗅探/品类线索/报告渲染）
2. product_router 全品类路由（关键词路由/编码路由/未知兜底/规则表完整性）
3. voice_interface 归一化/中文数字/代码提取/意图优先级/引述切分
4. voice_interface 执行器离线动作 + 会话循环（fake speaker/listener 注入）
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import product_router as pr  # noqa: E402
import talk_analyzer as ta  # noqa: E402
import voice_interface as vi  # noqa: E402


# ================================================================ talk_analyzer

def test_talk_red_line_baoben():
    res = ta.analyze("经理说这个保本保息，稳赚不赔")
    assert "🔴" in res["verdict"]
    assert any(h["id"] == "R01" for h in res["findings"])


def test_talk_red_line_personal_account():
    res = ta.analyze("你先把钱转到我的账户，我帮你操作")
    assert any(h["id"] == "R04" and h["级别"] == "red" for h in res["findings"])


def test_talk_unlock_fee_is_red():
    # W10 编号但级别必须是 red（收网阶段）
    res = ta.analyze("先交保证金才能提现")
    hit = [h for h in res["findings"] if h["id"] == "W10"]
    assert hit and hit[0]["级别"] == "red"


def test_talk_warn_performance_benchmark():
    res = ta.analyze("业绩比较基准就是你能拿到的收益")
    assert "🟡" in res["verdict"]
    assert any(h["id"] == "W01" for h in res["findings"])


def test_talk_rate_sniffer_levels():
    assert any(h["id"] == "RATE" and h["级别"] == "red"
               for h in ta.analyze("锁定年化 12%")["findings"])
    assert any(h["id"] == "RATE" and h["级别"] == "warn"
               for h in ta.analyze("稳赚 6.5%")["findings"])
    # 5% 低于 6% 阈值，不触发数字嗅探
    assert not any(h["id"] == "RATE" for h in ta.analyze("承诺 5%")["findings"])


def test_talk_clean_text_and_empty():
    res = ta.analyze("这只基金近三年最大回撤 18%，规模 50 亿")
    assert res["verdict"].startswith("✅") and not res["findings"]
    assert "未提供" in ta.analyze("")["verdict"]


def test_talk_category_hints():
    res = ta.analyze("这个年金保险比存款利息高")
    assert "保险" in res["品类线索"]


def test_talk_render_md():
    md = ta.render_md(ta.analyze("内部消息，今天最后一天额度"))
    assert "销售话术红旗分析报告" in md
    assert "| 级别 |" in md
    assert "买前必问 3 句" in md


# ================================================================ product_router

def test_route_by_keyword():
    assert pr.route("平安鑫享分红险")["name"] == "保险"
    assert pr.route("某银行固收+理财")["name"] == "银行理财"
    assert pr.route("个人养老金目标日期基金")["name"] == "养老理财/养老目标基金"


def test_route_by_code():
    assert pr.route("Z7002824000062")["name"] == "银行理财"
    assert pr.route("005827")["name"] == "公募基金"
    assert "路由说明" in pr.route("Z7002824000062")


def test_route_unknown_is_redflag():
    res = pr.route("某某神秘高收益计划")
    assert res["name"] == "未能识别"
    assert "红旗" in res["threshold"]


def test_categories_table_complete():
    assert len(pr.CATEGORIES) == 11
    names = [c["name"] for c in pr.CATEGORIES]
    assert len(set(names)) == 11
    for c in pr.CATEGORIES:
        for key in ("match", "intro", "threshold", "check", "entry", "commands", "warn"):
            assert c.get(key), (c["name"], key)
        assert c["check"], c["name"]


def test_route_render():
    out = pr.render(pr.route("黄金积存金"))
    assert "黄金/贵金属" in out
    assert "官方核验入口" in out


# ================================================================ voice_interface 解析

def test_normalize_fullwidth_and_punct():
    assert vi.normalize_text("体检００５８２７！") == "体检005827"
    assert vi.normalize_text("  你好，世界。 ") == "你好 世界"


def test_cn_digits_to_arabic():
    assert vi.cn_digits_to_arabic("零零五八二七") == "005827"
    assert vi.cn_digits_to_arabic("幺两三四") == "1234"


def test_extract_fund_code_digit_guard():
    assert vi.extract_fund_code("体检零零五八二七") == "005827"
    assert vi.extract_fund_code("查一下 005827 基金") == "005827"
    assert vi.extract_fund_code("1234567 不是代码") is None  # 7 连数字守卫拒绝
    assert vi.extract_fund_code("没有代码") is None


def test_extract_wmp_code():
    assert vi.extract_wmp_code("编码是z7002824000062") == "Z7002824000062"
    assert vi.extract_wmp_code("Z700282400006 少一位") is None


def test_parse_priority_quit_help_profile():
    assert vi.parse_command("退出").action == "quit"
    assert vi.parse_command("你会什么").action == "help"
    assert vi.parse_command("我想做风险测评").action == "profile"


def test_parse_priority_code_over_talk():
    # 有 6 位代码时先走体检/背调（代码是更明确的指令）
    assert vi.parse_command("体检 005827").action == "checkup"
    assert vi.parse_command("查经理 005827").action == "manager"
    assert vi.parse_command("核验 Z7002824000062").action == "wmp"
    assert vi.parse_command("核验 Z7002824000062").code == "Z7002824000062"


def test_parse_talk_beats_route():
    # 「经理说：这个产品…」是待分析的话术，不能被「这个产品」路由抢走
    cmd = vi.parse_command("经理说：这个产品保本保息，稳赚不赔")
    assert cmd.action == "talk"
    assert cmd.talk_text.startswith("这个产品保本保息")


def test_parse_route_without_talk():
    cmd = vi.parse_command("平安鑫享分红险这个产品能买吗")
    assert cmd.action == "route"
    assert "平安鑫享分红险" in (cmd.query or "")


def test_parse_talk_fallback_quote():
    # 无 TALK_WORDS 触发词但出现引述句式 → 兜底话术分析
    cmd = vi.parse_command("他刚才跟我说，跟着老师买稳赚")
    assert cmd.action == "talk"
    assert cmd.talk_text


def test_parse_unknown():
    assert vi.parse_command("今天天气不错").action == "unknown"
    assert vi.parse_command("").action == "unknown"


# ================================================================ 执行器（离线动作）

def test_executor_talk_hit_and_guide():
    ex = vi.DefaultExecutor()
    out = ex.talk("经理说这个保本保息，稳赚不赔")
    assert "命中" in out and "下一步" in out
    assert "原话" in ex.talk("   ")  # 空输入给出引导


def test_executor_route_and_wmp():
    ex = vi.DefaultExecutor()
    assert "保险" in ex.route("平安鑫享分红险")
    assert "红旗" in ex.route("神秘高息计划")
    assert "未能识别" not in ex.route("平安鑫享分红险")
    assert "中国理财网" in ex.wmp("Z7002824000062")
    assert "格式不对" in ex.wmp("Z123")
    assert "引导" in ex.route("") or "告诉我" in ex.route("")


def test_executor_checkup_with_fake_scan(monkeypatch):
    """体检接线：redflag_scan.scan 返回 dict（findings 在键里），不是裸列表。"""
    import types
    fake = types.ModuleType("redflag_scan")
    fake.RED, fake.WARN = "red", "warn"
    fake.scan = lambda code, risk=None: {"findings": [
        ("red", "规模迷你（0.30 亿）", "清盘风险"),
        ("warn", "规模偏小", "注意"),
        ("ok", "经理资历完整", "好")]}
    monkeypatch.setitem(sys.modules, "redflag_scan", fake)
    out = vi.DefaultExecutor().checkup("000001")
    assert "红灯 1 条" in out and "规模迷你" in out and "建议先别买" in out


def test_executor_checkup_network_error(monkeypatch):
    import types
    fake = types.ModuleType("redflag_scan")
    def _boom(code, risk=None):
        raise OSError("网络不可用")
    fake.scan = _boom
    monkeypatch.setitem(sys.modules, "redflag_scan", fake)
    assert "体检失败" in vi.DefaultExecutor().checkup("000001")


def test_executor_demo_no_network():
    ex = vi.DefaultExecutor(demo=True)
    assert "不联网" in ex.checkup("005827")
    assert "不联网" in ex.manager("005827")
    assert ex.profile()  # 离线引导恒可用


# ================================================================ 会话（fake 注入）

class _FakeSpeaker:
    def __init__(self):
        self.said = []
        self.last_used = None

    def say(self, text):
        self.said.append(text)


class _FakeListener:
    def __init__(self, lines):
        self.lines = list(lines)

    def listen(self, prompt=""):
        return self.lines.pop(0) if self.lines else "退出"


def test_session_run_once_and_quit():
    sp = _FakeSpeaker()
    session = vi.VoiceSession(speaker=sp, executor=vi.DefaultExecutor(demo=True))
    reply = session.run_once("经理说保本保息")
    assert reply and sp.said[-1] == reply
    assert session.run_once("退出") is None


def test_session_loop_ends_on_quit():
    sp = _FakeSpeaker()
    session = vi.VoiceSession(speaker=sp, listener=_FakeListener(["帮助", "退出"]),
                              executor=vi.DefaultExecutor(demo=True))
    session.run()
    joined = "\n".join(sp.said)
    assert "理财防坑顾问已就绪" in joined
    assert vi.HELP_TEXT in joined
    assert "再见" in sp.said[-1]


def test_session_unknown_guides():
    session = vi.VoiceSession(speaker=_FakeSpeaker(), executor=vi.DefaultExecutor())
    assert "没听懂" in session.run_once("嗯嗯啊啊")


def test_speaker_off_and_fallback(monkeypatch):
    sp = vi.Speaker(engine="off")
    sp.say("测试")
    assert sp.last_used == "off"

    def _boom(text):
        raise RuntimeError("no sapi")

    sp2 = vi.Speaker(engine="sapi")
    monkeypatch.setattr(vi, "sapi_speak", _boom)
    sp2.say("测试降级")
    assert sp2.last_used == "print"


def test_listener_text_fallback(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt="": "打字输入")
    li = vi.Listener(engine="text")
    assert li.listen() == "打字输入"
    assert li.last_used == "text"


# ================================================================ 版本一致性

def test_version_200():
    """版本一致性：版本号以 SKILL.md 前置元数据为准，测试里不写死版本。

    （细项对账在 test_delivery_guard.test_version_chain，这里只保证三件套互相对得上。）
    """
    skill = open(os.path.join(ROOT, "SKILL.md"), encoding="utf-8").read()
    ver = re.search(r"^version:\s*([0-9.]+)", skill, re.M).group(1)
    meta_text = open(os.path.join(ROOT, "_meta.json"), encoding="utf-8").read()
    assert json.loads(meta_text).get("version") == ver, "_meta.json 版本与 SKILL.md 不一致"
    readme = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
    assert ver in readme, "README 缺少版本 %s 的记录" % ver
