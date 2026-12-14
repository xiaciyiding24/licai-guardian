# -*- coding: utf-8 -*-
"""pytext.py — 控制台中文输出守卫（所有 CLI 脚本入口共用）

Windows 控制台默认 GBK：脚本里的 ✅🔴 与「」等符号会让 print 直接抛
UnicodeEncodeError，用户看到的是 traceback 而不是结论。reconfigure 只换
编码不动内容（errors='replace' 兜住极旧终端），失败则原样返回，绝不因
输出问题影响分析主流程。

用法（脚本 main() 开头）：
    import pytext; pytext.setup()
"""
import sys

sys.dont_write_bytecode = True  # 交付包禁止 .pyc 字节码残留

_ENCODING_CANDIDATES = ('utf-8', 'gbk')


def _reconfigure(stream):
    for enc in _ENCODING_CANDIDATES:
        try:
            stream.reconfigure(encoding=enc, errors='replace')
            return enc
        except (AttributeError, ValueError, OSError):
            continue
    return None


def setup(stdout=None, stderr=None):
    """把 stdout/stderr 切到可用的中文编码，返回 {流名: 生效编码}。"""
    streams = {'stdout': stdout if stdout is not None else sys.stdout,
               'stderr': stderr if stderr is not None else sys.stderr}
    out = {}
    for name, s in streams.items():
        if s is None:
            continue
        enc = _reconfigure(s)
        out[name] = enc or getattr(s, 'encoding', None)
    return out
