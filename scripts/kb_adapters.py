# -*- coding: utf-8 -*-
"""kb_adapters.py — 十一类知识库写入适配器（licai-guardian v2.1）

支持目标（覆盖主流知识库/数据库）：
  markdown   通用 Markdown 目录（本地文件夹；语雀/飞书/印象笔记均可导入 md）
  obsidian   Obsidian vault（frontmatter + 双链 MOC；Logseq 同样可读）
  sqlite     SQLite 查验历史库（= check_store；可被任何 BI/工具查询）
  json       JSON 交换包（任意系统二次导入 / 离线回放）
  csv        CSV 表格（Excel/WPS 导入）
  ima        腾讯 ima 知识库（官方 OpenAPI，零依赖；联网）
  dify       Dify 知识库（Dataset API，create-by-text/update-by-text + retrieve；联网）
  notion     Notion API（需 NOTION_TOKEN + options.database_id；联网）
  yuque      语雀（REST API，需 YUQUE_TOKEN + options.repo；联网）
  siyuan     思源笔记（本地 API 127.0.0.1:6806 + options.notebook；联网）
  flomo      flomo webhook（需 FLOMO_WEBHOOK；碎片卡片）

联网适配器统一行为：
  - 幂等：写入映射存 kb_state.sync_state[目标名]，重复 sync 不产生重复内容
    （ima 变更=追加更新段；dify/notion/yuque/siyuan 原地更新；本地类型整覆写）；
  - 失败隔离：由 kb_sync.run_sync 保证，单目标异常不拖垮其它目标。

bundle 契约（kb_sync.build_bundle 产出）：
  meta:    {'check_date','generated'}
  checks:  [{'key','title','md'}...]（查验卡/话术卡）
  digest:  {'md','date'}（每日查验日报）
  moc:     {'md'}（索引，可选）
  payload: {'checks': check_store 行, 'rows': screen_pool 行}（sqlite/json/csv 用）
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import sys
from typing import Dict, List

sys.dont_write_bytecode = True

_SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import check_store  # noqa: E402
import kb_http  # noqa: E402
import kb_render  # noqa: E402

TARGET_TYPES = ['markdown', 'obsidian', 'sqlite', 'json', 'csv',
                'ima', 'dify', 'notion', 'yuque', 'siyuan', 'flomo']
NET_TYPES = ('ima', 'dify', 'notion', 'yuque', 'siyuan', 'flomo')


def _md5(text: str) -> str:
    return hashlib.md5(text.encode('utf-8')).hexdigest()


def _md_path(target: Dict, *parts) -> str:
    full = os.path.join(target['path'], *parts)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    return full


def _write_text(path: str, text: str) -> None:
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)


def _net_state(target: Dict, sync_maps) -> Dict:
    maps = sync_maps if sync_maps is not None else {}
    return maps.setdefault(target.get('name') or '?', {})


def _doc_items(bundle: Dict) -> List[tuple]:
    """打包成 (key, 标题, md) 列表（联网适配器共用）。"""
    items = []
    for c in bundle.get('checks', []):
        items.append((c['key'], c['title'], c['md']))
    if 'digest' in bundle:
        d = bundle['digest']
        items.append((f'digest:{d["date"]}', f'查验日报 {d["date"]}', d['md']))
    if 'moc' in bundle:
        items.append(('moc', '理财查验档案MOC', bundle['moc']['md']))
    return items


# ---------------------------------------------------------------- 本地文件型
def sync_markdown(target: Dict, bundle: Dict, wikilinks: bool = False) -> List[str]:
    """markdown / obsidian 共用：写目录树（整覆写，幂等天然成立）。

    wikilinks=True（obsidian）时 MOC 用 bundle 里留存的原始清单就地重渲染成双链，
    不然这个开关是个没人接的假参数。
    """
    written = []
    for c in bundle.get('checks', []):
        safe = c['title'].replace('/', '-').replace('\\', '-')
        p = _md_path(target, '查验卡', safe + '.md')
        _write_text(p, c['md'])
        written.append(p)
    if 'digest' in bundle:
        p = _md_path(target, '日报', f'{bundle["digest"]["date"]}.md')
        _write_text(p, bundle['digest']['md'])
        written.append(p)
    if 'moc' in bundle:
        moc = bundle['moc']
        md = moc['md']
        if wikilinks and moc.get('products') is not None:
            md = kb_render.render_moc(moc['products'], moc.get('dates') or [],
                                      wikilinks=True)
        p = _md_path(target, '理财查验档案MOC.md')
        _write_text(p, md)
        written.append(p)
    return written


def sync_json(target: Dict, bundle: Dict) -> List[str]:
    path = _md_path(target, 'check_bundle.json')
    with open(path, 'w', encoding='utf-8') as fp:
        json.dump(bundle, fp, ensure_ascii=False, indent=2, default=str)
    return [path]


def sync_csv(target: Dict, bundle: Dict) -> List[str]:
    written = []
    root = target['path']
    os.makedirs(root, exist_ok=True)
    payload = bundle.get('payload') or {}
    check_date = bundle.get('meta', {}).get('check_date', '')

    def dump(fname, cols, rows):
        p = os.path.join(root, fname)
        with open(p, 'w', encoding='utf-8-sig', newline='') as fp:
            w = csv.DictWriter(fp, fieldnames=cols, extrasaction='ignore')
            w.writeheader()
            for r in rows:
                w.writerow(r)
        written.append(p)

    checks = [{'check_date': check_date, 'kind': c.get('kind', ''),
               'code': c.get('code', ''), 'name': c.get('name', ''),
               'verdict': c.get('verdict', ''), 'red': c.get('red', 0),
               'warn': c.get('warn', 0), 'risk_level': c.get('risk_level', ''),
               'channel': c.get('channel', '')}
              for c in payload.get('checks', []) or []]
    if checks:
        dump('checks.csv', ['check_date', 'kind', 'code', 'name', 'verdict',
                            'red', 'warn', 'risk_level', 'channel'], checks)
    findings = []
    for c in payload.get('checks', []) or []:
        for f in c.get('findings', []) or []:
            findings.append({'check_date': check_date, 'kind': c.get('kind', ''),
                             'code': c.get('code', ''), 'name': c.get('name', ''),
                             'level': f.get('level', ''), 'title': f.get('title', ''),
                             'detail': f.get('detail', '')})
    if findings:
        dump('findings.csv', ['check_date', 'kind', 'code', 'name',
                              'level', 'title', 'detail'], findings)
    pool = [{'screen_date': r.get('screen_date', ''), 'ftype': r.get('ftype', ''),
             'code': r.get('code', ''), 'name': r.get('name', ''),
             'ret3': r.get('ret3', ''), 'rety': r.get('rety', ''),
             'retc': r.get('retc', ''), 'found_date': r.get('found_date', '')}
            for r in payload.get('pool_rows', []) or []]
    if pool:
        dump('screen_pool.csv', ['screen_date', 'ftype', 'code', 'name',
                                 'ret3', 'rety', 'retc', 'found_date'], pool)
    return written


def sync_sqlite(target: Dict, bundle: Dict) -> List[str]:
    """SQLite 目标 = check_store 查验历史库（结构化入库，幂等）。"""
    payload = bundle.get('payload') or {}
    n = 0
    for c in payload.get('checks', []) or []:
        check_store.save_check(_check_payload(c), db_path=target['path'])
        n += 1
    if payload.get('pool_rows'):
        check_store.save_screen(payload['pool_rows'],
                                ftype=payload.get('pool_ftype', ''),
                                screen_date=bundle.get('meta', {}).get('check_date'),
                                db_path=target['path'])
    return [f"{target['path']}（checks={n}）"]


def _check_payload(c: Dict) -> Dict:
    """把 check_store 查询行还原为 save_check 的 payload。"""
    return {'kind': c.get('kind'), 'code': c.get('code') or '',
            'name': c.get('name', ''), 'verdict': c.get('verdict', ''),
            'findings': c.get('findings') or [],
            'risk_level': c.get('risk_level', ''), 'channel': c.get('channel', ''),
            'check_date': c.get('check_date'),
            'extra': (json.loads(c['extra']) if isinstance(c.get('extra'), str)
                      and c.get('extra') else (c.get('extra') or {}))}


# ---------------------------------------------------------------- 联网型
def sync_ima(target: Dict, bundle: Dict, sync_maps=None) -> List[str]:
    """腾讯 ima：写入个人笔记（官方 OpenAPI）。options.notebook_id 指定笔记夹；
    options.kb_id 指向可添加的知识库时，写入后逐篇尝试挂载（挂载不全要报错）。"""
    import ima_client
    client = ima_client.ImaClient()
    opts = target.get('options') or {}
    sm = _net_state(target, sync_maps).setdefault('notes', {})
    out = []
    for key, title, md in _doc_items(bundle):
        action, nid, h = client.write_note(title, md, sm.get(key),
                                           folder_id=opts.get('notebook_id') or None)
        sm[key] = {'note_id': nid, 'hash': h, 'title': title}
        out.append(f'{action}: {title}')
    if opts.get('kb_id'):
        items = _doc_items(bundle)
        missed = []
        for key, title, _md in items:
            try:
                client.add_note_to_kb(sm[key]['note_id'], title, opts['kb_id'])
            except ima_client.ImaError as e:
                missed.append(f'{title}：{e.msg}')  # 不 break：后面的笔记照样挂
        if missed:
            # 明细里塞 ⚠️ 仍会被 kb_sync 记成同步成功，抛错才会落到 failed 目标里
            raise RuntimeError(
                'ima 笔记已写入，但 %d/%d 篇没挂进知识库 %s：%s'
                '（修好该库的可添加权限后重跑 write 即可补挂）'
                % (len(missed), len(items), opts['kb_id'], '；'.join(missed[:3])))
    return out


def sync_dify(target: Dict, bundle: Dict, sync_maps=None) -> List[str]:
    """Dify 知识库（Dataset API）：
      - 需环境变量 DIFY_API_KEY（知识库数据集 API Key）；
      - options.dataset_id 指定数据集（可传 --option dataset_id=xxx，
        或 options.dataset=数据集名 + 自动检索）；
      - 云端默认 https://api.dify.ai/v1，私有化用环境变量 DIFY_BASE_URL 覆盖；
      - 未变跳过（md5 幂等）；变了 update-by-text 原地更新（分段不重嵌入旧文档）。"""
    api_key = os.environ.get('DIFY_API_KEY')
    if not api_key:
        raise RuntimeError('dify 目标需要：环境变量 DIFY_API_KEY'
                           '（Dify 控制台 → 知识库 → API → 数据集 API Key）。')
    base = (os.environ.get('DIFY_BASE_URL') or 'https://api.dify.ai/v1').rstrip('/')
    headers = {'Authorization': f'Bearer {api_key}'}
    opts = target.get('options') or {}
    dataset_id = opts.get('dataset_id')
    if not dataset_id and opts.get('dataset'):
        _status, obj = kb_http.get_json(f'{base}/datasets?page=1&limit=100', headers)
        for ds in (obj.get('data') or []) if isinstance(obj, dict) else []:
            if ds.get('name') == opts['dataset']:
                dataset_id = ds.get('id')
                break
        if not dataset_id:
            raise RuntimeError(f'Dify 中未找到数据集「{opts["dataset"]}」'
                               '（请检查名称，或改用 dataset_id）')
    if not dataset_id:
        raise RuntimeError('dify 目标需要 --option dataset_id=xxx 或 --option dataset=数据集名')

    sm = _net_state(target, sync_maps).setdefault('docs', {})
    out = []
    for key, title, md in _doc_items(bundle):
        h = _md5(md)
        rec = sm.get(key) or {}
        if rec.get('doc_id') and rec.get('hash') == h:
            out.append(f'unchanged: {title}')
            continue
        body = {'name': title[:200], 'text': md,
                'indexing_technique': opts.get('indexing_technique', 'high_quality'),
                'process_rule': {'mode': 'automatic'}}
        if rec.get('doc_id'):
            _status, obj = kb_http.post_json(
                f'{base}/datasets/{dataset_id}/documents/{rec["doc_id"]}/update-by-text',
                body, headers, timeout=60)
            action = 'updated'
        else:
            _status, obj = kb_http.post_json(
                f'{base}/datasets/{dataset_id}/document/create-by-text',
                body, headers, timeout=60)
            action = 'created'
        doc = (obj.get('document') or {}) if isinstance(obj, dict) else {}
        doc_id = doc.get('id') or rec.get('doc_id')
        if not doc_id:
            raise RuntimeError(f'dify 写入未返回 document id（{title}）：{str(obj)[:200]}')
        sm[key] = {'doc_id': doc_id, 'hash': h, 'title': title,
                   'batch': obj.get('batch', '') if isinstance(obj, dict) else ''}
        out.append(f'{action}: {title}')
    return out


def sync_notion(target: Dict, bundle: Dict, sync_maps=None) -> List[str]:
    """Notion API：需要 NOTION_TOKEN + options.database_id。查验结果作为
    database 页面行写入（标题行 + 正文首段摘要；零依赖走 kb_http）。

    幂等：未变跳过；变了 PATCH 已有 page_id 原地更新——只 POST 新页会让库里
    堆满同一份日报的重复行。"""
    token = os.environ.get('NOTION_TOKEN')
    db_id = (target.get('options') or {}).get('database_id')
    if not token or not db_id:
        raise RuntimeError('notion 目标需要：环境变量 NOTION_TOKEN + '
                           'add-target 时 --option database_id=xxx（Notion 集成授权该库）。')
    headers = {'Authorization': f'Bearer {token}', 'Notion-Version': '2022-06-28'}
    sm = _net_state(target, sync_maps).setdefault('pages', {})
    out = []
    for key, title, md in _doc_items(bundle):
        h = _md5(md)
        rec = sm.get(key) or {}
        if rec.get('hash') == h:
            out.append(f'unchanged: {title}')
            continue
        props = {
            '标题': {'title': [{'text': {'content': title[:1900]}}]},
            '摘要': {'rich_text': [{'text': {'content': md[:1800]}}]},
        }
        page_id = rec.get('page_id')
        if page_id:
            status, obj = kb_http.patch_json(f'https://api.notion.com/v1/pages/{page_id}',
                                             {'properties': props}, headers, timeout=30)
            action = 'updated'
        else:
            status, obj = kb_http.post_json('https://api.notion.com/v1/pages',
                                            {'parent': {'database_id': db_id},
                                             'properties': props}, headers, timeout=30)
            action = 'created'
        if status in (200, 201) and isinstance(obj, dict):
            pid = obj.get('id') or page_id
            if not pid:  # 没有 page_id 就无法原地更新，下次必然多建一行
                raise RuntimeError(f'notion 未返回 page_id（{title}）：{str(obj)[:200]}')
            sm[key] = {'page_id': pid, 'hash': h, 'title': title}
            out.append(f'{action}: {title}')
        else:
            raise RuntimeError(f'notion {action} 失败（{title}）：HTTP {status}')
    return out


def sync_yuque(target: Dict, bundle: Dict, sync_maps=None) -> List[str]:
    """语雀 REST API v2：slug 稳定映射 + md5 幂等 + 原地更新。"""
    from urllib.parse import quote
    token = os.environ.get('YUQUE_TOKEN')
    repo = (target.get('options') or {}).get('repo')
    if not token or not repo:
        raise RuntimeError('yuque 目标需要：环境变量 YUQUE_TOKEN + '
                           'add-target 时 --option repo=用户名/知识库。')
    base = 'https://www.yuque.com/api/v2'
    headers = {'X-Auth-Token': token}
    sm = _net_state(target, sync_maps).setdefault('docs', {})
    out = []
    for key, title, md in _doc_items(bundle):
        rec = sm.get(key) or {}
        h = _md5(md)
        if rec.get('slug') and rec.get('hash') == h:
            out.append(f'unchanged: {title}')
            continue
        if rec.get('slug'):
            slug = rec['slug']
            kb_http.put_json(f'{base}/repos/{quote(repo, safe="")}/docs/{slug}',
                             {'title': title, 'body': md, 'private': True}, headers)
            action = 'updated'
        else:
            slug = 'licaiguardian-' + _md5(key)[:10]
            _status, obj = kb_http.post_json(
                f'{base}/repos/{quote(repo, safe="")}/docs',
                {'title': title, 'slug': slug, 'format': 'markdown', 'body': md,
                 'private': True}, headers)
            slug = (obj.get('data') or {}).get('slug') or slug if isinstance(obj, dict) else slug
            action = 'created'
        sm[key] = {'slug': slug, 'hash': h, 'title': title}
        out.append(f'{action}: {title}')
    return out


def sync_siyuan(target: Dict, bundle: Dict, sync_maps=None) -> List[str]:
    """思源笔记本地 API：createDocWithMd 新建 / updateBlock 原地更新。"""
    opts = target.get('options') or {}
    endpoint = (opts.get('endpoint') or os.environ.get('SIYUAN_ENDPOINT')
                or 'http://127.0.0.1:6806').rstrip('/')
    notebook = opts.get('notebook')
    if not notebook:
        raise RuntimeError('siyuan 目标需要 --option notebook=笔记本ID'
                           '（思源左栏笔记本图标 → 右键复制 ID）。')
    headers = {}
    token = opts.get('token') or os.environ.get('SIYUAN_TOKEN')
    if token:
        headers['Authorization'] = f'Token {token}'

    def post(path, body):
        _status, obj = kb_http.post_json(endpoint + path, body, headers, timeout=15)
        if not isinstance(obj, dict) or obj.get('code') not in (0, None):
            msg = obj.get('msg') if isinstance(obj, dict) else str(obj)[:200]
            raise RuntimeError(f'思源 {path} 失败：{msg}')
        return obj.get('data')

    sm = _net_state(target, sync_maps).setdefault('docs', {})
    out = []
    for key, title, md in _doc_items(bundle):
        if key.startswith(('check:', 'talk:')):
            sub = '查验卡'
        elif key.startswith('digest:'):
            sub = '日报'
        else:
            sub = ''
        path_ = f'/理财查验/{sub}/{title}.md' if sub else f'/理财查验/{title}.md'
        rec = sm.get(key) or {}
        h = _md5(md)
        if rec.get('doc_id') and rec.get('hash') == h:
            out.append(f'unchanged: {title}')
            continue
        doc_id = rec.get('doc_id')
        action = 'created'
        if doc_id:
            try:
                post('/api/block/updateBlock', {'id': doc_id, 'dataType': 'markdown', 'data': md})
                action = 'updated'
            except (RuntimeError, kb_http.HttpError, OSError):
                # 更新失败可能是块被删、内核没起或返回 4xx，三种都得给重建一次的机会
                doc_id, action = None, 'recreated'
        if not doc_id:
            try:
                doc_id = post('/api/filetree/createDocWithMd',
                              {'notebook': notebook, 'path': path_, 'markdown': md})
            except (RuntimeError, kb_http.HttpError, OSError) as e:
                raise RuntimeError(
                    f'思源写入失败（{title}）：{e}。请检查①思源内核是否在跑、'
                    f'API 端点是否为 {endpoint}（设置 → API 与安全性）；'
                    f'②--option notebook=笔记本ID 是否正确（笔记本图标右键复制）。') from e
            if not doc_id:  # 拿不到 ID 就记不下幂等映射，下次又是一篇新文档
                raise RuntimeError(f'思源 createDocWithMd 未返回文档 ID（{title}）')
        sm[key] = {'doc_id': doc_id, 'hash': h, 'path': path_}
        out.append(f'{action}: {title}')
    return out


def sync_flomo(target: Dict, bundle: Dict, sync_maps=None) -> List[str]:
    """flomo webhook（Pro）：只推摘要卡片——当日日报 1 张（不逐卡推送，防刷屏）。"""
    webhook = (target.get('options') or {}).get('webhook') or os.environ.get('FLOMO_WEBHOOK')
    if not webhook:
        raise RuntimeError('flomo 目标需要：环境变量 FLOMO_WEBHOOK 或 '
                           '--option webhook=https://flomoapp.com/iwh/xxx。')
    sm = _net_state(target, sync_maps).setdefault('memos', {})
    cards = []
    if 'digest' in bundle:
        cards.append((f'digest:{bundle["digest"]["date"]}',
                      f'查验日报 {bundle["digest"]["date"]}', bundle['digest']['md']))
    if 'moc' in bundle:
        cards.append(('moc', '理财查验档案MOC', bundle['moc']['md']))
    out = []
    for key, title, md in cards:
        h = _md5(md)
        if (sm.get(key) or {}).get('hash') == h:
            out.append(f'unchanged: {title}')
            continue
        content = '#理财查验\n\n' + md
        if len(content) > 8000:
            content = content[:8000] + '\n\n…（内容较长已截断，全文见本地/完整知识库）'
        _status, obj = kb_http.post_json(webhook, {'content': content}, timeout=15)
        code = obj.get('code') if isinstance(obj, dict) else -1
        if code != 0:
            msg = obj.get('message') if isinstance(obj, dict) else str(obj)[:200]
            raise RuntimeError(f'flomo 写入失败：{msg}')
        sm[key] = {'hash': h, 'title': title}
        out.append(f'sent: {title}')
    return out


# ---------------------------------------------------------------- 注册表
def sync_target(target: Dict, bundle: Dict, sync_maps=None) -> List[str]:
    t = target.get('type')
    if t in ('markdown', 'obsidian'):
        return sync_markdown(target, bundle, wikilinks=(t == 'obsidian'))
    if t == 'sqlite':
        return sync_sqlite(target, bundle)
    if t == 'json':
        return sync_json(target, bundle)
    if t == 'csv':
        return sync_csv(target, bundle)
    if t == 'ima':
        return sync_ima(target, bundle, sync_maps)
    if t == 'dify':
        return sync_dify(target, bundle, sync_maps)
    if t == 'notion':
        return sync_notion(target, bundle, sync_maps)
    if t == 'yuque':
        return sync_yuque(target, bundle, sync_maps)
    if t == 'siyuan':
        return sync_siyuan(target, bundle, sync_maps)
    if t == 'flomo':
        return sync_flomo(target, bundle, sync_maps)
    raise RuntimeError(f'未知目标类型 {t}，支持：{"/".join(TARGET_TYPES)}')
