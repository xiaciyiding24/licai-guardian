# -*- coding: utf-8 -*-
"""licai-guardian 公共数据层：天天基金公开接口封装（无需登录鉴权）。

数据源：
- pingzhongdata/{code}.js   基金全景数据（名称/经理/收益率/净值/持有人/规模/资产配置）
- fundf10 jbgk_{code}.html  基金基本档案（类型/成立/规模/管理人/托管人/费率）
- FundSearchAPI             基金搜索
- rankhandler.aspx          基金排行（按类型/收益区间排序）
- manager/{id}.html         基金经理档案（任职时间/简历/在管基金）

所有接口均为公开页面数据，带 UA/Referer 访问，仅供个人研究核对使用。
"""
import ast
import hashlib
import json
import os
import re
import sys
import time

import requests

sys.dont_write_bytecode = True  # 交付包禁止 .pyc 字节码残留

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
DEFAULT_TIMEOUT = 20
RETRIES = 3

# ---------------------------------------------------------------- 运行优化（v2.1）
# 1) Session 复用：同一进程内多次请求共享连接池（逐只体检 3-5 只时显著减少握手）。
# 2) URL 级磁盘缓存：T-1 聚合数据，短时间内重复查验直接命中本地缓存
#    （默认 TTL 1800 秒；LICAI_CACHE_TTL=0 关闭；缓存放 ~/.licai-guardian/cache）。
CACHE_DIR = os.path.join(os.path.expanduser("~"), ".licai-guardian", "cache")


def cache_ttl():
    try:
        return float(os.environ.get("LICAI_CACHE_TTL", "1800"))
    except ValueError:
        return 1800.0


_session = None


def _get_session():
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers.update({"User-Agent": UA})
    return _session


def _cache_path(url):
    return os.path.join(CACHE_DIR, hashlib.md5(url.encode("utf-8")).hexdigest() + ".txt")


def _cache_get(url):
    if cache_ttl() <= 0:
        return None
    p = _cache_path(url)
    try:
        if time.time() - os.path.getmtime(p) <= cache_ttl():
            with open(p, "r", encoding="utf-8") as fp:
                return fp.read()
    except OSError:
        pass
    return None


def _cache_put(url, text):
    if cache_ttl() <= 0:
        return
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(_cache_path(url), "w", encoding="utf-8") as fp:
            fp.write(text)
    except OSError:
        pass


class FetchError(Exception):
    pass


def fetch(url, referer=None, timeout=DEFAULT_TIMEOUT, retries=RETRIES, encoding="utf-8",
          cache=True):
    """带 UA/Referer/重试/磁盘缓存的 GET，返回文本。

    cache=False 或 LICAI_CACHE_TTL=0 时绕过缓存（在线冒烟测试用）。
    """
    if cache:
        hit = _cache_get(url)
        if hit is not None:
            return hit
    headers = {}
    if referer:
        headers["Referer"] = referer
    session = _get_session()
    last = None
    for i in range(retries):
        try:
            r = session.get(url, headers=headers, timeout=timeout)
            if r.status_code == 200:
                r.encoding = encoding
                text = r.text
                if cache:
                    _cache_put(url, text)
                return text
            last = FetchError("HTTP %s for %s" % (r.status_code, url))
        except requests.RequestException as e:
            last = e
        time.sleep(1.2 * (i + 1))
    raise last


# ---------------------------------------------------------------- pingzhongdata

def _split_js_vars(text):
    """pingzhongdata.js 是压缩单行的 `var A = x;var B = y;` 序列（含 /* 注释 */），
    先去注释，再按每处 `var NAME =` 声明位置切片。"""
    text = re.sub(r"/\*.*?\*/", ";", text, flags=re.S)
    out = {}
    decls = list(re.finditer(r"\bvar\s+([A-Za-z_]\w*)\s*=", text))
    for i, m in enumerate(decls):
        end = decls[i + 1].start() if i + 1 < len(decls) else len(text)
        raw = text[m.end():end].strip().rstrip(";").strip()
        if raw:
            out[m.group(1)] = raw
    return out


