# -*- coding: utf-8 -*-
"""版本号的唯一来源。

别在别处写死版本：日志首行、托盘「关于」、--version、打包时读的都取自这里。
发版流程：改这里 → build.ps1 打包 → 打 tag v{__version__} → 上传 exe。
"""

from __future__ import annotations

# 内部标识：数据目录（%LOCALAPPDATA%\Glint）、开机自启注册表值、exe 文件名都用它。
# 改它等于搬家，老用户的历史和配置都会找不到，所以这个名字别再动。
APP_NAME = "Glint"

# 显示名：托盘气泡、窗口标题、弹窗、exe 属性里的「产品名称」都用它。
# 想改对外叫法只改这一行，别去动 APP_NAME。
APP_TITLE = "Glint · 划词翻译"

__version__ = "1.4.1"

# 方便按数字比较（升级提示、日志判断都能用），别用它拼显示字符串
VERSION_TUPLE = tuple(int(p) for p in __version__.split("."))