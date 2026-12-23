# -*- coding: utf-8 -*-
"""check_store.py — 查验历史 SQLite 数据库（licai-guardian v2.1「数据库交互」核心）

把每次产品体检 / 经理背调 / 话术扫描 / 理财编码核验 / 风险画像 / 初筛池
落盘为结构化历史，支持复查对比（同一产品上次查出什么红旗、这次是新增还是消失）、
红旗统计与数据保留策略。

设计要点：
  - 默认路径 ~/.licai-guardian/db/check_history.db（用户目录，不放 skill 包内
    —— .db 是二进制文件，历史上"二进制上传被拒"）；
    环境变量 LICAI_DB_PATH 可整体覆盖默认路径。
  - 幂等：同一 check_id（kind:code:日期）重跑 = 先删后写（事务内），不产生重复行。
  - 单事务批量写入（executemany），亚秒级完成。

表结构：
  check_runs   每次查验一条：kind/对象/结论/红黄旗计数/渠道…
  findings     逐条发现（check_id × title 主键，天然去重）
  products     产品档案汇总（每查一次更新 last_* 与计数）
  screen_pool  初选池落库（日期 × 代码 主键）
  talk_events  话术红旗事件（日期 × 规则 × 命中原文 主键）

CLI 探针：python scripts/check_store.py stats [--db 路径]
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import sqlite3
import sys

sys.dont_write_bytecode = True

DB_FILE = 'check_history.db'
DEFAULT_DB_DIR = os.path.join(os.path.expanduser('~'), '.licai-guardian', 'db')

# 带对象代码、可做「与上次对比」的查验类型（talk/profile 无固定对象不参与）。
KINDS = ('fund', 'manager', 'wmp', 'talk', 'profile', 'route', 'screener',
         'insurance', 'fee', 'portfolio')
KIND_LABEL = {
    'fund': '基金体检', 'manager': '经理背调', 'wmp': '理财编码核验',
    'talk': '话术分析', 'profile': '风险画像', 'route': '品类路由',
    'screener': '初筛池',
    'insurance': '保险IRR测算', 'fee': '费率临界点', 'portfolio': '持仓体检',
}
# 固定 code 的"组合/问卷"不是单一产品，跨对象的 compare 会把两个不同组合
# 当成同一只产品算"新增/消失红旗"（v2.5 修），复查对比只留给有稳定产品代码的品类。
COMPARE_KINDS = ('fund', 'manager', 'wmp', 'insurance', 'fee')
SINGLETON_KINDS = ('profile', 'portfolio')
LEVELS = ('red', 'warn', 'info', 'ok')
LEVEL_ICON = {'red': '🔴', 'warn': '🟡', 'info': 'ℹ️', 'ok': '✅'}

# 表结构版本（写在 PRAGMA user_version）。加列走 _migrate，禁止位置式 INSERT。
SCHEMA_VERSION = 2
RUN_COLUMNS_LIST = ('check_id', 'check_date', 'kind', 'code', 'name', 'verdict',
                    'red', 'warn', 'info', 'ok', 'risk_level', 'channel',
                    'generated_at', 'extra')
SCREEN_COLUMNS = ('screen_date', 'ftype', 'code', 'name',
                  'ret3', 'rety', 'retc', 'found_date')


def today() -> str:
    return datetime.date.today().isoformat()


def resolve_db_path(db_path=None) -> str:
    """db 路径解析优先级：入参 > 环境变量 LICAI_DB_PATH > 默认用户目录。"""
    p = db_path or os.environ.get('LICAI_DB_PATH') or os.path.join(DEFAULT_DB_DIR, DB_FILE)
    parent = os.path.dirname(os.path.abspath(p))
    if parent:
        os.makedirs(parent, exist_ok=True)
    return p


def connect(db_path=None) -> sqlite3.Connection:
    conn = sqlite3.connect(resolve_db_path(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    init_db(conn)  # 查询 API 在空库上也要可用（CREATE IF NOT EXISTS 幂等）
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS check_runs(
        check_id TEXT PRIMARY KEY,
        check_date TEXT, kind TEXT, code TEXT, name TEXT,
        verdict TEXT,
        red INTEGER DEFAULT 0, warn INTEGER DEFAULT 0,
        info INTEGER DEFAULT 0, ok INTEGER DEFAULT 0,
        risk_level TEXT, channel TEXT,
        generated_at TEXT, extra TEXT);
    CREATE INDEX IF NOT EXISTS idx_runs_code ON check_runs(code);
    CREATE INDEX IF NOT EXISTS idx_runs_date ON check_runs(check_date);
    CREATE INDEX IF NOT EXISTS idx_runs_kind ON check_runs(kind);
    CREATE TABLE IF NOT EXISTS findings(
        check_id TEXT, level TEXT, title TEXT, detail TEXT,
        PRIMARY KEY(check_id, title));
    CREATE INDEX IF NOT EXISTS idx_findings_level ON findings(level);
    CREATE TABLE IF NOT EXISTS products(
        code TEXT PRIMARY KEY,
        kind TEXT, name TEXT,
        last_check_date TEXT, last_verdict TEXT,
        last_red INTEGER DEFAULT 0, check_count INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS screen_pool(
        screen_date TEXT, ftype TEXT, code TEXT, name TEXT,
        ret3 REAL, rety REAL, retc REAL, found_date TEXT,
        PRIMARY KEY(screen_date, code));
    CREATE TABLE IF NOT EXISTS talk_events(
        event_date TEXT, rule_id TEXT, level TEXT, hit TEXT, label TEXT,
        PRIMARY KEY(event_date, rule_id, hit));
    """)
    _migrate(conn)


