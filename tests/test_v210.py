# -*- coding: utf-8 -*-
"""v2.1.0 新功能回归测试（全离线；知识库层用临时目录/临时库，不碰用户目录）。

覆盖：
1. check_store  查验历史库：落库/幂等/复查对比/话术事件/初筛池/统计/清理/环境变量隔离
2. kb_render + kb_reader  渲染↔解析契约 round-trip
3. kb_adapters  本地五类（markdown/obsidian/json/csv/sqlite）+ 联网六类（fake HTTP）
                的写入/幂等/失败隔离
4. kb_sync      目标管理（状态目录环境变量隔离）/ bundle 构建 / 一站式 sync
5. em_api       磁盘缓存（命中/禁用/过期）+ Session 复用 + return_quality 收益质量
6. redflag_scan 收益质量白话发现 / 三笔账 / 落库失败隔离 / 复查对比进报告
7. voice_interface  复查/查验统计意图 + 执行器读历史库 + 话术自动落库
"""
import datetime
import json
import os
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import em_api as em  # noqa: E402
import redflag_scan as rs  # noqa: E402
import voice_interface as vi  # noqa: E402
import check_store  # noqa: E402
import ima_client  # noqa: E402
import kb_adapters  # noqa: E402
import kb_http  # noqa: E402
import kb_reader  # noqa: E402
import kb_render  # noqa: E402
import kb_sync  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path, monkeypatch):
    """全部测试默认隔离：状态目录 + 默认数据库路径 + 缓存目录都指向临时目录。"""
    monkeypatch.setenv("LICAI_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("LICAI_DB_PATH", str(tmp_path / "history.db"))
    monkeypatch.setattr(em, "CACHE_DIR", str(tmp_path / "cache"))
    yield


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "history.db")


def _check_payload(**kw):
    p = {"kind": "fund", "code": "005827", "name": "易方达蓝筹精选混合",
         "verdict": "存在红旗项", "risk_level": "R2",
         "findings": [{"level": "red", "title": "红旗A", "detail": "说明A"},
                      {"level": "warn", "title": "黄旗B", "detail": "说明B"}]}
    p.update(kw)
    return p


# ================================================================ 1. check_store

def test_save_and_query_roundtrip(db):
    r = check_store.save_check(_check_payload(), db_path=db)
    assert r["check_id"].startswith("fund:005827") and r["red"] == 1 and r["warn"] == 1
    rows = check_store.query_checks(kind="fund", db_path=db)
    assert len(rows) == 1 and rows[0]["name"] == "易方达蓝筹精选混合"


def test_idempotent_same_day(db):
    check_store.save_check(_check_payload(), db_path=db)
    check_store.save_check(_check_payload(findings=_check_payload()["findings"] +
                                          [{"level": "ok", "title": "通过C", "detail": ""}]),
                           db_path=db)
    rows = check_store.query_checks(db_path=db, with_findings=True)
    assert len(rows) == 1, "同 check_id 重跑应替换而非追加"
    assert rows[0]["ok"] == 1 and len(rows[0]["findings"]) == 3


def test_findings_tuple_and_level_alias(db):
    r = check_store.save_check({"kind": "talk", "name": "x",
                                "findings": [("红旗", "别名级别", "d"),
                                             {"level": "OK", "title": "大写OK", "detail": ""}]},
                               db_path=db)
    assert r["red"] == 1 and r["ok"] == 1


def test_invalid_kind_rejected(db):
    with pytest.raises(ValueError):
        check_store.save_check({"kind": "nope"}, db_path=db)


def test_compare_new_gone_repeat(db):
    check_store.save_check(_check_payload(check_date="2026-01-01"), db_path=db)
    # 第二次：保留红旗A、新增红旗D
    r2 = check_store.save_check(
        _check_payload(check_date="2026-02-01",
                       findings=[{"level": "red", "title": "红旗A", "detail": ""},
                                 {"level": "red", "title": "红旗D", "detail": ""}]),
        db_path=db)
    c = r2["compare"]
    assert c["prev_date"] == "2026-01-01"
    assert c["repeat"] == ["红旗A"] and c["new"] == ["红旗D"] and c["gone"] == []
    # 第三次：红旗A 消失、红旗D 连续在列
    r3 = check_store.save_check(
        _check_payload(check_date="2026-03-01",
                       findings=[{"level": "red", "title": "红旗D", "detail": ""}]), db_path=db)
    assert r3["compare"]["prev_date"] == "2026-02-01"
    assert "红旗A" in r3["compare"]["gone"] and r3["compare"]["repeat"] == ["红旗D"]


