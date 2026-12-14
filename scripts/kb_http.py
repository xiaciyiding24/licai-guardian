# -*- coding: utf-8 -*-
"""kb_http.py — 零依赖 HTTP JSON 工具（ima/dify/语雀/思源/flomo/notion 适配器共用）

只用标准库 http.client，不用 urllib.request——后者会把自定义请求头键名
capitalize（ima-openapi-clientid → Ima-openapi-clientid），ima 服务端按
原样小写校验头键名。测试通过 monkeypatch post_json/put_json/patch_json/get_json
离线模拟。
"""
from __future__ import annotations

import http.client
import json
import sys
from urllib.parse import urlsplit

sys.dont_write_bytecode = True  # 交付包禁止 .pyc 字节码残留

DEFAULT_TIMEOUT = 30


class HttpError(Exception):
    """HTTP 状态码 >= 400；body 截断进消息。"""

    def __init__(self, status, text):
        self.status = status
        super().__init__(f'HTTP {status}: {text[:300]}')


def split_url(url):
    """URL → (scheme, host, port, path_with_query)；scheme 非法直接报错。"""
    parts = urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        raise ValueError(f'仅支持 http/https 绝对 URL：{url}')
    port = parts.port or (443 if parts.scheme == 'https' else 80)
    path = parts.path or '/'
    if parts.query:
        path += '?' + parts.query
    return parts.scheme, parts.hostname, port, path


def _connection(url, timeout):
    scheme, host, port, path = split_url(url)
    cls = http.client.HTTPSConnection if scheme == 'https' else http.client.HTTPConnection
    conn = cls(host, port, timeout=timeout)
    return conn, path


def _request(method, url, body_bytes, headers, timeout):
    conn, path = _connection(url, timeout)
    try:
        conn.request(method, path, body=body_bytes, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, data
    finally:
        conn.close()


def _decode(data):
    text = data.decode('utf-8', 'replace')
    try:
        return json.loads(text)
    except ValueError:
        return text


def _payload_bytes(body):
    return bytes(body if isinstance(body, (bytes, bytearray)) else
                 json.dumps(body or {}, ensure_ascii=False).encode('utf-8'))


def post_json(url, body=None, headers=None, timeout=DEFAULT_TIMEOUT):
    """POST JSON，返回 (status, obj)；obj 为解析后的 JSON，解析失败为原始文本。

    状态码 >= 400 抛 HttpError（连接失败向上抛 OSError，由调用方翻译成人话）。
    """
    hdrs = {'Content-Type': 'application/json; charset=utf-8'}
    hdrs.update(headers or {})
    status, data = _request('POST', url, _payload_bytes(body), hdrs, timeout)
    if status >= 400:
        raise HttpError(status, data.decode('utf-8', 'replace'))
    return status, _decode(data)


def put_json(url, body=None, headers=None, timeout=DEFAULT_TIMEOUT):
    """PUT JSON，语义同 post_json。"""
    hdrs = {'Content-Type': 'application/json; charset=utf-8'}
    hdrs.update(headers or {})
    status, data = _request('PUT', url, _payload_bytes(body), hdrs, timeout)
    if status >= 400:
        raise HttpError(status, data.decode('utf-8', 'replace'))
    return status, _decode(data)


def get_json(url, headers=None, timeout=DEFAULT_TIMEOUT):
    """GET JSON，返回 (status, obj)；>=400 抛 HttpError。"""
    status, data = _request('GET', url, None, dict(headers or {}), timeout)
    if status >= 400:
        raise HttpError(status, data.decode('utf-8', 'replace'))
    return status, _decode(data)


def patch_json(url, body=None, headers=None, timeout=DEFAULT_TIMEOUT):
    """PATCH JSON，语义同 post_json（Notion 原地更新页面用）。"""
    hdrs = {'Content-Type': 'application/json; charset=utf-8'}
    hdrs.update(headers or {})
    status, data = _request('PATCH', url, _payload_bytes(body), hdrs, timeout)
    if status >= 400:
        raise HttpError(status, data.decode('utf-8', 'replace'))
    return status, _decode(data)
