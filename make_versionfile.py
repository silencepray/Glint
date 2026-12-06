# -*- coding: utf-8 -*-
"""生成 PyInstaller 的 Windows 版本资源文件。

exe 右键「属性 → 详细信息」里的版本号、产品名、说明都来自这里，
数字一律取自 version.py，别在这个文件里另写一份。

产物：build/version_info.txt（build.ps1 第 3 步调用，随后 --version-file 传给 PyInstaller）
"""

from __future__ import annotations

from pathlib import Path

from version import APP_NAME, APP_TITLE, VERSION_TUPLE

OUT_PATH = Path(__file__).resolve().parent / "build" / "version_info.txt"

FILE_DESCRIPTION = APP_TITLE
PRODUCT_NAME = APP_TITLE
COMPANY = "silencepray"
COPYRIGHT = "Copyright (C) 2026 silencepray"
# 2052 = 简体中文, 1200 = Unicode，拼成 "080404b0" 交给 StringTable
LANG_CODEDPAGE = "080404b0"

TEMPLATE = """# UTF-8
# 由 make_versionfile.py 生成，别手改（改 version.py 后重新打包即可）
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={vers},
    prodvers={vers},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(
        '{lang}',
        [
          StringStruct('CompanyName', '{company}'),
          StringStruct('FileDescription', '{desc}'),
          StringStruct('FileVersion', '{ver_str}'),
          StringStruct('InternalName', '{app}'),
          StringStruct('LegalCopyright', '{copyright}'),
          StringStruct('OriginalFilename', '{app}.exe'),
          StringStruct('ProductName', '{product}'),
          StringStruct('ProductVersion', '{ver_str}')
        ]
      )
    ]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
"""


def _four(parts: tuple[int, ...]) -> tuple[int, int, int, int]:
    """补/截到四段：Windows 的版本资源固定四位。"""
    nums = list(parts) + [0, 0, 0, 0]
    return tuple(nums[:4])  # type: ignore[return-value]


def render(version: str = ".".join(str(n) for n in VERSION_TUPLE)) -> str:
    vers = _four(tuple(int(p) for p in version.split(".")))
    return TEMPLATE.format(
        vers=vers,
        lang=LANG_CODEDPAGE,
        company=COMPANY,
        desc=FILE_DESCRIPTION,
        ver_str=version,
        app=APP_NAME,
        product=PRODUCT_NAME,
        copyright=COPYRIGHT,
    )


def main() -> None:
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(render(), encoding="utf-8")
    print(f"版本资源：{OUT_PATH}  ({'.'.join(str(n) for n in VERSION_TUPLE)})")


if __name__ == "__main__":
    main()