def _js_load(raw):
    try:
        return json.loads(raw)
    except Exception:
        try:
            return ast.literal_eval(raw)
        except Exception:
            return raw


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def load_pingzhongdata(code):
    """解析基金全景数据，返回结构化 dict。"""
    text = fetch("https://fund.eastmoney.com/pingzhongdata/%s.js" % code,
                 referer="https://fund.eastmoney.com/")
    vs = _split_js_vars(text)
    d = {"code": code, "name": _js_load(vs.get("fS_name", '""'))}
    if not d["name"] or d["name"].startswith("<"):
        raise FetchError("基金代码 %s 无数据（pingzhongdata 解析失败，响应头 %s）"
                         % (code, text[:80]))

    d["syl"] = {  # 区间收益率(%)
        "近1月": _f(_js_load(vs.get("syl_1y", "null"))),
        "近3月": _f(_js_load(vs.get("syl_3y", "null"))),
        "近6月": _f(_js_load(vs.get("syl_6y", "null"))),
        "近1年": _f(_js_load(vs.get("syl_1n", "null"))),
    }
    d["申购费率_原始"] = _f(_js_load(vs.get("fund_sourceRate", "null")))
    d["申购费率_现价"] = _f(_js_load(vs.get("fund_Rate", "null")))

    managers = []
    for m in _js_load(vs.get("Data_currentFundManager", "[]")) or []:
        power = m.get("power") or {}
        profit = (m.get("profit") or {})
        labels = profit.get("categories") or []
        series = profit.get("series") or []
        values = []
        if len(series) == 1 and len(series[0].get("data") or []) == len(labels):
            # 单序列多点：数据点按索引对应 categories（任期收益/同类平均/沪深300）
            values = [p.get("y") if isinstance(p, dict) else p for p in series[0]["data"]]
        else:
            for s in series:
                pts = s.get("data") or []
                values.append(pts[-1].get("y") if pts and isinstance(pts[-1], dict) else (pts[-1] if pts else None))
        managers.append({
            "id": m.get("id"),
            "name": m.get("name"),
            "star": m.get("star"),
            "workTime": m.get("workTime"),
            "fundSize": m.get("fundSize"),
            "power": dict(zip(power.get("categories") or [], power.get("data") or [])),
            "power_avr": _f((m.get("power") or {}).get("avr")),
            "profit_labels": labels,
            "profit_values": values,  # 口径以 profit_labels 为准，取数走 profit_map()
        })
    d["managers"] = managers

    pe = _js_load(vs.get("Data_performanceEvaluation", "null")) or {}
    d["five_scores"] = dict(zip(pe.get("categories") or [], pe.get("data") or []))

    nav = [(p.get("x"), p.get("y")) for p in _js_load(vs.get("Data_netWorthTrend", "[]")) or []]
    d["nav"] = [(int(x), float(y)) for x, y in nav if x and y]

    def series_last(varname):
        obj = _js_load(vs.get(varname, "null"))
        if not isinstance(obj, dict):
            return None
        cats = obj.get("categories") or []
        series = obj.get("series") or []
        if not series:
            return None
        # 新结构（规模变动）：series 为时间点序列 [{"y":..,"mom":..},...]，无 name/data，
        # 整个列表构成一条无名序列，需合并为单一 values 列表而非逐元素处理。
        if isinstance(series[0], dict) and "data" not in series[0] and "y" in series[0]:
            values = [p.get("y") if isinstance(p, dict) else p for p in series]
            return {"series": {"cats": cats, "last": values[-1], "values": values}}
        res = {}
        for s in series:
            data = s.get("data") or []
            if data:
                res[s.get("name") or "series"] = {
                    "cats": cats,
                    "last": data[-1],
                    "values": data,
                }
        return res or None

    d["holder_raw"] = series_last("Data_holderStructure")   # 持有人结构
    d["scale_raw"] = series_last("Data_fluctuationScale")   # 规模变动
    d["alloc_raw"] = series_last("Data_assetAllocation")    # 资产配置
    return d


