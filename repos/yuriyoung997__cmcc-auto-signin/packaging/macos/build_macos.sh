#!/usr/bin/env bash
# 构建 macOS 桌面版：签到领福利.app + DMG（ad-hoc 签名，未公证）。
#
# 用法（必须在 macOS 上运行；开发者没有 Mac，实际由 GitHub Actions 的
# macos-15 / macos-15-intel runner 执行）：
#   ./packaging/macos/build_macos.sh arm64
#   ./packaging/macos/build_macos.sh x86_64
# 不传参数时用当前机器架构。架构必须与 runner 匹配；跨架构需要 universal2 Python。
#
# 产物：
#   dist/macos/签到领福利.app
#   dist/macos/cmcc-auto-signin-macos-<arch>.dmg
#   dist/macos/cmcc-auto-signin-macos-<arch>.dmg.sha256
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

ARCH="${1:-${CMCC_MACOS_ARCH:-$(uname -m)}}"
case "$ARCH" in
  arm64|x86_64) ;;
  *) echo "错误：架构只能是 arm64 或 x86_64（收到：${ARCH}）" >&2; exit 2 ;;
esac

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "错误：本脚本只能在 macOS 上运行（PyInstaller 的 .app/BUNDLE 仅 macOS 可用）。" >&2
  exit 2
fi

PYTHON="${PYTHON:-python3}"
if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "错误：找不到 ${PYTHON}，请先安装 Python 3.9+。" >&2
  exit 2
fi

echo "==> 解释器 / 架构检查"
"$PYTHON" - "$ARCH" <<'PY'
import platform, sys
arch, host = sys.argv[1], platform.machine()
print(f"    python: {sys.version.split()[0]} ({host})，目标: {arch}")
if sys.version_info < (3, 9):
    raise SystemExit("错误：Python 3.9+ 才能构建。")
PY
# PyInstaller 只能从包含目标架构的 Python 构建。arm64 runner 上的普通 arm64
# Python 无法产出 x86_64，必须换 macos-15-intel（或用 universal2 Python）。
PYBIN="$("$PYTHON" -c 'import sys; print(sys.executable)')"
PY_ARCHS="$(lipo -archs "$PYBIN" 2>/dev/null || true)"
if [[ -n "$PY_ARCHS" && " $PY_ARCHS " != *" $ARCH "* ]]; then
  echo "错误：当前 Python 只有 [${PY_ARCHS}]，不含目标架构 ${ARCH}。" >&2
  echo "      arm64 用 macos-15 runner，x86_64 用 macos-15-intel runner。" >&2
  exit 2
fi

echo "==> 安装构建依赖"
"$PYTHON" -m pip install --upgrade pip
"$PYTHON" -m pip install -r requirements.txt -c constraints-release.txt
"$PYTHON" -m pip install "pyinstaller>=6.0"
"$PYTHON" -c "import webview, PyInstaller, objc; print('    pywebview/PyInstaller/pyobjc OK')"

DIST="$ROOT/dist/macos"
WORK="$ROOT/build/macos-$ARCH"
APP="$DIST/签到领福利.app"
DMG="$DIST/cmcc-auto-signin-macos-$ARCH.dmg"

# 生成 .icns（仓库只有 Windows 的 app.ico；sips 读不了就退回默认图标）
ICON="$ROOT/packaging/macos/AppIcon.icns"
if [[ ! -f "$ICON" && -f "$ROOT/app.ico" ]]; then
  mkdir -p "$WORK"
  if sips -s format icns "$ROOT/app.ico" --out "$WORK/AppIcon.icns" >/dev/null 2>&1; then
    ICON="$WORK/AppIcon.icns"
    echo "==> 已从 app.ico 生成 AppIcon.icns"
  else
    echo "==> app.ico 转 .icns 失败，使用 PyInstaller 默认图标"
  fi
fi

echo "==> PyInstaller 构建（arch=${ARCH}）"
CMCC_MACOS_ARCH="$ARCH" CMCC_MACOS_ICON="$ICON" \
  "$PYTHON" -m PyInstaller --noconfirm --clean \
  --distpath "$DIST" --workpath "$WORK" \
  packaging/macos/签到领福利.spec

if [[ ! -d "$APP" ]]; then
  echo "错误：没有生成 $APP" >&2
  exit 1
fi

echo "==> 架构校验"
APP_BIN="$APP/Contents/MacOS/签到领福利"
APP_ARCHS="$(lipo -archs "$APP_BIN")"
echo "    app: $APP_ARCHS"
if [[ " $APP_ARCHS " != *" $ARCH "* ]]; then
  echo "错误：产物架构 [$APP_ARCHS] 与目标 $ARCH 不符。" >&2
  exit 1
fi

echo "==> ad-hoc 签名"
xattr -cr "$APP" 2>/dev/null || true
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict --verbose=2 "$APP"

echo "==> 生成 DMG"
STAGE="$WORK/dmg"
rm -rf "$STAGE"
mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
rm -f "$DMG" "$DMG.sha256"
hdiutil create -volname "签到领福利" -srcfolder "$STAGE" -ov -format UDZO "$DMG"
# DMG 本身也做 ad-hoc 签名；未公证，Gatekeeper 仍会拦首次打开（见 README）。
codesign --force --sign - "$DMG" 2>/dev/null || true
( cd "$DIST" && shasum -a 256 "$(basename "$DMG")" > "$(basename "$DMG").sha256" )

echo
echo "构建完成："
echo "  app: $APP"
echo "  dmg: $DMG"
echo "  sha: $DMG.sha256"
echo "注意：ad-hoc 签名且未公证，仅在 macOS 上做过构建期校验；功能未经真机验证。"