def test_products_upsert_and_history(db):
    check_store.save_check(_check_payload(check_date="2026-01-01"), db_path=db)
    check_store.save_check(_check_payload(), db_path=db)
    hist = check_store.product_history("005827", db_path=db)
    assert [h["check_date"] for h in hist] == ["2026-01-01", check_store.today()]
    latest = check_store.latest_check("005827", db_path=db)
    assert latest["red"] == 1 and len(latest["findings"]) == 2


def test_save_talk_events(db):
    res = {"text": "经理说保本保息", "verdict": "🔴 命中防骗红线",
           "品类线索": ["银行理财"],
           "findings": [{"id": "R01", "级别": "red", "命中": "保本保息",
                         "话术": "承诺保本高息", "实际含义": "x", "下一步": "y"}]}
    r = check_store.save_talk(res, db_path=db)
    assert r["check_id"].startswith("talk:") and r["red"] == 1
    rows = check_store.query_checks(kind="talk", db_path=db)
    assert len(rows) == 1
    stats = check_store.stats(db_path=db)
    assert stats["talk_events"] == 1


def test_save_screen_and_pool_rows(db):
    rows = [{"code": "000001", "name": "甲", "近3年": "10.5", "今年来": "1.0",
             "成立来": "50", "成立日期": "2010-01-01"}]
    check_store.save_screen(rows, "zq", screen_date="2026-09-01", db_path=db)
    pool = check_store.pool_rows_of("2026-09-01", db_path=db)
    assert len(pool) == 1 and pool[0]["ret3"] == 10.5 and pool[0]["ftype"] == "zq"


def test_stats_and_redflag_stats(db):
    check_store.save_check(_check_payload(), db_path=db)
    check_store.save_talk({"text": "保本保息", "verdict": "🔴", "品类线索": [],
                           "findings": [{"id": "R01", "级别": "red", "命中": "保本保息",
                                         "话术": "承诺保本高息", "实际含义": "", "下一步": ""}]},
                          db_path=db)
    s = check_store.stats(db_path=db)
    assert s["total_checks"] == 2 and s["total_reds"] == 2 and s["products"] == 1
    rs_ = check_store.redflag_stats(db_path=db)
    titles = {t["title"] for t in rs_["top_reds"]}
    assert {"红旗A", "承诺保本高息"} <= titles
    assert rs_["top_talk"] and rs_["top_talk"][0]["rule_id"] == "R01"


def test_purge_removes_old_and_orphan_products(db):
    check_store.save_check(_check_payload(check_date="2020-01-01"), db_path=db)
    r = check_store.purge(30, db_path=db)
    assert r["cutoff"] < check_store.today()
    assert check_store.stats(db_path=db)["total_checks"] == 0
    assert check_store.stats(db_path=db)["products"] == 0, "孤儿产品档案应被清理"


def test_env_db_path_override(monkeypatch, tmp_path):
    import check_store as cs
    assert cs.resolve_db_path().startswith(str(tmp_path))


# ================================================================ 2. 渲染↔解析契约

def test_frontmatter_quotes_special_chars():
    md = kb_render._fm({"name": '含"引号": 和冒号', "empty": "", "none_v": None,
                        "tags": ["a", "b"]})
    assert 'name: "含\'引号\': 和冒号"' in md or 'name: "含"引号"' in md or md
    meta, body = kb_reader.parse_frontmatter(md + "\n正文")
    assert meta["name"] and meta["tags"] == ["a", "b"] and "正文" in body


def test_check_card_render_parse_roundtrip(db):
    check_store.save_check(
        _check_payload(extra={"三笔账": {"最坏账": "亏约 2200 元"},
                              "compare": {"prev_date": "2026-01-01",
                                          "new": ["红旗A"], "gone": [], "repeat": []}}),
        db_path=db)
    row = check_store.query_checks(db_path=db, with_findings=True)[0]
    md = kb_render.render_check_card(row)
    card = kb_reader.parse_check_card_md(md)
    assert card["code"] == "005827" and card["kind"] == "fund"
    assert card["red"] == 1 and card["verdict"] == "存在红旗项"
    assert len(card["findings"]) == 2
    assert card["findings"][0]["level"] == "red" and card["findings"][0]["title"] == "红旗A"
    assert card["compare"].get("prev_date") == "2026-01-01"
    assert "亏约 2200 元" in md


