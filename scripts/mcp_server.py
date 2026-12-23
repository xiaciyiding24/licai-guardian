# -*- coding: utf-8 -*-
"""licai-guardian 的 stdio MCP 服务（纯标准库，行分隔 JSON-RPC 2.0）。

为什么要它：宿主 Agent 原本要用 shell 逐条调 `py scripts/xxx.py`，现在一次 initialize
就能把本 skill 的离线分析器当工具直接调用，结果按 MCP content 回来。

协议：MCP stdio 传输，stdout 每行一条 JSON-RPC 消息；**stdout 是协议帧通道**，
任何诊断/进度/异常一律写 stderr，绝不 print 到 stdout。导入期不碰 stdout 编码
（多个业务模块的 main() 会调 pytext.setup() 改 stdout 编码——那是它们 CLI 的事，
本模块只在 main() 里改道，且协议帧走 sys.stdout.buffer 显式 utf-8，编码怎么切都不影响帧）。

用法：
  py -3.14 scripts/mcp_server.py             # 由 MCP 客户端启动（stdio）
  py -3.14 scripts/mcp_server.py --help      # 人读说明（不进协议循环）
  py -3.14 scripts/mcp_server.py --list-tools # 工具计数+清单（发布门反查用）
  py -3.14 scripts/mcp_server.py --selftest  # 自检 JSON（版本/工具数/离线条目试跑）

暴露 20 个工具（TOOLS 一个可迭代对象，数量由构造决定，不必手写）：
  talk_analyze / product_route / check_wmp_code / insurance_irr_analyze /
  fee_compare_analyze / portfolio_check_analyze / risk_profile_score /
  voice_parse_command / history_latest_check / history_recent_objects /
  history_query_checks / history_product / history_stats / history_redflag_stats /
  kb_list_targets / kb_sync_write / kb_read_digest / kb_read_check / kb_search /
  selfcheck

暂不暴露（另一 agent 正在改，联网依赖，等文档门更新后再补）：
  redflag_scan.scan、query_fund.fund_card、query_manager.*、em_api.*
"""
from __future__ import annotations

import importlib
import json
import os
import sys

sys.dont_write_bytecode = True  # 交付包禁止 .pyc 字节码残留

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)
if BASE not in sys.path:
    sys.path.insert(0, BASE)

SERVER_NAME = "licai-guardian"
SERVER_VERSION = "2.6.0"
PROTOCOL_VERSION = "2024-11-05"

INSTRUCTIONS = (
    "理财守卫 · 银行理财/基金/保险买前核验与防忽悠（离线优先）。"
    "所有工具输出都是购买前风险教育与核验路径，不构成投资建议；"
    "🔴 红旗=疑似违规或骗局，应立即停止转账与签约；"
    "🟡 黄旗=销售误导或费用陷阱，应先问清再决定；✅ 只代表未检出已知红旗，不等于保本。"
    "凭证（token/webhook/api_key 等）在任何工具结果里都只回‘已配置’，不回原值。")

# --------------------------------------------------------------- 惰性导入
# 业务模块一律按需导入（连离线分析器也是），两条理由：
# 1. 本服务必须能在零第三方包（requests 也没装）的环境里 import 成功——快、干净；
# 2. 某个模块正在被别的 agent 改、暂时 import 失败（哪怕语法错）时，只有对应工具回
#    isError，协议循环照跑，宿主不会看到一个起不来的 server。

_LAZY_CACHE = {}


def _mod(name):
    """导入 scripts/ 下的业务模块（失败时抛中文错误，不冒 traceback）。"""
    if name not in _LAZY_CACHE:
        try:
            _LAZY_CACHE[name] = importlib.import_module(name)
        except Exception as exc:  # noqa: BLE001
            raise ValueError("模块 %s 当前不可用：%s" % (name, exc)) from None
    return _LAZY_CACHE[name]


class _Lazy(object):
    """模块代理：属性访问时才 import，让处理器代码保持 `talk_analyzer.analyze(...)` 原样。"""

    def __init__(self, name):
        object.__setattr__(self, "_name", name)

    def __getattr__(self, attr):
        return getattr(_mod(object.__getattribute__(self, "_name")), attr)


talk_analyzer = _Lazy("talk_analyzer")
product_router = _Lazy("product_router")
check_wmp_code = _Lazy("check_wmp_code")
insurance_irr = _Lazy("insurance_irr")
fee_compare = _Lazy("fee_compare")
portfolio_check = _Lazy("portfolio_check")
risk_profile = _Lazy("risk_profile")
voice_interface = _Lazy("voice_interface")


def log(message):
    """诊断只进 stderr。"""
    print("[%s] %s" % (SERVER_NAME, message), file=sys.stderr, flush=True)


# --------------------------------------------------------------- 结果封装

def _scrub(obj):
    """递归打码凭证字段。

    脱敏逻辑只有 kb_cli.redacted 一份（键名集合 + ‘已配置’写法都在它里面），
    这里逐层调用它，不另写第二个 masker。
    """
    if isinstance(obj, list):
        return [_scrub(v) for v in obj]
    if not isinstance(obj, dict):
        return obj
    safe = _kb_cli().redacted(obj)
    return {k: _scrub(v) for k, v in safe.items()}


def _kb_cli():
    return _mod("kb_cli")


def _text(payload):
    """工具输出统一为可读 JSON 文本（str 原样，其它序列化，凭证先打码）。"""
    if isinstance(payload, str):
        return payload
    return json.dumps(_scrub(payload), ensure_ascii=False, indent=2, default=str)


def _flag_markdown(res, renderer, *args):
    """markdown=true 时把白话报告拼在 JSON 后面（人/Agent 都能直接贴给客户看）。"""
    text = _text(res)
    if args:
        return text + "\n\n" + renderer(res, *args)
    return text + "\n\n" + renderer(res)


# --------------------------------------------------------------- 参数小工具

def _want(args, key, what, required=True):
    """取必填参数，缺失时给小白能照做的中文理由。"""
    val = args.get(key)
    if val is None or (isinstance(val, str) and not val.strip()):
        if required:
            raise ValueError("缺少参数 %s：%s" % (key, what))
    return val


