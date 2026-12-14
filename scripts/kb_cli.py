#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kb_cli.py — 知识库/数据库交互 CLI（licai-guardian v2.1）

写入（查验结果 → 知识库）：
  python scripts/kb_cli.py add-target --name 本地库 --type markdown --path "D:/kb/理财查验"
  python scripts/kb_cli.py add-target --name ima笔记 --type ima
  python scripts/kb_cli.py add-target --name dify库 --type dify --option dataset_id=xxx
  python scripts/kb_cli.py write                      # 把今天的查验推送到全部目标
  python scripts/kb_cli.py write --date 2026-09-01 --target ima笔记
  python scripts/kb_cli.py list-targets / remove-target --name x

读取（知识库/数据库 → 屏）：
  python scripts/kb_cli.py read  --code 005827 [--target 本地库]   # 读回查验卡
  python scripts/kb_cli.py read  --date 2026-09-01 [--target ...]  # 读回日报
  python scripts/kb_cli.py search --query 蓝筹 [--target ...]       # 全类型搜索

数据库（SQLite 查验历史，默认 ~/.licai-guardian/db/check_history.db）：
  python scripts/kb_cli.py query  --code 005827        # 某对象查验记录
  python scripts/kb_cli.py history --code 005827       # 产品复查时间线
  python scripts/kb_cli.py compare --code 005827       # 与上次体检对比
  python scripts/kb_cli.py stats                       # 数据库总览 + 红旗统计
  python scripts/kb_cli.py purge --days 180            # 清理 N 天前历史

详见 references/knowledge-base.md（各知识库凭证与配置说明）。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.dont_write_bytecode = True

SKILL_DIR = Path(__file__).resolve().parent.parent
if str(SKILL_DIR / "scripts") not in sys.path:
    sys.path.insert(0, str(SKILL_DIR / "scripts"))

import check_store  # noqa: E402
import kb_reader  # noqa: E402
import kb_sync  # noqa: E402
import pytext  # noqa: E402


def _print_read_result(r: dict) -> None:
    if not r.get("success"):
        print(f"❌ {r.get('error')}")
        return
    print(f"✅ 来源：{r.get('source')}")
    card = r.get("card")
    if isinstance(card, dict) and "findings" in card:
        print(f"   [{check_store.KIND_LABEL.get(card.get('kind', ''), card.get('kind', ''))}] "
              f"{card.get('code') or '-'} {card.get('name', '')} "
              f"查验日 {card.get('check_date')}")
        print(f"   结论：{card.get('verdict', '')}（🔴{card.get('red', 0)} 🟡{card.get('warn', 0)}）")
        for f in (card.get("findings") or [])[:6]:
            print(f"   {check_store.LEVEL_ICON.get(f.get('level'), '')} {f.get('title', '')}")
    elif card:
        for k, v in list(card.items())[:12]:
            print(f"   {k}: {v}")
    digest = r.get("digest")
    if digest:
        print(f"   {digest.get('check_date')} 查验 {digest.get('checks')} 次")
        for row in (digest.get("rows") or [])[:10]:
            print(f"   - [{row.get('kind')}] {row.get('code') or '-'} "
                  f"{row.get('name', '')} 🔴{row.get('red', 0)}")


def _option_dict(options):
    out = {}
    for kv in options or []:
        k, _, v = kv.partition("=")
        out[k] = v
    return out


# 目标选项里可能是凭证的键名（list-targets 会打到屏上，必须打码）
_SECRET_KEYS = ("token", "webhook", "api_key", "apikey", "secret", "password",
                "access_key", "private")


