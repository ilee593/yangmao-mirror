# CI / 发布流程基线与审计

> 范围：`.github/workflows/tests.yml`、`.github/workflows/release.yml` 及与之关联的版本、产物校验。
> 基线时间：2026-12-05。本文只记录现状、缺口与建议，不涉及业务代码改动。

## 1. 现状

### 1.1 持续集成（`tests.yml`）

- 触发：`push` 到 `main`、`pull_request`、`workflow_dispatch`。
- 作业：
  - `unittest`：矩阵 `os × python-version`，`fail-fast: false`。每次变更前的组合为
    `windows-latest`、`ubuntu-24.04` × Python `3.9`、`3.12`，共 4 格；步骤为
    `checkout@v5` → `setup-python@v6` → `pip install -r requirements.txt` →
    `python -m unittest discover -s tests -v`。
  - `lint`：`ubuntu-24.04` + Python 3.12，`ruff check .`（规则见 `pyproject.toml`）。
  - `js-lint`：`ubuntu-24.04` + Node 22，`npm ci` → `npm run lint:js` → `npm run test:js`。
- 没有缓存、并发取消、超时限制；`uses` 全部使用浮动大版本标签（`v5`/`v6`/`v4`）。

### 1.2 发布（`release.yml`）

- 触发：推送 `v*` 标签，或 `workflow_dispatch` 传入 `tag`；`permissions: contents: write`。
- 单一作业 `release-win64`，`windows-latest` + PowerShell：
  1. 安装 `requirements.txt`、`pywebview`、`pyinstaller`；
  2. 跑一遍单元测试；
  3. PyInstaller 按 `签到领福利.spec` 产出 `dist/签到领福利.exe`；
  4. 解析标签（`workflow_dispatch` 输入优先，否则 `github.ref_name`）；
  5. 白名单方式打便携压缩包 `cmcc-auto-signin-<tag>-win64.zip`（脚本、配置模板、文档、静态资源；排除 `configs/`、`gui_data/`、`logs/`、`tests/`）；
  6. 生成 `SHA256SUMS.txt`（zip 与 exe 两个 SHA256）；
  7. 从 `CHANGELOG.md` 截取对应 `## vX.Y.Z` 段落作为 Release 正文，找不到则回退为
     `版本 $tag（详见 CHANGELOG.md）`；
  8. 用 `softprops/action-gh-release@v3` 发布 zip 与校验文件。

### 1.3 安全边界

单元测试全部使用临时目录与假响应，不读取 `configs/`、不发出任何真实请求，因此**凭证不会进入 CI**
（README 的「不要用 GitHub Actions 跑」指的是签到任务本身，而非这套测试）。发布流程目前也不注入任何
真实账号、令牌或凭证。后续任何新增作业都必须保持这条边界：不得在 CI 中使用真实中国移动账号或凭证。

## 2. 缺口

### G1 — 平台构建缺失

- 发布只产出 Windows x64 的便携 exe；**没有 macOS**（arm64/x86_64）、**没有 Linux**（x64/arm64）
  可执行文件，也**没有 Docker 镜像**。
- 本次扩展后的测试矩阵已覆盖 5 个平台，但发布侧仍是单一 Windows 作业，测试覆盖与交付矩阵不对称。
- 没有跨平台的产物命名规范，无法把多架构产物汇总到同一个 `SHA256SUMS.txt`。
- `签到领福利.spec` 为 Windows 打包配置，其他平台需独立构建方案（PyInstaller 分平台 spec 或 Nuitka）。

### G2 — SHA256 与产物完整性

- `SHA256SUMS.txt` 已生成，但**只在 Windows 作业里生成**、只覆盖 zip 和 exe；**没有任何步骤回读并校验**，
  也没有覆盖源码归档。
- 没有签名（cosign / GPG）与 provenance/SLSA，用户无法验证产物确实来自该次 CI。
- 校验文件随 Release 发布，但 README/Release 正文没有给出可复制的验证命令。

### G3 — 版本一致性检查缺失

版本散落在多处且无人校对：