def _as_list(value):
    """把 'checks,digest' / 逗号中文顿号 之类转成 list。"""
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return [p.strip() for p in str(value).replace("，", ",").replace("、", ",").split(",")
            if p.strip()]


def _as_answers(value):
    """风险问卷答案 → 6 个 1-4 整数（接受 [2,2,1,2,2,1] 或 '2,2,1,2,2,1'）。"""
    raw = _as_list(value)
    if not raw:
        raise ValueError("缺少参数 answers：需要 6 个 1-4 的答案，如 '2,2,1,2,2,1'"
                         "（每题选第几项就填几，1 到 4）")
    answers = []
    for token in raw:
        try:
            answers.append(int(float(token)))
        except (TypeError, ValueError):
            raise ValueError("answers 里有非数字项：%s。应为 6 个 1-4 的整数" % token) from None
    return answers


def _float_arg(args, key, default=None):
    val = args.get(key)
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        raise ValueError("参数 %s 得是数字，收到的是 %r" % (key, val)) from None


def _int_arg(args, key, default=None):
    val = args.get(key)
    if val is None or val == "":
        return default
    try:
        return int(float(val))
    except (TypeError, ValueError):
        raise ValueError("参数 %s 得是整数，收到的是 %r" % (key, val)) from None


def _bool_arg(args, key):
    val = args.get(key)
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "y", "是", "要")
    return bool(val)


def _side(args, key, shorthand_key, label):
    """A/C 一侧费率：既收 {申购费%,年费%,赎回费%} 对象，也收 '0.15/1.50/0.50' 简写。"""
    raw = args.get(key)
    if raw is None and shorthand_key:
        raw = args.get(shorthand_key)
    if raw is None:
        raise ValueError("缺少 %s 份额费率：给对象 {\"申购费%\":0.15,\"年费%\":1.50,"
                         "\"赎回费%\":0.50}，或简写字符串 \"0.15/1.50/0.50\"" % label)
    if isinstance(raw, str):
        return fee_compare.parse_rate_triple(raw, label)
    if isinstance(raw, dict):
        return fee_compare.norm_side(raw, label)
    raise ValueError("%s 份额费率格式不对：只能是对象或 '申购/年费/赎回' 简写字符串" % label)


def _cash_table(args):
    """现金价值表：优先 table 对象 {年份: 金额}，其次 table_text 口语整段解析。"""
    table = args.get("table")
    if isinstance(table, dict) and table:
        return table
    if isinstance(table, str) and table.strip():
        # 宿主端常照抄 CLI 的 `--table "1:60000,5:210000"` 写法，同一串文本照样解析
        return insurance_irr.cash_value_table(table)
    text = args.get("table_text")
    if isinstance(text, str) and text.strip():
        return insurance_irr.cash_value_table(text)
    raise ValueError("缺少现金价值表：table 传 {\"5\": 92000, \"10\": 105000}"
                     "（年份: 第年退保能拿回的现金价值，元），或 table_text 直接粘贴"
                     "「5:9.2万 10:10.5万 20:15万」这样的一行一条原文")


def _target_for(args):
    """按 target 名称取已登记知识库目标；没登记就给白话指引。"""
    kb_reader = _mod("kb_reader")
    kb_sync = _mod("kb_sync")
    name = str(args.get("target") or "").strip()
    targets = kb_sync.list_targets()
    if not targets:
        raise ValueError("还没有登记过知识库目标。先跑："
                         "python scripts/kb_cli.py add-target --name 本地库 "
                         "--type markdown --path \"D:/kb/理财查验\"")
    if name:
        t = kb_reader.get_target(name)
        if t is None:
            raise ValueError("找不到知识库目标『%s』，已登记的有：%s"
                             % (name, "、".join(x["name"] for x in targets)))
        return t
    for t in targets:
        if t["type"] not in kb_reader.UNSUPPORTED_READ:
            return t
    raise ValueError("已登记的目标（%s）不支持本地读回，请指定 target 参数"
                     % "、".join(x["name"] for x in targets))


# --------------------------------------------------------------- 工具实现
# 约定：处理器只做「调既有入口 + 组装结果」，不重写业务逻辑；
# 抛 ValueError 即可由协议层转成 isError:true 的中文说明。


def _autosave(store_fn, *payload, **kwargs):
    """MCP 分析工具自动落库，与命令行口径一致；失败隔离且不改变工具返回。

    store_result 自身会吞异常并回 {'error': ...}：这里必须把这类"静默没写进去"
    记到 stderr，否则工具照样出结果、档案却一直是空的（v2.5 修）。
    """
    try:
        saved = store_fn(*payload, **kwargs)
    except Exception as exc:  # noqa: BLE001  档案写入不该让分析工具失败
        log("自动落库失败：%s" % exc)
        return None
    if isinstance(saved, dict) and saved.get("error"):
        log("自动落库失败：%s" % saved["error"])
    return saved


def _tool_talk_analyze(args):
    text = str(_want(args, "text", "把销售/客户经理原话整段贴进来，越接近原文越好") or "")
    res = talk_analyzer.analyze(text)
    _autosave(talk_analyzer.store_result, res)
    if _bool_arg(args, "markdown"):
        return _flag_markdown(res, talk_analyzer.render_md)
    return _text(res)


def _tool_product_route(args):
    name = str(_want(args, "name", "产品名或品类关键词，如「增额终身寿」「养老理财」") or "")
    res = product_router.route(name)
    _autosave(product_router.store_result, res)
    payload = {"输入": res.get("输入"), "品类": res["name"], "是什么": res["intro"],
               "门槛与红线": res["threshold"], "买前核验清单": res["check"],
               "官方核验入口": res["entry"], "本 skill 工具": res["commands"],
               "高发话术红旗": res["warn"]}
    if res.get("路由说明"):
        payload["编码路由"] = res["路由说明"]
    if _bool_arg(args, "markdown"):
        return _text(payload) + "\n\n" + product_router.render(res)
    return _text(payload)


