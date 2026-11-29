"""开机自启：写注册表 HKCU 下的 Run 键。

只有打包成 exe 的形态才能自启（源码运行时 sys.executable 是 python.exe，
让它开机启动没有意义），所以 target_command() 在非 frozen 状态下返回 None。
"""

import sys
import winreg

APP_NAME = "Glint"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def target_command() -> str | None:
    """返回当前程序的自启命令行；源码运行返回 None。"""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    return None


def _read_value() -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as k:
            value, _ = winreg.QueryValueEx(k, APP_NAME)
            return str(value)
    except OSError:
        return ""


def is_enabled() -> bool:
    return bool(_read_value())


def enable() -> bool:
    cmd = target_command()
    if not cmd:
        return False
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, cmd)
    return True


def disable() -> None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, APP_NAME)
    except OSError:
        pass


def apply(enabled: bool) -> bool:
    """按开关状态写入或删除；返回是否真正生效。"""
    if enabled:
        return enable()
    disable()
    return True


def sync_path() -> None:
    """exe 挪了位置时把自启路径改成当前路径，免得开机启动一个不存在的文件。"""
    cmd = target_command()
    if not cmd:
        return
    if not is_enabled():
        return
    if _read_value() != cmd:
        enable()