- git tag（`v1.5.4`）；
- `common.py` 的 `VERSION = "1.5.4"`（控制台版本显示来源）；
- `CHANGELOG.md` 的 `## v1.5.4 (2026-12-03)`；
- `workflow_dispatch` 的 `tag` 输入可为任意字符串。

现状风险：tag 与代码版本不一致、tag 在 CHANGELOG 中没有对应段落时，发布不会失败，只会静默回退成
通用说明文本，从而发出「版本号对不上、说明为空」的 Release。没有 `vX.Y.Z` 格式校验，也没有
`tag == v$VERSION` 的门禁。

### G4 — 运行健壮性与供应链

- Python 3.9 已于 2025-10 EOL。`setup-python` 在 macOS arm64 上只提供到 3.9.12/3.9.13，其他架构到
  3.9.25；写 `"3.9"` 虽然能解析，但不同架构落到的补丁版本不同，环境并非严格一致。
- arm64 公共 runner 仅对 public 仓库免费；仓库转私有后 `ubuntu-24.04-arm` 会失败。
- `macos-15-intel` 是 GitHub 最后一个 x86_64 macOS 镜像，2027-08 后该腿必须下线。
- actions 未固定到 commit SHA；workflow 级 `permissions` 未显式收敛；无 `concurrency` 取消被取代的旧 run；
  无 `timeout-minutes`；pip/npm 未启用缓存。
- 发布前没有「测试产物」环节：只跑了源码单测，没有对打出的 exe/压缩包做冒烟验证。

## 3. 建议（按优先级）

**P0-1 版本一致性门禁。** 新增 `check-version` 作业，在 PR、标签推送与手动触发时校验：tag 匹配
`^v\d+\.\d+\.\d+$`；tag 等于 `v$(从 common.py 读取 VERSION)`；`CHANGELOG.md` 存在对应
`## vX.Y.Z` 段落；不一致直接 fail，并将其设为分支保护必需检查。

**P0-2 校验和加固。** 每个平台产物都生成校验和，汇总为单一 `SHA256SUMS.txt`；发布前增加回读校验步骤；
用 GitHub OIDC 的 keyless `cosign sign-blob` 对校验文件签名（不引入任何长期凭证或真实账号）；
在 Release 正文与 README 中给出验证命令。

**P1-1 扩展发布矩阵。** 增加 `macos-15`（arm64）、`macos-15-intel`、`ubuntu-24.04`（x64）、
`ubuntu-24.04-arm` 四个构建作业，产物命名统一为 `cmcc-auto-signin-<tag>-<platform>-<arch>`；
用 `actions/upload-artifact` 汇聚后由一个独立发布作业统一发版。

**P1-2 Docker 镜像。** 用 buildx + QEMU 构建 `linux/amd64`、`linux/arm64` 多架构镜像推送到 GHCR；
非 root 运行、带健康检查，镜像内不得打包 `configs/`、`gui_data/` 或任何凭证。

**P1-3 供应链与效率。** actions 固定到完整 commit SHA；workflow 级设 `permissions: contents: read`，
仅发布作业提升到 `write`；增加 `concurrency` 与 `timeout-minutes`；启用 pip/npm 缓存。

**P2。** 引入 staging 标签的 dry-run 发布、SBOM、下载链接定期巡检；在 README 记录最低 Python 版本
与各平台产物对应关系。

## 4. 本次变更对应关系

- `tests.yml` 单测矩阵由 4 格扩为 10 格（5 OS × 2 Python）：保留 `windows-latest`、`ubuntu-24.04`、
  Python `3.9`/`3.12`；新增 `ubuntu-24.04-arm`、`macos-15`、`macos-15-intel`。
- 原定的 `macos-14` 与 `macos-13` 标签均已退役（分别为 2026-11-02、2025-12-04），改用 GitHub 官方
  替代标签 `macos-15`（arm64）与 `macos-15-intel`（x86_64）；详见 workflow 内注释。
- 新增桌面入口导入自检，跳过无头 Linux，避免 pywebview 在无 GUI 栈环境导致失败；`lint`、`js-lint`
  作业保持不变。
- 本次未改动任何业务代码，未引入真实账号或凭证；G1–G3 的缺口留待上述建议逐项落地。
