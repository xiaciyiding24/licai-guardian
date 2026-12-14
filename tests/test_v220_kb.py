# -*- coding: utf-8 -*-
"""v2.2.0 知识库写入层回归测试（全离线：kb_http 传输与 ImaClient 全部 monkeypatch）。

专治「工具说成功了，但数据其实重复/缺失」四类缺陷：
1. sync_notion      内容变了必须 PATCH 已有 page_id，不能每次 POST 新页（库里堆重复日报）
2. sync_ima         挂载知识库部分失败 → 说清几篇没挂上，并走 kb_sync 的失败目标机制
3. sync_siyuan      回退重建要接住 HttpError/OSError（内核没起、块 ID 失效），报错给排查方向
4. ima_client       IMA_BASE_URL 主机与协议固定，凭证不会发给野域名；CLI 报错一律走 stderr
5. kb_http.patch_json  新动词的返回/抛错语义
"""
import json
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import check_store  # noqa: E402
import ima_client  # noqa: E402
import kb_adapters  # noqa: E402
import kb_http  # noqa: E402
import kb_sync  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path, monkeypatch):
    """状态目录/数据库进临时目录；IMA 相关环境变量默认清空，避免串味。"""
    monkeypatch.setenv("LICAI_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("LICAI_DB_PATH", str(tmp_path / "history.db"))
    monkeypatch.setenv("LICAI_IMA_PACE", "0")
    for var in ("IMA_BASE_URL", "IMA_TRUSTED_HOSTS", "IMA_CLIENT_ID", "IMA_API_KEY",
                "IMA_OPENAPI_CLIENTID", "IMA_OPENAPI_APIKEY", "NOTION_TOKEN"):
        monkeypatch.delenv(var, raising=False)

    def _no_network(*a, **kw):
        raise AssertionError("测试不许联网：%s" % (a[:1],))

    monkeypatch.setattr(kb_http, "_request", _no_network)  # 漏 patch 的调用直接报错
    yield


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "kb.db")


def _check_payload(**kw):
    p = {"kind": "fund", "code": "005827", "name": "易方达蓝筹精选混合",
         "verdict": "存在红旗项", "risk_level": "R2",
         "findings": [{"level": "red", "title": "红旗A", "detail": "说明A"}]}
    p.update(kw)
    return p


def _bundle(db):
    """一份真实结构的 bundle：查验卡 + 日报 + MOC 共 3 个文档项。"""
    check_store.save_check(_check_payload(), db_path=db)
    return kb_sync.build_bundle(check_store.checks_on(db_path=db), db_path=db)


def _changed(bundle, extra="内容变了"):
    """只改日报正文，模拟第二天的日报刷新。"""
    b = dict(bundle)
    b["digest"] = {"date": bundle["digest"]["date"], "md": bundle["digest"]["md"] + extra}
    return b


def _digest_key(bundle):
    return "digest:" + bundle["digest"]["date"]


# ================================================================ 1. Notion 原地更新

