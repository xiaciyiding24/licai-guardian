# -*- coding: utf-8 -*-
"""全品类金融产品路由器（v2.0 新增）：给我一个产品名/关键词，告诉你它是什么品类、
去哪里官方核验、买前必须核对什么。覆盖：存款、公募基金、银行理财、保险、
股票/券商、债券、私募、信托、黄金/贵金属、养老理财、期货/衍生品、未知（=红旗）。

用法：
  python product_router.py "平安鑫享分红险"
  python product_router.py --code Z7002824000062     # 按登记编码格式路由
  python product_router.py --json "高瓴私募股权基金"
"""
import argparse
import json
import re
import sys

sys.dont_write_bytecode = True  # 交付包禁止 .pyc 字节码残留

try:
    from . import pytext
except ImportError:
    import pytext

# 品类规则表：按顺序匹配，先匹配先命中（顺序即优先级）。
# name: 品类名 | match: 命中关键词 | intro: 是什么 | threshold: 门槛与监管红线
# check: 买前核验清单 | entry: 官方核验入口 | commands: 本 skill 可用工具 | warn: 高频话术红旗
CATEGORIES = [
    dict(name="保险", match=("保险", "保单", "年金", "增额终身寿", "终身寿险", "分红险", "万能险",
                             "投连", "重疾", "两全"),
         intro="保障/储蓄型保险合同，流动性差，提前退保按'现金价值'结算可能亏本金。",
         threshold="无门槛。注意：存款变保单是银行渠道最高发的误导；犹豫期（通常 15 天）内可全额退。",
         check=["合同抬头是否为'保险合同'（而非理财协议/存款凭证）",
                "现金价值表：第几年回本？第 5 年退保拿回多少？",
                "演示利率 vs 保证利率：只有'保证'二字写进合同的才算数",
                "犹豫期天数与退保流程"],
         entry="中国保险行业协会条款库（iachina.cn 查产品备案）；保险公司官方客服核对保单号",
         commands="详见 references/redflags-insurance.md；可让销售提供现金价值表，自己算 IRR",
         warn=("把保险说成'利息更高的存款'；只讲演示收益不讲保证利率；"
               "催你'过了犹豫期就不能退了'（实际犹豫期内可全额退）。")),
    # 养老类必须排在银行理财/公募基金之前：否则「养老理财」「个人养老金目标日期基金」
    # 会被「理财」「基金」关键词先截胡，本品类永远命中不了（先匹配先命中）。
    dict(name="养老理财/养老目标基金", match=("养老", "个人养老金", "目标日期", "目标风险"),
         intro="养老专属产品：养老理财（理财子）、养老目标基金（公募）、专属商业养老保险。",
         threshold="个人养老金账户每年缴存上限 1.2 万（可抵税）；封闭期普遍 5 年以上，流动性差。",
         check=["是否在个人养老金产品名录内（人社部/金融监管总局公布）",
                "封闭期与提前支取规则",
                "费率与业绩基准"],
         entry="国家社会保险公共服务平台/银行个人养老金专区查产品名录",
         commands="养老目标基金可用 redflag_scan.py 体检",
         warn=("把普通理财包装成'养老专属'；不提示封闭期。")),
    dict(name="银行理财", match=("理财", "理财子", "固收+", "净值型", "R1", "R2", "R3", "R4", "R5"),
         intro="银行或理财子公司发行的净值型产品，非存款，不保本。",
         threshold="无硬门槛，但你的风险测评等级必须 ≥ 产品风险等级（R1-R5），否则属违规销售。",
         check=["登记编码（Z 开头 14 位）——没有或查不到 = 直接拒绝",
                "发行机构是'本行发行'还是'代销'",
                "业绩比较基准是区间还是单值？有无'超额业绩报酬'条款",
                "期限：封闭/定开/开放日；最坏季度净值"],
         entry="中国理财网 www.chinawealth.com.cn（唯一官方登记平台，输编码即查）",
         commands="python scripts/check_wmp_code.py Z7002824000062",
         warn=("保本保息承诺；'跟存款一样安全'；教唆风险测评照他说的选；拒绝双录。")),
    dict(name="信托", match=("信托",),
         intro="信托公司发行的私募性质资管产品，高风险，出问题投资者自担。",
         threshold="100 万元起投 + 合格投资者认定（家庭金融净资产 300 万或近 3 年年均收入 40 万）。"
                   "'帮你凑单/拼单'买信托 = 违规，法律保护极弱。",
         check=["信托公司金融许可证（银保监会官网可查）",
                "产品是否完成信托登记（中国信托登记有限责任公司）",
                "底层资产是什么：政信/地产/工商企业？还款来源？",
                "风控措施：抵押物估值与抵押率"],
         entry="国家金融监督管理总局官网查信托公司牌照；中国信托登记有限责任公司查产品",
         commands="命中'凑单/无门槛'话术时，用 talk_analyzer.py 复核对话",
         warn=("('低于 100 万也能买/帮你凑'话术；宣称'政信项目政府兜底'（政府不得兜底）；"
              "用'预期收益率'代替风险说明。")),
    dict(name="私募", match=("私募", "私募股权", "私募证券", "私募基金"),
         intro="私募基金，仅面向合格投资者非公开募集，风险自担、流动性差。",
         threshold="硬门槛：金融资产 ≥300 万或近三年年均收入 ≥50 万，且单只产品 100 万起投。"
                   "任何'放宽门槛/拼单/代持'说法都是违规信号。",
         check=["管理人是否在 AMAC 登记（名称/登记编号）",
                "基金是否完成备案（备案编码）",
                "是否做过合格投资者认定与风险揭示书双签",
                "托管方是谁（无托管要格外小心）"],
         entry="中国证券投资基金业协会 amac.org.cn → 信息公示 → 私募基金管理人/基金产品",
         commands="对方向你说的话，可先丢进 talk_analyzer.py 扫一遍",
         warn=("('没有门槛/帮你凑单'；'内部份额'；承诺保本或固定收益——私募禁止承诺保本。")),
    # 放在黄金/债券/基金之前：期货/期权类名称常带"黄金""指数""ETF"字样，晚匹配会被抢走。
    dict(name="期货/衍生品", match=("期货", "期权", "衍生品", "差价合约", "CFD", "外汇",
                                   "现货", "雪球结构", "对赌"),
         intro="带杠杆的场内期货/期权与场外衍生品。涨跌双向、保证金交易，亏损可以超过本金。",
         threshold="场内期货须实名开户，保证金进中国期货市场监控中心的安全存管账户；"
                   "场外期权/雪球结构只面向专业投资者（机构或金融资产门槛极高），"
                   "对个人卖'期权''保本高息衍生品'本身就是违规——绝大多数是盘口对赌或诈骗。",
         check=["机构是否在中期协公示的会员单位名单里（不是'投资公司''科技公司'自称）",
                "资金账号能否在中国期货市场监控中心查到结算单（查不到=钱没进市场）",
                "合同主体与收款账户是否一致；收款是个人账户即诈骗",
                "行情来源与交易时间是否与交易所一致（24 小时不停盘的'外盘'多半是虚拟盘）"],
         entry="中国期货业协会 cfia.org.cn → 信息公示 → 会员单位；中国期货市场监控中心 cfmmc.com.cn 查资金账户与结算单",
         commands="对方发来的'老师带单/稳赚不赔/内部通道'原话，先丢进 talk_analyzer.py 扫描",
         warn=("('保本高息期权'；'老师带单、亏损包赔'；入金到个人或科技公司账户；"
               "虚拟盘对赌（行情由平台自己发）。")),
    dict(name="黄金/贵金属", match=("黄金", "金条", "积存金", "纸黄金", "黄金 ETF", "伦敦金", "炒金", "贵金属"),
         intro="分三类：实物金/账户金（银行）、黄金 ETF（场内）、杠杆类境外盘（高风险）。",
         threshold="实物金与黄金 ETF 无门槛；任何'高杠杆炒金/伦敦金/外盘'平台多数不持牌，劝退。",
         check=["渠道：银行/上海黄金交易所会员/券商（黄金 ETF），三者之外一律警惕",
                "实物金：回购条款与手续费",
                "杠杆类：监管牌照（国内只有上期所黄金期货与上金所延期合约持牌）"],
         entry="上海黄金交易所官网（会员名单）；上交所/深交所查黄金 ETF 代码",
         commands="命中'高杠杆/伦敦金'时，用 talk_analyzer.py 复核",
         warn=("('十倍百倍杠杆稳赚'；境外对赌平台；'老师带单炒金'。")),
    dict(name="债券", match=("可转债", "债券", "城投债", "公司债", "国债", "政金债"),
         intro="国债/政金债近乎无风险；公司债/城投债有信用风险；可转债兼具股性波动大。",
         threshold="国债无门槛；信用债与可转债需证券账户（可转债还需 2 年经验+10 万资产门槛）。",
         check=["发行主体与评级（AAA 也会违约，评级只作参考）",
                "到期收益率与票面利率的差别；有无回售/赎回条款",
                "可转债：强赎条款与转股溢价率"],
         entry="巨潮资讯网 cninfo.com.cn 查发行公告；中证协/交易所查债券代码",
         commands="公募债基可用 redflag_scan.py 体检（--type zq 初筛）",
         warn=("('城投债政府兜底'（政策明确打破刚兑）；把低评级高息债当'固收理财'卖。")),
    dict(name="公募基金", match=("基金", "混合", "股票型", "指数", "ETF", "QDII", "货币"),
         intro="公开募集、证监会监管、银行/券商/三方平台可查，是小白最透明的品类。",
         threshold="无门槛（1 元起）。但风险等级要与你的测评匹配。",
         check=["基金代码 6 位 + 名称在天天基金/基金业协会可查",
                "规模 ≥2 亿、成立满 3 年、经理任职满 3 年为基本线",
                "费率：管理+托管+申购（平台通常 1 折）",
                "近 3 年最大回撤 × 你的投入金额 = 最坏账"],
         entry="AMAC 产品公示 amac.org.cn；天天基金 F10 交叉核对",
         commands=("python scripts/redflag_scan.py 005827 --risk R2\n"
                   "  python scripts/query_manager.py --code 005827"),
         warn=("('新基金打新更划算'；只讲任期收益不讲同类排名；一拖多挂名经理。")),
    dict(name="股票/券商", match=("股票", "开户", "荐股", "配资", "打板", "涨停"),
         intro="A 股开户只能找持牌券商；荐股群/配资/代客理财是诈骗重灾区。",
         threshold="开户免费；两融有 50 万+半年经验门槛。任何'代你操作'均违规。",
         check=["券商是否在证券业协会公示名单（sac.net.cn）",
                "佣金费率书面确认；是否诱导频繁交易刷佣金",
                "是否承诺收益或代客理财（违规）"],
         entry="中国证券业协会 sac.net.cn → 信息公示 → 机构/从业人员",
         commands="命中'老师带单/配资'话术 → talk_analyzer.py + references/redflags-stock-broker.md",
         warn=("('群里老师带单'；配资平台；'涨停板敢死队'内部席位。")),
    dict(name="存款/现金管理", match=("存款", "大额存单", "定期", "活期", "余额宝", "零钱通", "现金管理"),
         intro="受存款保险保护（同一银行 50 万以内本息全额赔付），是最安全的品类。",
         threshold="无门槛。注意 50 万存款保险上限，超出部分分散到不同银行。",
         check=["确认是'存款'而非'理财/保险'（看合同抬头）",
                "利率与期限；提前支取按活期计息的条款",
                "智能存款/结构性产品要单独看清条款"],
         entry="银行官方 APP/网点；存款保险标识（参加存款保险的银行均有）",
         commands="若销售把它说成'利息更高的理财'，用 talk_analyzer.py 复核",
         warn=("('存款升级版'实为保险/理财；超出 50 万不提示分散。")),
]

