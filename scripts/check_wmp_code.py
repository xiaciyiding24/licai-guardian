# -*- coding: utf-8 -*-
"""银行理财产品登记编码核验：格式校验 + 人工核验指引 + 话术红旗清单。

银行理财唯一官方登记机构是"中国理财网"（银行业理财登记托管中心，www.chinawealth.com.cn），
正规银行理财产品必须有以 Z 开头、共 14 位的登记编码，且能在该网站查到。
官网查询接口有访问防护，本脚本做离线校验并给出核验步骤。

用法：
  python check_wmp_code.py Z7002824000062
  python check_wmp_code.py Z7002824000062 --open   # 同时打开中国理财网
"""
import argparse
import re
import sys
import webbrowser

sys.dont_write_bytecode = True  # 交付包禁止 .pyc 字节码残留

try:
    from . import pytext
except ImportError:
    import pytext

SIGNS = [
    ("承诺'保本保息/绝对不亏'", "资管新规后银行理财不允许保本，敢这么承诺的要么违规、要么是假的。"),
    ("收益率明显高于市场（如'内部通道 8%'）", "正规净值型理财的业绩比较基准与市场利率同量级，高息必有问题。"),
    ("登记编码查不到 / 不给你编码", "查不到 = 没有登记 = 可能是'飞单'或假产品，直接拒绝。"),
    ("要求转到个人账户 / 非本行 APP 转账", "买理财的钱只能进出你在同一家银行的同名账户，任何例外都是诈骗。"),
    ("催你'今天最后一天额度'但给不出产品说明书", "以产品说明书和登记编码为准，没有书面的就不买。"),
    ("让你做假风险测评（'照我说的选'）", "测评是保护你，虚高等级出了亏损能追责的空间也小，且买到超风险产品会放大损失。"),
]


def validate(code):
    code = (code or "").strip().upper()
    if not re.fullmatch(r"Z\d{13}", code):
        return False, ("登记编码格式不对：正规编码是 Z 开头 + 13 位数字，共 14 位。"
                       "你给的是「%s」，先让客户经理给出完整书面编码。" % code)
    return True, "格式正确（Z + 13 位数字）"


def store_result(code, ok, msg, note='', channel='', db_path=None):
    """编码核验落库，CLI 与 MCP 共用；失败由调用方隔离。"""
    import check_store
    return check_store.save_check({
        "kind": "wmp", "code": code if ok else "", "name": note or "",
        "verdict": ("格式通过，待中国理财网人工核验三要素" if ok
                    else "编码格式不合规——先让客户经理给出完整书面编码"),
        "findings": ([] if ok else [{"level": "red", "title": "登记编码格式不合规",
                                     "detail": msg}]),
        "channel": channel or "", "extra": {"格式说明": msg}},
        db_path=db_path)


def main():
    pytext.setup()
    ap = argparse.ArgumentParser(description="银行理财登记编码核验")
    ap.add_argument("code", help="理财产品登记编码（Z 开头 14 位）")
    ap.add_argument("--open", action="store_true", help="同时打开中国理财网")
    ap.add_argument("--note", help="产品名称备注（落库用）")
    ap.add_argument("--channel", help="销售渠道（如：工行网点/招行APP），落库用")
    ap.add_argument("--no-store", action="store_true", help="不写入查验历史数据库")
    ap.add_argument("--db", help="查验历史数据库路径（默认 ~/.licai-guardian/db）")
    args = ap.parse_args()

    code = args.code.strip().upper()
    ok, msg = validate(code)
    if not args.no_store:
        try:
            store_result(code, ok, msg, args.note or '', args.channel or '', args.db)
        except Exception as e:  # noqa: BLE001 - 落库失败不阻断核验主流程
            print("（查验历史落库跳过：%s）" % e)
    print("=" * 56)
    print("登记编码：%s" % code)
    print("格式校验：%s" % ("✅ " + msg if ok else "❌ " + msg))
    print("=" * 56)
    print("""
三步官方核验（务必本人操作，别让客户经理代查）：
  1. 打开中国理财网 www.chinawealth.com.cn，首页搜索框输入该编码
     —— 查得到的才是经过银行业理财登记托管中心登记的正规产品。
  2. 核对三要素与销售说法是否一致：
     产品名称、发行机构（哪个银行/理财子）、风险等级（R1-R5）。
     你的风险测评等级必须 ≥ 产品风险等级，低于就是违规销售。
  3. 下载/留存产品说明书与协议：业绩比较基准写的是"区间"还是单值？
     是否有"超额业绩报酬"条款？期限是定开还是封闭？最坏情况亏谁承担？""")
    print("话术红旗（出现任何一条，先停手）：")
    for i, (s, why) in enumerate(SIGNS, 1):
        print("  %d. %s —— %s" % (i, s, why))
    if args.open:
        webbrowser.open("https://www.chinawealth.com.cn/")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