def test_notion_updates_page_instead_of_duplicating(db, monkeypatch):
    b = _bundle(db)
    monkeypatch.setenv("NOTION_TOKEN", "secret")
    tg = {"name": "n", "type": "notion", "path": "", "options": {"database_id": "DB1"}}
    calls = []

    def fake_post(url, body=None, headers=None, timeout=30):
        calls.append(("POST", url, body, headers))
        return 200, {"id": "P1"}

    def fake_patch(url, body=None, headers=None, timeout=30):
        calls.append(("PATCH", url, body, headers))
        return 200, {"id": url.rsplit("/", 1)[-1]}

    monkeypatch.setattr(kb_http, "post_json", fake_post)
    monkeypatch.setattr(kb_http, "patch_json", fake_patch)

    maps = {}
    out1 = kb_adapters.sync_target(tg, b, maps)          # 走注册表分发
    assert all(o.startswith("created") for o in out1)
    assert sum(1 for c in calls if c[0] == "POST") == 3
    assert sum(1 for c in calls if c[0] == "PATCH") == 0

    out2 = kb_adapters.sync_notion(tg, b, maps)
    assert all(o.startswith("unchanged") for o in out2)
    assert len(calls) == 3, "内容未变不该发出任何请求"

    # 内容变了：只 PATCH 已知 page_id，绝不 POST 新页
    n_post = sum(1 for c in calls if c[0] == "POST")
    out3 = kb_adapters.sync_notion(tg, _changed(b), maps)
    assert any(o.startswith("updated") for o in out3), "变更应报 updated"
    fresh = calls[n_post:]
    assert [c[0] for c in fresh] == ["PATCH"], "变更后不许再建新页（重复行的根因）"
    method, url, body, headers = fresh[0]
    assert url == "https://api.notion.com/v1/pages/P1"
    assert "properties" in body and "parent" not in body
    assert headers["Notion-Version"] == "2022-06-28"
    rec = maps["n"]["pages"][_digest_key(b)]
    assert rec["page_id"] == "P1", "更新后仍指向同一页面"
    assert rec["hash"] == kb_adapters._md5(b["digest"]["md"] + "内容变了")


def test_notion_first_run_only_creates_when_no_page_id(db, monkeypatch):
    b = _bundle(db)
    monkeypatch.setenv("NOTION_TOKEN", "secret")
    tg = {"name": "n2", "type": "notion", "path": "", "options": {"database_id": "DB1"}}
    urls = []

    def fake_post(url, body=None, headers=None, timeout=30):
        urls.append(url)
        assert body["parent"]["database_id"] == "DB1"
        return 200, {"id": "PX"}

    monkeypatch.setattr(kb_http, "post_json", fake_post)
    out = kb_adapters.sync_notion(tg, b, {})
    assert urls == ["https://api.notion.com/v1/pages"] * 3
    assert all(o.startswith("created") for o in out)


def test_notion_missing_page_id_is_not_silent(db, monkeypatch):
    """返回体没有 id 时不能写空映射——那等于下次再建一行重复页。"""
    b = _bundle(db)
    monkeypatch.setenv("NOTION_TOKEN", "secret")
    monkeypatch.setattr(kb_http, "post_json",
                        lambda *a, **k: (200, {"id": ""}))
    with pytest.raises(RuntimeError, match="page_id"):
        kb_adapters.sync_notion({"name": "n3", "type": "notion", "path": "",
                                 "options": {"database_id": "D"}}, b, {})


def test_notion_patch_http_error_propagates(db, monkeypatch):
    b = _bundle(db)
    monkeypatch.setenv("NOTION_TOKEN", "secret")

    def boom(*a, **k):
        raise kb_http.HttpError(404, "page not found")

    maps = {"n4": {"pages": {_digest_key(b): {"page_id": "P1",
                                              "hash": "旧", "title": "日报"}}}}
    monkeypatch.setattr(kb_http, "post_json", lambda *a, **k: (200, {"id": "P1"}))
    monkeypatch.setattr(kb_http, "patch_json", boom)
    tg = {"name": "n4", "type": "notion", "path": "", "options": {"database_id": "D"}}
    with pytest.raises(kb_http.HttpError):
        kb_adapters.sync_notion(tg, _changed(b), maps)
    ok, failed, details = kb_sync.run_sync([tg], _changed(b), maps)
    assert ok == [] and failed == ["n4"] and "❌" in details["n4"][0]


# ================================================================ 2. ima 挂载部分失败

def _ima_fake_post(fail_titles):
    calls = []

    def fake_post(url, body=None, headers=None, timeout=30):
        calls.append((url, body))
        if "import_doc" in url:
            return 200, {"code": 0, "data": {"note_id": "N%d" % len(calls)}}
        if "add_knowledge" in url:
            if any(t in (body or {}).get("title", "") for t in fail_titles):
                return 200, {"code": 100001, "msg": "该知识库不可添加"}
            return 200, {"code": 0, "data": {"media_id": "M1"}}
        return 200, {"code": 0, "data": {}}

    return fake_post, calls