FALLBACK = dict(name="未能识别", match=(),
                intro="该产品名未命中任何已知品类关键词。",
                threshold="⚠ 无法识别本身就是红旗：正规产品一定能在某个官方系统里对号入座。",
                check=["要求销售给出：发行机构全称、产品登记编码/代码、监管批文",
                       "逐一去对应官方系统核验；查不到 = 不买"],
                entry="中国理财网 / AMAC / 保险协会 / 证券业协会 / 巨潮 逐一排查",
                commands="把完整对话丢进 talk_analyzer.py 做话术扫描",
                warn=("('特殊渠道/内部产品'；'不用登记'；'查不到是正常的'。"))


def _route_by_code(code):
    c = (code or "").strip().upper()
    if re.fullmatch(r"Z\d{13}", c):
        return "银行理财", "登记编码格式正确（Z+13 位），请继续到中国理财网核验三要素。"
    if re.fullmatch(r"\d{6}", c):
        return "公募基金", "6 位数字代码，按公募流程体检：redflag_scan.py %s" % c
    if re.fullmatch(r"S[A-Z0-9]{6,}", c) or re.search(r"备案编号|备案编码", code or ""):
        return "私募", "疑似私募备案编码，请到 amac.org.cn 核验。"
    return None, None


def route(name):
    """产品名/关键词 → 品类路由结果。"""
    name = (name or "").strip()
    cat, note = _route_by_code(name)
    if cat is None:
        matched = next((c for c in CATEGORIES if any(k in name for k in c["match"])), None)
        if matched is None:
            return dict(FALLBACK, 输入=name)
        return dict(matched, 输入=name)
    info = next(c for c in CATEGORIES if c["name"] == cat)
    return dict(info, 输入=name, 路由说明=note)


