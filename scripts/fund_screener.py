# -*- coding: utf-8 -*-
"""基金初筛池：按类型 + 年限筛出候选清单（买前仍需 redflag_scan 体检）。

用法：
  python fund_screener.py --type zq --min-years 3 --pn 15   # 债券基金池
  python fund_screener.py --type hh --sort 3nzf             # 混合基金按近3年收益排
  类型: gp=股票型 hh=混合型 zq=债券型 zs=指数型 bb=QDII
"""
import argparse
import datetime
import json
import sys

sys.dont_write_bytecode = True  # 交付包禁止 .pyc 字节码残留

try:
    from . import em_api as em
except ImportError:
    import em_api as em

try:
    from . import pytext
except ImportError:
    import pytext


SORT_COL = {"1nzf": "近1年", "2nzf": "近2年", "3nzf": "近3年", "jnzf": "今年来", "clzf": "成立来"}


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return float("-inf")


def check_sort(sort):
    """排序键必须命中 SORT_COL：拼错的键东财不报错，只按它自己的默认序返回，
    而表头会照样写上你要的排序 —— 那是骗人。"""
    key = str(sort or "").strip()
    if key not in SORT_COL:
        raise ValueError(
            "排序方式「%s」不认识，本次不出榜（给一张排序名不副实的表比不给更危险）。\n"
            "可用的排序：%s" % (sort, "、".join("%s＝%s" % (k, SORT_COL[k]) for k in SORT_COL)))
    return key


def screen(ft, sort="3nzf", min_years=3, pn=20):
    sort = check_sort(sort)
    rows, total = em.rank_list(ft=ft, sort=sort, page=1, pn=max(pn * 3, 60))
    meta = dict(getattr(rows, "meta", None) or {})
    cutoff = datetime.date.today() - datetime.timedelta(days=int(min_years * 365.25))
    col = SORT_COL[sort]
    out = [r for r in rows
           if r.get("成立日期") and _isodate(r["成立日期"]) and _isodate(r["成立日期"]) <= cutoff]
    # 接口返回顺序不稳定，客户端按目标收益列降序重排
    out.sort(key=lambda r: _num(r.get(col)), reverse=True)
    picked = out[:pn]
    usable = meta.get("usable")
    meta.update({
        "ft": ft, "sort_key": sort, "sort_col": col, "min_years": min_years,
        "scanned": int(meta.get("raw") or len(rows)),
        "usable": int(len(rows) if usable is None else usable),
        "dropped": int(meta.get("dropped") or 0),
        "too_young": max(0, len(rows) - len(out)),
        "pool": len(out), "picked": len(picked), "total": total,
    })
    return em.RankRows(picked, meta), total


def coverage_notes(meta, pn):
    """如实交代扫了多少、丢了多少、够不够 —— 让用户知道这不是全市场排名。"""
    scanned = int(meta.get("scanned") or 0)
    total = int(meta.get("total") or 0)
    notes = []
    if scanned and total and scanned < total:
        notes.append("只扫了排行榜前 %d 条，非全市场排名（该类型共 %d 只，第 %d 名以后没看到）"
                     % (scanned, total, scanned + 1))
    if meta.get("dropped"):
        notes.append("%d 条数据列对不上已跳过（列错位就丢掉，不能把'近3年'读成别人的数）"
                     % meta["dropped"])
    if meta.get("too_young"):
        notes.append("%d 条成立不满设定年限未入选" % meta["too_young"])
    if int(meta.get("picked") or 0) < pn:
        notes.append("可用 %d 只不足你要的 %d 只，池子偏窄（本次榜内就这些）"
                     % (int(meta.get("picked") or 0), pn))
    return notes


def _isodate(s):
    try:
        return datetime.date.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def main():
    pytext.setup()
    ap = argparse.ArgumentParser(description="基金初筛池")
    ap.add_argument("--type", default="zq", choices=list(em.FT_LABEL), help="基金类型（默认债券型）")
    ap.add_argument("--sort", default="3nzf",
                    help="排序：1nzf/2nzf/3nzf/jnzf/clzf（默认近3年收益）")
    ap.add_argument("--min-years", type=float, default=3.0, help="成立满 N 年才入选（默认 3）")
    ap.add_argument("--pn", type=int, default=15, help="输出条数")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-store", action="store_true", help="不写入查验历史数据库")
    ap.add_argument("--db", help="查验历史数据库路径（默认 ~/.licai-guardian/db）")
    args = ap.parse_args()

    try:
        sort = check_sort(args.sort)
    except ValueError as e:
        print(e)
        return 2

    rows, total = screen(args.type, sort, args.min_years, args.pn)
    meta = getattr(rows, "meta", None) or {}
    if meta.get("raw") and not meta.get("usable"):
        print("这次排行数据不可信：接口返回 %d 条，字段对不上的 %d 条，一条都没敢用。"
              % (meta.get("raw"), meta.get("dropped") or 0))
        print("东财排行接口可能改版了。请先别按这份空清单做决定，"
              "可到 fund.eastmoney.com/data/fundranking.html 人工核对，或稍后再试。")
        return 2
    notes = coverage_notes(meta, args.pn)

    if not args.no_store:
        try:
            import check_store
            check_store.save_screen(rows, args.type, db_path=args.db)
            check_store.save_check({
                "kind": "screener", "code": args.type,
                "name": "%s初筛池" % em.FT_LABEL[args.type],
                "verdict": "%d 只入选（成立满 %.0f 年，按 %s 排序；只扫了榜内前 %d 条，"
                           "非全市场排名）；入选≠推荐，逐只体检后再看" % (
                    len(rows), args.min_years, meta.get("sort_col", sort),
                    meta.get("scanned") or len(rows)),
                "findings": [{"level": "info", "title": n, "detail": ""} for n in notes],
                "extra": {"total": total, "sort": sort, "scanned": meta.get("scanned"),
                          "dropped": meta.get("dropped")}},
                db_path=args.db)
        except Exception as e:  # noqa: BLE001 - 落库失败不阻断筛选主流程
            print("（初筛池落库跳过：%s）" % e)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0

    print("初筛池：%s | 成立满 %.0f 年 | 按「%s」排序 | 全类型共 %d 只，输出 %d 只"
          % (em.FT_LABEL[args.type], args.min_years, meta.get("sort_col", SORT_COL[sort]),
             total, len(rows)))
    for n in notes:
        print("说明：%s" % n)
    print("-" * 86)
    print("%-8s %-22s %8s %8s %8s  %s" % ("代码", "名称", "近3年%", "今年来%", "成立来%", "成立日期"))
    for r in rows:
        def g(k):
            v = r.get(k, "")
            try:
                return "%.2f" % float(v)
            except (TypeError, ValueError):
                return "-"
        print("%-8s %-22s %8s %8s %8s  %s" % (r["code"], r["name"][:20],
                                              g("近3年"), g("今年来"), g("成立来"), r["成立日期"]))
    print("-" * 86)
    print("提示：这只是收益初筛，入选 ≠ 推荐。请对前 3-5 只依次执行：")
    print("  python redflag_scan.py <代码> --risk R2 --out 报告.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
