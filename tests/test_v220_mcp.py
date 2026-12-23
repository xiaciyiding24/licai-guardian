# -*- coding: utf-8 -*-
"""v2.2.0 MCP stdio 服务测试（scripts/mcp_server.py）。

为什么必须起真子进程：stdout 就是协议帧通道，而这个 bug 在本仓库已经犯过一次——
只要有任何东西（print、pytext.setup() 改 stdout、进度噪声）混进 stdout，宿主就解不了帧。
进程内调 handle_request 测不出「服务到底有没有真的把帧发出去」，所以主线是
`py -3.14 -X utf8 scripts/mcp_server.py` 真子进程：写真 JSON 行、读真 JSON 行、解析断言。

覆盖：
1. 目录构造：TOOLS/HANDLERS/tool_count 一致、inputSchema 合规、联网类工具故意缺席
2. 导入纯净：import mcp_server 不许向 stdout 写一个字节；顶层不许 print/reconfigure
3. 子进程协议：initialize / tools/list / tools/call（离线分析真结果）/ 通知不回帧 /
   未知方法 -32601 / 未知工具与参数非法 -32602 / 业务异常回 isError / 坏 JSON -32700 /
   EOF 退出码 0 且无 traceback / stderr 无 traceback
4. 脱敏：kb_list_targets 的 token/webhook/api_key 只回「已配置」（复用 kb_cli.redacted）
5. 发布门：selfcheck 工具与 --list-tools/--selftest 反查真实工具数
6. 交付守卫：跑完后树内无 __pycache__/.pyc/.pytest_cache/.db

全离线：不联网；历史库与知识库状态全部指向 tmp_path（绝不落进 skill 目录）。
"""
import ast
import io
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SCRIPT = ROOT / "scripts" / "mcp_server.py"
sys.path.insert(0, str(ROOT / "scripts"))

import mcp_server as M  # noqa: E402

READ_TIMEOUT = 20.0          # 每次读帧都带超时：卡住要大声失败，不许死锁整条测试链
OFFLINE_ANALYSIS_TOOLS = 20  # 与 TOOLS 构造一致，由 test_catalog_* 反查，不许手抄


# ----------------------------------------------------------------- 解释器探测

def _child_env(extra=None):
    """子进程环境：切断父解释器的 PYTHONHOME/PYTHONPATH 泄漏。

    本机默认 `python` 是 LibreOffice 内置的 3.13，它把 PYTHONHOME 与 PYTHONPATH 指向
    自己那套 3.13 stdlib。由 pytest（该解释器）用 `py -3.14` 起子进程时，这些变量会
    原样传进去，3.14 于是加载 3.13 的 socket.py，报
    `Error in sitecustomize; ImportError: DLL load failed while importing _socket`
    并在收到第一帧前退出。py.exe 从 shell 直接启动会自行清理，从 Python 进程启动不会，
    因此测试脚手架必须显式隔离；保留 PYTHONPYCACHEPREFIX 等与字节码/编码有关的变量。
    """
    env = dict(os.environ)
    for key in ("PYTHONHOME", "PYTHONPATH", "PYTHONEXECUTABLE", "PYTHONUSERBASE"):
        env.pop(key, None)
    if extra:
        env.update(extra)
    return env


def _py_prefix():
    """返回 [py 路径, '-3.14']；真不可用时返回 None（测试会明确 skip，不静默通过）。"""
    launcher = shutil.which("py")
    if not launcher:
        return None
    try:
        p = subprocess.run([launcher, "-3.14", "-c", "import sys, socket"],
                           capture_output=True, timeout=30, env=_child_env())
    except (OSError, subprocess.TimeoutExpired):
        return None
    return [launcher, "-3.14"] if p.returncode == 0 else None


PY_PREFIX = _py_prefix()
needs_py = pytest.mark.skipif(
    PY_PREFIX is None,
    reason="本机没有可用的 `py -3.14` 启动器（默认 python 是 LibreOffice 构建，无法起子进程）")


# ----------------------------------------------------------------- 帧收发脚手架