def redacted(options):
    """凭证字段只回'已配置'，不回值——控制台/日志/知识库都不是存密钥的地方。"""
    out = {}
    for k, v in (options or {}).items():
        if v and any(s in str(k).lower() for s in _SECRET_KEYS):
            out[k] = "已配置"
        else:
            out[k] = v
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="理财查验 · 知识库/数据库交互")
    ap.add_argument("action", choices=[
        "add-target", "list-targets", "remove-target", "write",
        "read", "search", "query", "history", "compare", "stats", "purge"])
    ap.add_argument("--name")
    ap.add_argument("--type", dest="type_", choices=kb_sync.kb_adapters.TARGET_TYPES)
    ap.add_argument("--path", help="目标路径（目录或 sqlite 文件）")
    ap.add_argument("--option", action="append", default=[], help="附加选项 key=value")
    ap.add_argument("--target", help="只操作指定名称的目标（默认全部/自动选择）")
    ap.add_argument("--date", help="查验日期（默认今天）")
    ap.add_argument("--what", help="写入子集（checks,digest,moc）")
    ap.add_argument("--code")
    ap.add_argument("--kind", choices=list(check_store.KINDS))
    ap.add_argument("--query")
    ap.add_argument("--days", default=365, help="purge 保留天数")
    ap.add_argument("--db", default=None, help="SQLite 历史库路径（默认 ~/.licai-guardian/db）")
    args = ap.parse_args(argv)
    pytext.setup()

    if args.action == "add-target":
        opts = _option_dict(args.option)
        r = kb_sync.add_target(args.name or "", args.type_ or "",
                               args.path or "", opts)
        if not r["success"]:
            print(f"❌ {r['error']}")
            return 1
        print(f"✅ 已添加知识库目标 {r['target']['name']}（{r['target']['type']}）。"
              "体检/背调后运行 write 开始写入。")
        secrets = [k for k in opts
                   if opts[k] and any(s in k.lower() for s in _SECRET_KEYS)]
        if secrets:
            print(f"⚠ {'、'.join(secrets)} 已明文写入 {kb_sync.state_path()}；"
                  "更稳妥的做法是删掉该选项、改用环境变量"
                  "（IMA_OPENAPI_CLIENTID/IMA_OPENAPI_APIKEY、DIFY_API_KEY、"
                  "YUQUE_TOKEN、SIYUAN_TOKEN、NOTION_API_KEY、FLOMO_WEBHOOK）。")
        return 0

    if args.action == "list-targets":
        targets = kb_sync.list_targets()
        if not targets:
            print("（还没有知识库目标，先 add-target）")
            return 0
        for t in targets:
            tag = "联网" if t["net"] else "本地"
            print(f"- {t['name']}（{t['type']}，{tag}）{t['path'] or redacted(t['options'])}")
        return 0

    if args.action == "remove-target":
        r = kb_sync.remove_target(args.name or "")
        print(("✅ " if r["success"] else "❌ ") + (r.get("removed") or r.get("error", "")))
        return 0 if r["success"] else 1

    if args.action == "write":
        what = [w.strip() for w in args.what.split(",")] if args.what else None
        r = kb_sync.sync(check_date=args.date or "", target=args.target or "",
                         what=what, db_path=args.db)
        if not r.get("success"):
            print(f"❌ {r.get('error')}")
            return 1
        print(f"✅ {r['check_date']} 查验 {r['checks']} 条 → "
              f"成功 {len(r['ok'])} 个目标"
              + (f"，失败 {len(r['failed'])}：{r['failed']}" if r["failed"] else ""))
        for name, lines in (r.get("details") or {}).items():
            for line in lines[:8]:
                print(f"   [{name}] {line}")
        return 0 if not r["failed"] else 2

    if args.action == "read":
        if args.date:
            target = _resolve_target(args.target)
            if not target:
                print("❌ 没有可用知识库目标（先 add-target）")
                return 1
            _print_read_result(kb_reader.read_digest(args.date, target))
            return 0
        if not args.code:
            ap.error("read 需要 --code <对象代码> 或 --date <日期>")
        target = _resolve_target(args.target)
        if not target:
            print("❌ 没有可用知识库目标（先 add-target）")
            return 1
        _print_read_result(kb_reader.read_check(args.code, target, kind=args.kind or ""))
        return 0

    if args.action == "search":
        if not args.query:
            ap.error("search 需要 --query")
        target = _resolve_target(args.target)
        if not target:
            print("❌ 没有可用知识库目标（先 add-target）")
            return 1
        r = kb_reader.search_kb(args.query, target)
        if not r.get("success"):
            print(f"❌ {r.get('error')}")
            return 1
        print(f"✅ 来源 {r['source']}，命中 {len(r['hits'])} 条：")
        for h in r["hits"][:15]:
            print(f"   - {h.get('title', '')}  {h.get('key', '') or h.get('path', '')}")
        return 0

    if args.action == "query":
        rows = check_store.query_checks(kind=args.kind, code=args.code, date=args.date,
                                        db_path=args.db, with_findings=True)
        if not rows:
            print("（无记录）")
            return 0
        for r in rows[:30]:
            print(f"{r['check_date']}  [{check_store.KIND_LABEL.get(r['kind'], r['kind'])}] "
                  f"{r['code'] or '-'} {r['name'][:16]:<16} "
                  f"🔴{r['red']} 🟡{r['warn']}  {r['verdict'][:36]}")
            for f in r["findings"][:4]:
                print(f"     {check_store.LEVEL_ICON.get(f['level'], '')} {f['title']}")
        print(f"\n共 {len(rows)} 条")
        return 0

    if args.action == "history":
        if not args.code:
            ap.error("history 需要 --code")
        rows = check_store.product_history(args.code, db_path=args.db)
        if not rows:
            print(f"（{args.code} 无查验历史）")
            return 0
        print(f"{args.code} 查验时间线：")
        for r in rows:
            print(f"  {r['check_date']}  [{check_store.KIND_LABEL.get(r['kind'], r['kind'])}] "
                  f"🔴{r['red']} 🟡{r['warn']}  {r['verdict'][:40]}")
        return 0

    if args.action == "compare":
        if not args.code:
            ap.error("compare 需要 --code")
        latest = check_store.latest_check(args.code, kind=args.kind or None,
                                          db_path=args.db)
        if not latest:
            print(f"（{args.code} 无查验记录，先体检）")
            return 0
        reds = [f["title"] for f in latest.get("findings", []) if f["level"] == "red"]
        c = check_store.compare_with_previous(
            args.code, latest["kind"], current_red_titles=reds,
            current_date=latest["check_date"], db_path=args.db)
        print(f"{args.code} 最近一次查验 {latest['check_date']}"
              f"（🔴{latest['red']} 🟡{latest['warn']}）")
        if not c.get("prev_date"):
            print("（没有更早的同类型查验，无法对比）")
            return 0
        print(f"  对比 {c['prev_date']}：")
        print(f"  🆕 新增红旗：{'、'.join(c['new']) or '无'}")
        print(f"  ✅ 已消失：{'、'.join(c['gone']) or '无'}")
        print(f"  🔁 连续在列：{'、'.join(c['repeat']) or '无'}")
        return 0

    if args.action == "stats":
        s = check_store.stats(db_path=args.db)
        print(f"📊 数据库：{s['db']}")
        print(f"   查验天数 {s['check_days']}  最新 {s['latest_date']}  "
              f"共 {s['total_checks']} 次（🔴{s['total_reds']} 🟡{s['total_warns']}）"
              f" 产品 {s['products']} 个 / 话术事件 {s['talk_events']} 条")
        for k in s["by_kind"]:
            print(f"   {check_store.KIND_LABEL.get(k['kind'], k['kind'])}: "
                  f"{k['n']} 次（🔴 {k['reds'] or 0}）")
        rs = check_store.redflag_stats(db_path=args.db)
        if rs["top_reds"]:
            print("   高频红旗：")
            for t in rs["top_reds"][:5]:
                print(f"     {t['n']}次  {t['title'][:40]}")
        if rs["top_talk"]:
            print("   高频话术：")
            for t in rs["top_talk"][:5]:
                print(f"     {t['n']}次  [{t['rule_id']}] {t['label'][:36]}")
        return 0

    r = check_store.purge(args.days, db_path=args.db)
    print(f"🧹 已清理 {r['cutoff']} 之前的数据：{r['deleted']}")
    return 0


def _auto_target():
    """没有指定 --target 时自动选第一个已登记目标。"""
    targets = kb_sync.list_targets()
    return kb_reader.get_target(targets[0]["name"]) if targets else None


def _resolve_target(name):
    """--target 给了名字就必须按名取到；取不到要明说，不能静默退回'第一个目标'。"""
    if not name:
        return _auto_target()
    t = kb_reader.get_target(name)
    if not t:
        known = "、".join(x["name"] for x in kb_sync.list_targets()) or "无"
        print(f"❌ 未登记的知识库目标 {name}（已登记：{known}）")
    return t


if __name__ == "__main__":
    sys.exit(main())
