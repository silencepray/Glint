# -*- coding: utf-8 -*-
"""运行时路径：程序目录、配置、日志/状态目录。

单独抽出来是因为 history.py 也要用 STATE_DIR，而 run.py 反过来要 import history，
放一起会成环。这里只放常量和建目录，不依赖项目里任何其它模块。
"""

from __future__ import annotations

import os
import sys

# 打包成 exe 后 __file__ 指向临时解压目录，配置必须放在 exe 旁边
if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

CONFIG_PATH = os.path.join(BASE_DIR, "config.json")

# 日志、缓存、历史都不放 dist：build.ps1 清理 dist 时会把它们一起删掉，
# 而且 dist 里的写入更容易被杀软误判。统一收到 %LOCALAPPDATA%\Glint。
STATE_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "Glint"
)
try:
    os.makedirs(STATE_DIR, exist_ok=True)
except Exception:
    STATE_DIR = BASE_DIR

LOG_PATH = os.path.join(STATE_DIR, "translator.log")
CRASH_PATH = os.path.join(STATE_DIR, "crash.log")

# comtypes 缓存：onefile 每次启动的 _MEIPASS 目录都是新的，
# 不固定的话每次都新建一个临时缓存目录。实测生成模块随包带好了，
# 省下的是每次启动的建目录动作和"往临时目录写文件"这个杀软误报诱因。
COMTYPES_CACHE = os.path.join(STATE_DIR, "comtypes_cache")