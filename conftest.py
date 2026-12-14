# -*- coding: utf-8 -*-
"""根 conftest：禁用字节码写入 + 清理历史遗留的 __pycache__。

背景：上传/分发平台禁止二进制文件；直跑 `pytest` 会生成
tests/__pycache__/*.pyc 导致上传被拒。双重防线：
1. 会话开始时清掉任何历史残留的 __pycache__（含 conftest 自身刚生成的）；
2. sys.dont_write_bytecode 阻止后续测试模块的字节码写入。
"""
import shutil
import sys
from pathlib import Path

sys.dont_write_bytecode = True

_ROOT = Path(__file__).resolve().parent
for _d in _ROOT.rglob("__pycache__"):
    shutil.rmtree(_d, ignore_errors=True)