def _patch_ima_client(monkeypatch):
    monkeypatch.setattr(ima_client, "resolve_credentials", lambda *a, **k: ("cid", "key"))


def test_ima_partial_mount_reports_how_many_missing(db, monkeypatch):
    b = _bundle(db)
    fake_post, calls = _ima_fake_post(["日报", "MOC"])
    monkeypatch.setattr(kb_http, "post_json", fake_post)
    _patch_ima_client(monkeypatch)
    tg = {"name": "ima", "type": "ima", "path": "", "options": {"kb_id": "KB1"}}

    maps = {}
    with pytest.raises(RuntimeError) as ei:
        kb_adapters.sync_ima(tg, b, maps)
    msg = str(ei.value)
    assert "2/3" in msg and "没挂进知识库" in msg, "必须说清几篇没挂上"
    assert sum(1 for u, _ in calls if "add_knowledge" in u) == 3, "首篇失败不许中断后面"
    assert len(maps["ima"]["notes"]) == 3, "笔记映射要留住，重跑不重建笔记"
    assert "KB1" in msg


def test_ima_mount_failure_marks_target_failed_in_kb_sync(db, monkeypatch):
    """kb_sync 已有的机制：适配器抛错 → 目标进 failed，用户不会看到"同步成功"。"""
    b = _bundle(db)
    fake_post, _calls = _ima_fake_post(["MOC"])
    monkeypatch.setattr(kb_http, "post_json", fake_post)
    _patch_ima_client(monkeypatch)
    tg = {"name": "ima", "type": "ima", "path": "", "options": {"kb_id": "KB1"}}
    ok, failed, details = kb_sync.run_sync([tg], b, {})
    assert ok == [] and failed == ["ima"]
    assert any("1/3" in line for line in details["ima"])


def test_ima_full_mount_still_succeeds(db, monkeypatch):
    b = _bundle(db)
    fake_post, calls = _ima_fake_post([])
    monkeypatch.setattr(kb_http, "post_json", fake_post)
    _patch_ima_client(monkeypatch)
    tg = {"name": "ima", "type": "ima", "path": "", "options": {"kb_id": "KB1"}}
    out = kb_adapters.sync_ima(tg, b, {})
    assert all(o.startswith("created") for o in out)
    assert sum(1 for u, _ in calls if "add_knowledge" in u) == 3


# ================================================================ 3. 思源回退与报错

def _siyuan_target():
    return {"name": "s", "type": "siyuan", "path": "", "options": {"notebook": "NB1"}}


@pytest.mark.parametrize("boom", [kb_http.HttpError(404, "Block not found"),
                                  OSError("拒绝连接")])
def test_siyuan_recreates_on_http_and_network_errors(db, monkeypatch, boom):
    b = _bundle(db)
    calls = []

    def fake_post(url, body=None, headers=None, timeout=15):
        calls.append(url)
        if "updateBlock" in url:
            raise boom
        return 200, {"code": 0, "data": "NEW1"}

    monkeypatch.setattr(kb_http, "post_json", fake_post)
    key = _digest_key(b)
    maps = {"s": {"docs": {key: {"doc_id": "OLD", "hash": "旧", "path": "/x"}}}}
    out = kb_adapters.sync_siyuan(_siyuan_target(), _changed(b), maps)
    assert any(o.startswith("recreated") for o in out), "更新失败要能走到重建"
    assert maps["s"]["docs"][key]["doc_id"] == "NEW1"
    assert any("createDocWithMd" in u for u in calls)


def test_siyuan_business_error_still_recreates(db, monkeypatch):
    """code!=0 的 RuntimeError 路径（原有行为）不能被改坏。"""
    b = _bundle(db)

    def fake_post(url, body=None, headers=None, timeout=15):
        if "updateBlock" in url:
            return 200, {"code": -1, "msg": "块不存在"}
        return 200, {"code": 0, "data": "NEW2"}

    monkeypatch.setattr(kb_http, "post_json", fake_post)
    key = _digest_key(b)
    maps = {"s": {"docs": {key: {"doc_id": "OLD", "hash": "旧"}}}}
    out = kb_adapters.sync_siyuan(_siyuan_target(), _changed(b), maps)
    assert any(o.startswith("recreated") for o in out)