def max_drawdown(nav, since_ms=None):
    """最大回撤(%)；since_ms 限定起点（毫秒时间戳）。"""
    peak, mdd = None, 0.0
    for x, y in nav:
        if since_ms and x < since_ms:
            continue
        if peak is None or y > peak:
            peak = y
        elif peak > 0:
            dd = (peak - y) / peak
            mdd = max(mdd, dd)
    return mdd * 100


def nav_since(nav, years):
    cutoff = nav[-1][0] - int(years * 365.25 * 86400 * 1000) if nav else 0
    return [(x, y) for x, y in nav if x >= cutoff]


# ---------------------------------------------------------------- 收益质量（v2.1）

def _std(vals):
    if len(vals) < 2:
        return None
    mean = sum(vals) / len(vals)
    var = sum((v - mean) ** 2 for v in vals) / (len(vals) - 1)
    return var ** 0.5


def return_quality(nav, years=3, risk_free=1.5, trading_days=244):
    """近 N 年收益质量指标（小白白话解读在 redflag_scan 里做）：

    - ann_return 年化收益(%)：区间几何年化
    - ann_vol 年化波动(%)：日收益率标准差 × √244
    - ratio 收益波动比：(年化收益 − 无风险) / 年化波动，近似夏普；越高越"赚得稳"
    - worst_year 最差一年(%)：任意起点持有满一年（约 250 交易日）的最差区间收益
    返回 dict，数据不足的键为 None。
    """
    out = {"年化收益": None, "年化波动": None, "收益波动比": None, "最差一年": None}
    seg = nav_since(nav, years) if nav else []
    if len(seg) < trading_days // 2:
        return out
    span_years = (seg[-1][0] - seg[0][0]) / (365.25 * 86400 * 1000)
    if span_years <= 0.25 or seg[0][1] <= 0:
        return out
    ann = ((seg[-1][1] / seg[0][1]) ** (1.0 / span_years) - 1) * 100
    out["年化收益"] = round(ann, 2)
    rets = [(seg[i][1] / seg[i - 1][1] - 1) for i in range(1, len(seg))
            if seg[i - 1][1] > 0]
    sd = _std(rets)
    if sd is not None:
        vol = sd * (trading_days ** 0.5) * 100
        out["年化波动"] = round(vol, 2)
        if vol > 0:
            out["收益波动比"] = round((ann - risk_free) / vol, 2)
    window = trading_days
    if len(seg) > window + 20:
        ys = [y for _, y in seg]
        worst = min(ys[i + window] / ys[i] - 1 for i in range(len(ys) - window)
                    if ys[i] > 0)
        out["最差一年"] = round(worst * 100, 1)
    return out


# ---------------------------------------------------------------- 基金档案 F10

def _clean(html):
    html = re.sub(r"<[^>]+>", " ", html)
    html = html.replace("&nbsp;", " ").replace("&amp;", "&")
    return re.sub(r"\s+", " ", html).strip()


def fund_profile(code):
    """F10 基本概况：类型/成立/资产规模/管理人/托管人/费率。
    页面存在未闭合 <td>（基金代码行），值解析以下一个 <th>/</tr> 为界。"""
    html = fetch("https://fundf10.eastmoney.com/jbgk_%s.html" % code,
                 referer="https://fundf10.eastmoney.com/")
    prof = {}
    for m in re.finditer(r"<th[^>]*>(.*?)</th>(.*?)(?=<th[^>]*>|</tr>|</table>)", html, re.S):
        key = _clean(m.group(1))
        val = _clean(m.group(2))
        if key and val and key not in prof:
            prof[key] = val
    d = {
        "code": code,
        "全称": prof.get("基金全称", ""),
        "类型": prof.get("基金类型", ""),
        "发行日期": prof.get("发行日期", ""),
        "成立日期_份额": prof.get("成立日期/规模", ""),
        "资产规模": prof.get("净资产规模", prof.get("资产规模", "")),
        "管理人": prof.get("基金管理人", ""),
        "托管人": prof.get("基金托管人", ""),
        "管理费率": prof.get("管理费率", ""),
        "托管费率": prof.get("托管费率", ""),
        "销售服务费率": prof.get("销售服务费率", ""),
        "最高认购费率": prof.get("最高认购费率", ""),
        "最高申购费率": prof.get("最高申购费率(前端)", prof.get("最高申购费率", "")),
        "最高赎回费率": prof.get("最高赎回费率(前端)", prof.get("最高赎回费率", "")),
    }
    return d