def table_columns(conn, table) -> set:
    """表的实际列名集合（读端按列名取值，不依赖列顺序）。"""
    return {r[1] for r in conn.execute('PRAGMA table_info(%s)' % table).fetchall()}


def _migrate(conn) -> None:
    """旧库就地升级：按 PRAGMA user_version 补建缺失列，缺列才 ALTER。

    存在意义：CREATE TABLE IF NOT EXISTS 对已存在的旧表不生效，
    新版本加的列若不在这里补上，位置式写入会写错列、按名列查询会 no such column。
    """
    if conn.execute('PRAGMA user_version').fetchone()[0] < SCHEMA_VERSION:
        for table, cols, ddl in (
            ('check_runs', RUN_COLUMNS_LIST,
             {'risk_level': 'TEXT', 'channel': 'TEXT',
              'generated_at': 'TEXT', 'extra': 'TEXT'}),
            ('screen_pool', SCREEN_COLUMNS,
             {'ret3': 'REAL', 'rety': 'REAL', 'retc': 'REAL',
              'found_date': 'TEXT'}),
        ):
            have = table_columns(conn, table)
            for name in cols:
                if name not in have and name in ddl:
                    conn.execute('ALTER TABLE %s ADD COLUMN %s %s'
                                 % (table, name, ddl[name]))
        conn.execute('PRAGMA user_version=%d' % SCHEMA_VERSION)
        conn.commit()


def _norm_level(level) -> str:
    lv = str(level or '').strip().lower()
    if lv in LEVELS:
        return lv
    alias = {'redflag': 'red', '红旗': 'red', '红': 'red', '🔴': 'red',
             'warn': 'warn', '黄旗': 'warn', '黄': 'warn', '🟡': 'warn',
             'info': 'info', '说明': 'info', 'ℹ️': 'info',
             'ok': 'ok', '通过': 'ok', '✅': 'ok'}
    return alias.get(lv, 'info')


def _num(v, default=None):
    try:
        f = float(v)
        return default if f != f else f  # NaN != NaN
    except (TypeError, ValueError):
        return default


def make_check_id(kind, code, check_date, seed='') -> str:
    """幂等主键：kind:code:日期；无 code 的类型（talk/profile/route）用内容散列。"""
    if code:
        return f'{kind}:{code}:{check_date}'
    return f'{kind}:{hashlib.md5(str(seed).encode("utf-8")).hexdigest()[:12]}:{check_date}'