def _tool_check_wmp_code(args):
    code = str(_want(args, "code", "银行理财产品登记编码（Z 开头 + 13 位数字，共 14 位）") or "")
    ok, msg = check_wmp_code.validate(code)
    _autosave(check_wmp_code.store_result, code.strip().upper(), ok, msg)
    return _text({"编码": code.strip().upper(), "格式正确": ok, "说明": msg,
                  "下一步": ("格式只是第一关，必须去中国理财网（chinawealth.com.cn）"
                             "按编码查到在册产品，查不到就是飞单/假产品。") if ok else
                            "先让客户经理给出完整书面编码；拿不出编码的『银行理财』一律别买。"})


def _tool_insurance_irr(args):
    kwargs = {}
    if args.get("product") is not None:
        kwargs["product"] = str(args["product"])
    kwargs["pay"] = _float_arg(args, "pay", 0.0)
    kwargs["pay_years"] = _int_arg(args, "pay_years", 1)
    if args.get("table") or args.get("table_text"):
        kwargs["table"] = _cash_table(args)
    if args.get("at") is not None and args.get("value") is not None:
        kwargs["at"] = _int_arg(args, "at")
        kwargs["value"] = _float_arg(args, "value")
    for k in ("guaranteed", "demo", "ref", "total_premium"):
        if args.get(k) is not None and args.get(k) != "":
            kwargs[k] = _float_arg(args, k)
    res = insurance_irr.analyze(**kwargs)
    _autosave(insurance_irr.store_result, res)
    if _bool_arg(args, "markdown"):
        return _flag_markdown(res, insurance_irr.render_md)
    return _text(res)


def _tool_fee_compare(args):
    kwargs = {"a": _side(args, "a", "a_rates", "A"),
              "c": _side(args, "c", "c_rates", "C")}
    if args.get("product") is not None:
        kwargs["product"] = str(args["product"])
    kwargs["amount"] = _float_arg(args, "amount", 10000.0)
    if args.get("hold_days") is not None and args.get("hold_days") != "":
        kwargs["hold_days"] = _int_arg(args, "hold_days")
    for k in ("a_code", "c_code"):
        if args.get(k):
            kwargs[k] = str(args[k])
    res = fee_compare.analyze(**kwargs)
    _autosave(fee_compare.store_result, res)
    if _bool_arg(args, "markdown"):
        return _flag_markdown(res, fee_compare.render_md)
    return _text(res)


def _tool_portfolio_check(args):
    raw = args.get("holdings")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise ValueError("缺少参数 holdings：把持仓写成「代码:金额」，如 "
                         "005827:20000,161725:1万（金额单位元，支持万/中文逗号换行）")
    if isinstance(raw, (list, tuple)):
        holdings = [dict(x) if isinstance(x, dict) else x for x in raw]
    else:
        holdings = portfolio_check.parse_holdings(str(raw))
    kwargs = {"holdings": holdings}
    if isinstance(args.get("metrics"), dict) and args["metrics"]:
        kwargs["metrics"] = args["metrics"]  # 不传=不联网，一律「未能核验」
    if args.get("risk"):
        kwargs["risk"] = str(args["risk"])
    if args.get("monthly_expense") is not None and args.get("monthly_expense") != "":
        kwargs["monthly_expense"] = _float_arg(args, "monthly_expense")
    if args.get("cash_amount") is not None and args.get("cash_amount") != "":
        kwargs["cash_amount"] = _float_arg(args, "cash_amount")
    if args.get("label"):
        kwargs["label"] = str(args["label"])
    res = portfolio_check.analyze(**kwargs)
    plan = None
    if _bool_arg(args, "with_plan"):
        plan = portfolio_check.rebalance_plan(res, kwargs.get("risk"))
    _autosave(portfolio_check.store_result, res, plan=plan)
    payload = res if plan is None else dict(res, 调整方案=plan)
    if _bool_arg(args, "markdown"):
        return _text(payload) + "\n\n" + portfolio_check.render_md(res, plan)
    return _text(payload)


def _tool_risk_profile(args):
    # show_questions 是"先拿题目问用户"的第一步，此时还没 answers；
    # 不能先校验 answers，否则工具描述承诺的标准用法必然报错（v2.5 修）。
    if args.get("show_questions"):
        return _text({"题目": [{"题号": i + 1, "问题": q, "选项": opts}
                              for i, (q, opts) in enumerate(risk_profile.QUESTIONS)],
                      "填法": "answers 传 6 个 1-4 的整数（选第几项就填几），如 '2,2,1,2,2,1'",
                      "总分": "%d-%d，档位见 R1-R5" % (risk_profile.BANDS[0][0],
                                                    risk_profile.BANDS[-1][1])})
    answers = _as_answers(args.get("answers"))
    p = risk_profile.profile_of(answers)
    _autosave(risk_profile.store_result, p, answers)
    return _text(p)


def _tool_voice_parse(args):
    text = str(_want(args, "text", "用户随口说的那句话，如「经理说这个保本保息稳赚不赔」") or "")
    cmd = voice_interface.parse_command(text)
    return _text({"action": cmd.action, "code": cmd.code, "query": cmd.query,
                  "talk_text": cmd.talk_text, "raw": cmd.raw,
                  "说明": "action 是路由意图：talk 走 talk_analyze，route 走 product_route，"
                          "wmp 走 check_wmp_code，profile 走 risk_profile_score，"
                          "manager/checkup 需要联网体检（本服务暂未暴露）；"
                          "unknown 表示没听懂，请让用户换个说法"})


def _tool_history_latest(args):
    check_store = _mod("check_store")
    code = args.get("code")
    kind = args.get("kind")
    row = check_store.latest_check(code=str(code) if code else None,
                                   kind=str(kind) if kind else None,
                                   db_path=args.get("db_path") or None)
    if row is None:
        return _text({"结果": None,
                      "说明": "历史库里还没有这条查验记录（代码：%s，类型：%s）。"
                              "先跑一次对应的核验/体检工具，结果会自动落库。"
                              % (code or "不限", kind or "不限")})
    return _text(row)


