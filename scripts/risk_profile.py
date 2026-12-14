# -*- coding: utf-8 -*-
"""小白风险画像问卷：6 道题，输出 R1-R5 风险等级 + 建议配置框架。

用法：
  python risk_profile.py                 # 交互式问答
  python risk_profile.py --answers 2,2,1,2,2,1   # 直接给答案（1-4）
  python risk_profile.py --json          # 额外输出 JSON
"""
import argparse
import json
import sys

sys.dont_write_bytecode = True  # 交付包禁止 .pyc 字节码残留

try:
    import pytext
except ImportError:  # 直跑 python scripts/risk_profile.py 时 scripts/ 未必在路径上
    import os
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import pytext

try:
    from . import em_api  # noqa: F401  (保持包内一致性)
except ImportError:
    pass

QUESTIONS = [
    ("你的年龄段？", ["30 岁以下", "30-45 岁", "46-60 岁", "60 岁以上"]),
    ("这笔钱大约占你家金融资产（存款+理财+基金+股票）的比例？",
     ["10% 以内", "10%-30%", "30%-50%", "50% 以上"]),
    ("如果买入后半年内账面浮亏到下面哪个数，你会睡不着觉、想立刻卖掉？",
     ["亏 3% 就受不了", "亏 10% 就受不了", "亏 20% 才难受", "亏 30% 也能拿住"]),
    ("这笔钱预计多久之内不需要动用？",
     ["1 年内可能要用", "1-3 年", "3-5 年", "5 年以上"]),
    ("你最想要的结果是？",
     ["本金别亏，利息比活期高点就行", "稳稳跑赢存款和通胀",
      "能接受小波动，追求稳健增值", "愿意承担大波动换更高收益"]),
    ("你以前买过什么？",
     ["只存过款/买过余额宝", "买过银行理财或债券基金",
      "买过混合/股票基金", "炒过股票，懂点 K 线"]),
]

# R1-R5 档位
BANDS = [
    (6, 9, "R1 保守型", "以货币基金、存款、国债为主（80% 以上）；权益类不超过 10%。",
     "任何让你'亏本金'的产品都不适合，客户经理再热情也请拒绝。"),
    (10, 13, "R2 稳健型", "债券基金/固收+ 为主（60%-80%），指数基金定投不超过 20%。",
     "主要目标是跑赢存款，不要碰股票型基金和行业主题基金。"),
    (14, 17, "R3 平衡型", "固收类 40%-60%，权益类（宽基指数/均衡混合）30%-50%。",
     "适合'核心宽基指数 + 卫星固收'，避开单一行业赛道基金。"),
    (18, 21, "R4 成长型", "权益类 50%-70%，固收类 30%-40%。",
     "可以配置偏股基金，但仍需分散，最大回撤心理线约 30%。"),
    (22, 24, "R5 进取型", "权益类 70% 以上，保留少量现金。",
     "能承受 40% 以上回撤，但同样禁止加杠杆和押注单一股票。"),
]


def score_answers(answers):
    if len(answers) != 6 or not all(1 <= a <= 4 for a in answers):
        raise ValueError("需要 6 个 1-4 的答案，如 --answers 2,2,1,2,2,1")
    return sum(answers)


def profile_of(answers):
    total = score_answers(answers)
    _, _, level, alloc, note = next(b for b in BANDS if b[0] <= total <= b[1])
    raw_level = level
    cautions = []
    cap = 5  # 允许的最高档位序号（R1=1 … R5=5）
    if answers[3] == 1:
        cautions.append("⚠ 这笔钱 1 年内要用：无论测出什么等级，都只能放货币基金/存款/短债，不要买偏股类。")
        cap = 1
    if answers[1] >= 3:
        cautions.append("⚠ 这笔钱占比超过 30%：建议按整体比例下调一档执行，先留足应急钱。")
    if answers[0] == 4 and total >= 14:
        cautions.append("⚠ 60 岁以上：默认按 R2 及以下执行，重点考虑养老理财/国债/大额存单。")
        cap = min(cap, 2)
    # 警示必须真正覆盖档位与配置，否则「1 年内用钱」仍会输出 R4/70% 权益，自相矛盾
    if cap < 5:
        band = next(b for b in BANDS if b[2].startswith('R%d ' % cap))
        level, alloc, note = band[2], band[3], band[4]
        note += "（原测评 %s，因上述短期/年龄约束下调）" % raw_level
    return {
        "总分": total, "等级": level, "配置建议": alloc, "提醒": note,
        "特别警示": cautions, "原始等级": raw_level,
    }


def store_result(p, answers, db_path=None):
    """画像落库（check_store.save_check, kind='profile'）；失败隔离由调用方兜。"""
    import check_store
    return check_store.save_check({
        "kind": "profile", "code": "PROFILE", "name": p["等级"],
        "verdict": "%s（总分 %d/24）" % (p["等级"], p["总分"]),
        "findings": [{"level": "warn", "title": c.split("：")[0].strip("⚠ "),
                      "detail": c} for c in p["特别警示"]],
        "extra": {"answers": answers, "配置建议": p["配置建议"], "提醒": p["提醒"]}},
        db_path=db_path)


def main(argv=None):
    pytext.setup()
    ap = argparse.ArgumentParser(description="小白风险画像问卷")
    ap.add_argument("--answers", help="逗号分隔的 6 个 1-4 答案")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-store", action="store_true", help="不写入查验历史数据库")
    ap.add_argument("--db", help="查验历史数据库路径（默认 ~/.licai-guardian/db）")
    args = ap.parse_args(argv)

    if args.answers:
        try:
            answers = [int(x) for x in args.answers.split(",")]
            score_answers(answers)
        except (ValueError, TypeError):
            print("--answers 需要正好 6 个 1-4 的数字，如 --answers 2,2,1,2,2,1"
                  "（你给了「%s」）" % args.answers)
            return 2
    else:
        answers = []
        print("=" * 46)
        print("风险画像问卷（6 题，请输入选项前的数字）")
        print("=" * 46)
        for q, opts in QUESTIONS:
            print("\n" + q)
            for i, o in enumerate(opts, 1):
                print("  %d. %s" % (i, o))
            while True:
                try:
                    v = int(input("你的选择（1-4）：").strip())
                    if 1 <= v <= 4:
                        answers.append(v)
                        break
                except ValueError:
                    pass
                print("输入无效，请输入 1-4")

    p = profile_of(answers)
    out = {"answers": answers, **p}
    if not getattr(args, "no_store", False):
        try:
            store_result(p, answers, db_path=getattr(args, "db", None))
        except Exception as e:  # noqa: BLE001 - 落库失败不阻断画像主流程
            print("（画像落库跳过：%s）" % e)
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print("\n" + "=" * 46)
        print("你的风险画像：%s（总分 %d/24）" % (p["等级"], p["总分"]))
        print("-" * 46)
        print("配置框架：%s" % p["配置建议"])
        print("核心提醒：%s" % p["提醒"])
        for c in p["特别警示"]:
            print(c)
        print("-" * 46)
        print("下一步：把产品（名称/代码/登记编码）发给顾问查验，")
        print("或用 fund_screener.py 按你的等级筛选初选池。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
