# -*- coding: utf-8 -*-
"""licai-guardian v2.6 知识库/数据库交互层

模块：
  kb_http      零依赖 HTTP JSON 工具（头键名原样发送，ima 服务端按原样校验）
  ima_client   腾讯 ima OpenAPI 客户端（幂等写入 + 分块 + 限频 + 主机白名单）
  check_store  SQLite 查验历史数据库（写入/查询/复查对比/统计/清理）
  kb_render    查验结果 → 知识库 Markdown（渲染产物 = 读取端解析契约）
  kb_adapters  十一类知识库适配器（markdown/obsidian/sqlite/json/csv/ima/dify/
               notion/yuque/siyuan/flomo）
  kb_sync      目标管理 + bundle 构建 + 失败隔离同步
  kb_reader    从知识库读回（读查验卡/日报 + 搜索）
  pytext       Windows 控制台编码降级（只在各 main() 内改道，导入期不动 stdout，
               以免污染 mcp_server 的 stdio 协议帧）

零第三方依赖：只用标准库；联网适配器失败被 kb_sync 隔离，不影响离线功能。
"""
import sys

sys.dont_write_bytecode = True  # 交付包禁止 .pyc 字节码残留

import check_store  # noqa: F401
import ima_client  # noqa: F401
import kb_adapters  # noqa: F401
import kb_http  # noqa: F401
import kb_reader  # noqa: F401
import kb_render  # noqa: F401
import kb_sync  # noqa: F401
import pytext  # noqa: F401

__all__ = ['check_store', 'ima_client', 'kb_adapters', 'kb_http',
           'kb_reader', 'kb_render', 'kb_sync', 'pytext']
