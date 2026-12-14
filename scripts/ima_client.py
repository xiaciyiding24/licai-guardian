# -*- coding: utf-8 -*-
"""ima_client.py — 腾讯 ima 知识库 OpenAPI 零依赖客户端（licai-guardian 适配版）

接口对齐官方 ima-skill（笔记: openapi/note/v1，知识库: openapi/wiki/v1），
并把官方 skill 的强制规则落进代码：
  - 头键名小写原样发送（http.client 不改写），凭证只发给 ima.qq.com；
  - 笔记只有 import_doc（新建）/ append_doc（追加），没有更新接口 →
    write_note() 用「note_id 映射 + 内容哈希」实现幂等：未变跳过、变了追加更新段；
  - 单次写入有大小上限（错误码 100009）→ 超限自动分块（import 首块 + append 余块）；
  - 20002 限频 → ImaError(kind='rate')，平时按 pace 节流（默认 0.35s/次）。

凭证优先级：入参 → IMA_CLIENT_ID/IMA_API_KEY → IMA_OPENAPI_CLIENTID/
IMA_OPENAPI_APIKEY → ~/.config/ima/{client_id,api_key}。

base_url 只认可信主机：每次请求都把 client_id + api_key 放在头里，所以
IMA_BASE_URL / base_url 入参必须是 https 且主机在 IMA_ALLOWED_HOSTS 内
（默认仅 ima.qq.com），否则直接报错——一个手滑或被劫持的变量值等于把凭证
寄给别人。真要连私有部署，显式加白：IMA_TRUSTED_HOSTS=域名[,域名2]。

CLI 探针：python scripts/ima_client.py probe [查询词] [--kb 知识库名或ID]
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import os
import sys
import time
from urllib.parse import urlsplit

sys.dont_write_bytecode = True

# 包内/直跑双模式导入 kb_http
try:
    import kb_http  # scripts/ 在 sys.path 时
except ImportError:  # 直跑 python scripts/ima_client.py
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import kb_http

NOTE_CHUNK = 30000          # 单次写入字符上限（保守，防 100009 超限）
PAGE_LIMIT = 50             # 列表分页每页上限
SEARCH_LIMIT = 20           # 后端校验 SearchKnowledgeBaseReq.Limit ∈ (0, 20]
MAX_PAGES = 10              # 分页兜底上限（防游标异常死循环）
IMA_DEFAULT_BASE = 'https://ima.qq.com'
IMA_ALLOWED_HOSTS = frozenset({'ima.qq.com'})  # 凭证可落地的官方主机


class ImaError(Exception):
    """kind: business 后端业务错误 / rate 限频 / auth 鉴权 / http HTTP层 / network 连接 / program 配置。"""

    def __init__(self, code, msg, kind='business'):
        self.code, self.msg, self.kind = code, msg, kind
        super().__init__(f'[{kind}:{code}] {msg}')


def _read_file(path):
    try:
        with open(path, encoding='utf-8') as f:
            return f.read().strip()
    except OSError:
        return ''


def resolve_credentials(client_id=None, api_key=None):
    cid = client_id or os.environ.get('IMA_CLIENT_ID') or os.environ.get('IMA_OPENAPI_CLIENTID')
    key = api_key or os.environ.get('IMA_API_KEY') or os.environ.get('IMA_OPENAPI_APIKEY')
    cfg = os.path.join(os.path.expanduser('~'), '.config', 'ima')
    if not cid:
        cid = _read_file(os.path.join(cfg, 'client_id'))
    if not key:
        key = _read_file(os.path.join(cfg, 'api_key'))
    if not cid or not key:
        raise ImaError(-1, '缺少 IMA 凭证：设置环境变量 IMA_OPENAPI_CLIENTID / IMA_OPENAPI_APIKEY，'
                           '或在 ~/.config/ima/{client_id,api_key} 放置凭证'
                           '（ima.qq.com/agent-interface 获取）。', kind='program')
    return cid, key


def trusted_hosts():
    """官方主机 + IMA_TRUSTED_HOSTS 显式加白的私有部署域名。"""
    extra = os.environ.get('IMA_TRUSTED_HOSTS') or ''
    added = {h.strip().lower() for h in extra.replace('，', ',').split(',') if h.strip()}
    return set(IMA_ALLOWED_HOSTS) | added


def validate_base_url(raw=None):
    """校验并规范化 ima base_url：非 https / 非可信主机一律拒绝（凭证不外流）。

    raw 为空时取 IMA_BASE_URL，再空则官方默认。主机名整段比对，
    ima.qq.com.evil.com 这类后缀伪装照样拦下。
    """
    url = ((raw if raw is not None else os.environ.get('IMA_BASE_URL'))
           or IMA_DEFAULT_BASE).strip().rstrip('/')
    parts = urlsplit(url)
    host = (parts.hostname or '').lower()
    if parts.scheme != 'https':
        raise ImaError(-1, f'IMA base_url 必须是 https 绝对地址，当前为「{url}」：'
                           '请求头里带 client_id/api_key，明文发送等于裸奔。', kind='program')
    if parts.username or parts.password or '@' in (parts.netloc or ''):
        raise ImaError(-1, f'IMA base_url 不允许内嵌账号信息（{url}）：'
                           '这种写法会把请求转到 @ 后面的主机。', kind='program')
    if parts.query or parts.fragment:
        raise ImaError(-1, f'IMA base_url 不能带查询串或锚点（{url}）。', kind='program')
    if host not in trusted_hosts():
        raise ImaError(-1, f'IMA base_url 主机「{host or url}」不在可信清单'
                           f'（{"/".join(sorted(IMA_ALLOWED_HOSTS))}），已拒绝发送凭证。'
                           f'确需连私有部署：把该主机加进环境变量 IMA_TRUSTED_HOSTS'
                           f'（如 IMA_TRUSTED_HOSTS={host or "该域名"}），官方服务无需此项。',
                       kind='program')
    return url


class ImaClient:
    def __init__(self, client_id=None, api_key=None, base_url=None,
                 pace=None, timeout=30, sleep=None):
        # 先验主机：配置被篡改时不该去读凭证文件，更不该发请求
        self.base_url = validate_base_url(base_url)
        self.client_id, self.api_key = resolve_credentials(client_id, api_key)
        if pace is None:
            pace = os.environ.get('LICAI_IMA_PACE', '0.35')
        self.pace = float(pace)
        self.timeout = timeout
        self._sleep = sleep or time.sleep
        self._last = 0.0

    # ---------------------------------------------------------------- 底层
    def post(self, api_path, body=None):
        wait = self.pace - (time.time() - self._last)
        if wait > 0:
            self._sleep(wait)
        headers = {
            'ima-openapi-clientid': self.client_id,
            'ima-openapi-apikey': self.api_key,
            'ima-openapi-ctx': 'skill_version=licai-guardian',
            'Accept': 'application/json',
        }
        self._last = time.time()
        try:
            _status, obj = kb_http.post_json(f'{self.base_url}/{api_path.lstrip("/")}',
                                             body or {}, headers, self.timeout)
        except kb_http.HttpError as e:
            raise ImaError(e.status, str(e), kind='http')
        except OSError as e:
            raise ImaError(-1, f'网络错误：{e}（检查网络/代理后重试）', kind='network')
        if isinstance(obj, dict) and obj.get('code') == 0:
            return obj.get('data') if obj.get('data') is not None else {}
        code = obj.get('code') if isinstance(obj, dict) else 'non-json'
        msg = obj.get('msg') if isinstance(obj, dict) else str(obj)[:200]
        if code == 20002:
            kind = 'rate'
        elif code == 20004:
            kind = 'auth'
        else:
            kind = 'business'
        raise ImaError(code, f'{msg}（api={api_path}）', kind=kind)

    def _paged(self, api_path, body, list_key):
        """游标分页拉全量（统一 '' 起步；上限 MAX_PAGES 页防游标异常死循环）。"""
        out, cursor = [], ''
        for _ in range(MAX_PAGES):
            data = self.post(api_path, {**body, 'cursor': cursor})
            out.extend(data.get(list_key) or [])
            if data.get('is_end') or not data.get('next_cursor'):
                break
            cursor = data['next_cursor']
        return out

    # ---------------------------------------------------------------- 笔记 openapi/note/v1
    def import_doc(self, title, content, folder_id=None):
        body = {'content_format': 1, 'title': title, 'content': content}
        if folder_id:
            body['folder_id'] = folder_id
        data = self.post('openapi/note/v1/import_doc', body)
        return data.get('note_id')

    def append_doc(self, note_id, content):
        data = self.post('openapi/note/v1/append_doc',
                         {'note_id': str(note_id), 'content_format': 1, 'content': content})
        return data.get('note_id') or note_id

    def get_doc_content(self, note_id, plain=True):
        data = self.post('openapi/note/v1/get_doc_content',
                         {'note_id': str(note_id), 'target_content_format': 0 if plain else 1})
        return data.get('content') or ''

    def search_note(self, query, by_content=False, limit=SEARCH_LIMIT):
        body = {'search_type': 1 if by_content else 0,
                'query_info': {'content': query} if by_content else {'title': query},
                'start': 0, 'end': min(limit, SEARCH_LIMIT)}
        infos = self.post('openapi/note/v1/search_note', body).get('search_note_infos') or []
        return [it.get('note_book_info') or {} for it in infos]

    def list_notebook(self, limit=PAGE_LIMIT):
        out, cursor = [], '0'
        for _ in range(MAX_PAGES):
            data = self.post('openapi/note/v1/list_notebook', {'cursor': cursor, 'limit': limit})
            out.extend(data.get('note_folder_infos') or [])
            if data.get('is_end') or not data.get('next_cursor'):
                break
            cursor = data['next_cursor']
        return out

    def list_note(self, folder_id='', limit=PAGE_LIMIT):
        return self._paged('openapi/note/v1/list_note',
                           {'folder_id': folder_id or '', 'sort_type': 0, 'limit': limit},
                           'note_list') or []

    # ---------------------------------------------------------------- 知识库 openapi/wiki/v1
    def search_knowledge_base(self, query='', limit=SEARCH_LIMIT):
        return self._paged('openapi/wiki/v1/search_knowledge_base',
                           {'query': query or '', 'limit': min(limit, SEARCH_LIMIT)}, 'info_list')

    def addable_knowledge_bases(self, limit=PAGE_LIMIT):
        return self._paged('openapi/wiki/v1/get_addable_knowledge_base_list',
                           {'limit': limit}, 'info_list')

    def search_knowledge(self, kb_id, query, limit=SEARCH_LIMIT):
        return self._paged('openapi/wiki/v1/search_knowledge',
                           {'query': query, 'knowledge_base_id': kb_id,
                            'limit': min(limit, SEARCH_LIMIT)},
                           'info_list')

    def add_note_to_kb(self, note_id, title, kb_id):
        """把一篇笔记挂到 ima 知识库（media_type=11）。需要该库可添加，否则后端报错。"""
        data = self.post('openapi/wiki/v1/add_knowledge',
                         {'media_type': 11, 'note_info': {'content_id': str(note_id)},
                          'title': title, 'knowledge_base_id': kb_id})
        return data.get('media_id') or ''

    # ---------------------------------------------------------------- 幂等写入
    @staticmethod
    def content_hash(md):
        return hashlib.md5(md.encode('utf-8')).hexdigest()

    def _import_chunked(self, title, md, folder_id=None):
        nid = None
        for i in range(0, len(md), NOTE_CHUNK):
            chunk = md[i:i + NOTE_CHUNK]
            if nid is None:
                nid = self.import_doc(title, f'# {title}\n\n{chunk}' if not md.startswith('# ') else chunk,
                                      folder_id)
                if not nid:
                    raise ImaError(-1, 'import_doc 未返回 note_id', kind='business')
            else:
                self.append_doc(nid, chunk)
        return nid

    def _append_chunked(self, note_id, md):
        for i in range(0, len(md), NOTE_CHUNK):
            self.append_doc(note_id, md[i:i + NOTE_CHUNK])

    def write_note(self, title, md, prev=None, today=None, folder_id=None):
        """幂等写一篇笔记。prev 为上次写入记录 {'note_id','hash'}（来自 kb_sync 的 sync_state）。

        返回 (action, note_id, hash)，action ∈ created / updated / unchanged：
        无记录→新建；哈希未变→跳过（不重写，防重复刷屏）；内容变了→追加「更新」段
        （ima 无覆盖更新接口，历史段保留可追溯）。超长自动分块。
        """
        today = today or datetime.date.today().isoformat()
        h = self.content_hash(md)
        prev = prev or {}
        if prev.get('note_id') and prev.get('hash') == h:
            return 'unchanged', prev['note_id'], h
        if prev.get('note_id'):
            self._append_chunked(prev['note_id'], f'\n\n---\n\n## 🔄 更新（{today}）\n\n{md}')
            return 'updated', prev['note_id'], h
        return 'created', self._import_chunked(title, md, folder_id), h


# ---------------------------------------------------------------- CLI 探针
def main(argv=None):
    ap = argparse.ArgumentParser(description='IMA OpenAPI 连通性探针')
    ap.add_argument('action', nargs='?', default='probe', choices=['probe'])
    ap.add_argument('query', nargs='?', default='', help='搜索词（默认看全部知识库）')
    ap.add_argument('--kb', default=None, help='在其中搜索内容的知识库名称或 ID')
    ap.add_argument('--pace', default=None)
    args = ap.parse_args(argv)
    try:
        from . import pytext
    except ImportError:
        import pytext
    pytext.setup()
    try:
        client = ImaClient(pace=args.pace)
        kbs = client.search_knowledge_base(args.query)
        print(f'📚 知识库 {len(kbs)} 个：')
        for kb in kbs:
            print(f'- {kb.get("kb_name")}（{kb.get("base_type")}）{kb.get("kb_id")}')
        addable = client.addable_knowledge_bases()
        print(f'\n✍️ 可添加的知识库 {len(addable)} 个' +
              ('（无 → 写入走个人笔记）' if not addable else
               '：' + '、'.join(kb.get('kb_name') or '' for kb in addable)))
        notes = client.search_note(args.query or '基金')
        print(f'\n📝 笔记标题命中 {len(notes)} 篇')
        if args.kb:
            target = next((kb for kb in kbs if args.kb in (kb.get('kb_name'), kb.get('kb_id'))), None)
            if not target:
                print(f'⚠️ 未找到知识库 {args.kb}', file=sys.stderr)
                return 1
            items = client.search_knowledge(target['kb_id'], args.query or '基金')
            print(f'\n🔍 「{target.get("kb_name")}」内容命中 {len(items)} 条（取前 5）：')
            for it in items[:5]:
                print(f'- [{it.get("media_type")}] {it.get("title")} | {it.get("media_id")}')
        return 0
    except ImaError as e:
        print(f'❌ {e}', file=sys.stderr)
        return 1
    except (OSError, ValueError) as e:
        # 探针的结论只走 stdout，任何失败（含 pace 配错、网络栈异常）统一 stderr
        print(f'❌ IMA 探针失败：{type(e).__name__}: {e}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
