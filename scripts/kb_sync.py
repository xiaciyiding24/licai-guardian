# -*- coding: utf-8 -*-
"""kb_sync.py — 知识库同步引擎：目标管理 + bundle 构建 + 失败隔离

状态文件 ~/.licai-guardian/kb_state.json（环境变量 LICAI_STATE_DIR 可覆盖
整个目录）：
  targets:    [{'name','type','path','options','created'}...]
  sync_state: {目标名: {notes/docs/memos/pages: {key: {hash,...}}}}（联网适配器幂等映射）
  last_sync:  日期

程序化入口（供 kb_cli / 各查验脚本调用）：
  add_target / remove_target / list_targets
  build_bundle(checks, ...)  # check_store 查验行 → 渲染好的知识库 bundle
  run_sync(targets, bundle)  # 逐目标同步（失败隔离）
  sync(check_date=..., ...)  # 一站式：取当日查验 + bundle + 同步 + 状态落盘
"""
from __future__ import annotations

import datetime
import json
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

sys.dont_write_bytecode = True

_SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import check_store  # noqa: E402
import kb_adapters  # noqa: E402
import kb_render  # noqa: E402

STATE_FILE = 'kb_state.json'
DEFAULT_STATE_DIR = os.path.join(os.path.expanduser('~'), '.licai-guardian')


def state_dir() -> str:
    return os.environ.get('LICAI_STATE_DIR') or DEFAULT_STATE_DIR


def _state_path() -> str:
    return os.path.join(state_dir(), STATE_FILE)


def state_path() -> str:
    """状态文件绝对路径（凭证与幂等映射都在这里面）。"""
    return _state_path()


def _today() -> str:
    return datetime.date.today().isoformat()


def load_state() -> Dict[str, Any]:
    p = _state_path()
    if not os.path.exists(p):
        return {'targets': [], 'sync_state': {}, 'last_sync': ''}
    try:
        with open(p, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError, ValueError):
        return {'targets': [], 'sync_state': {}, 'last_sync': ''}
    if not isinstance(data, dict):
        return {'targets': [], 'sync_state': {}, 'last_sync': ''}
    data.setdefault('targets', [])
    data.setdefault('sync_state', {})
    return data


def save_state(state: Dict[str, Any]) -> None:
    p = _state_path()
    d = os.path.dirname(p)
    if d:
        os.makedirs(d, exist_ok=True)
    # options 里可能被人手填了 token/webhook：以 0600 创建，避免同机其他账号读到
    try:
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    except OSError:
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(p, 0o600)
    except (OSError, NotImplementedError):
        pass  # Windows 上 chmod 只影响只读位，权限由 ACL 管，失败即忽略