def test_siyuan_dead_kernel_gives_actionable_error(db, monkeypatch):
    b = _bundle(db)

    def fake_post(url, body=None, headers=None, timeout=15):
        raise OSError("由于连接方在一段时间后没有正确答复")

    monkeypatch.setattr(kb_http, "post_json", fake_post)
    with pytest.raises(RuntimeError) as ei:
        kb_adapters.sync_siyuan(_siyuan_target(), b, {})
    msg = str(ei.value)
    assert "127.0.0.1:6806" in msg, "要告诉用户端点在哪"
    assert "内核" in msg and "notebook" in msg, "要给出可检查项"


def test_siyuan_endpoint_from_options_is_reported(db, monkeypatch):
    b = _bundle(db)
    tg = {"name": "s2", "type": "siyuan", "path": "",
          "options": {"notebook": "NB", "endpoint": "http://127.0.0.1:6807"}}

    def fake_post(url, body=None, headers=None, timeout=15):
        raise kb_http.HttpError(500, "kernel busy")

    monkeypatch.setattr(kb_http, "post_json", fake_post)
    with pytest.raises(RuntimeError, match="6807"):
        kb_adapters.sync_siyuan(tg, b, {})


def test_siyuan_create_without_doc_id_is_not_silent(db, monkeypatch):
    """data 为空时不记 ID，下次就是又建一篇重复文档。"""
    b = _bundle(db)
    monkeypatch.setattr(kb_http, "post_json",
                        lambda *a, **k: (200, {"code": 0, "data": None}))
    with pytest.raises(RuntimeError, match="文档 ID"):
        kb_adapters.sync_siyuan(_siyuan_target(), b, {})


# ================================================================ 4. ima base_url 固定

@pytest.mark.parametrize("bad, hint", [
    ("http://ima.qq.com", "https"),
    ("ftp://ima.qq.com", "https"),
    ("ima.qq.com", "https"),
    ("https://evil.example.com", "可信清单"),
    ("https://ima.qq.com.evil.com", "可信清单"),
    ("https://user@evil.example.com", "账号信息"),
    ("https://ima.qq.com/redirect?to=https://evil.example.com", "查询串"),
])
def test_validate_base_url_rejects(bad, hint):
    with pytest.raises(ima_client.ImaError) as ei:
        ima_client.validate_base_url(bad)
    assert ei.value.kind == "program"
    assert hint in ei.value.msg


def test_validate_base_url_accepts_official_and_trusted(monkeypatch):
    assert ima_client.validate_base_url("https://ima.qq.com/") == "https://ima.qq.com"
    monkeypatch.delenv("IMA_BASE_URL", raising=False)
    assert ima_client.validate_base_url() == ima_client.IMA_DEFAULT_BASE
    monkeypatch.setenv("IMA_BASE_URL", "")  # 手滑设成空值也不能变成无主机地址
    assert ima_client.validate_base_url() == ima_client.IMA_DEFAULT_BASE
    with pytest.raises(ima_client.ImaError):
        ima_client.validate_base_url("https://ima.internal.example")


def test_private_deployment_needs_explicit_trust(monkeypatch):
    """逃生舱：私有部署必须显式加白，且加白也不许明文 http。"""
    monkeypatch.setenv("IMA_TRUSTED_HOSTS", "ima.internal.example，other.example.com")
    assert ima_client.validate_base_url(
        "https://ima.internal.example:8443/ima") == "https://ima.internal.example:8443/ima"
    assert ima_client.validate_base_url("https://other.example.com") == "https://other.example.com"
    with pytest.raises(ima_client.ImaError, match="https"):
        ima_client.validate_base_url("http://ima.internal.example")
    with pytest.raises(ima_client.ImaError):
        ima_client.validate_base_url("https://unlisted.example.com")