def store_result(res, db_path=None):
    """路由结论入库（kind=route）：查过哪些产品、当时判成什么品类，复查时接得上。"""
    try:
        import check_store
        unknown = res.get("name") == "未能识别"
        findings = ([{"level": "red", "title": "品类无法识别",
                      "detail": "正规产品一定能在某个官方系统里对号入座，查不到就不买。"}]
                    if unknown else
                    [{"level": "info", "title": "官方核验入口",
                      "detail": res.get("entry", "")}])
        return check_store.save_check({
            "kind": "route", "code": "", "name": res.get("输入", ""),
            "verdict": "品类：%s" % res.get("name", ""),
            "findings": findings,
            "extra": {"entry": res.get("entry", ""),
                      "threshold": res.get("threshold", "")}}, db_path=db_path)
    except Exception as e:  # noqa: BLE001 - 落库失败不阻断路由主流程
        return {"error": str(e)}


def render(res):
    lines = ["=" * 60,
             "产品：%s" % res.get("输入", ""),
             "品类：%s" % res["name"],
             "=" * 60,
             "是什么：%s" % res["intro"],
             "门槛与红线：%s" % res["threshold"],
             "",
             "买前核验清单："]
    lines += ["  %d. %s" % (i, c) for i, c in enumerate(res["check"], 1)]
    lines += ["", "官方核验入口：%s" % res["entry"],
              "本 skill 工具：%s" % res["commands"],
              "", "该品类高发话术红旗：%s" % res["warn"]]
    if res.get("路由说明"):
        lines.append("\n编码路由：%s" % res["路由说明"])
    lines.append("\n> 免责：仅提供核验路径与风险教育，不构成投资建议。")
    return "\n".join(lines)


def main():
    pytext.setup()
    ap = argparse.ArgumentParser(description="全品类金融产品路由（定位官方核验入口）")
    ap.add_argument("name", nargs="?", help="产品名称/关键词/登记编码/基金代码")
    ap.add_argument("--code", help="等价于位置参数（兼容写法）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--list", action="store_true", help="列出全部支持品类")
    ap.add_argument("--no-store", action="store_true", help="不写入查验历史数据库")
    ap.add_argument("--db", help="查验历史数据库路径（默认 ~/.licai-guardian/db）")
    args = ap.parse_args()

    if args.list:
        print("支持品类（%d 类）：" % len(CATEGORIES))
        for c in CATEGORIES:
            print("  - %s：关键词 %s" % (c["name"], "、".join(c["match"][:5])))
        return 0
    target = args.name or args.code
    if not target:
        ap.error("请给出产品名称、登记编码或代码（或用 --list 查看支持品类）")
    res = route(target)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(render(res))
    if not args.no_store:
        r = store_result(res, db_path=args.db)
        if r.get("error"):
            print("（路由结论落库跳过：%s）" % r["error"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
