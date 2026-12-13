# Linux 打包（无头版）

产出 `cmcc-console-linux-<arch>.tar.gz`：PyInstaller **onedir** 目录 + 启动二进制，
不包含 pywebview，不需要图形界面，默认只监听 `127.0.0.1`。
远程访问复用 `dashboard.py` 的 token/白名单机制（见下文与 `docs/platform/linux.md`）。

## 构建

要求：Linux（x86_64 或 aarch64）、Python 3.9+、pip、能访问 PyPI（装 PyInstaller）。

```bash
# 当前架构
./packaging/linux/build.sh

# 指定解释器
PYTHON=python3.11 ./packaging/linux/build.sh

# arm64 需要在 arm64 机器/容器里构建（PyInstaller 不支持交叉编译）
./packaging/linux/build.sh --arch arm64
```

产物：

```
dist/linux/cmcc-console/                       # PyInstaller onedir 原始目录
dist/linux/cmcc-console-linux-x64/             # 可直接分发的目录
dist/linux/cmcc-console-linux-x64.tar.gz
```

压缩包内包含：`cmcc-console` 二进制与 `_internal/`、`static/`、项目全部 `.py`
（磁盘优先加载 + `--run-script` 需要）、配置样例、`README-LINUX.md`、
systemd/desktop 示例。

构建脚本最后会执行 `cmcc-console --help` 做冒烟检查。

## 安装与运行

```bash
tar xzf cmcc-console-linux-x64.tar.gz
mv cmcc-console-linux-x64 ~/.local/opt/cmcc-console
~/.local/opt/cmcc-console/cmcc-console --port 8765
```

浏览器打开 `http://127.0.0.1:8765`。远程机器推荐 SSH 端口转发：

```bash
ssh -L 8765:127.0.0.1:8765 用户@服务器
```

需要直接对外监听时，必须同时提供 token 与可信 Host/Origin（与 `dashboard.py` 一致）：

```bash
export CMCC_DASH_TOKEN="$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))')"
~/.local/opt/cmcc-console/cmcc-console --host 0.0.0.0 --port 8765 \
  --trusted-authority nas.example:8765
```

安装到 `/opt/cmcc-console` 也可以：状态和日志会写到 XDG 数据目录，
安装目录保持只读即可（见下）。

## 常驻（systemd 用户服务）

```bash
mkdir -p ~/.config/systemd/user
cp ~/.local/opt/cmcc-console/share/systemd/user/cmcc-console.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now cmcc-console.service
systemctl --user status cmcc-console.service
```

开机即用（不依赖登录会话）需要开启 linger：

```bash
loginctl enable-linger "$USER"
loginctl show-user "$USER" -p Linger     # 应为 yes
```

改过 service 里的路径后要重新 `daemon-reload`。卸载：

```bash
systemctl --user disable --now cmcc-console.service
rm ~/.config/systemd/user/cmcc-console.service
```

## 桌面快捷方式

`share/applications/cmcc-console.desktop` 是示例，`Exec` 里的路径按实际位置修改后：

```bash
cp ~/.local/opt/cmcc-console/share/applications/cmcc-console.desktop ~/.local/share/applications/
update-desktop-database ~/.local/share/applications 2>/dev/null || true
```

已有常驻服务时再点图标会因端口占用退出，脚本里的 `|| xdg-open` 会打开已在运行的页面。

## 数据与日志

| 内容 | 位置 |
|---|---|
| 账号配置、统计数据、控制台日志 | `${XDG_DATA_HOME:-~/.local/share}/中国移动自动签到/`（控制台数据在其下 `gui_data/`） |
| 覆盖数据目录 | `CMCC_DATA_DIR=/path` 或 `--data-dir /path` |
| 定时任务日志 | 程序目录下 `logs/`（`run_all.py` 等脚本自身写入） |

源码目录里若已存在 `gui_data/`、`configs/` 等旧目录，会优先沿用旧布局，不迁移。

## 已知限制

- 远程绑定必须配置 token 与可信 Host/Origin，否则拒绝启动；token 不支持命令行参数。
- 打包版里控制台的「注册定时任务」依赖系统里有 `python` 可执行文件；
  只有 `python3` 的发行版会提示找不到 Python。用源码运行控制台可规避。
- systemd 定时任务（`cmcc.morning` 等）由控制台创建，首次使用请先阅读
  `docs/platform/linux.md` 的审查结论。

## 验证状态

本目录的构建脚本、spec、service/desktop 示例尚未在 Linux 真机执行过，
详见 `docs/platform/linux.md` 的「未真机验证」清单。
