# -*- mode: python ; coding: utf-8 -*-
# macOS 打包配置：build_macos.sh 用它产出「签到领福利.app」。
#
# 和 Windows 的 签到领福利.spec 一样，exe/app 旁边的 .py、static/ 都是「可编辑副本」：
#   · app 自带一份，双击就能跑，不依赖用户装 Python；
#   · disk_imports.py 会优先读这些磁盘文件，改签到规则不用重新打包。
# 因此 CONTENTS 目录必须是扁平的（contents_directory='.'），让 PyInstaller 把
# datas 放到 Contents/MacOS/，而不是默认的 Contents/MacOS/_internal/。
#
# 架构：CMCC_MACOS_ARCH=arm64|x86_64 指定；不设则用当前解释器的架构。
#   arm64 在 macos-15 runner 构建，x86_64 在 macos-15-intel runner 构建。
import os
import re
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all

if sys.platform != 'darwin':
    raise SystemExit(
        '这是 macOS 专用 spec：请在 macOS 或 GitHub Actions 的 macOS runner 上构建；'
        'Windows 请用仓库根目录的 签到领福利.spec。'
    )

ROOT = Path(SPECPATH).resolve().parents[1]          # packaging/macos -> 仓库根
ARCH = os.environ.get('CMCC_MACOS_ARCH') or None
if ARCH not in (None, 'arm64', 'x86_64', 'universal2'):
    raise SystemExit('CMCC_MACOS_ARCH 只能是 arm64 / x86_64 / universal2')

m = re.search(r'^VERSION\s*=\s*"([^"]+)"', (ROOT / 'common.py').read_text(encoding='utf-8'), re.M)
VERSION = m.group(1) if m else '0.0.0'

# 打包进 app 的「磁盘可编辑副本」。缺一个，打包版启动 preflight 就会报缺脚本。
datas = []
for py in sorted(ROOT.glob('*.py')):
    datas.append((str(py), '.'))
for py in sorted((ROOT / 'cmcc_platform').glob('*.py')):
    datas.append((str(py), 'cmcc_platform'))
datas.append((str(ROOT / 'static'), 'static'))
for name in ('app.ico', 'config.example.json', 'config_fj.example.json'):
    src = ROOT / name
    if src.is_file():
        datas.append((str(src), '.'))

binaries = []
hiddenimports = ['stats_store', 'task_runner', 'cmcc_platform.filelock']

tmp_ret = collect_all('webview')
datas += tmp_ret[0]
binaries += tmp_ret[1]
hiddenimports += tmp_ret[2]

# 消消乐请求头要 AES；见 Windows spec 的说明，不显式收进来打包后必缺模块。
tmp_ret = collect_all('Crypto')
datas += tmp_ret[0]
binaries += tmp_ret[1]
hiddenimports += tmp_ret[2]

# pywebview 的 Cocoa 后端靠 pyobjc 动态加载 AppKit/WebKit，PyInstaller 没有
# 内置 hook；逐个 collect 子模块，否则窗口起不来（会回退浏览器，但等于没 GUI）。
for pkg in ('objc', 'Foundation', 'AppKit', 'WebKit', 'Quartz',
            'UniformTypeIdentifiers', 'Security'):
    try:
        tmp_ret = collect_all(pkg)
    except Exception:
        continue
    datas += tmp_ret[0]
    binaries += tmp_ret[1]
    hiddenimports += tmp_ret[2]

# 与 Windows spec 保持一致：本机 site-packages 里的这些库项目本身不用，排掉省体积。
excludes = ['numpy', 'PIL', 'scipy', 'pandas', 'matplotlib']

a = Analysis(
    [str(ROOT / 'app_desktop.py')],
    pathex=[str(ROOT)],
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
    name='签到领福利',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,                 # 压缩会破坏 macOS 代码签名，禁用
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=ARCH,
    codesign_identity=None,    # None = PyInstaller 先做 ad-hoc 签名，build 脚本再整包重签
    entitlements_file=None,
    contents_directory='.',    # 扁平布局：datas 落在 Contents/MacOS/，紧挨可执行文件
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='签到领福利',
)

# 图标：有 packaging/macos/AppIcon.icns 或 CMCC_MACOS_ICON 就用，没有则用
# PyInstaller 默认图标（仓库只有 Windows 的 app.ico，macOS 需 .icns）。
icon = os.environ.get('CMCC_MACOS_ICON') or str(Path(SPECPATH).resolve() / 'AppIcon.icns')
if not Path(icon).is_file():
    icon = None

app = BUNDLE(
    coll,
    name='签到领福利.app',
    icon=icon,
    bundle_identifier='local.cmcc.autosignin',
    version=VERSION,
    info_plist={
        'CFBundleDisplayName': '签到领福利',
        'CFBundleName': '签到领福利',
        'CFBundleShortVersionString': VERSION,
        'LSMinimumSystemVersion': '11.0',
        'NSHighResolutionCapable': True,
        # 本地控制台走 http://127.0.0.1，显式允许本地网络，避免 ATS 误伤。
        'NSAppTransportSecurity': {'NSAllowsLocalNetworking': True},
    },
)