def _object_fingerprint(payload: dict) -> str:
    """固定 code 类型（profile/portfolio）的对象指纹：取自 extra 里的稳定字段。

    不能用生成时间/verdict 之类会变的值——同一对象重跑必须落回同一 check_id。
    """
    extra = payload.get('extra') or {}
    if payload.get('kind') == 'profile':
        basis = {'answers': extra.get('answers'), 'level': payload.get('name')}
    else:
        basis = {'name': payload.get('name'), 'risk': payload.get('risk_level'),
                 '合计': extra.get('合计'), '构成': extra.get('构成')}
    blob = json.dumps(basis, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.md5(blob.encode('utf-8')).hexdigest()[:10]


def _normalize_findings(findings):
    """findings 入参兼容元组 (level,title,detail) 与 dict {level,title,detail}。"""
    out = []
    for f in findings or []:
        if isinstance(f, dict):
            out.append({'level': _norm_level(f.get('level')),
                        'title': str(f.get('title', ''))[:200],
                        'detail': str(f.get('detail', ''))[:1000]})
        else:
            lv, title, detail = (list(f) + ['', '', ''])[:3]
            out.append({'level': _norm_level(lv), 'title': str(title)[:200],
                        'detail': str(detail)[:1000]})
    return out


def compare_with_previous(code, kind, current_red_titles=None, current_date=None,
                          db_path=None, conn=None) -> dict:
    """同一对象同类型「与上次查验对比」：新增 / 消失 / 连续红旗（按标题对齐）。

    上次即使零红旗也参与对比（此时本次红旗全部计入"新增"）。
    """
    own = conn is None
    conn = conn or connect(db_path)
    try:
        cur_date = current_date or today()
        row = conn.execute(
            'SELECT check_id, check_date FROM check_runs '
            'WHERE code=? AND kind=? AND check_date<? '
            'ORDER BY check_date DESC LIMIT 1', (str(code), kind, cur_date)).fetchone()
        if not row:
            return {'prev_date': None, 'new': [], 'gone': [], 'repeat': []}
        prev_reds = [r['title'] for r in conn.execute(
            'SELECT title FROM findings WHERE check_id=? AND level=?',
            (row['check_id'], 'red')).fetchall()]
        cur = list(current_red_titles or [])
        return {'prev_date': row['check_date'],
                'new': [t for t in cur if t not in prev_reds],
                'gone': [t for t in prev_reds if t not in cur],
                'repeat': [t for t in cur if t in prev_reds]}
    finally:
        if own:
            conn.close()


def save_check(payload: dict, db_path=None, conn=None) -> dict:
    """把一次查验结果入库（同 check_id 重跑 = 替换，幂等）。

    payload 键：
      kind        必填，见 KINDS
      code        对象代码（基金 6 位 / Z 编码 / 'PROFILE'…；talk/route 可空）
      name        对象名称
      verdict     一句话结论
      findings    [{'level','title','detail'}] 或元组列表
      risk_level  买方风险等级（可空）
      channel     推荐渠道（可空）
      check_date  默认今天（复查对比按此日期分界）
      extra       dict，JSON 落盘（收益质量/三笔账/画像答案…）

    返回 {'check_id','check_date','findings','db','compare'}。
    """
    kind = str(payload.get('kind', '')).strip()
    if kind not in KINDS:
        raise ValueError(f'未知查验类型 {kind!r}，支持：{"/".join(KINDS)}')
    check_date = payload.get('check_date') or today()
    code = str(payload.get('code') or '').strip()
    findings = _normalize_findings(payload.get('findings'))
    counts = {lv: sum(1 for f in findings if f['level'] == lv) for lv in LEVELS}
    check_id = make_check_id(kind, code, check_date, seed=payload.get('name') or payload.get('text') or '')
    # profile/portfolio 用的是固定 code；同一天做两份不同问卷/两个不同组合时，
    # 只靠 kind:code:日期 会互相覆盖。追加稳定对象指纹：同对象重跑仍幂等，
    # 不同对象各占一行（v2.5 修）。
    if kind in SINGLETON_KINDS and code:
        check_id = f'{check_id}:{_object_fingerprint(payload)}'

    compare = None
    if code and kind in COMPARE_KINDS:
        try:
            compare = compare_with_previous(
                code, kind,
                current_red_titles=[f['title'] for f in findings if f['level'] == 'red'],
                current_date=check_date, db_path=db_path, conn=conn)
        except Exception:  # noqa: BLE001 - 对比失败不阻断落库
            compare = None
    extra = dict(payload.get('extra') or {})
    if compare is not None and compare.get('prev_date'):
        extra['compare'] = compare

    own_conn = conn is None
    conn = conn or connect(db_path)
    try:
        init_db(conn)
        cur = conn.cursor()
        cur.execute('BEGIN')
        cur.execute('DELETE FROM findings WHERE check_id=?', (check_id,))
        cur.execute('DELETE FROM check_runs WHERE check_id=?', (check_id,))
        cur.execute(
            'INSERT OR REPLACE INTO check_runs(%s) VALUES(%s)'
            % (', '.join(RUN_COLUMNS_LIST),
               ', '.join('?' * len(RUN_COLUMNS_LIST))),
            (check_id, check_date, kind, code, payload.get('name', '') or '',
             payload.get('verdict', '') or '',
             counts['red'], counts['warn'], counts['info'], counts['ok'],
             payload.get('risk_level', '') or '', payload.get('channel', '') or '',
             datetime.datetime.now().isoformat(timespec='seconds'),
             json.dumps(extra, ensure_ascii=False, default=str)))
        if findings:
            cur.executemany(
                'INSERT OR REPLACE INTO findings(check_id, level, title, detail) '
                'VALUES(?,?,?,?)',
                [(check_id, f['level'], f['title'], f['detail']) for f in findings])
        if code:
            cur.execute(
                """INSERT INTO products(code, kind, name, last_check_date, last_verdict,
                                        last_red, check_count)
                   VALUES(?,?,?,?,?,?,1)
                   ON CONFLICT(code) DO UPDATE SET
                     kind=excluded.kind, name=excluded.name,
                     last_check_date=excluded.last_check_date,
                     last_verdict=excluded.last_verdict,
                     last_red=excluded.last_red,
                     check_count=check_count+1""",
                (code, kind, payload.get('name', '') or '', check_date,
                 payload.get('verdict', '') or '', counts['red']))
        conn.commit()
        return {'check_id': check_id, 'check_date': check_date,
                'findings': len(findings), 'db': resolve_db_path(db_path),
                'red': counts['red'], 'warn': counts['warn'],
                'info': counts['info'], 'ok': counts['ok'], 'compare': compare}
    except Exception:
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        if own_conn:
            conn.close()


def save_talk(res: dict, db_path=None, conn=None) -> dict:
    """talk_analyzer.analyze() 结果入库：话术事件 + 一次话术分析记录。"""
    text = res.get('text', '') or ''
    findings = res.get('findings') or []
    payload = {
        'kind': 'talk',
        'code': '',
        'name': (text[:40] + '…') if len(text) > 40 else text,
        'verdict': res.get('verdict', ''),
        'findings': [{'level': h.get('级别', 'warn'), 'title': h.get('话术', ''),
                      'detail': f'「{h.get("命中", "")}」 {h.get("实际含义", "")}'}
                     for h in findings],
        'extra': {'品类线索': res.get('品类线索') or [], 'text': text[:2000]},
    }
    own = conn is None
    conn = conn or connect(db_path)
    try:
        r = save_check(payload, conn=conn)
        cur = conn.cursor()
        rows = []
        for h in findings:
            rows.append((r['check_date'], h.get('id', ''), str(h.get('级别', '')),
                         str(h.get('命中', ''))[:200], str(h.get('话术', ''))[:200]))
        if rows:
            cur.executemany(
                'INSERT OR REPLACE INTO talk_events(event_date, rule_id, level, hit, label) '
                'VALUES(?,?,?,?,?)', rows)
        conn.commit()
        return r
    finally:
        if own:
            conn.close()


def save_screen(rows, ftype, screen_date=None, db_path=None, conn=None) -> dict:
    """初筛池落库（fund_screener）。"""
    screen_date = screen_date or today()
    own = conn is None
    conn = conn or connect(db_path)
    try:
        init_db(conn)
        cur = conn.cursor()
        cur.execute('BEGIN')
        cur.execute('DELETE FROM screen_pool WHERE screen_date=? AND ftype=?',
                    (screen_date, ftype))
        data = []
        for r in rows or []:
            data.append((screen_date, ftype, str(r.get('code', '')),
                         r.get('name', '') or '',
                         _num(r.get('近3年')), _num(r.get('今年来')),
                         _num(r.get('成立来')), r.get('成立日期', '') or ''))
        if data:
            cur.executemany(
                'INSERT OR REPLACE INTO screen_pool(%s) VALUES(%s)'
                % (', '.join(SCREEN_COLUMNS),
                   ', '.join('?' * len(SCREEN_COLUMNS))), data)
        conn.commit()
        return {'screen_date': screen_date, 'ftype': ftype, 'rows': len(data),
                'db': resolve_db_path(db_path)}
    except Exception:
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        if own:
            conn.close()


def pool_rows_of(screen_date=None, db_path=None, conn=None) -> list:
    """某天落库的初筛池行（kb_sync bundle 构建 / csv 导出用）。"""
    screen_date = screen_date or today()
    own = conn is None
    conn = conn or connect(db_path)
    try:
        return [dict(r) for r in conn.execute(
            'SELECT screen_date, ftype, code, name, ret3, rety, retc, found_date '
            'FROM screen_pool WHERE screen_date=? ORDER BY ret3 DESC',
            (screen_date,)).fetchall()]
    finally:
        if own:
            conn.close()


# ---------------------------------------------------------------- 查询 API
RUN_COLUMNS = ', '.join(RUN_COLUMNS_LIST)


def _with_findings(conn, rows) -> list:
    out = []
    for r in rows:
        item = dict(r)
        item['findings'] = [dict(f) for f in conn.execute(
            'SELECT level, title, detail FROM findings WHERE check_id=? '
            'ORDER BY CASE level WHEN \'red\' THEN 0 WHEN \'warn\' THEN 1 '
            'WHEN \'info\' THEN 2 ELSE 3 END, title', (r['check_id'],)).fetchall()]
        out.append(item)
    return out


def query_checks(kind=None, code=None, date=None, min_red=None, limit=50,
                 db_path=None, conn=None, with_findings=False) -> list:
    """按 类型/对象/日期/最少红旗数 过滤查验记录（默认最近 50 条，按日期降序）。"""
    sql = f'SELECT {RUN_COLUMNS} FROM check_runs WHERE 1=1'
    args = []
    if kind:
        sql += ' AND kind=?'
        args.append(kind)
    if code:
        sql += ' AND code=?'
        args.append(str(code).strip())
    if date:
        sql += ' AND check_date=?'
        args.append(date)
    if min_red is not None:
        sql += ' AND red>=?'
        args.append(int(min_red))
    sql += ' ORDER BY check_date DESC, generated_at DESC LIMIT ?'
    args.append(int(limit))
    own = conn is None
    conn = conn or connect(db_path)
    try:
        rows = conn.execute(sql, args).fetchall()
        return _with_findings(conn, rows) if with_findings else [dict(r) for r in rows]
    finally:
        if own:
            conn.close()


def latest_check(code=None, kind=None, db_path=None, conn=None):
    """某对象（或全局）最近一次查验记录（含 findings），无则 None。"""
    sql = f'SELECT {RUN_COLUMNS} FROM check_runs WHERE 1=1'
    args = []
    if code:
        sql += ' AND code=?'
        args.append(str(code).strip())
    if kind:
        sql += ' AND kind=?'
        args.append(kind)
    sql += ' ORDER BY check_date DESC, generated_at DESC LIMIT 1'
    own = conn is None
    conn = conn or connect(db_path)
    try:
        rows = conn.execute(sql, args).fetchall()
        return _with_findings(conn, rows)[0] if rows else None
    finally:
        if own:
            conn.close()


def recent_objects(limit=8, db_path=None, conn=None) -> list:
    """最近查验过的对象清单（code/名称/末次日期/末次红旗数）。

    供「我查过什么」这类没给代码的追问使用：不能拿全局最近一条冒充用户问的那只。
    """
    own = conn is None
    conn = conn or connect(db_path)
    try:
        return [dict(r) for r in conn.execute(
            'SELECT code, MAX(name) AS name, MAX(check_date) AS last_date, '
            'SUM(red) AS reds, COUNT(*) AS checks FROM check_runs '
            "WHERE code != '' GROUP BY code ORDER BY last_date DESC LIMIT ?",
            (int(limit),)).fetchall()]
    finally:
        if own:
            conn.close()


def _like_arg(term: str) -> str:
    """把用户输入里的 LIKE 通配符转义掉（值本身走参数化，这里只防 %/_ 越权扩大命中）。"""
    return '%' + str(term).replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'


def search_objects(term, limit=50, db_path=None, conn=None) -> list:
    """模糊查曾查验过的对象：纯数字按代码精确查，否则匹配名称/结论/红旗标题。

    读取端（kb_reader.search_kb 的 sqlite 分支）共用，避免各处自己 sqlite3.connect
    绕过 connect()/init_db()——表结构不存在时裸连接会抛 OperationalError。
    """
    term = str(term or '').strip()
    if not term:
        return []
    own = conn is None
    conn = conn or connect(db_path)
    try:
        if term.isdigit():
            rows = conn.execute(
                'SELECT code, MAX(name) AS name, MAX(kind) AS kind, '
                'MAX(check_date) AS check_date, SUM(red) AS reds FROM check_runs '
                'WHERE code=? GROUP BY code ORDER BY check_date DESC LIMIT ?',
                (term, int(limit))).fetchall()
            return [dict(r) for r in rows]
        like = _like_arg(term)
        rows = conn.execute(
            'SELECT cr.code, MAX(cr.name) AS name, MAX(cr.kind) AS kind, '
            'MAX(cr.check_date) AS check_date, SUM(cr.red) AS reds '
            'FROM check_runs cr WHERE cr.name LIKE ? ESCAPE '
            "'\\' OR cr.verdict LIKE ? ESCAPE '\\' OR EXISTS "
            "(SELECT 1 FROM findings f WHERE f.check_id = cr.check_id "
            " AND f.title LIKE ? ESCAPE '\\') "
            'GROUP BY cr.code ORDER BY check_date DESC LIMIT ?',
            (like, like, like, int(limit))).fetchall()
        return [dict(r) for r in rows]
    finally:
        if own:
            conn.close()


def product_history(code, db_path=None, conn=None) -> list:
    """同一产品的全部查验历史（按日期升序）→ 复查趋势。"""
    own = conn is None
    conn = conn or connect(db_path)
    try:
        return [dict(r) for r in conn.execute(
            f'SELECT {RUN_COLUMNS} FROM check_runs WHERE code=? '
            'ORDER BY check_date, generated_at', (str(code).strip(),)).fetchall()]
    finally:
        if own:
            conn.close()


def checks_on(date=None, db_path=None, conn=None) -> list:
    """某天的全部查验记录（含 findings），供 bundle 构建/日报渲染。"""
    return query_checks(date=date or today(), limit=200, db_path=db_path,
                        conn=conn, with_findings=True)


def redflag_stats(db_path=None, conn=None) -> dict:
    """红旗统计：最常命中红旗、红旗最多的产品、高频话术规则。"""
    own = conn is None
    conn = conn or connect(db_path)
    try:
        top_reds = [dict(r) for r in conn.execute(
            'SELECT title, COUNT(*) AS n FROM findings WHERE level IN (?,?) '
            'GROUP BY title ORDER BY n DESC LIMIT 10', ('red', 'warn')).fetchall()]
        worst_products = [dict(r) for r in conn.execute(
            'SELECT code, MAX(name) AS name, SUM(red) AS reds, COUNT(*) AS checks '
            'FROM check_runs WHERE code != \'\' GROUP BY code '
            'ORDER BY reds DESC, checks DESC LIMIT 10').fetchall()]
        top_talk = [dict(r) for r in conn.execute(
            'SELECT rule_id, label, COUNT(*) AS n FROM talk_events '
            'GROUP BY rule_id, label ORDER BY n DESC LIMIT 10').fetchall()]
        return {'top_reds': top_reds, 'worst_products': worst_products,
                'top_talk': top_talk}
    finally:
        if own:
            conn.close()


def stats(db_path=None, conn=None) -> dict:
    """数据库总览：查验天数/总次数/各类型分布/红旗总数/最新日期。"""
    own = conn is None
    conn = conn or connect(db_path)
    try:
        def one(sql, args=()):
            row = conn.execute(sql, args).fetchone()
            return list(row)[0] if row else None

        by_kind = [dict(r) for r in conn.execute(
            'SELECT kind, COUNT(*) AS n, SUM(red) AS reds FROM check_runs '
            'GROUP BY kind ORDER BY kind').fetchall()]
        return {
            'db': resolve_db_path(db_path),
            'check_days': one('SELECT COUNT(DISTINCT check_date) FROM check_runs') or 0,
            'latest_date': one('SELECT MAX(check_date) FROM check_runs'),
            'total_checks': one('SELECT COUNT(*) FROM check_runs') or 0,
            'total_reds': one('SELECT COALESCE(SUM(red),0) FROM check_runs') or 0,
            'total_warns': one('SELECT COALESCE(SUM(warn),0) FROM check_runs') or 0,
            'products': one('SELECT COUNT(*) FROM products') or 0,
            'talk_events': one('SELECT COUNT(*) FROM talk_events') or 0,
            'by_kind': by_kind,
        }
    finally:
        if own:
            conn.close()


def purge(retention_days, db_path=None, conn=None) -> dict:
    """清理 N 天前的历史（数据保留策略），返回删除量。"""
    cutoff = (datetime.date.today() - datetime.timedelta(days=int(retention_days))).isoformat()
    own = conn is None
    conn = conn or connect(db_path)
    try:
        cur = conn.cursor()
        ids = [r[0] for r in cur.execute(
            'SELECT check_id FROM check_runs WHERE check_date<?', (cutoff,)).fetchall()]
        out = {}
        if ids:
            ph = ','.join('?' * len(ids))
            cur.execute(f'DELETE FROM findings WHERE check_id IN ({ph})', ids)
            out['findings'] = cur.rowcount
        for table, col in (('check_runs', 'check_date'), ('screen_pool', 'screen_date'),
                           ('talk_events', 'event_date')):
            cur.execute(f'DELETE FROM {table} WHERE {col}<?', (cutoff,))
            out[table] = cur.rowcount
        cur.execute('DELETE FROM products WHERE code NOT IN (SELECT DISTINCT code FROM check_runs WHERE code != \'\')')
        conn.commit()
        return {'cutoff': cutoff, 'deleted': out}
    finally:
        if own:
            conn.close()


# ---------------------------------------------------------------- CLI 探针
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='查验历史数据库探针')
    ap.add_argument('action', nargs='?', default='stats',
                    choices=['stats', 'query', 'purge'])
    ap.add_argument('--db', default=None, help='数据库文件路径')
    ap.add_argument('--code', default=None)
    ap.add_argument('--kind', default=None)
    ap.add_argument('--date', default=None)
    ap.add_argument('--days', default=365, help='purge 保留天数')
    args = ap.parse_args(argv)
    try:
        from . import pytext
    except ImportError:
        import pytext
    pytext.setup()
    if args.action == 'stats':
        s = stats(db_path=args.db)
        print(f"📊 数据库：{s['db']}")
        print(f"   查验天数 {s['check_days']}  最新 {s['latest_date']}  "
              f"共 {s['total_checks']} 次（🔴{s['total_reds']} 🟡{s['total_warns']}）"
              f" 产品 {s['products']} 个 / 话术事件 {s['talk_events']} 条")
        for k in s['by_kind']:
            print(f"   {KIND_LABEL.get(k['kind'], k['kind'])}: {k['n']} 次（🔴 {k['reds'] or 0}）")
        return 0
    if args.action == 'query':
        rows = query_checks(kind=args.kind, code=args.code, date=args.date,
                            db_path=args.db, with_findings=True)
        for r in rows[:50]:
            print(f"{r['check_date']}  [{KIND_LABEL.get(r['kind'], r['kind'])}] "
                  f"{r['code'] or '-'} {r['name'][:16]:<16} "
                  f"🔴{r['red']} 🟡{r['warn']}  {r['verdict'][:36]}")
        print(f"\n共 {len(rows)} 条")
        return 0
    r = purge(args.days, db_path=args.db)
    print(f"🧹 已清理 {r['cutoff']} 之前的数据：{r['deleted']}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
