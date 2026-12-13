# -*- mode: python ; coding: utf-8 -*-
# Linux 无头版打包配置：PyInstaller onedir，产物是一棵可直接 tar 的目录。
# 由 packaging/linux/build.sh 调用，不要在 Windows 上用它（Linux 二进制不能交叉编译）。
import os

from PyInstaller.utils.hooks import collect_all

project_root = os.path.abspath(os.path.join(SPECPATH, "..", ".."))

datas = [
    (os.path.join(project_root, "static"), "static"),
    (os.path.join(project_root, "config.example.json"), "."),
    (os.path.join(project_root, "config_fj.example.json"), "."),
]
binaries = []
hiddenimports = ["stats_store", "task_runner", "cmcc_platform.filelock"]

# 消消乐用 AES 造请求头，不显式收进来，冻结后运行会报「缺少 pycryptodome」。
tmp_ret = collect_all("Crypto")
datas += tmp_ret[0]
binaries += tmp_ret[1]
hiddenimports += tmp_ret[2]

# Linux 无头版不装 pywebview；numpy/Pillow 等是本机 site-packages 里的无关依赖。
excludes = ["webview", "numpy", "PIL", "scipy", "pandas", "matplotlib"]

a = Analysis(
    [os.path.join(project_root, "headless.py")],
    pathex=[project_root],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="cmcc-console",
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
    name="cmcc-console",
)
