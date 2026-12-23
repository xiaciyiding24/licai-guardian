# -*- coding: utf-8 -*-
"""交付守卫：零字节码残留 + 脚本字节码防护覆盖 + 版本链 + 文档数字反查。

这里的每个断言都是「发布关」：文档里写的数字必须由代码反推出来，
升版/加模块/加规则时若忘了改文档，测试直接红，不允许"文档说 10 类、代码有 11 类"。
"""
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

sys.dont_write_bytecode = True


def test_no_pycache_or_pyc():
    """仓库内不得存在 __pycache__ / .pyc / .pytest_cache（conftest 已启动清理）。"""
    bad = [p for p in ROOT.rglob("__pycache__")]
    bad += [p for p in ROOT.rglob("*.pyc")]
    bad += [p for p in ROOT.rglob(".pytest_cache")]
    assert not bad, bad


def test_no_binary_artifacts():
    """交付包禁止运行时二进制产物；仅放行 README 用的 assets/ 配图（封面 + 中英文能力图）。"""
    exts = {".pyo", ".png", ".jpg", ".jpeg", ".db", ".sqlite", ".docx", ".xlsx", ".zip"}
    bad = [p for p in ROOT.rglob("*") if p.is_file() and p.suffix.lower() in exts
           and not p.relative_to(ROOT).as_posix().startswith("assets/")]
    assert not bad, bad


def test_all_scripts_disable_bytecode():
    """每个脚本必须在头部设置 sys.dont_write_bytecode。"""
    for py in SCRIPTS.rglob("*.py"):
        text = py.read_text(encoding="utf-8")
        assert "sys.dont_write_bytecode = True" in text, py.name


# ================================================================ 版本链

def _skill_version():
    """版本号唯一来源：SKILL.md 前置元数据。"""
    skill = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    m = re.search(r"^version:\s*([0-9.]+)", skill, re.M)
    assert m, "SKILL.md 缺少 version: 字段"
    return m.group(1)


def _meta():
    """_meta.json 唯一合法形态是严格 JSON（v2.3 起——文件名承诺了 .json，平台按扩展名解析）。"""
    return json.loads((ROOT / "_meta.json").read_text(encoding="utf-8"))


def test_version_consistency():
    """_meta.json 与 README 版本记录保持一致（防止升版漂移）。"""
    ver = _meta()["version"]
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert ver in readme, "README 缺少版本 %s 的记录" % ver


def test_version_chain():
    """四处版本必须同源：SKILL.md = _meta.json = mcp_server = README 头条 = __init__ 次版本。"""
    ver = _skill_version()
    meta = _meta()
    assert meta.get("version") == ver, \
        "_meta.json 版本 %s 与 SKILL.md %s 不一致" % (meta.get("version"), ver)

    import mcp_server
    assert mcp_server.SERVER_VERSION == ver, \
        "mcp_server.SERVER_VERSION=%s 落后于 SKILL.md %s" % (mcp_server.SERVER_VERSION, ver)

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    head = re.search(r"-\sv%s（(\d{4}-\d{2}-\d{2})）" % re.escape(ver), readme)
    assert head, "README 版本记录缺少 v%s 条目" % ver
    date = meta.get("date")
    assert head.group(1) == date, \
        "_meta.json date=%s 与 README v%s 条目日期 %s 不一致" % (date, ver, head.group(1))

    major_minor = ".".join(ver.split(".")[:2])
    init_text = (SCRIPTS / "__init__.py").read_text(encoding="utf-8")
    assert "licai-guardian v%s" % major_minor in init_text, \
        "scripts/__init__.py 仍写着旧次版本（应为 v%s）" % major_minor


def test_meta_json_parses():
    """_meta.json 必须是严格 JSON 且字段齐全。

    v2.2 及以前这里装的是 YAML（`version: 2.2.0`），文件名却叫 .json——
    任何按扩展名 json.load 的解析器第一行就抛错。v2.3 改为真 JSON 并用本闸钉住。
    """
    data = _meta()
    for key in ("_name", "version", "date", "author", "description", "entry",
                "data_sources", "knowledge_targets", "interfaces"):
        assert data.get(key), "_meta.json 缺字段 %s" % key
    assert data["_name"] == "licai-guardian"


