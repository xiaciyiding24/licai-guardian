# -*- coding: utf-8 -*-
"""kb_render.py — 把查验结果渲染成知识库 Markdown（frontmatter + 正文）

渲染产物同时是「读取端」kb_reader 的解析契约：
  - 查验卡：frontmatter 带 type=check_card/kind/code/name/verdict/check_date，
    正文含 红黄旗发现表 + 与上次对比；key = check:<code 或内容散列>
  - 话术证据卡：frontmatter type=talk_card，正文含命中话术表；key = talk:<id>
  - 每日查验日报：frontmatter type=check_digest，正文为当日查验一览表；
    key = digest:<date>
  - MOC 索引（obsidian 双链）

所有渲染函数只依赖 dict（check_store 查询产物），离线可测。
"""
from __future__ import annotations

import datetime
import re
import sys

sys.dont_write_bytecode = True

from check_store import KIND_LABEL  # noqa: E402


def today() -> str:
    return datetime.date.today().isoformat()


def _fm(data: dict) -> str:
    """极简 YAML frontmatter（读取端 kb_reader.parse_frontmatter 负责解析）。

    空值键跳过不写（读取端会得到 None，调用方用 `or ''` 兜底）；
    含 YAML 特殊字符的值加引号，防破坏解析。
    """
    lines = ['---']
    for k, v in data.items():
        if v is None or v == '':
            continue
        if isinstance(v, list):
            lines.append(f'{k}:')
            for it in v:
                lines.append(f'  - {it}')
        else:
            sv = str(v)
            if any(c in sv for c in ':#"\''):
                sv = '"' + sv.replace('"', "'") + '"'
            lines.append(f'{k}: {sv}')
    lines.append('---')
    return '\n'.join(lines)


def _fmt(v, nd=2, suffix=''):
    if v is None:
        return '-'
    try:
        return f'{float(v):.{nd}f}{suffix}'
    except (TypeError, ValueError):
        return str(v)


def _esc(s):
    return str(s or '').replace('|', '／').replace('\n', ' ')


def safe_filename(text, limit: int = 80) -> str:
    """查验卡标题 → 跨平台合法文件名。

    用户粘贴的对话原文会直接进标题：半角 : ? " 等在 Windows 上非法，
    会让整个 markdown/obsidian 目标写入失败（v2.5 修）。写读两端共用这一份规则。
    """
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '-', str(text or ''))
    s = re.sub(r'\s+', ' ', s).strip().strip('. ')
    return s[:limit] or '查验卡'


def check_label(code: str, name: str = '', kind: str = '') -> str:
    name = safe_filename(name)
    kind = KIND_LABEL.get(kind, kind)
    prefix = f'{kind}' if kind else '查验'
    if name:
        return f'{prefix} {code} {name}' if code else f'{prefix} {name}'
    return f'{prefix} {code}' if code else prefix


LEVEL_ICON = {'red': '🔴 红旗', 'warn': '🟡 黄旗', 'info': 'ℹ️ 说明', 'ok': '✅ 通过'}


# ---------------------------------------------------------------- 查验卡
def render_check_card(check: dict) -> str:
    """单次查验知识卡：frontmatter + 发现表 + 与上次对比 + extra 补充段。"""
    code = str(check.get('code') or '')
    kind = check.get('kind', '')
    findings = check.get('findings') or []
    extra = {}
    if isinstance(check.get('extra'), str):
        import json as _json
        try:
            extra = _json.loads(check['extra'])
        except ValueError:
            extra = {}
    elif isinstance(check.get('extra'), dict):
        extra = check.get('extra') or {}
    lines = [
        _fm({
            'type': 'check_card',
            'kind': kind,
            'code': code,
            'name': check.get('name', ''),
            'verdict': check.get('verdict', ''),
            'check_date': check.get('check_date') or today(),
            'red': check.get('red', 0),
            'warn': check.get('warn', 0),
            'risk_level': check.get('risk_level', ''),
            'channel': check.get('channel', ''),
        }),
        f"# {check_label(code, check.get('name', ''), kind)}"
        f"（{check.get('check_date') or today()}）",
        '',
        f"> 结论：{check.get('verdict', '') or '（未给结论）'}｜"
        f"🔴 {check.get('red', 0)} 条 / 🟡 {check.get('warn', 0)} 条",
        '',
        '## 发现清单',
        '',
    ]
    if findings:
        lines += ['| 级别 | 发现 | 说明 |', '| --- | --- | --- |']
        for f in findings:
            lv = f.get('level', 'info') if isinstance(f, dict) else str(f)
            if isinstance(f, dict):
                lines.append(f"| {LEVEL_ICON.get(lv, lv)} | {_esc(f.get('title'))} "
                             f"| {_esc(f.get('detail'))} |")
    else:
        lines.append('（无逐条发现）')
    compare = extra.get('compare')
    if isinstance(compare, dict) and compare.get('prev_date'):
        lines += ['', '## 与上次体检对比', '',
                  f"- 上次体检：{compare['prev_date']}",
                  f"- 🆕 新增红旗（{len(compare.get('new', []))}条）："
                  + ('、'.join(compare['new']) or '无'),
                  f"- ✅ 已消失红旗（{len(compare.get('gone', []))}条）："
                  + ('、'.join(compare['gone']) or '无'),
                  f"- 🔁 连续在列（{len(compare.get('repeat', []))}条）："
                  + ('、'.join(compare['repeat']) or '无')]
    for key, title in (('三笔账', '三笔账（按你的金额）'), ('收益质量', '收益质量')):
        if extra.get(key):
            lines += ['', f'## {title}', '']
            val = extra[key]
            if isinstance(val, dict):
                for k, v in val.items():
                    lines.append(f'- {k}：{v}')
            else:
                lines.append(str(val))
    lines += ['', '---',
              '*本卡片由 licai-guardian 小白理财防坑顾问自动生成，'
              '仅为购买前核对线索，不构成投资建议。*']
    return '\n'.join(lines) + '\n'