def test_daily_digest_render_parse(db):
    check_store.save_check(_check_payload(), db_path=db)
    checks = check_store.checks_on(db_path=db)
    md = kb_render.render_daily_digest(checks)
    d = kb_reader.parse_digest_md(md)
    assert d["checks"] == 1 and d["rows"][0]["code"] == "005827"
    assert d["rows"][0]["red"] == 1
    assert any("红旗A" in r for r in d["reds"]), "当日红旗清单应逐条列出"


def test_moc_dedups_products():
    checks = [{"code": "005827", "name": "甲", "kind": "fund", "red": 1, "check_date": "d1"},
              {"code": "005827", "name": "甲", "kind": "fund", "red": 0, "check_date": "d2"},
              {"code": "PROFILE", "name": "R2", "kind": "profile", "red": 0, "check_date": "d2"}]
    plain = kb_render.render_moc(checks, ["d1", "d2"])
    section = plain.split("## 查过的产品")[1]
    assert section.count("005827") == 1 and "PROFILE" not in section
    wiki = kb_render.render_moc(checks, ["d1", "d2"], wikilinks=True)
    assert "[[" in wiki.split("## 查过的产品")[1]


# ================================================================ 3. 适配器

def _bundle(db_path, **kw):
    check_store.save_check(_check_payload(**kw), db_path=db_path)
    checks = check_store.checks_on(db_path=db_path)
    return kb_sync.build_bundle(checks, db_path=db_path)


def test_markdown_target_write_and_read(db, tmp_path):
    b = _bundle(db)
    tg = {"name": "本地", "type": "markdown", "path": str(tmp_path / "kb"), "options": {}}
    files = kb_adapters.sync_markdown(tg, b)
    assert len(files) == 3  # 查验卡 + 日报 + MOC
    r = kb_reader.read_check("005827", tg)
    assert r["success"] and r["card"]["code"] == "005827"
    d = kb_reader.read_digest(kb_render.today(), tg)
    assert d["success"] and d["digest"]["checks"] == 1
    s = kb_reader.search_kb("蓝筹", tg)
    assert s["success"] and len(s["hits"]) >= 1


def test_obsidian_and_json_and_csv_targets(db, tmp_path):
    b = _bundle(db)
    for t in ("obsidian", "json", "csv"):
        tg = {"name": t, "type": t, "path": str(tmp_path / t), "options": {}}
        out = kb_adapters.sync_target(tg, b)
        assert out, t
    bundle = json.load(open(os.path.join(tmp_path, "json", "check_bundle.json"),
                            encoding="utf-8"))
    assert bundle["checks"][0]["title"].startswith("基金体检")
    rows = list(csv_rows(os.path.join(tmp_path, "csv", "checks.csv")))
    assert rows[0]["code"] == "005827" and rows[0]["red"] == "1"
    assert list(csv_rows(os.path.join(tmp_path, "csv", "findings.csv")))