def _line(obj):
    return (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")


def rpc(msg_id, method, params=None):
    m = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        m["params"] = params
    return m


def call(msg_id, name, arguments=None):
    params = {"name": name}
    if arguments is not None:
        params["arguments"] = arguments
    return rpc(msg_id, "tools/call", params)


class McpChild(object):
    """真子进程 MCP 客户端：写一行 JSON-RPC，读回一行 JSON-RPC，超时即失败。"""

    expect = 0      # 本轮应有几帧（通知不计）——多一帧/少一帧都要炸

    def __init__(self, work_dir):
        assert PY_PREFIX is not None, "py -3.14 不可用"
        env = _child_env({
            "LICAI_DB_PATH": str(work_dir / "db" / "check_history.db"),
            "LICAI_STATE_DIR": str(work_dir / "state"),
            "PYTHONPYCACHEPREFIX": str(work_dir / "pycache"),   # 字节码绝不进仓库树
        })
        self.proc = subprocess.Popen(
            PY_PREFIX + ["-X", "utf8", str(SCRIPT)],
            cwd=str(ROOT), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=env)
        self._frames = queue.Queue()
        self._err = queue.Queue()
        threading.Thread(target=self._pump, args=(self.proc.stdout, self._frames),
                         daemon=True).start()
        threading.Thread(target=self._pump, args=(self.proc.stderr, self._err),
                         daemon=True).start()
        self.sent = 0

    @staticmethod
    def _pump(pipe, q):
        for raw in iter(pipe.readline, b""):
            q.put(raw)
        q.put(None)

    def send(self, obj):
        self.proc.stdin.write(_line(obj))
        self.proc.stdin.flush()
        self.sent += 1

    def read_frame(self, timeout=READ_TIMEOUT):
        try:
            raw = self._frames.get(timeout=timeout)
        except queue.Empty:
            pytest.fail("%ss 内没读到协议帧：服务卡住了（已发 %d 条消息）"
                        % (timeout, self.sent))
        if raw is None:
            pytest.fail("子进程 stdout 已关闭却没有回帧（服务提前退出或崩了）")
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            pytest.fail("stdout 上出现了非协议内容（非法 JSON 帧）：%r → %s"
                        % (raw[:200], exc))

    def frames(self):
        return [self.read_frame() for _ in range(self.expect)]

    def close_stdin(self):
        try:
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass

    def wait_exit(self, timeout=READ_TIMEOUT):
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=timeout)
            pytest.fail("stdin 关闭（EOF）后子进程不退出——它会挂住宿主客户端")

    def stderr_text(self):
        out = []
        while True:
            try:
                item = self._err.get(timeout=2.0)
            except queue.Empty:
                break
            if item is None:
                break
            out.append(item.decode("utf-8", "replace"))
        return "".join(out)

    def assert_stdout_closed(self, timeout=5.0):
        """stdout 只许剩下「流已关闭」哨兵（None），不许再有任何字节。"""
        extra = []
        while True:
            try:
                item = self._frames.get(timeout=timeout)
            except queue.Empty:
                break
            if item is None:
                break                      # 读取线程收到 EOF 的正常哨兵
            extra.append(item)
            timeout = 1.0
        assert not extra, "stdout 上还残留非协议内容：%r" % (extra[0][:200],)

    def shutdown(self):
        self.close_stdin()
        self.wait_exit()


def content_of(frame):
    """tools/call 结果的文本块 + isError（顺带校验 content 结构）。"""
    res = frame["result"]
    assert isinstance(res.get("content"), list) and res["content"], "content 必须非空"
    block = res["content"][0]
    assert block["type"] == "text", "本服务只出 text 内容块"
    return block["text"], res.get("isError")


def json_body(text):
    """工具文本 = JSON（markdown=true 时后面另附报告），取前半段解析。"""
    return json.loads(text.split("\n\n")[0])


# ----------------------------------------------------------------- 1. 目录构造

def test_catalog_count_is_derivable_and_handlers_match():
    names = [t["name"] for t in M.TOOLS]
    assert len(names) == len(set(names)) == len(M.HANDLERS) == M.tool_count()
    assert M.tool_count() == len(M.tool_names()) == OFFLINE_ANALYSIS_TOOLS
    assert sorted(names) == sorted(M.HANDLERS)


