# macOS 打包（签到领福利.app）

> **未真机验证。** 开发者没有 Mac，本目录的脚本只在代码层面完成，构建与校验依赖
> GitHub Actions 的 macOS runner。CI 通过不代表有人在 Mac 上双击运行过；
> 详细结论与未验证项见 [docs/platform/macos.md](../../docs/platform/macos.md)。

## 产物

| 文件 | 说明 |
|---|---|
| `签到领福利.spec` | macOS 专用 PyInstaller 配置（`.app`，按架构构建） |
| `build_macos.sh` | 构建 + ad-hoc 签名 + DMG + SHA256 |
| `AppIcon.icns`（可选） | 放这里会被用作 app 图标；没有则从 `app.ico` 尝试转换，失败用默认图标 |

运行后得到：

```
dist/macos/签到领福利.app
dist/macos/cmcc-auto-signin-macos-arm64.dmg      # 或 -x86_64
dist/macos/cmcc-auto-signin-macos-arm64.dmg.sha256
```

## 构建

必须在 macOS 上执行（PyInstaller 的 `.app`/`BUNDLE` 仅 macOS 可用）：

```bash
./packaging/macos/build_macos.sh arm64     # Apple Silicon runner（macos-15）
./packaging/macos/build_macos.sh x86_64    # Intel runner（macos-15-intel）
```

脚本会：检查 Python ≥ 3.9 与目标架构 → 安装 `requirements.txt` + `pyinstaller` →
按 spec 构建 → `lipo -archs` 校验架构 → `codesign --force --deep --sign -`（ad-hoc）→
`codesign --verify` → `hdiutil` 生成 DMG → 输出 SHA256。

### 在 GitHub Actions 上构建

没有 Mac 时，在 `macos-15` / `macos-15-intel` runner 上执行同一条命令即可；例如：

```yaml
jobs:
  macos:
    strategy:
      matrix:
        include:
          - { os: macos-15,       arch: arm64 }
          - { os: macos-15-intel, arch: x86_64 }
    runs-on: ${{ matrix.os }}
    steps:
      - uses: actions/checkout@v5
      - uses: actions/setup-python@v6
        with: { python-version: "3.12" }
      - run: chmod +x packaging/macos/build_macos.sh
      - run: ./packaging/macos/build_macos.sh ${{ matrix.arch }}
      - uses: actions/upload-artifact@v4
        with:
          name: macos-${{ matrix.arch }}
          path: dist/macos/*
```

（本仓库的发布 workflow 尚未接入 macOS 作业；上面的片段只是给 CI 维护者的参考，
D01 未修改 `.github/workflows/`。）

## 安装与首次打开

1. 打开 DMG，把「签到领福利.app」拖入「应用程序」。
2. 产物是 **ad-hoc 签名、未公证**，Gatekeeper 会提示「无法验证开发者」：
   右键 app →「打开」→ 再次确认；或 `xattr -dr com.apple.quarantine /Applications/签到领福利.app`。
3. 不要把 app 直接从 DMG 或下载目录里双击运行：macOS 会把它放进随机只读路径
   （App Translocation），虽然本版本已将状态目录移出 app 包，配置目录仍是包内
   （见下文限制），行为不稳定。

## 数据位置

- 运行状态 / 启动日志：`~/Library/Application Support/中国移动自动签到/gui_data/`
  （`gui_data` 通过 `CMCC_DASHBOARD_DATA` 重定向到这里，与 common 的数据目录约定一致）。
- 账号配置：**仍在 app 包内** `签到领福利.app/Contents/MacOS/configs/`，
  受 app 包只读/升级即丢影响，打包版目前不能稳定管理账号（见限制）。

## 已知限制

- **配置目录未迁出 app 包**（B6）：打包版新增/编辑账号不可用，需等 dashboard
  改用 `cmcc_platform.paths.data_dir()`。源码运行（`python app_desktop.py`）不受影响。
- **定时任务**：
  - 打包版找不到可用的系统 Python，注册计划任务会报错；
  - 即使有 Python，plist 的路径/日志也指向 app 包内（B2），translocation 下注册失败；
  - 重复型任务的状态查询有列表解析 bug（B1）。
  以上均属 `scheduler.py` / `dashboard.py`，按分工由 C01/Codex 修复，D01 不改。
- 未做 Apple Developer ID 签名与公证，无法直接分发给普通用户。
- 图标：仓库只有 Windows `app.ico`，`.icns` 由脚本尽力转换；失败则用默认图标。

细节与行号引用见 [docs/platform/macos.md](../../docs/platform/macos.md)。