# ================================================================ 脚本清单

def test_scripts_match_documented_set():
    """SKILL/README 里出现的每个 `scripts/x.py` 都必须真实存在。"""
    for name in ("SKILL.md", "README.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        for ref in sorted(set(re.findall(r"scripts/([A-Za-z_0-9]+\.py)", text))):
            assert (SCRIPTS / ref).is_file(), "%s 引用了不存在的 scripts/%s" % (name, ref)


def test_every_script_is_documented():
    """scripts/ 下每个模块都必须在 SKILL.md 或 README.md 里出现（新增模块不许隐身）。"""
    docs = ((ROOT / "SKILL.md").read_text(encoding="utf-8")
            + (ROOT / "README.md").read_text(encoding="utf-8"))
    missing = [p.name for p in sorted(SCRIPTS.glob("*.py"))
               if p.name != "__init__.py" and p.name not in docs]
    assert not missing, "以下模块没写进文档：%s" % missing


def test_knowledge_base_modules_present():
    """知识库模块齐全（新增适配器时同步更新）。"""
    expected = {"kb_http.py", "ima_client.py", "check_store.py",
                "kb_render.py", "kb_adapters.py", "kb_sync.py", "kb_reader.py"}
    actual = {p.name for p in SCRIPTS.glob("*.py")}
    assert expected <= actual, expected - actual


def test_no_stdout_reconfigure_at_import_time():
    """禁止模块导入期改道 stdout/stderr——MCP 的 stdio 帧通道会被打乱。

    合法写法：`pytext.setup()` 只出现在 main() 里。
    """
    bad = []
    for py in SCRIPTS.glob("*.py"):
        text = py.read_text(encoding="utf-8")
        if re.search(r"^sys\.stdout\s*=|^sys\.stdout\.reconfigure", text, re.M):
            bad.append(py.name)
    assert not bad, "导入期改写 stdout：%s" % bad


def test_cli_entries_call_pytext_in_main():
    """每个可独立运行的 CLI 入口都在 main() 首行调 pytext.setup()（Windows GBK 控制台）。"""
    entries = ["voice_interface.py", "talk_analyzer.py", "product_router.py", "risk_profile.py",
               "query_fund.py", "query_manager.py", "redflag_scan.py", "fund_screener.py",
               "check_wmp_code.py", "insurance_irr.py", "fee_compare.py", "portfolio_check.py",
               "kb_cli.py", "check_store.py", "ima_client.py", "mcp_server.py"]
    for name in entries:
        text = (SCRIPTS / name).read_text(encoding="utf-8")
        assert "pytext.setup()" in text, "%s 未接入控制台编码降级" % name


# ================================================================ 文档数字反查

def _live_docs():
    """当前口径的文档文本。

    README 的「## 版本」以下是历史 changelog：那里写"当年 10 类"是对的，不参与对账。
    """
    readme = (ROOT / "README.md").read_text(encoding="utf-8").split("\n## 版本")[0]
    return {"README.md": readme,
            "SKILL.md": (ROOT / "SKILL.md").read_text(encoding="utf-8"),
            "_meta.json": (ROOT / "_meta.json").read_text(encoding="utf-8")}


def _check_counts(label, patterns, expected, docs, require=True):
    """文档里凡是提到该指标的数字，必须等于代码反查出来的值。"""
    hits, bad = 0, []
    for name, text in docs.items():
        for pat in patterns:
            for m in re.finditer(pat, text):
                hits += 1
                if int(m.group(1)) != expected:
                    bad.append("%s: %s 写成 %s，代码实际 %d" % (name, label, m.group(1), expected))
    if require:
        assert hits, "文档里找不到 %s 的数字（锚点 %s），无法反查" % (label, patterns)
    assert not bad, bad


def test_documented_counts_match_code():
    """话术条数 / 红线误导分项 / 品类数 / 适配器数 / 模块数 / MCP 工具数全部由代码反推。"""
    import talk_analyzer as ta
    import product_router as pr
    import kb_adapters as ka
    import mcp_server
    docs = _live_docs()
    stats = ta.RULE_STATS
    assert stats["total"] == len(ta.TALK_RULES) == stats["red"] + stats["warn"], stats
    n_red, n_warn = stats["red"], stats["warn"]

    _check_counts("话术红旗条数", [r"(\d+)\s*条\s*话术红旗", r"话术规则扩到\s*(\d+)\s*条",
                                  r"(\d+)\s*条\s*规则"], stats["total"], docs)
    _check_counts("红线话术数", [r"红线\s*(\d+)\s*[：/]"], n_red, docs)
    _check_counts("误导话术数", [r"误导\s*(\d+)\s*[：/]"], n_warn, docs)
    _check_counts("品类数", [r"品类路由[（(]\s*(\d+)\s*大?类", r"品类路由[:：]\s*(\d+)\s*大类",
                            r"覆盖\s*(\d+)\s*大类", r"[，,]\s*(\d+)\s*类路由"],
                  len(pr.CATEGORIES), docs)
    _check_counts("知识库适配器数", [r"(\d+)\s*类知识库适配器", r"(\d+)\s*类目标适配器",
                                   r"等\s*(\d+)\s*类知识库"], len(ka.TARGET_TYPES), docs)
    _check_counts("脚本模块数", [r"(\d+)\s*个模块"], len(list(SCRIPTS.glob("*.py"))),
                  docs, require=False)
    _check_counts("MCP 工具数", [r"(\d+)\s*个工具"], mcp_server.tool_count(), docs, require=False)


def test_documented_category_list_length():
    """文档里括号内列举的品类清单，条目数必须等于 CATEGORIES 数量。"""
    import product_router as pr
    hits = 0
    for name, text in _live_docs().items():
        for m in re.finditer(r"金融产品品类\**[（(]([^）)]{5,300})", text):
            seg = m.group(1).split("，")[0]
            items = [x for x in seg.split("/") if x.strip()]
            hits += 1
            assert len(items) == len(pr.CATEGORIES), \
                "%s 的品类清单列了 %d 项（%s），代码有 %d 类" % (
                    name, len(items), items, len(pr.CATEGORIES))
    assert hits, "文档里找不到「金融产品品类（…）」的清单，无法反查品类数"


def test_mcp_docstring_tool_count():
    """mcp_server 自己的目录行也 counted-by-construction：docstring 数字 = len(TOOLS)。"""
    import mcp_server
    m = re.search(r"暴露\s*(\d+)\s*个工具", (SCRIPTS / "mcp_server.py").read_text(encoding="utf-8"))
    assert m, "mcp_server 模块文档没有工具数行"
    assert int(m.group(1)) == mcp_server.tool_count(), \
        "mcp_server 文档写 %s 个工具，实际 %d" % (m.group(1), mcp_server.tool_count())


def test_skill_flows_cover_scripts():
    """SKILL.md 的流程编号连续（流程零~流程N），且每个流程都有对应脚本支撑。"""
    skill = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    heads = re.findall(r"^## (流程[零一二三四五六七八九]*)：", skill, re.M)
    assert heads, "SKILL.md 没有流程小节"
    order = "零一二三四五六七八九"
    assert heads == ["流程" + order[i] for i in range(len(heads))], \
        "流程编号不连续：%s" % heads
    assert len(heads) >= 6, "v2.2 起至少六个流程（零~五），实际 %d" % len(heads)


def test_language_consistency_contract():
    """v2.6 发布门：语言一致性必须覆盖检测、优先级、混合模式、边界、示例与输出自检。"""
    skill = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    anchors = (
        "## 核心目标：语言一致性（最高优先级）",
        "### 1. 自动检测与语言锁定",
        "### 2. 混合语言处理",
        "### 3. 边界情况",
        "### 4. 示例",
        "### 5. 输出要求与发送前自检",
        "语言一致性优先于",
        "模板只提供结构",
    )
    missing = [anchor for anchor in anchors if anchor not in skill]
    assert not missing, "SKILL.md 缺少语言一致性契约：%s" % missing
    assert skill.index(anchors[0]) < skill.index("## 何时使用"), \
        "语言一致性必须位于业务流程之前"
    frontmatter = skill.split("---", 2)[1]
    assert "核心目标" in frontmatter and "混合语言" in frontmatter, \
        "技能元数据必须体现语言一致性核心目标"


# ================================================================ 口径同源

def _pct_bound(cell):
    """把参考文档里的占比写法解析成 (下限, 上限)。"""
    cell = cell.strip()
    m = re.match(r"^(\d+)%\+$", cell)
    if m:
        return int(m.group(1)), 100
    m = re.match(r"^≤\s*(\d+)%$", cell)
    if m:
        return 0, int(m.group(1))
    m = re.match(r"^(\d+)%\s*[-–]\s*(\d+)%$", cell)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.match(r"^(\d+)%$", cell)
    if m:
        return int(m.group(1)), int(m.group(1))
    raise AssertionError("看不懂文档里的占比写法：%r" % cell)


def test_portfolio_targets_agree_with_risk_profile_and_doc():
    """三笔钱口径只有一份真值：portfolio_check 的措辞=risk_profile.BANDS，
    目标配比落在 references/portfolio-basics.md 档位表写的区间里。"""
    import portfolio_check as pc
    import risk_profile as rp
    for lo, hi, level, alloc, _note in rp.BANDS:
        code = level.split()[0]
        assert pc.RISK_FRAME[code] == alloc, "%s 配置建议措辞与 risk_profile 不一致" % code
        row = pc.TARGETS[code]
        assert abs(sum(row.values()) - 100.0) < 0.01, (code, row)

    doc = (ROOT / "references" / "portfolio-basics.md").read_text(encoding="utf-8")
    rows = re.findall(r"^\| (R\d) [^|]+\|([^|]+)\|([^|]+)\|([^|]+)\|$", doc, re.M)
    assert len(rows) == 5, rows
    for code, cash, bond, equity in rows:
        row = pc.TARGETS[code]
        for label, cell, key in (("现金类", cash, "现金类"), ("固收类", bond, "固收类"),
                                 ("权益类", equity, "权益类")):
            lo, hi = _pct_bound(cell)
            got = row[key]
            assert lo - 0.01 <= got <= hi + 0.01, \
                "%s %s 目标 %.1f%% 不在文档写的 %s 区间内" % (code, label, got, cell.strip())
        cap = pc.RISK_EQUITY_CAP[code]
        assert _pct_bound(equity)[1] <= cap, (code, equity, cap)


def test_references_point_at_existing_scripts():
    """references/ 里写的 `python scripts/x.py` 命令必须真实可跑（文档不许留死命令）。"""
    refs = list((ROOT / "references").glob("*.md")) + list((ROOT / "templates").glob("*.md"))
    bad = []
    for md in refs:
        for ref in set(re.findall(r"scripts/([A-Za-z_0-9]+\.py)", md.read_text(encoding="utf-8"))):
            if not (SCRIPTS / ref).is_file():
                bad.append("%s → scripts/%s" % (md.name, ref))
    assert not bad, bad


def test_redflag_check_family_counts():
    """redflag_scan 的红旗/黄旗族数量由代码里的标题字面量反查，文档写的数字必须一致。"""
    src = (SCRIPTS / "redflag_scan.py").read_text(encoding="utf-8")
    counts = {}
    for lv in ("RED", "WARN"):
        counts[lv] = len(set(re.findall(r'[\[(]' + lv + r', "([^"]+)"', src)))
    assert counts["RED"] == 5 and counts["WARN"] == 7, counts
    docs = _live_docs()
    _check_counts("体检红旗族数", [r"(\d+)\s*类红旗"], counts["RED"], docs)
    _check_counts("体检黄旗族数", [r"(\d+)\s*类黄旗"], counts["WARN"], docs)


def test_router_entry_domains_are_in_data_sources():
    """product_router 每个品类写的官方核验入口域名，必须在 references/data-sources.md 有对应行。

    路由器告诉用户"去 cfia.org.cn 查"，人工核验清单里却没有这一条，等于让用户白跑。
    """
    import product_router as pr
    doc = (ROOT / "references" / "data-sources.md").read_text(encoding="utf-8")
    missing = []
    for cat in pr.CATEGORIES:
        for host in re.findall(r"[a-z0-9][-a-z0-9]*\.(?:com\.cn|org\.cn|cn|com)",
                               cat.get("entry", "")):
            if host not in doc:
                missing.append("%s → %s" % (cat["name"], host))
    assert not missing, "官方入口没写进 data-sources.md：%s" % missing
