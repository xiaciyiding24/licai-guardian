# -*- coding: utf-8 -*-
"""v2.2 话术红旗规则库升级的回归闸门。

三件事：
  1. 每条规则都要被自己的正例命中（正则退化不会被发现，只能靠样本钉住）；
  2. 白话样本必须干净（红线规则越写越长，误报比漏报更伤信任）；
  3. references/talk-rules.md 与 TALK_RULES 同源对账（ID 集合 + 文档写的条数）。
"""
import os
import re
import sys

import pytest

sys.dont_write_bytecode = True
_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, os.path.join(_ROOT, "scripts"))

import talk_analyzer as ta  # noqa: E402

REF_MD = os.path.join(_ROOT, "references", "talk-rules.md")

# 每条规则一句"销售原话"正例；缺失即视为该规则无法被验证。
POSITIVE_CASES = {
    "R01": "这个保本保息，绝对不亏的",
    "R02": "我有内部渠道，别人买不到",
    "R03": "我们群里老师带单，跟着我操作就行",
    "R04": "你先转给我，我帮你办",
    "R05": "下载这个APP，点链接充值就可以入金",
    "R06": "今天最后一天额度，再不买就没了",
    "R07": "这是原始股，上市前份额内部认购一股两块八",
    "R08": "推荐你玩USDT稳定币理财，还有矿机托管",
    "R09": "这是国家扶持的重点项目，银保监会备案过的",
    "R10": "借你银行卡走个账刷下流水，给你五百块",
    "R11": "我们是官方清退平台，先缴两成税款才能回款",
    "R12": "投资养老社区床位，每年返12%本息还能免费住",
    "R13": "消费全返，买多少返多少，躺着赚钱",
    "R14": "拉两个人进来，返你三层佣金",
    "W01": "业绩比较基准4%就是说收益等于4%",
    "W02": "过去每年都赚，从来没亏过",
    "W03": "风险测评你照着我说的前三条选就行",
    "W04": "双录太麻烦了就不录了，签了字就行",
    "W05": "这个就当存款买，跟存款一样的",
    "W06": "这单我给你返一点佣金，算好处费",
    "W07": "新基金现在认购最划算，一块钱净值便宜",
    "W08": "私募没有门槛的，帮你凑单拼一个",
    "W09": "这个平台100倍杠杆做外盘伦敦金",
    "W10": "系统正在维护，先交保证金才能提现",
    "W11": "我们这款荐股软件AI操盘，量化跟单",
    "W12": "这笔钱用你亲戚名字代持，帮你拆分买",
    "W13": "先领个免费体验金小额试一下水",
}

# 真实但合规的销售表述；任何一条被命中都是误报。
CLEAN_SAMPLES = [
    "这只沪深300指数基金管理费0.15%，近三年跟踪误差都很小",
    "增额终身寿的现金价值是写进合同的，保证利率2.0%，演示部分按监管口径分三档",
    "这款银行理财是R2风险，业绩比较基准2.9%，不代表实际收益，历史净值在这里",
    "您的风险测评结果是C3，这只产品风险等级R3，可以适当参与",
    "按监管要求我们先做双录，请您对着镜头确认以上信息",
    "这只基金最坏的季度回撤8%，同类平均是5%，我把曲线指给您看",
    "这只新基金还在建仓期，没有历史业绩，建议等成立满三年再考虑",
    "您这笔是普通申购，收款方是本公司在XX银行的募集结算资金专用账户",
]


def _ids_in_doc():
    with open(REF_MD, encoding="utf-8") as fp:
        text = fp.read()
    found = set()
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if not cells:
            continue
        m = re.match(r"^([RW]\d{2})\*?$", cells[0])
        if m:
            found.add(m.group(1))
    return text, found


def test_rule_count_matches_stats():
    assert ta.RULE_STATS["total"] == len(ta.TALK_RULES) == 27
    assert ta.RULE_STATS["red"] == 15          # R01–R14 + W10
    assert ta.RULE_STATS["warn"] == 12


def test_rule_ids_unique():
    ids = [r[0] for r in ta.TALK_RULES]
    assert len(ids) == len(set(ids)), "规则 ID 重复会让文档对账失效"


def test_every_rule_has_positive_case():
    missing = [r[0] for r in ta.TALK_RULES if r[0] not in POSITIVE_CASES]
    assert not missing, "新规则必须配一句正例，否则正则退化无人察觉：%s" % missing


@pytest.mark.parametrize("rid", sorted(POSITIVE_CASES))
def test_rule_fires_on_positive_case(rid):
    hits = ta.analyze(POSITIVE_CASES[rid])["findings"]
    assert rid in [h["id"] for h in hits], "%r 未命中：%s" % (rid, POSITIVE_CASES[rid])


def test_red_and_warn_levels_are_respected():
    level_of = {r[0]: r[2] for r in ta.TALK_RULES}
    for rid, sample in POSITIVE_CASES.items():
        hit = next((h for h in ta.analyze(sample)["findings"] if h["id"] == rid), None)
        assert hit is not None
        assert hit["级别"] == level_of[rid]


@pytest.mark.parametrize("sample", CLEAN_SAMPLES)
def test_clean_samples_do_not_trigger_anything(sample):
    res = ta.analyze(sample)
    assert res["findings"] == [], "误报：%s → %s" % (
        sample, [(h["id"], h["命中"]) for h in res["findings"]])
    assert res["verdict"].startswith("✅")


def test_verdict_prefers_red_line():
    res = ta.analyze("业绩比较基准4%就是说收益等于4%，另外这个保本保息绝对不亏")
    assert res["verdict"].startswith("🔴")
    assert res["findings"][0]["级别"] == "red", "红线必须排在误导之前"


def test_rate_sniffer_levels():
    assert ta.analyze("稳赚 9%")["verdict"].startswith("🔴")
    assert ta.analyze("锁定 6.5%")["verdict"].startswith("🟡")
    assert not any(h["id"] == "RATE" for h in ta.analyze("业绩比较基准 5.0%")["findings"])


def test_doc_and_engine_are_same_source():
    _text, doc_ids = _ids_in_doc()
    engine_ids = set(ta.RULE_STATS["ids"])
    assert doc_ids == engine_ids, "文档与引擎规则不同源：缺 %s / 多 %s" % (
        sorted(engine_ids - doc_ids), sorted(doc_ids - engine_ids))


def test_doc_declared_counts_are_true():
    text, _doc_ids = _ids_in_doc()
    m = re.search(r"规则规模：\*\*(\d+)\s*条\*\*", text)
    assert m, "文档未声明规则规模"
    assert int(m.group(1)) == len(ta.TALK_RULES), (
        "文档写 %s 条，引擎实际 %d 条" % (m.group(1), len(ta.TALK_RULES)))
    assert ("R01–R%d" % 14) in text or "R01–R14" in text


def test_category_hints_cover_new_scam_domains():
    names = {n for n, _ in ta.CATEGORY_HINTS}
    assert {"股权/原始股", "数字资产/虚拟货币", "养老/消费返利"} <= names
    res = ta.analyze("这是原始股项目，上市前内部认购")
    assert "股权/原始股" in res["品类线索"]


def test_new_rule_actions_are_actionable():
    """新规则不能只写'很危险'，必须给'下一步'动作与可核验入口。"""
    for rid, pattern, level, label, meaning, action in ta.TALK_RULES:
        if rid not in POSITIVE_CASES:
            continue
        assert len(action) >= 10, "%s 的下一步动作太笼统" % rid
        assert len(meaning) >= 15, "%s 的实际含义没有解释清楚" % rid


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