def test_spoofed_env_blocks_client_construction(monkeypatch):
    monkeypatch.setenv("IMA_BASE_URL", "https://ima.qq.com.attacker.net")
    calls = []
    monkeypatch.setattr(kb_http, "post_json",
                        lambda *a, **k: calls.append(a) or (200, {"code": 0, "data": {}}))
    with pytest.raises(ima_client.ImaError, match="可信清单"):
        ima_client.ImaClient(client_id="cid", api_key="key", pace=0, sleep=lambda s: None)
    assert calls == [], "凭证配置非法时一次请求都不该发出"


def test_requests_stay_on_pinned_host(monkeypatch):
    seen = []

    def fake_post(url, body=None, headers=None, timeout=30):
        seen.append((url, headers))
        return 200, {"code": 0, "data": {"note_id": "N1"}}

    monkeypatch.setattr(kb_http, "post_json", fake_post)
    client = ima_client.ImaClient(client_id="cid", api_key="key", pace=0,
                                  sleep=lambda s: None)
    client.import_doc("标题", "正文")
    assert seen and all(u.startswith("https://ima.qq.com/") for u, _ in seen)
    assert seen[0][1]["ima-openapi-apikey"] == "key"


# ================================================================ 5. ima CLI 报错走 stderr

class _FakeProbe:
    def __init__(self, **kw):
        self.kw = kw

    def search_knowledge_base(self, query="", limit=20):
        return [{"kb_name": "我的库", "kb_id": "KB1", "base_type": "个人"}]

    def addable_knowledge_bases(self, limit=50):
        return []

    def search_note(self, query, by_content=False, limit=20):
        return []

    def search_knowledge(self, kb_id, query, limit=20):
        return []


def test_ima_cli_unknown_kb_on_stderr(monkeypatch, capsys):
    monkeypatch.setattr(ima_client, "ImaClient", _FakeProbe)
    assert ima_client.main(["probe", "基金", "--kb", "查无此库"]) == 1
    out, err = capsys.readouterr()
    assert "未找到知识库" in err
    assert "未找到知识库" not in out, "报错不许混进 stdout"


@pytest.mark.parametrize("exc", [ima_client.ImaError(-1, "缺少凭证", kind="program"),
                                 OSError("拒绝连接"),
                                 ValueError("could not convert string to float")])
def test_ima_cli_failures_on_stderr(monkeypatch, capsys, exc):
    class _Boom:
        def __init__(self, **kw):
            raise exc

    monkeypatch.setattr(ima_client, "ImaClient", _Boom)
    assert ima_client.main(["probe"]) == 1
    out, err = capsys.readouterr()
    assert err.startswith("❌") and "❌" not in out


# ================================================================ 6. kb_http.patch_json

def test_kb_http_patch_json_semantics(monkeypatch):
    seen = []

    def fake_request(method, url, body_bytes, headers, timeout):
        seen.append((method, url, json.loads(body_bytes.decode("utf-8")), headers, timeout))
        return 200, b'{"ok": true}'

    monkeypatch.setattr(kb_http, "_request", fake_request)
    status, obj = kb_http.patch_json("https://api.notion.com/v1/pages/P1",
                                     {"properties": {}}, {"X-Token": "t"}, timeout=7)
    assert status == 200 and obj == {"ok": True}
    assert seen[0][0] == "PATCH" and seen[0][2] == {"properties": {}}
    assert seen[0][3]["X-Token"] == "t" and seen[0][4] == 7

    monkeypatch.setattr(kb_http, "_request",
                        lambda *a, **k: (404, b'{"error":"not_found"}'))
    with pytest.raises(kb_http.HttpError) as ei:
        kb_http.patch_json("https://api.notion.com/v1/pages/P1", {})
    assert ei.value.status == 404 and "not_found" in str(ei.value)
