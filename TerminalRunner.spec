# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
import re
import tomllib

from PyInstaller.utils.hooks import collect_all, collect_data_files
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

pyproject = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
project = pyproject["project"]
version_str = str(project["version"])
release_match = re.match(r"^(\d+(?:\.\d+)*)", version_str)
version_parts = (
    [int(part) for part in release_match.group(1).split(".")[:4]]
    if release_match
    else []
)
version_parts.extend([0] * (4 - len(version_parts)))
version_tuple = (
    version_parts[0],
    version_parts[1],
    version_parts[2],
    version_parts[3],
)

version_info = VSVersionInfo(
    ffi=FixedFileInfo(
        filevers=version_tuple,
        prodvers=version_tuple,
        mask=0x3F,
        flags=0x0,
        OS=0x40004,
        fileType=0x1,
        subtype=0x0,
        date=(0, 0),
    ),
    kids=[
        StringFileInfo(
            [
                StringTable(
                    "040904B0",
                    [
                        StringStruct("CompanyName", "paket17"),
                        StringStruct("FileDescription", str(project["description"])),
                        StringStruct("FileVersion", version_str),
                        StringStruct("InternalName", "TerminalRunner"),
                        StringStruct("LegalCopyright", "Copyright (c) 2026 paket17"),
                        StringStruct("OriginalFilename", "TerminalRunner.exe"),
                        StringStruct("ProductName", "TerminalRunner"),
                        StringStruct("ProductVersion", version_str),
                    ],
                )
            ]
        ),
        VarFileInfo([VarStruct("Translation", [1033, 1200])]),
    ],
)

yaml_datas, yaml_binaries, yaml_hiddenimports = collect_all("tree_sitter_yaml")
winpty_datas, winpty_binaries, winpty_hiddenimports = collect_all("winpty")
datas = (
    collect_data_files("terminalrunner")
    + collect_data_files("textual", includes=["tree-sitter/highlights/yaml.scm"])
    + [("README.md", "."), ("README.ru.md", ".")]
    + yaml_datas
    + winpty_datas
)


a = Analysis(
    ["terminalrunner\\__main__.py"],
    pathex=[],
    binaries=yaml_binaries + winpty_binaries,
    datas=datas,
    hiddenimports=yaml_hiddenimports + winpty_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="TerminalRunner",
    icon="terminal-filled.ico",
    version=version_info,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="TerminalRunner",
)