def test_every_tool_has_agent_facing_description_and_valid_schema():
    for t in M.TOOLS:
        assert M._valid_schema(t), t["name"]
        assert t["inputSchema"]["type"] == "object"
        assert isinstance(t["inputSchema"]["properties"], dict)
        assert isinstance(t["inputSchema"]["required"], list)
        desc = t["description"]
        assert len(desc) >= 60, "%s 的 description 太短，宿主选不出工具" % t["name"]
        assert any(k in desc for k in ("时用", "先用", "用于", "用户")), \
            "%s 的 description 没写『用户会怎么说』" % t["name"]
        if t["name"] in ("talk_analyze", "portfolio_check_analyze", "fee_compare_analyze",
                         "insurance_irr_analyze", "risk_profile_score", "product_route",
                         "check_wmp_code", "history_product", "kb_read_digest"):
            assert any(k in desc for k in ("红旗", "🔴", "警示")), \
                "%s 的 description 没告诉小白 red/warn 意味着什么" % t["name"]


def test_network_dependent_tools_deliberately_absent():
    """联网类入口正被其他 agent 并发修改，本版故意不暴露（文档门后续再补）。"""
    blob = json.dumps(M.TOOLS, ensure_ascii=False) + "".join(M.HANDLERS)
    for banned in ("redflag_scan", "query_fund", "fund_card", "query_manager", "em_api"):
        assert banned not in blob, banned
    assert M.tool_names().count("selfcheck") == 1


def test_server_imports_without_third_party_and_writes_no_stdout(tmp_path):
    """import 期 stdout 必须一个字节都没有；requests/em_api 也不许被拉进来。

    `-B` 是硬要求：模块自身的 .pyc 是在执行模块体*之前*写盘的，`sys.dont_write_bytecode`
    来不及管自己——不加 -B 就会把 __pycache__ 落进交付树（守卫测试会立刻炸）。
    """
    if PY_PREFIX is None:
        pytest.skip("py -3.14 不可用")
    code = ("import sys; sys.path.insert(0, r'%s'); import mcp_server as m;"
            "sys.stderr.write('%%d|%%s|%%s' %% (m.tool_count(),"
            " 'requests' in sys.modules, 'em_api' in sys.modules))" % str(ROOT / "scripts"))
    env = _child_env({"PYTHONPYCACHEPREFIX": str(tmp_path / "pycache")})
    p = subprocess.run(PY_PREFIX + ["-X", "utf8", "-B", "-c", code],
                       capture_output=True, timeout=READ_TIMEOUT, cwd=str(ROOT), env=env)
    assert p.stdout == b"", "import 期向 stdout 写了东西：%r" % p.stdout[:200]
    assert p.returncode == 0, p.stderr[-400:]
    count, has_requests, has_em = p.stderr.decode("utf-8").split("|")
    assert (count, has_requests, has_em) == ("20", "False", "False"), p.stderr[-200:]


def test_no_import_time_stdout_touches():
    """静态守卫：模块顶层不许 print / pytext.setup / stdout.reconfigure / write_message。"""
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    forbidden = ("print", "write_message", "log")
    bad = []
    for node in tree.body:
        if not isinstance(node, (ast.Expr, ast.Assign, ast.Try)):
            continue
        for call_node in ast.walk(node):
            if not isinstance(call_node, ast.Call):
                continue
            f = call_node.func
            fname = getattr(f, "attr", None) or getattr(f, "id", None)
            recv = getattr(f, "value", None)
            rname = getattr(recv, "id", "") if isinstance(recv, ast.Name) else ""
            if isinstance(f, ast.Name) and fname in forbidden:
                bad.append("顶层 %s()" % fname)
            if fname in ("setup", "reconfigure", "write") and rname in ("pytext", "stdout"):
                bad.append("顶层 %s.%s()" % (rname, fname))
    assert not bad, bad
    src = SCRIPT.read_text(encoding="utf-8")
    assert "sys.dont_write_bytecode = True" in src
    assert src.index("sys.dont_write_bytecode") < src.index("def _mod")


# ----------------------------------------------------------------- 2. 真子进程协议

