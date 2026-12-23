# 发布流程（RELEASING）

> 适用：`.github/workflows/release.yml`、`tools/check_version.py`、
> `docs/release/RELEASE_NOTES_TEMPLATE.md`。
> **这些步骤无法在本地完整验证**：GitHub Actions 的 runner、`docker buildx`
> 多架构构建、macOS 的 `codesign`/`hdiutil`、Linux 的 PyInstaller 产物都只在
> CI 上执行。本地只能跑 `python -m pytest -q` 与 YAML 静态校验。

## 1. 铁律

- **默认不发布 Release。** 推送 tag 或手动触发都只构建并上传 artifact；
  只有手动触发时勾选 `publish=true`，且 `environment: release` 的人工审批通过，
  才会创建 GitHub Release。
- **CI 不跑真实签到，也不含任何真实凭证。** 发布流水线不读取 `configs/`、
  `configs_fj/`、`gui_data/`、`logs/`，不执行 `run_all.py` / `cmcc_*.py` 的签到逻辑。
- **Docker 默认只 build，不 push。** push 需要 `push_docker=true` 且人工审批；
  registry 凭证只从 `secrets.REGISTRY_USERNAME` / `secrets.REGISTRY_TOKEN`
  （GHCR 回退为 `github.actor` / `GITHUB_TOKEN`）读取，不写死在 workflow 里。
- 不修改任何现有打包脚本 / spec 的行为；Windows 继续用仓库根目录的
  `签到领福利.spec`，macOS/Linux 继续用 `packaging/` 下的脚本。
- 最低 Python 3.9：版本校验脚本与 workflow 的 meta 作业都用 3.9 跑。

## 2. 触发方式

| 方式 | 行为 |
|---|---|
| `git push origin v1.5.5` | 构建全部平台产物，上传 artifact；**不创建 Release** |
| Actions → release → Run workflow，填 `tag` | 同上；`tag` 必须是已存在的 tag 或当前 ref 名 |
| 同上，填 `ref`（如 `main`，不勾选发布） | 发版前在指定分支/提交试跑全平台构建，不创建 Release、不推送镜像 |
| 同上，勾选 `publish` | 构建 + 汇总 + **等待 `release` environment 人工审批** → 发布 Release |
| 同上，勾选 `push_docker` | Docker 多架构镜像推送，同样等待 `release` 审批 |

`workflow_dispatch` 不填 `tag` 且未填 `ref`、且当前 ref 不是 `vX.Y.Z` 时，`meta` 作业直接失败，
不会产生半成品发布；填了 `ref` 时若同时勾选 `publish` 或 `push_docker` 也会直接拒绝。

## 3. 作业与产物

| 作业 | Runner | 产物 | 说明 |
|---|---|---|---|
| `meta` | `ubuntu-24.04` | — | 解析 tag，跑 `tools/check_version.py` |
| `build-windows` | `windows-latest` | `cmcc-auto-signin-<tag>-win64.zip` | 沿用 `签到领福利.spec` 与既有便携包白名单 |
| `build-macos` | `macos-15` (arm64)、`macos-15-intel` (x86_64) | `cmcc-auto-signin-macos-<arch>.dmg` + `.sha256` | `packaging/macos/build_macos.sh`，`CMCC_MACOS_ARCH` 传架构，ad-hoc 签名 |
| `build-linux` | `ubuntu-24.04` (x64)、`ubuntu-24.04-arm` (arm64) | `cmcc-console-linux-<arch>.tar.gz` | `packaging/linux/build.sh --arch ...` |
| `build-docker` | `ubuntu-24.04` | 无文件产物 | buildx `linux/amd64,linux/arm64`，`push: false` |
| `summary` | `ubuntu-24.04` | `release-bundle`（全部产物 + `SHA256SUMS.txt` + `RELEASE_BODY.md`） | 再次校验版本、生成校验和并回读校验、渲染说明 |
| `publish-release` | `ubuntu-24.04` | GitHub Release | 仅 `publish=true`，`environment: release` |
| `publish-docker` | `ubuntu-24.04` | registry 镜像 | 仅 `push_docker=true`，`environment: release` |

