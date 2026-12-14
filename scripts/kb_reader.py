# -*- coding: utf-8 -*-
"""kb_reader.py — 从知识库读回查验结果（读取端）

支持读取的类型：
  markdown / obsidian  解析 frontmatter + 正文（查验卡按 code 定位文件名；
                       日报解析当日查验一览表）
  json                 读 check_bundle.json
  csv                  读 checks.csv / findings.csv
  sqlite               查 check_runs / findings 表（= check_store）
  ima                  sync_state 映射 → get_doc_content；退化标题搜索（联网）
  dify                 retrieve 检索接口按 query 搜索（联网）
  yuque / siyuan       按 sync_state 映射拉原文再解析（联网）
  notion / flomo       不支持读回（notion 块结构不适合全文契约；flomo 无读取 API），
                       调用时返回明确错误说明。

解析契约 = kb_render 的渲染格式（frontmatter / 发现表 / 对比段）。
"""
from __future__ import annotations

import csv
import glob
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

sys.dont_write_bytecode = True

_SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import check_store  # noqa: E402
import kb_http  # noqa: E402
import kb_render  # noqa: E402
import kb_sync  # noqa: E402

LEVEL_ICON = {'red': '🔴 红旗', 'warn': '🟡 黄旗', 'info': 'ℹ️ 说明', 'ok': '✅ 通过'}
_ICON_LEVEL = {v: k for k, v in LEVEL_ICON.items()}


# ---------------------------------------------------------------- Markdown 解析
def parse_frontmatter(md: str) -> Tuple[Dict[str, Any], str]:
    """解析 kb_render._fm 产出的极简 frontmatter。返回 (meta, 正文)。"""
    meta: Dict[str, Any] = {}
    if not md.startswith('---'):
        return meta, md
    end = md.find('\n---', 3)
    if end == -1:
        return meta, md
    body = md[end + 4:].lstrip('\n')
    key = None
    for line in md[3:end].strip().splitlines():
        if line.startswith('  - ') and key:
            if not isinstance(meta.get(key), list):
                meta[key] = []
            meta[key].append(line[4:].strip())
            continue
        m = re.match(r'^([A-Za-z_][\w]*):\s*(.*)$', line)
        if m:
            key = m.group(1)
            val = m.group(2).strip().strip('"')
            meta[key] = [] if val == '' else val
    return meta, body


def _parse_findings_table(body: str) -> List[Dict[str, Any]]:
    """解析发现表 `| 级别 | 发现 | 说明 |`。"""
    rows = []
    for line in body.splitlines():
        line = line.strip()
        if not (line.startswith('|') and line.endswith('|')):
            continue
        cells = [c.strip() for c in line.strip('|').split('|')]
        if len(cells) < 3 or cells[0] in ('级别',):
            continue
        if set(cells[0]) <= set('-: '):
            continue
        icon = cells[0].split()[0] if cells[0] else ''
        lv = _ICON_LEVEL.get(icon, next((k for k, v in LEVEL_ICON.items()
                                         if cells[0].startswith(v)), 'info'))
        rows.append({'level': lv, 'title': cells[1], 'detail': cells[2]})
    return rows


def _section(body: str, title: str) -> str:
    """取 `## <title>` 到下一个 `## ` 之间的正文。"""
    m = re.search(rf'## {re.escape(title)}\s*\n(.*?)(?=\n## |\Z)', body, re.S)
    return m.group(1).strip() if m else ''


def _parse_bullets(body: str) -> List[str]:
    return [l.lstrip('- ').strip() for l in body.splitlines()
            if l.strip().startswith('-')]


def parse_check_card_md(md: str) -> Dict[str, Any]:
    """解析查验卡：frontmatter + 发现表 + 对比段。"""
    meta, body = parse_frontmatter(md)
    compare_lines = _parse_bullets(_section(body, '与上次体检对比'))
    compare = {}
    for l in compare_lines:
        for tag, name in (('上次体检：', 'prev_date'), ('新增红旗', 'new'),
                          ('已消失红旗', 'gone'), ('连续在列', 'repeat')):
            if tag in l:
                compare[name] = l.split('：', 1)[-1] if '：' in l else l
    return {'kind': meta.get('kind', ''), 'code': str(meta.get('code', '') or ''),
            'name': meta.get('name', ''), 'verdict': meta.get('verdict', ''),
            'check_date': meta.get('check_date', ''),
            'red': int(meta.get('red') or 0), 'warn': int(meta.get('warn') or 0),
            'risk_level': meta.get('risk_level', ''), 'channel': meta.get('channel', ''),
            'findings': _parse_findings_table(_section(body, '发现清单')),
            'compare': compare, 'meta': meta}


