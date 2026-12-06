# -*- coding: utf-8 -*-
"""版本号的唯一来源。

别在别处写死版本：日志首行、托盘「关于」、--version、打包时读的都取自这里。
发版流程：改这里 → build.ps1 打包 → 打 tag v{__version__} → 上传 exe。
"""

from __future__ import annotations

APP_NAME = "Glint"

__version__ = "1.3.0"

# 方便按数字比较（升级提示、日志判断都能用），别用它拼显示字符串
VERSION_TUPLE = tuple(int(p) for p in __version__.split("."))