产物命名统一为 `cmcc-auto-signin-<tag>-<platform>-<arch>` 或
`cmcc-auto-signin-macos-<arch>` / `cmcc-console-linux-<arch>`，由 `summary`
汇总成单一 `SHA256SUMS.txt`。

## 4. 人工确认点

1. **GitHub Environment 审批**（必须先在仓库配置一次）
   - Settings → Environments → 新建 `release`；
   - 勾选 **Required reviewers**，至少 1 人；
   - 需要时限制可部署分支 / tag。
   - `publish-release` 与 `publish-docker` 都绑定该 environment，未审批时作业挂起，
     不会发布任何东西。
2. **手动触发时的两个开关**：`publish` 与 `push_docker` 默认都是 `false`，
   必须显式勾选；tag 推送永远不发布。
3. **发布前检查**（建议在审批界面前完成）：
   - `summary` 作业成功，`SHA256SUMS.txt` 回读校验通过；
   - `RELEASE_BODY.md` 的平台表里 Beta 标记正确；
   - 版本号三处一致（tag / `common.py` VERSION / CHANGELOG）；版本号允许三段 `X.Y.Z` 或四段 `X.Y.Z.W`（如 `1.8.0.1`）。

## 5. 版本发布步骤

1. 改 `common.py` 的 `VERSION = "X.Y.Z"`（或四段 `X.Y.Z.W`）；
2. 在 `CHANGELOG.md` 顶部加 `## vX.Y.Z (YYYY-MM-DD)` 或 `## vX.Y.Z.W (YYYY-MM-DD)` 段落；
3. 本地跑 `python tools/check_version.py --tag vX.Y.Z`（或 `vX.Y.Z.W`）与 `python -m pytest -q`；
4. 提交并推送分支（不要提交 main）；
5. 合并后打 tag 并推送：`git tag vX.Y.Z && git push origin vX.Y.Z`（四段版本同理）；
6. 在 Actions 的 release run 里确认所有构建 artifact 成功；
7. 需要正式发布时，Actions → release → Run workflow：
   - `tag`: `vX.Y.Z`（或 `vX.Y.Z.W`）
   - `publish`: ✅
   - `push_docker`: 按需
8. 在 `release` environment 等待人工审批，通过后才会创建 Release / 推送镜像。

## 6. Beta 平台

`RELEASE_NOTES_TEMPLATE.md` 已明确标注：

- **macOS arm64 / x86_64**：只做了构建期 `lipo`/`codesign` 校验，未在真机双击运行；
- **Linux x64 / arm64**：只做了 `--help` 冒烟，未在真实发行版部署；
- **Docker 多架构**：未在真实容器平台验证。

这些平台在 Release 正文中标记为 **Beta：未真机验证**。真机验证通过前不要移除该标记。

## 7. 本地能验证什么

```bash
python tools/check_version.py --tag v1.5.4   # 版本一致性
python -m pytest -q tests/test_release_workflows.py
python -m pytest -q                          # 全量单测
```

`tests/test_release_workflows.py` 会解析 workflow YAML，检查：

- 触发条件、五平台矩阵（Windows x64、macOS arm64/x86_64、Linux x64/arm64、Docker 多架构）；
- `permissions` 最小化：顶层只读，写权限只出现在绑定 `environment: release` 的发布作业；
- 没有明文凭证；
- 所有 `uses:` 固定到明确主版本（`@vN`）；
- 默认不 push Docker、不发布 Release；
- 汇总作业生成 `SHA256SUMS` 并渲染 Beta 说明模板。

**无法本地验证**：Actions 实际调度、macOS `codesign`/`hdiutil`、Linux PyInstaller
产物启动、buildx 多架构构建、registry 登录与推送、environment 审批行为。