def parse_digest_md(md: str) -> Dict[str, Any]:
    """解析每日查验日报：frontmatter + 一览表 + 红旗清单段。"""
    meta, body = parse_frontmatter(md)
    rows = []
    for line in body.splitlines():
        line = line.strip()
        if not (line.startswith('|') and line.endswith('|')):
            continue
        cells = [c.strip() for c in line.strip('|').split('|')]
        if len(cells) < 6 or cells[0] in ('类型',):
            continue
        if set(cells[0]) <= set('-: '):
            continue
        rows.append({'kind': cells[0], 'code': cells[1], 'name': cells[2],
                     'verdict': cells[3],
                     'red': int(cells[4]) if cells[4].isdigit() else 0,
                     'warn': int(cells[5]) if cells[5].isdigit() else 0})
    return {'check_date': meta.get('check_date', ''), 'checks': len(rows),
            'rows': rows, 'reds': _parse_bullets(_section(body, '当日红旗清单')),
            'meta': meta}


# ---------------------------------------------------------------- 本地目标读取
def _read_local_md(target: Dict, rel_parts: List[str]) -> Optional[str]:
    p = os.path.join(target.get('path') or '', *rel_parts)
    if not os.path.exists(p):
        return None
    with open(p, 'r', encoding='utf-8') as f:
        return f.read()


def _find_check_card(target: Dict, code: str) -> Optional[str]:
    root = target.get('path') or ''
    for p in sorted(glob.glob(os.path.join(root, '查验卡', f'*{code}*.md')),
                    reverse=True):
        with open(p, 'r', encoding='utf-8') as f:
            return f.read()
    return None


def _read_json_bundle(target: Dict) -> Optional[Dict]:
    p = os.path.join(target.get('path') or '', 'check_bundle.json')
    if not os.path.exists(p):
        return None
    try:
        with open(p, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError, ValueError):
        return None