def _tool_history_recent(args):
    check_store = _mod("check_store")
    limit = _int_arg(args, "limit", 8)
    rows = check_store.recent_objects(limit=max(1, min(200, limit)),
                                       db_path=args.get("db_path") or None)
    if not rows:
        return _text({"结果": [], "说明": "还没查过任何产品。先用 talk_analyze / "
                                          "check_wmp_code / portfolio_check_analyze 跑一次。"})
    return _text({"最近查验对象": rows, "说明": "按最后一次查验日期倒序；reds 是累计红旗条数"})


def _tool_history_query(args):
    check_store = _mod("check_store")
    filters = {}
    for key in ("kind", "code", "date"):
        if args.get(key):
            filters[key] = str(args[key])
    if args.get("min_red") is not None and args.get("min_red") != "":
        filters["min_red"] = _int_arg(args, "min_red")
    limit = _int_arg(args, "limit", 50)
    rows = check_store.query_checks(limit=max(1, min(500, limit)),
                                    with_findings=_bool_arg(args, "with_findings"),
                                    db_path=args.get("db_path") or None, **filters)
    return _text({"条数": len(rows), "记录": rows,
                  "说明": "没有记录不等于没问题——只是这台机器上还没查过。"})


def _tool_history_product(args):
    check_store = _mod("check_store")
    code = str(_want(args, "code", "要复查的产品代码，如 005827 或 Z1 开头的 14 位编码") or "")
    rows = check_store.product_history(code, db_path=args.get("db_path") or None)
    if not rows:
        return _text({"代码": code, "历史": [],
                      "说明": "这个代码没有历史查验记录，先跑一次体检再复查。"})
    return _text({"代码": code, "次数": len(rows), "历史": rows,
                  "趋势": [ "%s：%s（红旗 %s）" % (r.get("check_date"), r.get("verdict"),
                                                   r.get("red")) for r in rows]})


def _tool_history_stats(args):
    check_store = _mod("check_store")
    return _text(check_store.stats(db_path=args.get("db_path") or None))


def _tool_history_redflag_stats(args):
    check_store = _mod("check_store")
    return _text(check_store.redflag_stats(db_path=args.get("db_path") or None))


def _tool_kb_list_targets(args):
    kb_sync = _mod("kb_sync")
    targets = kb_sync.list_targets()
    return _text({"数量": len(targets),
                  "目标": [dict(t, options=_kb_cli().redacted(t.get("options") or {}))
                          for t in targets],
                  "说明": "凭证字段只显示『已配置』，不回原值；"
                          "要登记目标请用 kb_cli.py add-target。"})


def _tool_kb_sync_write(args):
    kb_sync = _mod("kb_sync")
    what = _as_list(args.get("what"))
    res = kb_sync.sync(check_date=str(args.get("check_date") or ""),
                       target=str(args.get("target") or ""), what=what,
                       db_path=args.get("db_path") or None)
    return _text(res)


def _tool_kb_read_digest(args):
    kb_reader = _mod("kb_reader")
    check_store = _mod("check_store")
    date = str(args.get("date") or "").strip() or check_store.today()
    res = kb_reader.read_digest(date, _target_for(args))
    if isinstance(res, dict):
        res = dict(res, 日期=date)
    return _text(res)


def _tool_kb_read_check(args):
    kb_reader = _mod("kb_reader")
    code = str(_want(args, "code", "要读回查验卡的产品代码，如 005827") or "")
    res = kb_reader.read_check(code, _target_for(args),
                              kind=str(args.get("kind") or ""))
    return _text(res)


def _tool_kb_search(args):
    kb_reader = _mod("kb_reader")
    query = str(_want(args, "query", "检索词，如「蓝筹」「保本」") or "")
    res = kb_reader.search_kb(query, _target_for(args))
    return _text(res)


def _tool_selfcheck(_args):
    names = [t["name"] for t in TOOLS]
    probes = []
    for name, arguments in (("talk_analyze", {"text": "这个保本保息，稳赚不赔"}),
                            ("check_wmp_code", {"code": "Z1000123456789"}),
                            ("risk_profile_score", {"answers": "2,2,1,2,2,1"})):
        try:
            out = call_tool(name, arguments)
            probes.append({"tool": name, "ok": bool(out), "chars": len(out or "")})
        except Exception as exc:  # noqa: BLE001
            probes.append({"tool": name, "ok": False, "error": str(exc)})
    return _text({"name": SERVER_NAME, "version": SERVER_VERSION,
                  "protocolVersion": PROTOCOL_VERSION,
                  "tool_count": len(names), "tools": names,
                  "schema_ok": all(_valid_schema(t) for t in TOOLS),
                  "offline_probes": probes,
                  "excluded_network_tools": ["redflag_scan.scan", "query_fund.fund_card",
                                              "query_manager", "em_api.*"]})


def _valid_schema(tool):
    schema = tool.get("inputSchema")
    return (isinstance(schema, dict) and schema.get("type") == "object"
            and isinstance(schema.get("properties"), dict)
            and isinstance(schema.get("required"), list)
            and bool(str(tool.get("description") or "").strip()))


# --------------------------------------------------------------- 工具注册
# 一个可迭代对象 = 目录本身：工具数量与清单只能从这里来，文档不得手写数字。