# ---------------------------------------------------------------- 目标管理
def add_target(name: str, type_: str, path: str = '',
               options: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    name = str(name or '').strip()
    if not name:
        return {'success': False, 'error': '目标名称不能为空'}
    if type_ not in kb_adapters.TARGET_TYPES:
        return {'success': False,
                'error': f'未知类型 {type_}，支持：{"/".join(kb_adapters.TARGET_TYPES)}'}
    if type_ not in kb_adapters.NET_TYPES and not path:
        return {'success': False, 'error': f'{type_} 目标需要 path（目录或 sqlite 文件）'}
    st = load_state()
    if any(t['name'] == name for t in st['targets']):
        return {'success': False, 'error': f'目标 {name} 已存在（remove 后可重建）'}
    st['targets'].append({'name': name, 'type': type_, 'path': path or '',
                          'options': dict(options or {}), 'created': _today()})
    save_state(st)
    return {'success': True, 'target': st['targets'][-1], 'total': len(st['targets'])}


def remove_target(name: str) -> Dict[str, Any]:
    st = load_state()
    before = len(st['targets'])
    st['targets'] = [t for t in st['targets'] if t['name'] != name]
    st['sync_state'].pop(name, None)
    if len(st['targets']) == before:
        return {'success': False, 'error': f'未找到目标 {name}'}
    save_state(st)
    return {'success': True, 'removed': name, 'total': len(st['targets'])}


def list_targets() -> List[Dict[str, Any]]:
    out = []
    for t in load_state()['targets']:
        out.append({'name': t['name'], 'type': t['type'],
                    'path': t.get('path') or '', 'options': t.get('options') or {},
                    'created': t.get('created', ''),
                    'net': t['type'] in kb_adapters.NET_TYPES})
    return out


# ---------------------------------------------------------------- bundle 构建
def build_bundle(checks: List[Dict], check_date: str = '',
                 what: Optional[List[str]] = None,
                 pool_rows: Optional[List[Dict]] = None,
                 pool_ftype: str = '', db_path=None) -> Dict[str, Any]:
    """check_store 查验行（checks_on 产物）→ 渲染好的知识库 bundle。

    what 子集（默认全部）：checks / digest / moc。
    空守卫：checks 为空 → 返回 {}（无内容可写）。
    """
    what = what or ['checks', 'digest', 'moc']
    check_date = check_date or (checks[0].get('check_date') if checks else '') \
        or check_store.today()
    meta = {'check_date': check_date, 'generated': _today()}
    bundle: Dict[str, Any] = {'meta': meta, 'payload': {
        'checks': checks, 'pool_rows': pool_rows or [], 'pool_ftype': pool_ftype}}

    if 'checks' in what:
        cards = []
        for c in checks:
            code = str(c.get('code') or '')
            key = (f'check:{code}' if code
                   else f"talk:{c.get('check_id', '')}")
            title = kb_render.check_label(code, c.get('name', ''), c.get('kind', ''))
            cards.append({'key': key, 'title': title,
                          'md': kb_render.render_check_card(c)})
        bundle['checks'] = cards
    if 'digest' in what:
        bundle['digest'] = {'date': check_date,
                            'md': kb_render.render_daily_digest(checks, check_date)}
    if 'moc' in what:
        try:
            recent_rows = check_store.query_checks(limit=400, db_path=db_path)
        except Exception:  # noqa: BLE001 - MOC 取历史失败不阻断当日写入
            recent_rows = []
        dates = [r['check_date'] for r in recent_rows]
        if check_date not in dates:
            dates.append(check_date)
        # 产品清单用全量历史行（当日 checks 只含今天查过的，MOC 会退化成'今日清单'）
        # render_moc 按 code 取首次出现，recent_rows 是日期降序 → 同名产品留最近一次
        products = recent_rows or checks
        bundle['moc'] = {'md': kb_render.render_moc(products, dates),
                         'dates': dates, 'products': products}
    # 单独补推 MOC 也是有效写入：只认 checks/digest 会把 `write --what moc` 变成死命令
    has_content = bool(bundle.get('checks') or bundle.get('digest') or bundle.get('moc'))
    if not has_content:
        return {}
    return bundle


# ---------------------------------------------------------------- 同步
def run_sync(targets: List[Dict], bundle: Dict,
             sync_maps: Dict) -> Tuple[List[str], List[str], Dict[str, List[str]]]:
    """逐目标同步（失败隔离）。返回 (成功名, 失败名, {目标名: 写入明细})。"""
    ok, failed, details = [], [], {}
    for t in targets:
        try:
            files = kb_adapters.sync_target(t, bundle, sync_maps)
        except Exception as e:  # noqa: BLE001 - 失败隔离：单目标失败不拖垮其它目标
            failed.append(t['name'])
            details[t['name']] = [f'❌ {type(e).__name__}: {e}']
            continue
        ok.append(t['name'])
        details[t['name']] = [str(f) for f in files]
    return ok, failed, details


def sync(check_date: str = '', target: str = '', what: Optional[List[str]] = None,
         targets_override: Optional[List[Dict]] = None,
         db_path=None) -> Dict[str, Any]:
    """程序化同步入口（kb_cli / 查验脚本落库后自动推送用）。

    targets_override 供测试/临时目标注入；正常走 kb_state 里登记的目标。
    """
    if targets_override is None:
        all_targets = load_state()['targets']
        if not all_targets:
            return {'success': False,
                    'error': '还没有知识库目标，先 kb_cli.py add-target 登记目标（类型支持 '
                             + '/'.join(kb_adapters.TARGET_TYPES) + '）'}
        targets = [t for t in all_targets if not target or t['name'] == target]
        if not targets:
            return {'success': False, 'error': f'未找到目标 {target}'}
    else:
        targets = [t for t in targets_override if not target or t['name'] == target]
        if not targets:
            return {'success': False, 'error': f'未找到目标 {target}'}
    checks = check_store.checks_on(check_date or check_store.today(), db_path=db_path)
    if not checks:
        return {'success': False,
                'error': f'{check_date or "今天"} 没有可写入的查验记录（先跑体检/背调/话术分析）'}
    the_date = check_date or check_store.today()
    bundle = build_bundle(checks, the_date, what,
                          pool_rows=check_store.pool_rows_of(the_date, db_path=db_path))
    if not bundle:
        return {'success': False, 'error': '没有可写入的内容'}
    st = load_state()
    sync_maps = st.setdefault('sync_state', {})
    ok, failed, details = run_sync(targets, bundle, sync_maps)
    if ok:
        st['last_sync'] = _today()
    save_state(st)
    return {'success': bool(ok), 'ok': ok, 'failed': failed, 'details': details,
            'what': what or ['checks', 'digest', 'moc'],
            'check_date': bundle['meta']['check_date'],
            'checks': len(bundle.get('checks', []))}