def parse_scale_yi(text):
    """从 '425.99亿元（2026-06-30）' 或 '26.142亿份' 提取数值。"""
    if not text:
        return None
    m = re.search(r"([\d.]+)\s*亿", text)
    return float(m.group(1)) if m else None


def parse_tenure_years(text):
    """'13年又337天' -> 13.92 年。"""
    if not text:
        return None
    y = re.search(r"(\d+)\s*年", text)
    dd = re.search(r"(\d+)\s*天", text)
    v = (float(y.group(1)) if y else 0) + (float(dd.group(1)) / 365.0 if dd else 0)
    return v if (y or dd) else None


# ---------------------------------------------------------------- 搜索 / 排行

def search_fund(keyword, limit=10):
    text = fetch("https://fundsuggest.eastmoney.com/FundSearch/api/FundSearchAPI.ashx?m=1&key=%s"
                 % requests.utils.quote(keyword))
    obj = json.loads(text)
    out = []
    for item in (obj.get("Datas") or [])[:limit]:
        out.append({
            "code": item.get("CODE"),
            "name": re.sub(r"<[^>]+>", "", item.get("NAME", "")),
            "类型": item.get("FundBaseInfo", {}).get("FTYPE", item.get("CATEGORYDESC", "")),
        })
    return out


FT_LABEL = {"gp": "股票型", "hh": "混合型", "zq": "债券型", "zs": "指数型", "bb": "QDII"}
RANK_FIELDS = ["code", "name", "pinyin", "净值日期", "单位净值", "累计净值",
               "日增长", "近1周", "近1月", "近3月", "近6月", "近1年", "近2年", "近3年",
               "今年来", "成立来", "成立日期"]
_RANK_CODE_RE = re.compile(r"^\d{6}$")
_RANK_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# 锚点列：代码/净值日期/成立日期；列一旦串位，这三个先错位，比逐列校验便宜且足够致命。
_RANK_ANCHORS = [(RANK_FIELDS.index(n), rex) for n, rex in
                 (("code", _RANK_CODE_RE), ("净值日期", _RANK_DATE_RE), ("成立日期", _RANK_DATE_RE))]


class RankRows(list):
    """排行结果 + 本次解析的"账本"（扫了几条、丢了几条），随结果一起交给调用方。

    仍是 list，(rows, total) 签名不变，老调用方无需改动。
    """

    def __init__(self, items=(), meta=None):
        list.__init__(self, items)
        self.meta = dict(meta or {})


def _rank_row(line):
    """单行排行数据 → dict；字段数不足或锚点列没就位则返回 None（错位行）。

    zip 从左边对齐，所以尾部多出的列（东财偶尔追加的手续费等）不影响取数；
    真正危险的是少列或被内嵌逗号挤歪 —— 那种行必须丢，不能让它把"近3年"
    读成别人的数。
    """
    f = line.split(",") if isinstance(line, str) else []
    if len(f) < len(RANK_FIELDS):
        return None
    for idx, rex in _RANK_ANCHORS:
        if not rex.match(f[idx].strip()):
            return None
    return dict(zip(RANK_FIELDS, f))