TOOLS = [
    {
        "name": "talk_analyze",
        "description": "【旗舰·防忽悠首选】销售话术红旗分析：把客户经理/销售人员说过的原话"
                       "（或微信聊天、录音转写文本）整段贴进来，离线规则引擎逐条回"
                       "「销售说X → 实际含义Y → 下一步反制动作」。用户说"
                       "“他跟我讲保本保息…”“帮我看看这段对话靠不靠谱”时用。"
                       "🔴 命中红线=对方在违规承诺或诈骗，对小白意味着立刻停止转账、别再听解释；"
                       "🟡 = 典型销售误导，要按给出的问题当面问清再决定；"
                       "✅ 只说明没说过头话，仍要另查产品登记信息，绝不等于保本。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string",
                         "description": "销售原话文本，多行/聊天记录直接粘贴，别改写润色"},
                "markdown": {"type": "boolean",
                             "description": "true 时追加人可读的《话术红旗分析报告》(Markdown)"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "product_route",
        "description": "品类路由 + 官方核验入口：给产品名/关键词（或登记编码），判断它到底属于"
                       "哪一类（保险/养老理财/银行理财/公募/存款/券商/期货衍生品…），并给出该品类的"
                       "门槛红线、买前核验清单、官方核验网站与该品类高发话术。用户问"
                       "“这是个什么东西”“银行推荐的这款合理吗”时先用它定品类。"
                       "结果里的『高发话术红旗』是这一品类最常用来骗小白的说法，逐条对着问；"
                       "路由到「未能识别」时说明关键词不足，需要用户提供合同抬头或编码。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string",
                         "description": "产品名、宣传页标题或品类关键词，也接受 Z 开头 14 位登记编码"},
                "markdown": {"type": "boolean", "description": "true 时追加完整路由卡片(Markdown)"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "check_wmp_code",
        "description": "银行理财产品登记编码格式核验（纯离线，只查格式不查在册）：正规编码是 Z + 13 位"
                       "数字共 14 位。用户拍下产品页说“这个编码对不对/能不能查”时用。"
                       "格式不对=大概率假产品或口播错号，让销售出具完整书面编码；格式对≠产品真——"
                       "必须再去中国理财网按编码查到在册记录，查不到就是飞单/假理财（红旗）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "理财产品登记编码，Z 开头 14 位"},
            },
            "required": ["code"],
        },
    },
    {
        "name": "insurance_irr_analyze",
        "description": "储蓄型保险真实收益测算：按保费现金流 + 合同《现金价值表》离线算出实测 IRR"
                       "（真实年化）、回本年数与红旗清单，揭穿“演示利率当保证利率”。用户说"
                       "“这张增额终身寿/年金险划不划算”“第 10 年退保能拿多少”时用。"
                       "🔴 通常意味着实测年化低于合同保证利率或低于参考存款利率、长期才能回本，"
                       "对小白就是“当存款买一定会后悔”；🟡 多为演示≠保证、缺保证利率数据、"
                       "前若干年退保亏本金；先把数字抄进参数再调用，表可以按年一条贴原文。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "product": {"type": "string", "description": "产品名（写进报告标题与归档编码）"},
                "pay": {"type": "number", "description": "每期（每年）缴纳的保费金额，元"},
                "pay_years": {"type": "integer", "description": "缴费年数，1 就是趸交，默认 1"},
                "table": {"type": ["object", "string"],
                          "description": "现金价值表 {\"5\": 92000, \"10\": 105000}，"
                                         "键是保单年度、值是退保可拿金额（元）；"
                                         "照 CLI 写法传 \"1:60000,5:210000\" 这样的字符串也认",
                          "additionalProperties": {"type": "number"}},
                "table_text": {"type": "string",
                               "description": "或直接粘贴表格原文，如 “5:9.2万 10:10.5万 20:15万”"},
                "at": {"type": "integer", "description": "额外测算点：第几个保单年度（配合 value）"},
                "value": {"type": "number", "description": "该年度销售口头承诺能拿到的金额，元"},
                "guaranteed": {"type": "number",
                               "description": "合同载明的保证利率，用数字本身（2.5 表示 2.5%）"},
                "demo": {"type": "number", "description": "销售演示/预期利率，数字本身（如 4.5）"},
                "ref": {"type": "number", "description": "对比参考年化，默认 1.5（银行定期档）"},
                "total_premium": {"type": "number",
                                  "description": "累计总保费（用户明确给了才传，否则按 pay×年数）"},
                "markdown": {"type": "boolean", "description": "true 时追加可给客户看的测算报告(Markdown)"},
            },
            "required": ["pay"],
        },
    },
    {
        "name": "fee_compare_analyze",
        "description": "同一只基金 A/C 份额真实总成本对比：算出费率临界持有天数、各期限成本表与"
                       "推荐份额，防止“该买 A 却推荐 C”（C 的销售服务费是长期隐形扣分）。用户说"
                       "“买 A 类还是 C 类”“我打算拿三年选哪个”时用。"
                       "🔴/🟡 出现在“预计持有已越过临界点却给了 C”“赎回费档位没给全”"
                       "“申购费没打折”等，对小白意味着同一只基金多花的钱是本可以省下的，"
                       "要按输出的问题去问销售。费率可传对象或 '申购/年费/赎回' 简写字符串。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "product": {"type": "string", "description": "基金名称"},
                "amount": {"type": "number", "description": "计划投入金额，元，默认 10000"},
                "a": {"description": "A 类费率：{\"申购费%\":0.15,\"年费%\":1.50,\"赎回费%\":0.5} "
                                      "或简写 \"0.15/1.50/0.50\"（年费=管理+托管+销售服务）",
                      "oneOf": [{"type": "object"}, {"type": "string"}]},
                "c": {"description": "C 类费率，写法同上（C 通常申购费 0，年费含销售服务费）",
                      "oneOf": [{"type": "object"}, {"type": "string"}]},
                "a_rates": {"type": "string", "description": "A 类简写替代写法，如 \"0.15/1.50/0.50\""},
                "c_rates": {"type": "string", "description": "C 类简写替代写法，如 \"0/1.80/0.10\""},
                "hold_days": {"type": "integer", "description": "预计持有天数，用来判是否越过临界点"},
                "a_code": {"type": "string", "description": "A 类份额基金代码（可选）"},
                "c_code": {"type": "string", "description": "C 类份额基金代码（可选）"},
                "markdown": {"type": "boolean", "description": "true 时追加费率对比报告(Markdown)"},
            },
            "required": ["a", "c"],
        },
    },
    {
        "name": "portfolio_check_analyze",
        "description": "持仓集中度体检（离线）：把「005827:20000,161725:1万」这样一串持仓贴进来，"
                       "算各类占比、单一产品/单一经理集中度、与 R1-R5 档位的目标配置偏差、"
                       "活钱（3-6 个月开支）缺口；with_plan=true 另给逐项调整金额（负数=卖出）。"
                       "用户说“帮我看看我的持仓”“这样搭配行不行”时用。"
                       "🔴 常见于单只占比过高/权益远超档位上限/几乎没有活钱，对小白是"
                       "“再涨也经不起一次回撤”，应先减集中度而不是加仓；"
                       "🟡 多为类型未核验、同一管理人重复等需要补资料的问题。"
                       "不传 metrics 就不联网，未核验项会明确标注而不是瞎猜。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "holdings": {"description": "持仓文本（代码:金额，逗号/分号/换行分隔，支持「万」单位）"
                                           "，或 [{\"code\": \"005827\", \"amount\": 20000}] 数组",
                             "oneOf": [{"type": "string"},
                                       {"type": "array", "items": {"type": "object"}}]},
                "risk": {"type": "string", "enum": ["R1", "R2", "R3", "R4", "R5"],
                         "description": "风险档位（先跑 risk_profile_score 得到），不传只提示先测"},
                "monthly_expense": {"type": "number", "description": "每月开支（元），算活钱缺口用"},
                "cash_amount": {"type": "number",
                                "description": "组合外的现金/货币基金金额（元）"},
                "metrics": {"type": "object", "description": "可选：代码→公开指标（名称/类型/回撤等），"
                                                            "缺省则标「未能核验」，不联网",
                            "additionalProperties": {"type": "object"}},
                "label": {"type": "string", "description": "这份持仓的称呼，如「我的养老账户」"},
                "with_plan": {"type": "boolean", "description": "true 时附再平衡调整金额方案"},
                "markdown": {"type": "boolean", "description": "true 时追加体检报告(Markdown)"},
            },
            "required": ["holdings"],
        },
    },
    {
        "name": "risk_profile_score",
        "description": "小白风险画像打分：6 道题（每题选第几项）→ 总分与 R1-R5 档位、建议配置框架、"
                       "特别警示。用户说“我该买哪种风险等级的”“帮我测一下风险承受能力”时用；"
                       "先传 show_questions=true 取题目原文问用户，再拿答案调用。"
                       "结果里的『特别警示』优先于档位本身：钱 1 年内要用或占家庭资产过半时，"
                       "无论测出什么档都只能放货基/存款/短债——这对小白的意义是"
                       "“销售推荐的偏股产品现在不能买”。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "answers": {"description": "6 个 1-4 的整数（每题选项序号），"
                                           "如 [2,2,1,2,2,1] 或 \"2,2,1,2,2,1\"",
                            "oneOf": [{"type": "array", "items": {"type": "integer"},
                                       "minItems": 6, "maxItems": 6},
                                      {"type": "string"}]},
                "show_questions": {"type": "boolean",
                                   "description": "true 时只返回 6 道题与选项原文（不打分）"},
            },
            "required": [],
        },
    },
    {
        "name": "voice_parse_command",
        "description": "口语指令解析（纯函数，不执行）：把用户随口说的一句话识别成意图"
                       "（quit/help/profile/kbstats/history/wmp/route/talk/checkup/manager/unknown）"
                       "与附带的代码/产品名/话术原文，用来决定接下来调哪个工具。用户的话看不出"
                       "要干什么、或一句话里既提代码又提产品名时先用它拆意图。"
                       "action=unknown 表示没听懂（不是坏事），应把原文转成 talk_analyze 或"
                       "追问用户；注意“经理说…”这类引述会被判成 talk 而不是产品名。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "用户原话，全角/口语/带标点都行"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "history_latest_check",
        "description": "查历史：某对象（或某类型）最近一次查验记录，含红旗明细。用户说"
                       "“上次帮我查的那只怎么样了”“这个产品之前查过吗”时用，避免重复核验或"
                       "拿旧结论冒充新结论。返回空说明本机没查过（不代表产品没问题），"
                       "应重新跑对应核验工具；结论里的 red 数变多是恶化信号，要提醒重新体检。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "产品代码/登记编码，留空则取全局最近一条"},
                "kind": {"type": "string", "enum": ["fund", "manager", "wmp", "talk", "profile",
                                                    "route", "screener", "insurance", "fee",
                                                    "portfolio"],
                         "description": "查验类型（可选）"},
                "db_path": {"type": "string", "description": "历史库路径，默认 ~/.licai-guardian/db"},
            },
            "required": [],
        },
    },
    {
        "name": "history_recent_objects",
        "description": "最近查验过的对象清单（代码/名称/末次日期/累计红旗数）。用户只说"
                       "“我最近都查了哪些”“上次那些产品”而没给代码时用，别拿全局最近一条冒充。"
                       "reds 高的对象应建议重新体检/复查，尤其结论是红旗且还没处理时。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 8,
                          "description": "返回条数"},
                "db_path": {"type": "string", "description": "历史库路径（可选）"},
            },
            "required": [],
        },
    },
    {
        "name": "history_query_checks",
        "description": "按类型/代码/日期/最少红旗数过滤历史查验记录。用户说“把 9 月查过的都列出来”"
                       "“我所有命中红旗的基金”时用。传 min_red=1 可以只看有问题的记录，"
                       "对小白等于“先看还没处理的雷”；with_findings=true 连红旗标题与说明一起回，"
                       "便于逐条给反制话术。空结果只说明没查过，不能当作安全结论。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "description": "查验类型，如 fund / talk / wmp"},
                "code": {"type": "string", "description": "产品代码"},
                "date": {"type": "string", "description": "查验日期 YYYY-MM-DD"},
                "min_red": {"type": "integer", "minimum": 0, "description": "只要红旗数≥N 的记录"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 50},
                "with_findings": {"type": "boolean", "description": "true 时附红旗明细"},
                "db_path": {"type": "string", "description": "历史库路径（可选）"},
            },
            "required": [],
        },
    },
    {
        "name": "history_product",
        "description": "单个产品的全部查验历史（按日期升序）+ 趋势摘要，用来复查“红旗变多了还是变少了”。"
                       "用户说“这只基金我之前查过，现在怎么样了”“再看一下上次那只”时用。"
                       "趋势里红旗数上升=恶化，应明确建议重新核验并停止追加投入；"
                       "只有历史、没有今天的结论时，别把旧结论当成当前判断。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "产品代码/登记编码"},
                "db_path": {"type": "string", "description": "历史库路径（可选）"},
            },
            "required": ["code"],
        },
    },
    {
        "name": "history_stats",
        "description": "历史库总览：查过多少天/多少次、各类型分布、红旗总数、最新日期。用户问"
                       "“你到底帮我查了多少东西”“我这些数据都存在哪儿了”时用，也可作为"
                       "「先确认库有没有数据」的第一步。注意各类型为 0 只表示没记录，"
                       "不是「所有产品都安全」。",
        "inputSchema": {"type": "object",
                        "properties": {"db_path": {"type": "string",
                                                   "description": "历史库路径（可选）"}},
                        "required": []},
    },
    {
        "name": "history_redflag_stats",
        "description": "个人红旗画像：最常命中的红旗标题、红旗最多的产品、高频话术规则。用户说"
                       "“我总是踩哪些坑”“哪几只最危险”时用，适合据此给出“下次遇到先问这三句”的"
                       "个性化提醒。top_talk 里反复出现的规则（如保本保息、内部额度）说明对方渠道"
                       "整体不靠谱，对小白是应该直接换渠道的信号，而不是继续砍价。",
        "inputSchema": {"type": "object",
                        "properties": {"db_path": {"type": "string",
                                                   "description": "历史库路径（可选）"}},
                        "required": []},
    },
    {
        "name": "kb_list_targets",
        "description": "列出已登记的知识库/笔记目标（markdown/obsidian/json/sqlite/ima/dify 等）与类型、"
                       "路径、是否联网类型。在写入或读回之前先用它确认有没有目标、目标叫什么名字。"
                       "凭证字段（token/webhook/api_key/secret 等）一律只显示『已配置』，"
                       "本工具不会把密钥回给宿主 Agent，回答用户时也不要提密钥内容。",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "kb_sync_write",
        "description": "把某天已落库的查验记录推送到登记好的知识库目标（查验卡/日报/MOC 全量或子集）。"
                       "用户说“今天查的整理到我的笔记里”“把查验结果同步到知识库”时用。"
                       "先跑核验工具再同步，否则回报“当天没有可写入的查验记录”属正常；"
                       "success=false 会带中文原因（目标没登记、路径不可写等），"
                       "不要把它解释成“数据丢了”。凭证不出现在结果里。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "check_date": {"type": "string",
                               "description": "查验日期 YYYY-MM-DD，默认今天"},
                "target": {"type": "string", "description": "只推某个目标名，默认全部"},
                "what": {"description": "写入子集：checks/digest/moc，可传数组或 \"checks,digest\"",
                         "oneOf": [{"type": "array", "items": {"type": "string"}},
                                   {"type": "string"}]},
                "db_path": {"type": "string", "description": "历史库路径（可选）"},
            },
            "required": [],
        },
    },
    {
        "name": "kb_read_digest",
        "description": "从知识库读回某天的查验日报（默认今天），用于“今天我查过什么、结论是什么”的"
                       "复述与追问。目标不存在/当天没日报时返回中文说明，不要臆造内容。"
                       "读回的日报里若含 🔴 红旗，应把它当作“尚未处理完的风险”，"
                       "提醒用户先按日报里的下一步动作做，再谈新的产品。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "日报日期 YYYY-MM-DD，默认今天"},
                "target": {"type": "string",
                            "description": "知识库目标名，留空自动选一个支持读回的本地目标"},
            },
            "required": [],
        },
    },
    {
        "name": "kb_read_check",
        "description": "从知识库读回某产品的查验卡（结论、红旗清单、下一步、日期），"
                       "适合用户问“那只 005827 上次是怎么说的”而本地历史库不方便查时。"
                       "读回的结论有时效，日期久了要建议重新跑核验工具；卡里 verdict 含 🔴 时，"
                       "先复述风险与下一步，不要顺手推荐同类产品。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "产品代码/登记编码，如 005827"},
                "kind": {"type": "string", "description": "查验类型（可选，缩小命中）"},
                "target": {"type": "string", "description": "知识库目标名（可选）"},
            },
            "required": ["code"],
        },
    },
    {
        "name": "kb_search",
        "description": "在登记的知识库里全文/标题检索（本地按内容与文件名，sqlite 查表，"
                       "ima 走标题搜索，dify 走语义检索）。用户说“我之前记过的那条关于保本的"
                       "话术”“知识库里有没有养老理财的卡片”时用。命中为空只说明没写过，"
                       "不构成产品安全结论；联网类目标失败时会给中文原因。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索词"},
                "target": {"type": "string", "description": "知识库目标名（可选）"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "selfcheck",
        "description": "本 MCP 服务自检：回真实工具数量与清单、协议/服务版本、inputSchema 合规性，"
                       "以及三个离线工具的试跑结果。发布门/排障时用，别把工具数写进文档手抄。",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
]