# ---------------------------------------------------------------- 每日日报
def render_daily_digest(checks: list, date: str | None = None) -> str:
    """当日查验日报：一览表 + 红旗摘要。"""
    date = date or today()
    total_red = sum(c.get('red', 0) or 0 for c in checks)
    total_warn = sum(c.get('warn', 0) or 0 for c in checks)
    lines = [
        _fm({'type': 'check_digest', 'check_date': date,
             'checks': len(checks), 'red': total_red, 'warn': total_warn}),
        f'# 每日查验日报 {date}',
        '',
        f"> 当日查验 {len(checks)} 次｜🔴 {total_red} 条红旗｜🟡 {total_warn} 条黄旗",
        '',
        '| 类型 | 对象 | 名称 | 结论 | 红 | 黄 |',
        '| --- | --- | --- | --- | --- | --- |',
    ]
    for c in checks:
        lines.append(
            f"| {KIND_LABEL.get(c.get('kind', ''), c.get('kind', ''))} "
            f"| {c.get('code', '') or '-'} | {c.get('name', '') or '-'} "
            f"| {_esc(c.get('verdict'))} | {c.get('red', 0)} | {c.get('warn', 0)} |")
    red_rows = [(c.get('code') or c.get('name') or '', f)
                for c in checks for f in (c.get('findings') or [])
                if isinstance(f, dict) and f.get('level') == 'red']
    if red_rows:
        lines += ['', '## 当日红旗清单', '']
        for obj, f in red_rows:
            lines.append(f"- 🔴 [{obj}] {f.get('title', '')}——{f.get('detail', '')}")
    lines += ['', '---',
              '*本日报由 licai-guardian 自动生成，仅为购买前核对线索，不构成投资建议。*']
    return '\n'.join(lines) + '\n'


# ---------------------------------------------------------------- MOC
def render_moc(checks: list, dates: list | None = None, wikilinks: bool = False,
               recent: int = 15) -> str:
    """查验档案 MOC：最近查验日期 + 查过的产品清单（obsidian 可用双链）。

    日期在本函数内排序去重：调用方给的可能是按日期降序、每查验一次重复一条的原始列表，
    切片顺序写错就会把'最近 15 天'变成'最早 15 天'。
    """
    ordered = sorted({str(d) for d in (dates or []) if d}, reverse=True)[:recent]
    lines = ['---', 'type: moc', '---', '# 理财查验档案 MOC', '', '## 最近查验', '']
    for d in ordered:
        lines.append(f'- 查验日报 {d}')
    lines += ['', '## 查过的产品', '']
    seen = set()
    for c in checks:
        code = str(c.get('code') or '')
        if not code or code in seen or code.startswith('PROFILE'):
            continue
        seen.add(code)
        label = check_label(code, c.get('name', ''), c.get('kind', ''))
        if wikilinks:
            lines.append(f"- [[{label}|{code}]] {c.get('name', '')}"
                         f"（{c.get('check_date', '')}，🔴{c.get('red', 0)}）")
        else:
            lines.append(f"- {label}（{c.get('check_date', '')}，🔴{c.get('red', 0)}）")
    return '\n'.join(lines) + '\n'