def rank_list(ft="zq", sort="3nzf", page=1, pn=20):
    """按类型取基金排行。sort: 1nzf/2nzf/3nzf(近N年收益)/jnzf(今年来)/clzf(成立来)。

    返回 (RankRows, 全类型总只数)；RankRows.meta 记录接口返回条数/可用条数/错位丢弃条数。
    """
    end = time.strftime("%Y-%m-%d")
    start = time.strftime("%Y-%m-%d", time.localtime(time.time() - 370 * 86400))
    url = ("https://fund.eastmoney.com/data/rankhandler.aspx?op=ph&dt=kf&ft=%s&rs=&gs=0"
           "&sc=%s&st=fd&sd=%s&ed=%s&qdii=&tabSubtype=,,,,,&pi=%d&pn=%d&dx=1"
           % (ft, sort, start, end, page, pn))
    text = fetch(url, referer="https://fund.eastmoney.com/data/fundranking.html")
    m = re.search(r"rankData\s*=\s*(\{.*\})", text, re.S)
    if not m:
        raise FetchError("排行接口解析失败")
    raw = re.sub(r"([{,])([A-Za-z_]\w*):", r'\1"\2":', m.group(1))
    obj = json.loads(raw)
    datas = obj.get("datas") or []
    rows, dropped = [], []
    for line in datas:
        row = _rank_row(line)
        if row is None:
            dropped.append(line)
            continue
        row["类型"] = FT_LABEL.get(ft, ft)
        rows.append(row)
    total = int(obj.get("allRecords", 0))
    return RankRows(rows, {
        "ft": ft, "sort": sort, "raw": len(datas),
        "usable": len(rows), "dropped": len(dropped),
        "dropped_samples": [str(d)[:80] for d in dropped[:2]],
        "fields": len(RANK_FIELDS), "all_records": total,
    }), total


# ---------------------------------------------------------------- 经理档案

# 收益数组的口径：接口给的 categories 顺序/条数并不固定，只有按标签文字对号入座，
# 才知道哪个数字才是"同类平均"。
PROFIT_LABEL_HINTS = (
    ("任期收益", ("任期", "任职")),
    ("同类平均", ("同类",)),
    ("沪深300", ("沪深", "300")),
)
PROFIT_KEYS = [k for k, _ in PROFIT_LABEL_HINTS]


def profit_map(labels, values):
    """经理收益数组按标签归类，返回 ({口径: 数值}, 是否按标签确认)。

    by_label=False 表示标签缺失或条数对不上，此时只能按接口默认顺序读，
    调用方不得据此下红旗结论。
    """
    vals = list(values or [])
    labs = [str(x).strip() for x in (labels or [])]
    if not (len(labs) == len(vals) > 0 and any(labs)):
        return {k: vals[i] for i, k in enumerate(PROFIT_KEYS) if i < len(vals)}, False
    out = {}
    for i, lab in enumerate(labs):
        for key, hints in PROFIT_LABEL_HINTS:
            if key not in out and any(h in lab for h in hints):
                out[key] = vals[i]
                break
    return out, True


def manager_profile(manager_id):
    """基金经理页：任职时间/起始日期/简历/在管与曾管基金列表。"""
    html = fetch("https://fund.eastmoney.com/manager/%s.html" % manager_id,
                 referer="https://fund.eastmoney.com/")
    m = re.search(r"累计任职时间：</span>\s*([^<]+)", html)
    tenure = _clean(m.group(1)) if m else ""
    m = re.search(r"任职起始日期：</span>\s*([0-9-]{10})", html)
    start = m.group(1) if m else ""
    m = re.search(r'<meta name="description" content="([^"]+)"', html)
    bio = _clean(m.group(1)) if m else ""
    funds = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
        cells = [_clean(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)]
        cells = [c for c in cells if c]
        if len(cells) >= 8 and re.match(r"^\d{6}$", cells[0]):
            funds.append({
                "code": cells[0], "name": cells[1], "类型": cells[3],
                "规模亿": _f(cells[4]), "任期区间": cells[5],
                "任职天数": cells[6], "任期回报": cells[7].replace("%", ""),
            })
    return {
        "id": manager_id,
        "任职时间": tenure,
        "任职年限": parse_tenure_years(tenure),
        "起始日期": start,
        "简历": bio,
        "基金列表": funds,
    }


def annualize(return_pct, tenure_text):
    """任期累计回报(%) + 任职天数文本 -> 粗略年化(%)。"""
    r, y = _f(return_pct), parse_tenure_years(tenure_text)
    if r is None or not y or y <= 0:
        return None
    mult = 1 + r / 100.0
    if mult <= 0:
        return None
    return round((mult ** (1.0 / y) - 1) * 100, 2)