HANDLERS = {
    "talk_analyze": _tool_talk_analyze,
    "product_route": _tool_product_route,
    "check_wmp_code": _tool_check_wmp_code,
    "insurance_irr_analyze": _tool_insurance_irr,
    "fee_compare_analyze": _tool_fee_compare,
    "portfolio_check_analyze": _tool_portfolio_check,
    "risk_profile_score": _tool_risk_profile,
    "voice_parse_command": _tool_voice_parse,
    "history_latest_check": _tool_history_latest,
    "history_recent_objects": _tool_history_recent,
    "history_query_checks": _tool_history_query,
    "history_product": _tool_history_product,
    "history_stats": _tool_history_stats,
    "history_redflag_stats": _tool_history_redflag_stats,
    "kb_list_targets": _tool_kb_list_targets,
    "kb_sync_write": _tool_kb_sync_write,
    "kb_read_digest": _tool_kb_read_digest,
    "kb_read_check": _tool_kb_read_check,
    "kb_search": _tool_kb_search,
    "selfcheck": _tool_selfcheck,
}


def call_tool(name, args):
    handler = HANDLERS.get(name)
    if handler is None:
        raise ValueError("未知工具：%s（可用 tools/list 取最新清单）" % name)
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ValueError("arguments 必须是对象（JSON object），收到的是 %s"
                         % type(args).__name__)
    return handler(args)


