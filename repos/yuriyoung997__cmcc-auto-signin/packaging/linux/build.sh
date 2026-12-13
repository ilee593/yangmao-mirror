#!/usr/bin/env bash
# Linux 无头版打包：PyInstaller onedir + tar.gz
#
#   ./packaging/linux/build.sh                 # 按当前机器架构打包
#   ./packaging/linux/build.sh --arch arm64    # 在 arm64 机器上打 arm64 包
#   PYTHON=python3.11 ./packaging/linux/build.sh
#
# PyInstaller 不能交叉编译：x64 包必须在 x64 机器/容器里构建，arm64 同理。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SPEC="$ROOT/packaging/linux/cmcc-console.spec"
ARCH=""
PYTHON="${PYTHON:-python3}"
INSTALL_DEPS=1

usage() {
    sed -n '2,9p' "$0"
}

while [ $# -gt 0 ]; do
    case "$1" in
        --arch) ARCH="${2:-}"; shift 2 ;;
        --arch=*) ARCH="${1#*=}"; shift ;;
        --python) PYTHON="${2:-}"; shift 2 ;;
        --no-install) INSTALL_DEPS=0; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "未知参数：$1" >&2; usage; exit 2 ;;
    esac
done

host_arch() {
    case "$(uname -m)" in
        x86_64|amd64) echo x64 ;;
        aarch64|arm64) echo arm64 ;;
        *) echo "unsupported" ;;
    esac
}

HOST="$(host_arch)"
[ -n "$ARCH" ] || ARCH="$HOST"
case "$ARCH" in
    amd64) ARCH=x64 ;;
    aarch64) ARCH=arm64 ;;
esac

if [ "$HOST" = "unsupported" ]; then
    echo "不支持的 CPU 架构：$(uname -m)（仅支持 x86_64 / aarch64）" >&2
    exit 1
fi
if [ "$ARCH" != "$HOST" ]; then
    cat >&2 <<EOF
目标架构 $ARCH 与当前机器 $HOST 不一致。
PyInstaller 不是交叉编译器：请在 $ARCH 机器或对应架构的容器里执行，
例如：docker run --rm -v "\$PWD:/src" -w /src arm64v8/python:3.12-slim ./packaging/linux/build.sh
EOF
    exit 1
fi
if [ "$(uname -s)" != "Linux" ]; then
    echo "该脚本只能在 Linux 上运行（当前：$(uname -s)）。" >&2
    exit 1
fi
if ! command -v "$PYTHON" >/dev/null 2>&1; then
    echo "找不到 Python：$PYTHON" >&2
    exit 1
fi

echo "==> 项目目录：$ROOT"
echo "==> 架构：$ARCH    Python：$($PYTHON -c 'import sys; print(sys.version.split()[0], sys.executable)')"

if ! "$PYTHON" -c "import PyInstaller" >/dev/null 2>&1; then
    if [ "$INSTALL_DEPS" -eq 0 ]; then
        echo "缺少 PyInstaller，且指定了 --no-install。" >&2
        exit 1
    fi
    echo "==> 安装打包依赖 PyInstaller ..."
    "$PYTHON" -m pip install --upgrade pyinstaller
fi

"$PYTHON" - <<'PY'
import sys
missing = []
for name in ("requests", "Crypto"):
    try:
        __import__(name)
    except ImportError:
        missing.append(name)
if missing:
    sys.exit("缺少运行依赖 %s，请先 pip install -r requirements.txt -c constraints-release.txt" % ", ".join(missing))
PY

rm -rf "$ROOT/build/linux" "$ROOT/dist/linux"
echo "==> PyInstaller 构建（onedir）..."
"$PYTHON" -m PyInstaller --noconfirm --clean \
    --distpath "$ROOT/dist/linux" \
    --workpath "$ROOT/build/linux" \
    "$SPEC"

APP="$ROOT/dist/linux/cmcc-console"
if [ ! -x "$APP/cmcc-console" ]; then
    echo "构建产物缺失：$APP/cmcc-console" >&2
    exit 1
fi

echo "==> 冒烟检查 --help ..."
"$APP/cmcc-console" --help >/dev/null

STAGE_NAME="cmcc-console-linux-$ARCH"
STAGE="$ROOT/dist/linux/$STAGE_NAME"
mkdir -p "$STAGE"
cp -a "$APP/." "$STAGE/"

# 任务脚本按磁盘优先加载（disk_imports）。打包版按钮执行脚本也走
# `cmcc-console --run-script xxx.py`，所以这些 .py 必须和二进制放在一起。
cp "$ROOT"/*.py "$STAGE/"
mkdir -p "$STAGE/cmcc_platform"
cp "$ROOT"/cmcc_platform/*.py "$STAGE/cmcc_platform/"
cp "$ROOT/config.example.json" "$ROOT/config_fj.example.json" "$STAGE/"
cp "$ROOT/app.ico" "$ROOT/LICENSE" "$STAGE/"
cp "$ROOT/packaging/linux/README.md" "$STAGE/README-LINUX.md"
mkdir -p "$STAGE/share/systemd/user" "$STAGE/share/applications"
cp "$ROOT/packaging/linux/cmcc-console.service" "$STAGE/share/systemd/user/"
cp "$ROOT/packaging/linux/cmcc-console.desktop" "$STAGE/share/applications/"

TARBALL="$ROOT/dist/linux/$STAGE_NAME.tar.gz"
echo "==> 打包 $TARBALL ..."
tar -C "$ROOT/dist/linux" -czf "$TARBALL" "$STAGE_NAME"

echo
echo "完成："
echo "  目录：$STAGE"
echo "  压缩包：$TARBALL"
if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$TARBALL"
fi
echo
echo "解压后直接运行：$STAGE_NAME/cmcc-console --port 8765"