@needs_py
class TestSubprocessProtocol(object):
    def test_initialize_advertises_protocol_capabilities_and_server_info(self, tmp_path):
        c = McpChild(tmp_path)
        try:
            c.expect = 1
            c.send(rpc(1, "initialize", {"protocolVersion": M.PROTOCOL_VERSION,
                                         "capabilities": {}, "clientInfo": {"name": "t"}}))
            f = c.read_frame()
            assert f["jsonrpc"] == "2.0" and f["id"] == 1 and "error" not in f
            r = f["result"]
            assert r["protocolVersion"] == M.PROTOCOL_VERSION
            assert "tools" in r["capabilities"], r["capabilities"]
            assert r["serverInfo"]["name"] == M.SERVER_NAME == "licai-guardian"
            assert r["serverInfo"]["version"] == M.SERVER_VERSION  # 与 SKILL.md 版本链同源，不写死数字
            assert "不构成投资建议" in r["instructions"]
        finally:
            c.shutdown()

    def test_tools_list_returns_full_catalog_with_schemas(self, tmp_path):
        c = McpChild(tmp_path)
        try:
            c.expect = 1
            c.send(rpc(2, "tools/list"))
            tools = c.read_frame()["result"]["tools"]
            assert len(tools) == M.tool_count() == OFFLINE_ANALYSIS_TOOLS
            assert [t["name"] for t in tools] == M.tool_names()
            for t in tools:
                assert t["inputSchema"]["type"] == "object"
                assert isinstance(t["inputSchema"]["properties"], dict)
                assert isinstance(t["inputSchema"]["required"], list)
            names = {t["name"] for t in tools}
            assert {"talk_analyze", "product_route", "check_wmp_code",
                    "insurance_irr_analyze", "fee_compare_analyze",
                    "portfolio_check_analyze", "risk_profile_score", "voice_parse_command",
                    "kb_list_targets", "selfcheck"} <= names
        finally:
            c.shutdown()

    def test_tools_call_offline_analyzer_returns_real_analysis(self, tmp_path):
        """旗舰工具：话术红旗必须真命中，且 isError 是 false。"""
        c = McpChild(tmp_path)
        try:
            c.expect = 2
            c.send(call(3, "talk_analyze",
                        {"text": "经理说这个保本保息，稳赚不赔，还有内部额度"}))
            c.send(call(4, "insurance_irr_analyze",
                        {"product": "某增额终身寿", "pay": 100000, "pay_years": 1,
                         "table_text": "5:9.2万 10:10.5万 20:15万", "guaranteed": 2.5}))
            fa, fb = c.frames()
            text, is_err = content_of(fa)
            assert is_err is False, text
            body = json_body(text)
            assert body["findings"], "一条红旗都没命中，这不是真结果"
            assert any(h["级别"] == "red" for h in body["findings"])
            assert "🔴" in body["verdict"]
            assert any("保本" in h["命中"] or "稳赚" in h["命中"] for h in body["findings"])
            assert body["findings"][0]["下一步"], "红旗必须给反制动作"
            text_b, err_b = content_of(fb)
            assert err_b is False, text_b
            assert json_body(text_b)["产品"] == "某增额终身寿"
        finally:
            c.shutdown()

    def test_insurance_table_accepts_cli_string_form(self, tmp_path):
        """宿主端常照抄 CLI 的 `--table "1:60000,20:460000"`：字符串写法也得认。"""
        c = McpChild(tmp_path)
        try:
            c.send(call(5, "insurance_irr_analyze",
                        {"product": "照抄CLI写法", "pay": 100000, "pay_years": 3,
                         "table": "1:60000,20:460000", "guaranteed": 2.5, "demo": 3.5}))
            text, is_err = content_of(c.read_frame())
            assert is_err is False, text
            body = json_body(text)
            assert body["回本年"] == 20, body.get("回本年")
            assert 1.5 < body["最差结论"]["IRR%"] < 3.5, body["最差结论"]
        finally:
            c.shutdown()

    def test_markdown_flag_and_portfolio_rebalance_plan_frames(self, tmp_path):
        c = McpChild(tmp_path)
        try:
            c.expect = 2
            c.send(call(5, "talk_analyze", {"text": "稳赚不赔", "markdown": True}))
            c.send(call(6, "portfolio_check_analyze",
                        {"holdings": "005827:20000,161725:1万", "risk": "R2",
                         "monthly_expense": 5000, "with_plan": True}))
            fa, fb = c.frames()
            ta, ea = content_of(fa)
            assert ea is False and "# 销售话术红旗分析报告" in ta
            tb, eb = content_of(fb)
            assert eb is False, tb
            body = json_body(tb)
            assert body["合计"]["总金额"] == 30000.0
            assert body["调整方案"], "with_plan=true 应给出再平衡金额"
        finally:
            c.shutdown()

    def test_notification_gets_no_response_frame(self, tmp_path):
        c = McpChild(tmp_path)
        try:
            c.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            c.sent = 0                      # 通知不该有帧：用后面的 ping 帧证明队首就是它
            c.expect = 1
            c.send(rpc(7, "ping"))
            f = c.read_frame()
            assert f["id"] == 7, "通知被回了帧（队首竟是 id=%s）" % f.get("id")
            assert f["result"] == {}
            assert c._frames.empty(), "通知多回了帧"
        finally:
            c.shutdown()

    def test_unknown_method_is_jsonrpc_error_32601(self, tmp_path):
        c = McpChild(tmp_path)
        try:
            c.expect = 2
            c.send(rpc(8, "tools/doMagic", {"x": 1}))
            c.send(rpc(9, "ping"))
            f, alive = c.frames()
            assert f["error"]["code"] == -32601, f
            assert "tools/doMagic" in f["error"]["message"]
            assert "result" not in f
            assert alive["id"] == 9, "未知方法后服务循环断了"
        finally:
            c.shutdown()

    def test_unknown_tool_is_clean_jsonrpc_error_not_traceback(self, tmp_path):
        c = McpChild(tmp_path)
        try:
            c.expect = 3
            c.send(call(10, "no_such_tool", {}))
            c.send(call(11, "talk_analyze/evil", {"text": "x"}))
            c.send(rpc(12, "tools/call", {"arguments": {}}))   # 连 name 都没有
            f1, f2, f3 = c.frames()
            for f, code in ((f1, -32602), (f2, -32602), (f3, -32602)):
                assert f["error"]["code"] == code, f
                assert "Traceback" not in json.dumps(f, ensure_ascii=False)
                assert "result" not in f
            assert "no_such_tool" in f1["error"]["message"]
            c.close_stdin()
            assert c.wait_exit() == 0
            assert "Traceback" not in c.stderr_text()
        finally:
            c.shutdown()

    def test_tools_call_without_arguments_defaults_to_empty_object(self, tmp_path):
        c = McpChild(tmp_path)
        try:
            c.expect = 1
            c.send(rpc(13, "tools/call", {"name": "selfcheck"}))
            text, is_err = content_of(c.read_frame())
            assert is_err is False, text
            assert json_body(text)["tool_count"] == M.tool_count()
        finally:
            c.shutdown()

    def test_bad_and_missing_arguments_return_isError_with_plain_chinese(self, tmp_path):
        c = McpChild(tmp_path)
        try:
            c.expect = 4
            c.send(call(20, "talk_analyze", {}))                        # 缺 text
            c.send(call(21, "risk_profile_score", {"answers": "1,2"}))   # 答案数量不对
            c.send(call(22, "insurance_irr_analyze", {"pay": "abc"}))    # 非数字
            c.send(rpc(23, "tools/call", {"name": "check_wmp_code", "arguments": [1, 2]}))
            f1, f2, f3, f4 = c.frames()
            for f, kw in ((f1, "text"), (f2, "6"), (f3, "pay")):
                text, is_err = content_of(f)
                assert is_err is True, text
                assert kw in text, text
                assert "Traceback" not in text and "File \"" not in text, text
            assert f4["error"]["code"] == -32602, f4    # arguments 不是对象 → 协议层错误
            c.expect = 1
            c.send(rpc(24, "ping"))
            assert c.read_frame()["id"] == 24, "异常把服务循环打断了"
        finally:
            c.shutdown()

    def test_malformed_line_gets_32700_and_server_keeps_running(self, tmp_path):
        c = McpChild(tmp_path)
        try:
            c.proc.stdin.write(b"{ not json }\n")
            c.proc.stdin.flush()
            c.expect = 2
            c.send(rpc(30, "ping"))
            f = c.read_frame()
            assert f["error"]["code"] == -32700, f
            assert c.read_frame()["id"] == 30
        finally:
            c.shutdown()

    def test_selfcheck_frame_lets_release_gate_reverse_derive_count(self, tmp_path):
        c = McpChild(tmp_path)
        try:
            c.expect = 2
            c.send(rpc(40, "tools/list"))
            c.send(call(41, "selfcheck"))
            lst, sc = c.frames()
            listed = len(lst["result"]["tools"])
            text, is_err = content_of(sc)
            assert is_err is False, text
            body = json.loads(text)
            assert body["tool_count"] == listed == M.tool_count() == OFFLINE_ANALYSIS_TOOLS
            assert body["tools"] == [t["name"] for t in lst["result"]["tools"]]
            assert body["schema_ok"] is True
            assert body["version"] == M.SERVER_VERSION  # 同上，跟版本链走
            assert all(p["ok"] for p in body["offline_probes"]), body
            assert body["excluded_network_tools"], "没说明哪些联网入口暂未暴露"
        finally:
            c.shutdown()

    def test_credentials_never_cross_the_protocol(self, tmp_path, monkeypatch):
        """kb_list_targets 复用 kb_cli.redacted：token/webhook/api_key 原值不许进帧。"""
        monkeypatch.setenv("LICAI_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setenv("LICAI_DB_PATH", str(tmp_path / "db" / "check_history.db"))
        kb_dir = tmp_path / "kb"
        kb_dir.mkdir()
        import kb_sync
        assert kb_sync.add_target("本地库", "markdown", path=str(kb_dir),
                                  options={"token": "SECRET-TOKEN-XYZ",
                                           "webhook": "https://hook/SECRET-WEBHOOK",
                                           "api_key": "AK-SECRET-9",
                                           "dataset_id": "ds-visible"})["success"]
        c = McpChild(tmp_path)
        try:
            c.expect = 1
            c.send(call(50, "kb_list_targets", {}))
            text, is_err = content_of(c.read_frame())
            assert is_err is False, text
            opts = json.loads(text)["目标"][0]["options"]
            assert opts["token"] == opts["webhook"] == opts["api_key"] == "已配置", opts
            assert opts["dataset_id"] == "ds-visible", "非凭证字段不该被打码"
            for secret in ("SECRET-TOKEN-XYZ", "SECRET-WEBHOOK", "AK-SECRET-9"):
                assert secret not in text, secret
        finally:
            c.shutdown()

    def test_kb_write_and_read_back_over_protocol(self, tmp_path, monkeypatch):
        """写库 → kb_sync_write → kb_read_digest：验证知识库链路在协议里可用。"""
        monkeypatch.setenv("LICAI_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setenv("LICAI_DB_PATH", str(tmp_path / "db" / "check_history.db"))
        kb_dir = tmp_path / "kb"
        kb_dir.mkdir()
        import kb_sync
        assert kb_sync.add_target("本地库", "markdown", path=str(kb_dir))["success"]
        import check_store
        check_store.save_check({"kind": "wmp", "code": "Z1000123456789",
                                "name": "某银行理财", "verdict": "🔴 有红旗",
                                "findings": [{"level": "red", "title": "查不到登记编码",
                                              "detail": "中国理财网无记录"}]})
        c = McpChild(tmp_path)
        try:
            c.expect = 2
            c.send(call(60, "kb_sync_write", {}))
            c.send(call(61, "kb_read_digest", {}))
            fw, fr = c.frames()
            tw, ew = content_of(fw)
            assert ew is False, tw
            assert json_body(tw)["success"] is True, tw
            tr, er = content_of(fr)
            assert er is False, tr
            assert json_body(tr)["success"] is True, tr
        finally:
            c.shutdown()

    def test_eof_exits_zero_without_traceback(self, tmp_path):
        c = McpChild(tmp_path)
        try:
            c.expect = 1
            c.send(rpc(70, "initialize", {"protocolVersion": M.PROTOCOL_VERSION,
                                          "capabilities": {}, "clientInfo": {"name": "t"}}))
            c.read_frame()
            c.close_stdin()
            assert c.wait_exit() == 0, "EOF 退出码应为 0"
            c.assert_stdout_closed()          # 只许有「流关闭」哨兵，不许再吐内容
            assert "Traceback" not in c.stderr_text()
        finally:
            c.shutdown()

    def test_stderr_has_diagnostic_and_no_traceback_across_a_session(self, tmp_path):
        c = McpChild(tmp_path)
        try:
            c.expect = 5
            c.send(rpc(1, "initialize", {"protocolVersion": M.PROTOCOL_VERSION,
                                         "capabilities": {}, "clientInfo": {"name": "t"}}))
            c.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            c.sent -= 1                       # 通知不该有帧
            c.send(rpc(2, "tools/list"))
            c.send(call(3, "voice_parse_command", {"text": "经理说这个保本保息"}))
            c.send(call(4, "check_wmp_code", {"code": "Z1000123456789"}))
            c.send(call(5, "history_stats", {}))
            frames = c.frames()
            assert [f["id"] for f in frames] == [1, 2, 3, 4, 5], "帧数/顺序与请求不符"
            assert all("error" not in f for f in frames), frames
            text, is_err = content_of(frames[2])
            assert is_err is False and json_body(text)["action"] == "talk"
        finally:
            c.close_stdin()
            assert c.wait_exit() == 0
            err = c.stderr_text()
            assert "Traceback" not in err, err[-600:]
            assert "licai-guardian" in err, "启动日志应在 stderr：%r" % err[-300:]


# ----------------------------------------------------------------- 3. 进程内补测

def test_write_message_emits_one_line_of_utf8_json():
    old = sys.stdout
    buf = io.StringIO()
    try:
        sys.stdout = buf
        M.write_message({"jsonrpc": "2.0", "id": 1,
                         "result": {"content": [{"type": "text", "text": "🔴 红线"}]}})
    finally:
        sys.stdout = old
    out = buf.getvalue()
    assert out.endswith("\n") and out.count("\n") == 1, repr(out)
    assert json.loads(out)["result"]["content"][0]["text"] == "🔴 红线"


def test_serve_over_stringio_emits_exactly_the_request_frames():
    stdin = io.StringIO(
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
        + json.dumps(rpc(1, "ping")) + "\n" + "\n"
        + json.dumps(call(2, "risk_profile_score", {"answers": "2,2,1,2,2,1"})) + "\n")
    old_in, old_out = sys.stdin, sys.stdout
    buf = io.StringIO()
    try:
        sys.stdin, sys.stdout = stdin, buf
        M.serve()
    finally:
        sys.stdin, sys.stdout = old_in, old_out
    lines = [x for x in buf.getvalue().splitlines() if x.strip()]
    assert len(lines) == 2, lines            # 通知不回帧、空行跳过
    assert json.loads(lines[0])["id"] == 1
    frame = json.loads(lines[1])
    assert frame["id"] == 2 and frame["result"]["isError"] is False
    assert "R" in json_body(frame["result"]["content"][0]["text"])["等级"]


def test_handle_request_shape_for_non_object_and_unknown_method():
    assert M.handle_request("nope")["error"]["code"] == -32600
    assert M.handle_request(rpc(9, "nothing/here"))["error"]["code"] == -32601
    assert M.handle_request({"jsonrpc": "2.0", "method": "ping"}) is None
    assert M.handle_request(rpc(10, "tools/call", "not-an-obj"))["error"]["code"] == -32602


def test_scrub_reuses_kb_cli_redacted_for_every_dict_level():
    src = SCRIPT.read_text(encoding="utf-8")
    assert "redacted(" in src, "脱敏必须复用 kb_cli.redacted，不许另写一份"
    assert "_SECRET_KEYS" not in src, "本模块不该自带第二份凭证键名表"
    masked = M._scrub({"options": {"token": "T", "path": "P"},
                       "nested": [{"webhook": "W"}, "plain-string"]})
    assert masked == {"options": {"token": "已配置", "path": "P"},
                      "nested": [{"webhook": "已配置"}, "plain-string"]}, masked


def test_main_cli_flags_report_the_derived_count(capsys):
    assert M.main(["--list-tools"]) == 0
    out = capsys.readouterr().out
    assert "工具数：%d" % M.tool_count() in out and "talk_analyze" in out
    assert M.main(["--help"]) == 0
    assert "工具数：%d" % M.tool_count() in capsys.readouterr().out
    assert M.main(["--selftest"]) == 0
    body = json.loads(capsys.readouterr().out)
    assert body["tool_count"] == M.tool_count() and body["schema_ok"] is True


def test_no_binary_artifacts_left_in_the_tree():
    """上面这些真子进程调用之后，交付树里仍不许有 .pyc/.db/.pytest_cache。"""
    bad = [str(p) for p in ROOT.rglob("__pycache__")]
    bad += [str(p) for p in ROOT.rglob("*.pyc")]
    bad += [str(p) for p in ROOT.rglob(".pytest_cache")]
    bad += [str(p) for p in ROOT.rglob("*.db")]
    bad += [str(p) for p in ROOT.rglob("*.sqlite")]
    assert not bad, bad