def tool_names():
    return [t["name"] for t in TOOLS]


def tool_count():
    """给发布门反查的真实数量：只由 TOOLS 构造，不接受手抄数字。"""
    return len(TOOLS)


# --------------------------------------------------------------- JSON-RPC

def _ok(msg_id, result):
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _err(msg_id, code, message):
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def handle_request(message):
    """处理一条 JSON-RPC 消息；通知（无 id）返回 None，绝不回帧。"""
    if not isinstance(message, dict):
        return _err(None, -32600, "无效请求：消息必须是 JSON 对象")
    method = message.get("method")
    msg_id = message.get("id")
    if "id" not in message:                     # notifications/* —— 只读不回
        return None
    if method == "initialize":
        return _ok(msg_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": INSTRUCTIONS,
        })
    if method in ("initialized", "notifications/initialized", "notifications/cancelled"):
        return _ok(msg_id, {})
    if method == "ping":
        return _ok(msg_id, {})
    if method == "tools/list":
        return _ok(msg_id, {"tools": TOOLS})
    if method == "tools/call":
        params = message.get("params")
        if not isinstance(params, dict):
            return _err(msg_id, -32602, "tools/call 需要 params 对象（name + arguments）")
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return _err(msg_id, -32602, "tools/call 缺少 params.name（工具名字符串）")
        if name not in HANDLERS:
            return _err(msg_id, -32602, "未知工具：%s（先调 tools/list 取清单）" % name)
        arguments = params.get("arguments")
        if arguments is not None and not isinstance(arguments, dict):
            return _err(msg_id, -32602,
                        "参数非法：%s 的 arguments 必须是 JSON 对象，收到 %s"
                        % (name, type(arguments).__name__))
        try:
            text = call_tool(name, arguments)
        except Exception as exc:  # noqa: BLE001  业务失败回 isError，不打断服务循环
            log("工具 %s 失败：%s" % (name, exc))
            return _ok(msg_id, {
                "content": [{"type": "text",
                             "text": "没法完成『%s』：%s" % (name, exc)}],
                "isError": True,
            })
        return _ok(msg_id, {"content": [{"type": "text", "text": text}],
                            "isError": False})
    if method == "resources/list":
        return _ok(msg_id, {"resources": []})
    if method == "prompts/list":
        return _ok(msg_id, {"prompts": []})
    return _err(msg_id, -32601, "方法不支持：%s" % method)