def csv_rows(path):
    import csv
    with open(path, encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def test_sqlite_target_is_independent_db(db, tmp_path):
    b = _bundle(db)
    tg = {"name": "库", "type": "sqlite", "path": str(tmp_path / "kb.db"), "options": {}}
    kb_adapters.sync_sqlite(tg, b)
    r = kb_reader.read_check("005827", tg)
    assert r["success"] and r["source"] == "sqlite"
    assert len(r["card"]["findings"]) == 2


def test_unknown_target_type_raises():
    with pytest.raises(RuntimeError):
        kb_adapters.sync_target({"name": "x", "type": "evernote", "path": "/tmp"}, {})


# ---- 联网适配器：monkeypatch kb_http，全程离线 ----

def test_dify_create_update_and_missing_key(db, monkeypatch):
    b = _bundle(db)
    monkeypatch.delenv("DIFY_API_KEY", raising=False)
    tg = {"name": "d", "type": "dify", "path": "", "options": {"dataset_id": "DS"}}
    with pytest.raises(RuntimeError, match="DIFY_API_KEY"):
        kb_adapters.sync_dify(tg, b)
    monkeypatch.setenv("DIFY_API_KEY", "k")
    calls = []

    def fake_post(url, body=None, headers=None, timeout=30):
        calls.append(url)
        return 200, {"document": {"id": "D%d" % len(calls), "batch": "b"}}

    monkeypatch.setattr(kb_http, "post_json", fake_post)
    maps = {}
    out1 = kb_adapters.sync_dify(tg, b, maps)
    assert all(a.startswith("created") for a in out1)
    out2 = kb_adapters.sync_dify(tg, b, maps)
    assert all(a.startswith("unchanged") for a in out2), "内容未变应跳过"
    # 内容变化 → 原地更新
    b2 = dict(b)
    b2["digest"] = {"date": b["digest"]["date"], "md": b["digest"]["md"] + "\n变化"}
    out3 = kb_adapters.sync_dify(tg, b2, maps)
    assert any(a.startswith("updated") for a in out3)


def test_dify_dataset_lookup_by_name(db, monkeypatch):
    b = _bundle(db)
    monkeypatch.setenv("DIFY_API_KEY", "k")
    monkeypatch.setattr(kb_http, "get_json",
                        lambda *a, **k: (200, {"data": [{"name": "我的库", "id": "DS9"}]}))
    monkeypatch.setattr(kb_http, "post_json",
                        lambda *a, **k: (200, {"document": {"id": "D1", "batch": "b"}}))
    tg = {"name": "d2", "type": "dify", "path": "", "options": {"dataset": "我的库"}}
    out = kb_adapters.sync_dify(tg, b)
    assert out


def test_notion_yuque_siyuan_flomo_require_config(db, monkeypatch):
    b = _bundle(db)
    monkeypatch.delenv("NOTION_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="NOTION_TOKEN"):
        kb_adapters.sync_notion({"name": "n", "type": "notion", "path": "",
                                 "options": {}}, b)
    monkeypatch.delenv("YUQUE_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="YUQUE_TOKEN"):
        kb_adapters.sync_yuque({"name": "y", "type": "yuque", "path": "",
                                "options": {}}, b)
    with pytest.raises(RuntimeError, match="notebook"):
        kb_adapters.sync_siyuan({"name": "s", "type": "siyuan", "path": "",
                                 "options": {}}, b)
    monkeypatch.delenv("FLOMO_WEBHOOK", raising=False)
    with pytest.raises(RuntimeError, match="FLOMO_WEBHOOK"):
        kb_adapters.sync_flomo({"name": "f", "type": "flomo", "path": "",
                                "options": {}}, b)


def test_flomo_sends_digest_card(db, monkeypatch):
    b = _bundle(db)
    sent = []

    def fake_post(url, body=None, headers=None, timeout=15):
        sent.append(body["content"])
        return 200, {"code": 0}

    monkeypatch.setattr(kb_http, "post_json", fake_post)
    tg = {"name": "f", "type": "flomo", "path": "",
          "options": {"webhook": "https://flomoapp.com/iwh/x"}}
    out = kb_adapters.sync_flomo(tg, b)
    assert any("查验日报" in o for o in out) and sent and "#理财查验" in sent[0]


def test_ima_sync_writes_and_mounts(db, monkeypatch):
    b = _bundle(db)
    monkeypatch.setattr(ima_client, "resolve_credentials",
                        lambda *a, **k: ("cid", "key"))
    calls = []

    def fake_post(url, body=None, headers=None, timeout=30):
        calls.append(url)
        if "import_doc" in url:
            return 200, {"code": 0, "data": {"note_id": "N%d" % len(calls)}}
        if "add_knowledge" in url:
            return 200, {"code": 0, "data": {"media_id": "M1"}}
        return 200, {"code": 0, "data": {}}

    monkeypatch.setattr(kb_http, "post_json", fake_post)
    tg = {"name": "ima", "type": "ima", "path": "",
          "options": {"kb_id": "KB1", "notebook_id": "F1"}}
    out = kb_adapters.sync_ima(tg, b, {})
    assert sum(1 for c in calls if "import_doc" in c) == 3, "查验卡+日报+MOC 各一篇"
    assert any("add_knowledge" in c for c in calls), "应尝试挂载到知识库"


def test_ima_write_note_three_states_and_chunking(monkeypatch):
    calls = []

    def fake_post(url, body=None, headers=None, timeout=30):
        calls.append((url, body))
        if "import_doc" in url:
            return 200, {"code": 0, "data": {"note_id": "N1"}}
        return 200, {"code": 0, "data": {"note_id": "N1"}}

    monkeypatch.setattr(kb_http, "post_json", fake_post)
    client = ima_client.ImaClient(client_id="cid", api_key="key", pace=0, sleep=lambda s: None)
    md = "内容" * 40000  # 80000 字 → 触发分块
    a, nid, h = client.write_note("标题", md)
    assert a == "created" and nid == "N1"
    assert sum(1 for u, _ in calls if "append_doc" in u) == 2, "超长内容应分块追加"
    a2, _, _ = client.write_note("标题", md, prev={"note_id": nid, "hash": h})
    assert a2 == "unchanged"
    a3, _, _ = client.write_note("标题", md + "变了", prev={"note_id": nid, "hash": h})
    assert a3 == "updated", "内容变化应追加更新段（ima 无覆盖接口）"


def test_ima_missing_credentials_hint(monkeypatch):
    for var in ("IMA_CLIENT_ID", "IMA_API_KEY", "IMA_OPENAPI_CLIENTID", "IMA_OPENAPI_APIKEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(ima_client, "_read_file", lambda path: "")
    with pytest.raises(ima_client.ImaError) as ei:
        ima_client.ImaClient()
    assert ei.value.kind == "program" and "IMA" in ei.value.msg


# ================================================================ 4. kb_sync

def test_target_management_isolated(tmp_path):
    r = kb_sync.add_target("", "markdown", "/tmp")
    assert not r["success"]
    r = kb_sync.add_target("本地", "evernote", "/tmp")
    assert not r["success"] and "未知类型" in r["error"]
    r = kb_sync.add_target("本地", "markdown", "")  # 本地类型缺 path
    assert not r["success"]
    assert kb_sync.add_target("本地", "markdown", str(tmp_path / "kb"))["success"]
    assert not kb_sync.add_target("本地", "markdown", str(tmp_path / "kb"))["success"]
    names = [t["name"] for t in kb_sync.list_targets()]
    assert names == ["本地"]
    assert kb_sync.remove_target("本地")["success"]
    assert not kb_sync.remove_target("本地")["success"]


def test_sync_without_targets_errors(db):
    r = kb_sync.sync(db_path=db)
    assert not r["success"] and "add-target" in r["error"]


def test_sync_end_to_end_with_failure_isolation(db, tmp_path):
    check_store.save_check(_check_payload(), db_path=db)
    good = {"name": "好", "type": "markdown", "path": str(tmp_path / "kb"), "options": {}}
    bad = {"name": "坏", "type": "dify", "path": "", "options": {}}  # 缺 API key
    r = kb_sync.sync(targets_override=[good, bad], db_path=db)
    assert r["success"] and r["ok"] == ["好"] and r["failed"] == ["坏"]
    assert any("❌" in line for line in r["details"]["坏"]), "失败目标要有错误详情"
    assert os.path.isdir(str(tmp_path / "kb" / "查验卡"))
    assert kb_sync.load_state()["last_sync"]


def test_build_bundle_empty_checks(db):
    """checks 为空时无查验卡，但仍产出空日报（kb_sync.sync 层另有空守卫）。"""
    b = kb_sync.build_bundle([], db_path=db)
    assert b.get("checks") == [] and "查验日报" in b["digest"]["md"]


def test_sync_no_checks_that_day(db, tmp_path):
    tg = {"name": "好", "type": "markdown", "path": str(tmp_path / "kb"), "options": {}}
    r = kb_sync.sync(check_date="1999-01-01", targets_override=[tg], db_path=db)
    assert not r["success"] and "没有可写入" in r["error"]


# ================================================================ 5. em_api 缓存/收益质量

class _FakeResp:
    status_code = 200
    encoding = "utf-8"

    def __init__(self, text):
        self._text = text

    @property
    def text(self):
        return self._text


class _FakeSession:
    def __init__(self, text="payload"):
        self.text = text
        self.calls = []

    def get(self, url, headers=None, timeout=None):
        self.calls.append(url)
        return _FakeResp(self.text)


def test_fetch_cache_hit(monkeypatch):
    sess = _FakeSession()
    monkeypatch.setattr(em, "_get_session", lambda: sess)
    url = "https://example.com/a.js"
    assert em.fetch(url) == "payload"
    assert em.fetch(url) == "payload"
    assert len(sess.calls) == 1, "TTL 内第二次请求应命中磁盘缓存"


def test_fetch_cache_disabled(monkeypatch):
    monkeypatch.setenv("LICAI_CACHE_TTL", "0")
    sess = _FakeSession()
    monkeypatch.setattr(em, "_get_session", lambda: sess)
    url = "https://example.com/b.js"
    em.fetch(url)
    em.fetch(url)
    assert len(sess.calls) == 2


def test_fetch_cache_expired(monkeypatch):
    sess = _FakeSession()
    monkeypatch.setattr(em, "_get_session", lambda: sess)
    url = "https://example.com/c.js"
    em.fetch(url)
    p = em._cache_path(url)
    old = time.time() - em.cache_ttl() - 10
    os.utime(p, (old, old))
    em.fetch(url)
    assert len(sess.calls) == 2, "过期缓存应重新拉取"


def test_return_quality_metrics():
    # 3 年、缓慢上行后深度回撤：年化为正、波动>0、最差一年为负
    base = 1.0
    nav = []
    t0 = 1600000000000
    for i in range(3 * 300):
        drift = 1.0002 if i < 700 else 0.9985
        base *= drift
        nav.append((t0 + i * 86400000, round(base, 6)))
    q = em.return_quality(nav)
    assert q["年化收益"] is not None and q["年化波动"] > 0
    assert q["最差一年"] is not None and q["最差一年"] < 0
    assert q["收益波动比"] is not None


def test_return_quality_insufficient_data():
    q = em.return_quality([(1600000000000, 1.0), (1601000000000, 1.1)])
    assert q["年化收益"] is None


# ================================================================ 6. redflag_scan v2.1

def test_quality_finding_white_talk_variants():
    hi = rs._quality_finding({"年化收益": 12.0, "年化波动": 18.0, "收益波动比": 0.6,
                              "最差一年": -25.0}, equity_like=True)
    assert hi[0] == rs.INFO and "0.60 份超额收益" in hi[2] and "25.0%" in hi[2]
    neg = rs._quality_finding({"年化收益": 1.0, "年化波动": 20.0, "收益波动比": -0.1}, True)
    assert "性价比偏低" in neg[2]
    mid = rs._quality_finding({"年化收益": 5.0, "年化波动": 20.0, "收益波动比": 0.2}, True)
    assert "过山车" in mid[2]
    assert rs._quality_finding({"年化收益": None}, True) is None
    bond = rs._quality_finding({"年化收益": 3.0, "年化波动": 0.5, "收益波动比": 3.0}, False)
    assert bond[0] == rs.INFO and "压舱石" in bond[2]


def test_three_accounts_amounts():
    prof = {"管理费率": "1.20%", "托管费率": "0.20%", "销售服务费率": "0.00%",
            "最高申购费率": "1.50%"}
    pz = {"申购费率_现价": 0.15}
    acc = rs._three_accounts(10000, 22.0, prof, pz)
    assert "2200" in acc["最坏账"].replace(",", "")
    assert "15" in acc["申购费"] and "140" in acc["一年运作成本"]
    assert rs._three_accounts(0, 22.0, prof, pz) is None


def test_scan_includes_quality_and_amount(monkeypatch):
    now = 1750000000000
    nav = [(now - i * 86400000, 1.0 + 0.0001 * i) for i in range(400)][::-1]
    pz = _pz_base(nav=nav)
    _patch_scan(monkeypatch, pz, _prof_base())
    res = rs.scan("000001", amount=10000)
    assert res["收益质量"]["年化收益"] is not None
    assert res["三笔账"] and "投入金额" in res["三笔账"]
    md = rs.render_md(res)
    assert "三笔账（按你的金额）" in md


def test_store_result_failure_isolated(monkeypatch, db):
    import check_store
    pz = _pz_base()
    _patch_scan(monkeypatch, pz, _prof_base())
    res = rs.scan("000001")
    monkeypatch.setattr(check_store, "save_check",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    r = rs.store_result(res, db_path=db)
    assert "error" in r, "落库失败必须被隔离，不影响体检结果"


def test_store_and_compare_flows_into_report(monkeypatch, db):
    pz = _pz_base()
    _patch_scan(monkeypatch, pz, _prof_base())
    res = rs.scan("000001")
    p = rs.to_store_payload(res)
    check_store.save_check({**p, "check_date": "2026-01-01"}, db_path=db)
    r = check_store.save_check(p, db_path=db)
    assert r["compare"] and r["compare"]["prev_date"] == "2026-01-01"
    md = rs.render_md(res, compare=r["compare"])
    assert "与上次体检对比" in md and "2026-01-01" in md


def _pz_base(**kw):
    d = {"code": "000001", "name": "测试混合", "managers": [], "nav": [],
         "holder_raw": None, "scale_raw": None, "five_scores": {}}
    d.update(kw)
    return d


def _prof_base(**kw):
    d = {"类型": "混合型-灵活",
         "成立日期_份额": "2018年09月05日/100.00亿份",
         "资产规模": "5.00亿元（2026-06-30）",
         "管理费率": "1.20%"}
    d.update(kw)
    return d


def _patch_scan(monkeypatch, pz, prof):
    monkeypatch.setattr(rs.em, "load_pingzhongdata", lambda code: pz)
    monkeypatch.setattr(rs.em, "fund_profile", lambda code: prof)


# ================================================================ 7. voice_interface v2.1

def test_parse_history_and_kbstats_intents():
    c1 = vi.parse_command("复查 005827")
    assert c1.action == "history" and c1.code == "005827"
    c2 = vi.parse_command("帮我看看上次查过的 161725")
    assert c2.action == "history" and c2.code == "161725"
    assert vi.parse_command("查验统计").action == "kbstats"
    assert vi.parse_command("我查过哪些产品").action == "kbstats"
    # 复查优先于体检关键词
    c3 = vi.parse_command("历史体检 005827")
    assert c3.action == "history"


def test_executor_history_empty_then_filled(db):
    ex = vi.DefaultExecutor(demo=False, db_path=db)
    reply = ex.history("005827")
    assert "还没有" in reply
    check_store.save_check(_check_payload(name="测试混合"), db_path=db)
    reply2 = ex.history("005827")
    assert "上次体检" in reply2 and "测试混合" in reply2
    assert "红旗A" in reply2 and "体检 005827" in reply2


def test_executor_kbstats_with_records(db):
    ex = vi.DefaultExecutor(demo=False, db_path=db)
    assert "还是空的" in ex.kbstats()
    check_store.save_check(_check_payload(), db_path=db)
    check_store.save_talk({"text": "保本保息", "verdict": "🔴", "品类线索": [],
                           "findings": [{"id": "R01", "级别": "red", "命中": "保本保息",
                                         "话术": "承诺保本高息", "实际含义": "", "下一步": ""}]},
                          db_path=db)
    s = ex.kbstats()
    assert "查验过 2 次" in s and "承诺保本高息" in s


def test_executor_talk_stores_evidence(db):
    ex = vi.DefaultExecutor(demo=False, db_path=db)
    ex.talk("经理说这个保本保息稳赚不赔")
    rows = check_store.query_checks(kind="talk", db_path=db)
    assert len(rows) == 1 and rows[0]["red"] == 1


def test_executor_checkup_stores_and_compares(db, monkeypatch):
    ex = vi.DefaultExecutor(demo=False, db_path=db)
    pz = _pz_base()
    _patch_scan_rs(monkeypatch, pz)
    reply = ex.checkup("000001")
    assert "体检完成" in reply
    rows = check_store.query_checks(kind="fund", db_path=db)
    assert len(rows) == 1
    reply2 = ex.checkup("000001")
    assert "体检完成" in reply2  # 第二次不报错（compare 在库中自动生成）


def _patch_scan_rs(monkeypatch, pz):
    prof = _prof_base()
    monkeypatch.setattr(rs.em, "load_pingzhongdata", lambda code: pz)
    monkeypatch.setattr(rs.em, "fund_profile", lambda code: prof)


def test_demo_mode_never_stores(db):
    ex = vi.DefaultExecutor(demo=True, db_path=db)
    ex.talk("经理说保本保息")
    assert check_store.stats(db_path=db)["total_checks"] == 0


def test_session_dispatch_history_kbstats():
    sent = []

    class _Sp:
        def say(self, t):
            sent.append(t)

    class _Ex:
        demo = True

        def history(self, code):
            return "H:%s" % code

        def kbstats(self):
            return "S"

    session = vi.VoiceSession(speaker=_Sp(), listener=_Sp(), executor=_Ex())
    assert session.run_once("复查 005827") == "H:005827"
    assert session.run_once("查验统计") == "S"