def _read_csv_rows(target: Dict, fname: str) -> List[Dict[str, str]]:
    p = os.path.join(target.get('path') or '', fname)
    if not os.path.exists(p):
        return []
    with open(p, 'r', encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


# ---------------------------------------------------------------- 读取 API
UNSUPPORTED_READ = ('notion', 'flomo')


def _unsupported(target: Dict) -> Dict[str, Any]:
    return {'success': False,
            'error': f'{target.get("type")} 目标不支持读回'
                     '（notion 为块结构、flomo 无读取 API）；'
                     '请用 markdown/json/sqlite/csv/dify/ima 等类型'}


def read_check(code: str, target: Dict, kind: str = '') -> Dict[str, Any]:
    """按对象代码（基金代码/Z编码）从目标知识库读回最近一次查验卡。"""
    code = str(code or '').strip()
    t = target.get('type')
    if t in UNSUPPORTED_READ:
        return _unsupported(target)
    if t in ('markdown', 'obsidian'):
        md = _find_check_card(target, code)
        if md is None:
            return {'success': False,
                    'error': f'目标 {target.get("name")} 中未找到对象 {code} 的查验卡'}
        return {'success': True, 'source': t, 'card': parse_check_card_md(md)}
    if t == 'json':
        bundle = _read_json_bundle(target) or {}
        for c in bundle.get('checks', []):
            md = c.get('md', '')
            card = parse_check_card_md(md)
            if card['code'] == code and (not kind or card['kind'] == kind):
                return {'success': True, 'source': 'json', 'card': card}
        return {'success': False, 'error': f'bundle 中无对象 {code}'}
    if t == 'csv':
        for row in _read_csv_rows(target, 'checks.csv'):
            if str(row.get('code', '')).strip() == code:
                return {'success': True, 'source': 'csv', 'card': dict(row)}
        return {'success': False, 'error': f'checks.csv 中无对象 {code}'}
    if t == 'sqlite':
        rows = check_store.query_checks(code=code, kind=kind or None, limit=1,
                                        with_findings=True,
                                        db_path=target.get('path'))
        if not rows:
            return {'success': False, 'error': f'sqlite 中无对象 {code} 的查验记录'}
        return {'success': True, 'source': 'sqlite',
                'card': _store_row_to_card(rows[0]), 'rows': rows}
    md, why = _fetch_remote_doc(target, f'check:{code}', f'{code}')
    if md is None:
        return {'success': False,
                'error': f'未能从 {t} 读到对象 {code}：{why or "该目标没有可读回的查验卡"}'}
    return {'success': True, 'source': t, 'card': parse_check_card_md(md)}


def _store_row_to_card(row: Dict) -> Dict:
    """check_store 行（含 findings）→ 与 parse_check_card_md 同构的 card。"""
    extra = row.get('extra') or {}
    if isinstance(extra, str):
        try:
            extra = json.loads(extra) if extra else {}
        except ValueError:
            extra = {}
    return {'kind': row.get('kind', ''), 'code': str(row.get('code') or ''),
            'name': row.get('name', ''), 'verdict': row.get('verdict', ''),
            'check_date': row.get('check_date', ''),
            'red': int(row.get('red') or 0), 'warn': int(row.get('warn') or 0),
            'risk_level': row.get('risk_level', ''), 'channel': row.get('channel', ''),
            'findings': [{'level': f.get('level'), 'title': f.get('title'),
                          'detail': f.get('detail')} for f in row.get('findings', [])],
            'compare': extra.get('compare') or {}, 'meta': {}}


def read_digest(date: str, target: Dict) -> Dict[str, Any]:
    """按日期从目标知识库读回每日查验日报。"""
    t = target.get('type')
    if t in UNSUPPORTED_READ:
        return _unsupported(target)
    if t in ('markdown', 'obsidian'):
        md = _read_local_md(target, ['日报', f'{date}.md'])
        if md is None:
            return {'success': False,
                    'error': f'目标 {target.get("name")} 中未找到 {date} 的日报'}
        return {'success': True, 'source': t, 'digest': parse_digest_md(md)}
    if t == 'json':
        bundle = _read_json_bundle(target) or {}
        d = bundle.get('digest') or {}
        if str(d.get('date')) == str(date):
            return {'success': True, 'source': 'json',
                    'digest': parse_digest_md(d.get('md', ''))}
        return {'success': False, 'error': f'bundle 中无 {date} 的日报'}
    if t == 'sqlite':
        rows = check_store.checks_on(date, db_path=target.get('path'))
        if not rows:
            return {'success': False, 'error': f'sqlite 中无 {date} 的查验记录'}
        return {'success': True, 'source': 'sqlite',
                'digest': {'check_date': date, 'rows': [
                    {'kind': r.get('kind'), 'code': r.get('code'),
                     'name': r.get('name'), 'verdict': r.get('verdict'),
                     'red': r.get('red', 0), 'warn': r.get('warn', 0)}
                    for r in rows], 'checks': len(rows), 'reds': [], 'meta': {}}}
    md, why = _fetch_remote_doc(target, f'digest:{date}', f'查验日报 {date}')
    if md is None:
        return {'success': False, 'error': f'未能从 {t} 读到 {date} 的日报：{why or "无正文"}'}
    return {'success': True, 'source': t, 'digest': parse_digest_md(md)}


# ---------------------------------------------------------------- 联网目标读取
def _fetch_remote_doc(target: Dict, map_key: str, query: str) -> Tuple[Optional[str], str]:
    """联网目标取 markdown 正文：优先 sync_state 里的幂等映射，退化到搜索。

    返回 (正文, 失败原因)。原因必须能区分'没凭证'和'没这篇文档'——都回'读不到'
    会让人去查产品，而真正要补的是 IMA_OPENAPI_* 环境变量。
    """
    t = target.get('type')
    sm = (kb_sync.load_state().get('sync_state') or {}).get(target.get('name'), {})
    if t == 'ima':
        import ima_client
        try:
            client = ima_client.ImaClient()
        except ima_client.ImaError as e:
            return None, f'ima 未就绪：{e}'
        except Exception as e:  # noqa: BLE001 - 导入/配置类错误也不能抛 traceback
            return None, f'ima 客户端初始化失败：{e}'
        rec = (sm.get('notes') or {}).get(map_key) or {}
        if rec.get('note_id'):
            try:
                md = client.get_doc_content(rec['note_id'], plain=False)
                if md:
                    return md, ''
            except ima_client.ImaError:
                pass
        # 退化：标题搜索（订阅库正文禁拉，个人笔记可读）
        try:
            hits = client.search_note(query)
        except ima_client.ImaError as e:
            return None, f'ima 搜索失败：{e}'
        if not hits:
            return None, f'ima 里搜不到「{query}」（该文档可能未写入过）'
        nid = hits[0].get('note_id') or hits[0].get('id')
        if not nid:
            return None, 'ima 命中记录缺 note_id'
        try:
            md = client.get_doc_content(nid, plain=False)
            return (md, '') if md else (None, 'ima 正文为空（订阅库不支持拉取全文）')
        except ima_client.ImaError as e:
            return None, f'ima 取正文失败：{e}'
    if t == 'dify':
        r = dify_retrieve(query, target)
        if r.get('success') and r.get('records'):
            # 取最高分记录的段落拼回（segment 级检索，正文近似还原）
            best = max(r['records'], key=lambda x: x.get('score') or 0)
            return (best.get('content') or None), ('' if best.get('content')
                                                   else 'dify 命中段落正文为空')
        return None, (r.get('error') or f'dify 检索不到「{query}」')
    if t == 'yuque':
        from urllib.parse import quote
        token = os.environ.get('YUQUE_TOKEN')
        repo = (target.get('options') or {}).get('repo')
        rec = (sm.get('docs') or {}).get(map_key) or {}
        if not (token and repo and rec.get('slug')):
            missing = []
            if not token:
                missing.append('环境变量 YUQUE_TOKEN')
            if not repo:
                missing.append('add-target 时 --option repo=namespace/repo')
            if not rec.get('slug'):
                missing.append('本目标尚未 write 过（无 slug 映射）')
            return None, '语雀读取缺少：' + '、'.join(missing)
        try:
            _status, obj = kb_http.get_json(
                f'https://www.yuque.com/api/v2/repos/{quote(repo, safe="")}/docs/{rec["slug"]}',
                {'X-Auth-Token': token}, timeout=30)
        except (kb_http.HttpError, OSError) as e:
            return None, f'语雀请求失败：{e}'
        body = ((obj.get('data') or {}).get('body') if isinstance(obj, dict) else None)
        return body or None, ('' if body else '语雀文档正文为空')
    if t == 'siyuan':
        opts = target.get('options') or {}
        endpoint = (opts.get('endpoint') or os.environ.get('SIYUAN_ENDPOINT')
                    or 'http://127.0.0.1:6806').rstrip('/')
        rec = (sm.get('docs') or {}).get(map_key) or {}
        if not rec.get('doc_id'):
            return None, '思源读取需要本目标先 write 过（无 doc_id 映射）'
        headers = {}
        token = opts.get('token') or os.environ.get('SIYUAN_TOKEN')
        if token:
            headers['Authorization'] = f'Token {token}'
        try:
            _status, obj = kb_http.post_json(endpoint + '/api/export/exportMdContent',
                                             {'id': rec['doc_id']}, headers, timeout=15)
        except (kb_http.HttpError, OSError) as e:
            return None, f'思源请求失败（内核是否已在 {endpoint} 运行？）：{e}'
        if isinstance(obj, dict) and obj.get('code') == 0:
            content = (obj.get('data') or {}).get('content')
            return content or None, ('' if content else '思源文档正文为空')
        return None, f'思源返回异常：{str(obj)[:200]}'
    return None, f'{t} 目标不支持联网读回'


def dify_retrieve(query: str, target: Dict, top_k: int = 5) -> Dict[str, Any]:
    """Dify 知识库检索（Dataset retrieve 接口）。"""
    api_key = os.environ.get('DIFY_API_KEY')
    base = (os.environ.get('DIFY_BASE_URL') or 'https://api.dify.ai/v1').rstrip('/')
    opts = target.get('options') or {}
    dataset_id = opts.get('dataset_id')
    if not api_key or not dataset_id:
        return {'success': False,
                'error': 'dify 检索需要：环境变量 DIFY_API_KEY + '
                         'add-target 时 --option dataset_id=xxx'}
    try:
        _status, obj = kb_http.post_json(
            f'{base}/datasets/{dataset_id}/retrieve',
            {'query': query,
             'retrieval_model': {'search_method': opts.get('search_method', 'hybrid_search'),
                                 'reranking_enable': True, 'top_k': top_k,
                                 'score_threshold_enabled': False}},
            {'Authorization': f'Bearer {api_key}'}, timeout=30)
    except (kb_http.HttpError, OSError) as e:
        return {'success': False, 'error': str(e)}
    records = obj.get('records') or [] if isinstance(obj, dict) else []
    out = []
    for rec in records:
        seg = rec.get('segment') or {}
        doc = seg.get('document') or {}
        out.append({'score': rec.get('score'), 'content': seg.get('content', ''),
                    'doc_id': doc.get('id', ''), 'doc_name': doc.get('name', ''),
                    'position': seg.get('position')})
    return {'success': True, 'source': 'dify', 'records': out}


# ---------------------------------------------------------------- 搜索
def search_kb(query: str, target: Dict) -> Dict[str, Any]:
    """知识库搜索：本地类型按文件名/内容 grep，sqlite 查表，ima 标题搜索，
    dify 走 retrieve 语义检索。"""
    t = target.get('type')
    if t in ('markdown', 'obsidian'):
        root = target.get('path') or ''
        hits = []
        for p in glob.glob(os.path.join(root, '**', '*.md'), recursive=True):
            try:
                with open(p, 'r', encoding='utf-8') as f:
                    text = f.read()
            except OSError:
                continue
            if query in text or query in os.path.basename(p):
                hits.append({'path': p,
                             'title': os.path.splitext(os.path.basename(p))[0]})
        return {'success': True, 'source': t, 'hits': hits}
    if t == 'json':
        bundle = _read_json_bundle(target) or {}
        hits = []
        for c in bundle.get('checks', []):
            if query in (c.get('md', '') + c.get('title', '')):
                hits.append({'key': c.get('key', ''), 'title': c.get('title', '')})
        if 'digest' in bundle and query in (bundle['digest'] or {}).get('md', ''):
            hits.append({'key': f'digest:{bundle["digest"]["date"]}',
                         'title': f'查验日报 {bundle["digest"]["date"]}'})
        return {'success': True, 'source': 'json', 'hits': hits}
    if t == 'sqlite':
        if not os.path.exists(target.get('path') or ''):
            return {'success': False, 'error': f'sqlite 文件不存在：{target.get("path")}'}
        try:
            rows = check_store.search_objects(query, db_path=target.get('path'))
        except Exception as e:  # noqa: BLE001 - 坏文件/锁库回成人话，不抛 traceback
            return {'success': False, 'error': f'sqlite 搜索失败：{e}'}
        return {'success': True, 'source': 'sqlite',
                'hits': [{'key': f'check:{r.get("code", "")}',
                          'title': f'{r.get("code") or "-"} {r.get("name", "")}',
                          'kind': r.get('kind', ''), 'check_date': r.get('check_date', ''),
                          'red': r.get('reds') or 0}
                         for r in rows]}
    if t == 'csv':
        seen = set()
        hits = []
        for r in _read_csv_rows(target, 'checks.csv'):
            if query in (str(r.get('name', '')) + str(r.get('code', ''))
                         + str(r.get('verdict', ''))):
                key = f'check:{r.get("code")}'
                if key not in seen:
                    seen.add(key)
                    hits.append({'key': key,
                                 'title': kb_render.check_label(
                                     str(r.get('code', '')), r.get('name', ''),
                                     r.get('kind', ''))})
        return {'success': True, 'source': 'csv', 'hits': hits}
    if t == 'ima':
        import ima_client
        try:
            client = ima_client.ImaClient()
            notes = client.search_note(query)
        except ima_client.ImaError as e:
            return {'success': False, 'error': str(e)}
        return {'success': True, 'source': 'ima',
                'hits': [{'key': n.get('note_id') or n.get('id', ''),
                          'title': n.get('title', '')} for n in notes]}
    if t == 'dify':
        r = dify_retrieve(query, target)
        if not r.get('success'):
            return r
        return {'success': True, 'source': 'dify',
                'hits': [{'key': rec['doc_id'], 'title': rec['doc_name'],
                          'score': rec['score'], 'snippet': (rec['content'] or '')[:200]}
                         for rec in r.get('records', [])]}
    return {'success': False,
            'error': f'{t} 目标暂不支持搜索（试试 markdown/json/sqlite/csv/ima/dify）'}


def get_target(name: str) -> Optional[Dict]:
    """按名称取已登记目标。"""
    for t in kb_sync.list_targets():
        if t['name'] == name:
            return t
    return None