# 兼容兄弟 skill（bazi-master）的命名，便于跨 skill 复用测试脚手架
handle_message = handle_request


def write_message(message):
    """协议帧：一行 JSON，显式 utf-8 写 stdout。

    stdout 只用来发帧，所以走 buffer 并自己 encode——即使宿主或 pytext.setup()
    把文本层编码切成 GBK，帧里的中文与 emoji 也不会炸或变问号。
    """
    payload = json.dumps(message, ensure_ascii=False) + "\n"
    buf = getattr(sys.stdout, "buffer", None)
    if buf is not None:
        buf.write(payload.encode("utf-8", errors="replace"))
        buf.flush()
    else:  # 进程内测试注入了 StringIO 之类
        sys.stdout.write(payload)
    sys.stdout.flush()


def serve(stdin=None):
    """读行 → 处理 → 回帧；stdin 关闭（EOF）即自然返回。"""
    stdin = stdin if stdin is not None else sys.stdin
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            write_message(_err(None, -32700, "JSON 解析失败：%s（每行只放一条 JSON-RPC 消息）" % exc))
            continue
        try:
            response = handle_request(message)
        except Exception as exc:  # noqa: BLE001  兜底：服务循环不崩，异常写 stderr
            log("未捕获异常：%s" % exc)
            msg_id = message.get("id") if isinstance(message, dict) else None
            response = _err(msg_id, -32603, "内部错误：%s" % exc)
        if response is not None:
            write_message(response)
    return 0


def _human_tools():
    lines = ["%s MCP 服务 v%s（stdio，行分隔 JSON-RPC 2.0，协议 %s）"
             % (SERVER_NAME, SERVER_VERSION, PROTOCOL_VERSION),
             "工具数：%d（数量取自 TOOLS，不要在文档里手写）" % tool_count(), ""]
    for t in TOOLS:
        lines.append("- %s — %s" % (t["name"], t["description"].replace("\n", " ")[:96]))
    lines += ["", "联网类入口（redflag_scan / query_fund / query_manager / em_api）"
                  "本版暂未暴露。",
              "启动服务：py -3.14 scripts/mcp_server.py（日志写 stderr，stdout 仅协议帧）"]
    return "\n".join(lines)


def main(argv=None):
    """CLI：--help/--list-tools/--selftest 直接输出人读内容；否则进入 stdio 协议循环。"""
    argv = list(sys.argv[1:] if argv is None else argv)
    if any(a in ("-h", "--help") for a in argv):
        print(_human_tools())
        return 0
    if "--list-tools" in argv:
        print(_human_tools())
        return 0
    if "--selftest" in argv:
        try:
            print(_tool_selfcheck({}))
            return 0
        except Exception as exc:  # noqa: BLE001
            print("自检失败：%s" % exc, file=sys.stderr)
            return 1
    # 控制台编码只在 main() 里改道；协议帧走 buffer，不受这里影响。
    try:
        import pytext
        pytext.setup()
    except Exception:  # noqa: BLE001  编码改道失败也不能挡住协议服务
        pass
    log("启动 v%s（protocol %s，%d 个工具）"
        % (SERVER_VERSION, PROTOCOL_VERSION, tool_count()))
    try:
        serve()
    except KeyboardInterrupt:
        log("收到中断，退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
