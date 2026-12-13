# 中国移动自动签到 {{TAG}}

{{CHANGELOG}}

## 下载

| 平台 | 架构 | 文件 | 状态 |
|---|---|---|---|
| Windows | x64 | `cmcc-auto-signin-{{TAG}}-win64.zip` | 正式（Windows 上可运行） |
| macOS | arm64 | `cmcc-auto-signin-macos-arm64.dmg` | **Beta：未真机验证** |
| macOS | x86_64 | `cmcc-auto-signin-macos-x86_64.dmg` | **Beta：未真机验证** |
| Linux | x64 | `cmcc-console-linux-x64.tar.gz` | **Beta：未真机验证** |
| Linux | arm64 | `cmcc-console-linux-arm64.tar.gz` | **Beta：未真机验证** |
| Docker | amd64 / arm64 | 多架构镜像（仅在推送时提供） | **Beta：未真机验证** |

macOS 与 Linux 产物只经过构建期检查（`lipo`/`codesign`/`--help` 冒烟），
尚未在真机上双击或部署运行；Docker 多架构镜像也未在真实容器平台验证。
请把它们当作 Beta：发现问题时附上平台、架构与日志再反馈。

## 校验

```bash
# Linux / macOS
sha256sum -c SHA256SUMS.txt        # Linux
shasum -a 256 -c SHA256SUMS.txt    # macOS

# Windows（PowerShell）
Get-FileHash <文件> -Algorithm SHA256
```

校验和清单：

```text
{{SHA256SUMS}}
```

## 使用说明

### Windows 便携版

- 解压 `cmcc-auto-signin-{{TAG}}-win64.zip`，双击 **`签到领福利.exe`** 启动控制台（无需安装 Python）。
- **不要**把 exe 单独移出解压目录：它通过 `--run-script` 执行同目录下的 `cmcc_*.py`，完整目录结构才能运行。
- 仅配置 Windows 计划任务（`run_*.bat`）时才需要系统 Python 3.9+。
- PyInstaller 产物偶发被杀毒软件误报；如介意，可从源码运行 `run_gui.bat`。

### macOS（Beta）

- 打开 DMG，把 `签到领福利.app` 拖入「应用程序」。
- 产物为 **ad-hoc 签名、未公证**：首次打开会被 Gatekeeper 拦截，需在「系统设置 → 隐私与安全性」中允许，或右键 → 打开。
- 首次启动后数据写入 `~/Library/Application Support/中国移动自动签到/`。

### Linux（Beta）

```bash
tar -xzf cmcc-console-linux-<arch>.tar.gz
cd cmcc-console-linux-<arch>
./cmcc-console --port 8765
```

### Docker

镜像仅在维护者显式触发推送时才会出现在 registry；默认发布流程只做 build 验证、不推送。
拉取后仍需自行提供 `CMCC_DASH_TOKEN`（或挂载 token 文件），镜像内不含任何账号或凭证。

## 注意

- CI 只构建与校验产物，**不运行任何真实签到任务**，也不包含真实账号或凭证。
- 版本号与 git tag、`common.py` 的 `VERSION`、`CHANGELOG.md` 段落由
  `tools/check_version.py` 强制对齐。
