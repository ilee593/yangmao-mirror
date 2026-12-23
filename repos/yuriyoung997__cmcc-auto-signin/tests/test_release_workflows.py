# -*- coding: utf-8 -*-
"""发布流水线的静态校验（不需要 GitHub Actions 也能跑）。

覆盖：
  · YAML 可解析，触发条件与 job 结构正确；
  · 平台矩阵：Windows x64、macOS arm64/x86_64、Linux x64/arm64、Docker 多架构；
  · permissions 最小化，写权限只出现在带 environment: release 的发布作业；
  · 没有明文凭证，registry 凭证只来自 secrets；
  · 所有 action 固定到明确主版本（@vN）；
  · 默认只产出 artifact：build 不 push、publish 需显式 input + environment；
  · 汇总作业生成 SHA256SUMS、渲染 Beta 说明；
  · tools/check_version.py 的版本一致性逻辑。

真正跑 Actions、codesign、buildx、environment 审批无法在本地验证。
"""
import importlib.util
import re
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
TEMPLATE = ROOT / "docs" / "release" / "RELEASE_NOTES_TEMPLATE.md"
RELEASING = ROOT / "docs" / "release" / "RELEASING.md"
VERSION_SCRIPT = ROOT / "tools" / "check_version.py"

ACTION_REF = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@v\d+$")
SECRET_LITERALS = (
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"gho_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)


def load_workflow():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def trigger_block(doc):
    # PyYAML 按 YAML 1.1 把裸 on 解析成布尔 True。
    return doc.get("on", doc.get(True))


def jobs(doc):
    return doc["jobs"]


def steps(job):
    return job.get("steps", [])


def step_by_name(job, name):
    for step in steps(job):
        if step.get("name") == name:
            return step
    raise AssertionError(f"未找到步骤：{name}")


def run_text(job):
    return "\n".join(str(step.get("run", "")) for step in steps(job))


def load_version_module():
    spec = importlib.util.spec_from_file_location("check_version", VERSION_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WorkflowStructureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = load_workflow()
        cls.on = trigger_block(cls.doc)
        cls.jobs = jobs(cls.doc)

    def test_triggers_are_tag_push_and_manual(self):
        self.assertEqual(self.on["push"]["tags"], ["v*"])
        inputs = self.on["workflow_dispatch"]["inputs"]
        self.assertIn("tag", inputs)
        self.assertIn("ref", inputs)
        self.assertEqual(inputs["ref"]["default"], "")
        self.assertIn("publish", inputs)
        self.assertIn("push_docker", inputs)
        self.assertIn("registry", inputs)
        self.assertEqual(inputs["publish"]["type"], "boolean")
        self.assertFalse(inputs["publish"]["default"])
        self.assertEqual(inputs["push_docker"]["type"], "boolean")
        self.assertFalse(inputs["push_docker"]["default"])

    def test_expected_jobs_exist(self):
        for name in (
            "meta",
            "build-windows",
            "build-macos",
            "build-linux",
            "build-docker",
            "summary",
            "publish-release",
            "publish-docker",
        ):
            self.assertIn(name, self.jobs)

    def test_summary_depends_on_all_file_builds(self):
        needs = self.jobs["summary"]["needs"]
        for name in ("meta", "build-windows", "build-macos", "build-linux"):
            self.assertIn(name, needs)

    def test_publish_jobs_are_manually_gated(self):
        self.assertIn("inputs.publish", self.jobs["publish-release"]["if"])
        self.assertIn("inputs.push_docker", self.jobs["publish-docker"]["if"])
        self.assertEqual(self.jobs["publish-release"]["environment"], "release")
        self.assertEqual(self.jobs["publish-docker"]["environment"], "release")
        meta_text = run_text(self.jobs["meta"])
        self.assertIn("INPUT_REF", meta_text)
        self.assertIn("INPUT_PUBLISH", meta_text)
        self.assertIn("INPUT_PUSH_DOCKER", meta_text)


class PermissionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = load_workflow()
        cls.jobs = jobs(cls.doc)

    def test_top_level_is_read_only(self):
        self.assertEqual(self.doc["permissions"], {"contents": "read"})

    def test_write_permissions_only_on_release_jobs(self):
        writers = {}
        for name, job in self.jobs.items():
            perms = job.get("permissions") or {}
            granted = {key: value for key, value in perms.items() if value == "write"}
            if granted:
                writers[name] = granted
        self.assertEqual(set(writers), {"publish-release", "publish-docker"})
        for name in writers:
            self.assertEqual(self.jobs[name].get("environment"), "release",
                             f"{name} 有写权限却没有 environment: release 人工审批")
        self.assertEqual(writers["publish-release"], {"contents": "write"})
        self.assertEqual(writers["publish-docker"], {"packages": "write"})

    def test_build_docker_cannot_push_packages(self):
        self.assertNotIn("permissions", self.jobs["build-docker"])


class ActionsPinningTest(unittest.TestCase):
    def test_all_actions_use_explicit_major_version(self):
        refs = [
            step["uses"]
            for job in jobs(load_workflow()).values()
            for step in steps(job)
            if "uses" in step
        ]
        self.assertTrue(refs)
        for ref in refs:
            self.assertRegex(ref, ACTION_REF, f"action 未固定到明确主版本：{ref}")


class PlatformMatrixTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.jobs = jobs(load_workflow())

    @staticmethod
    def matrix_pairs(job):
        include = job["strategy"]["matrix"]["include"]
        return {(item["runner"], item["arch"]) for item in include}

    def test_windows_uses_existing_spec(self):
        job = self.jobs["build-windows"]
        self.assertEqual(job["runs-on"], "windows-latest")
        text = run_text(job)
        self.assertIn("签到领福利.spec", text)
        self.assertIn("PyInstaller", text)
        for required in ("cmcc_platform", "webauth.py", "features.py", "headless.py"):
            self.assertIn(required, text)

    def test_macos_both_arches(self):
        job = self.jobs["build-macos"]
        self.assertEqual(
            self.matrix_pairs(job),
            {("macos-15", "arm64"), ("macos-15-intel", "x86_64")},
        )
        build = step_by_name(job, "Build .app and DMG")
        self.assertEqual(build["run"], "./packaging/macos/build_macos.sh")
        self.assertEqual(build["env"]["CMCC_MACOS_ARCH"], "${{ matrix.arch }}")

    def test_linux_both_arches(self):
        job = self.jobs["build-linux"]
        self.assertEqual(
            self.matrix_pairs(job),
            {("ubuntu-24.04", "x64"), ("ubuntu-24.04-arm", "arm64")},
        )
        self.assertIn("./packaging/linux/build.sh --arch ${{ matrix.arch }}", run_text(job))

    def test_docker_is_multiarch(self):
        build = step_by_name(self.jobs["build-docker"], "Build multi-arch image (no push)")
        self.assertEqual(build["with"]["platforms"], "linux/amd64,linux/arm64")
        self.assertFalse(build["with"]["push"])


class ArtifactAndSummaryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.jobs = jobs(load_workflow())

    def test_each_platform_uploads_artifact(self):
        for name in ("build-windows", "build-macos", "build-linux"):
            uploads = [s for s in steps(self.jobs[name]) if s.get("uses") == "actions/upload-artifact@v4"]
            self.assertTrue(uploads, f"{name} 缺少 upload-artifact")
            self.assertEqual(uploads[0]["with"]["if-no-files-found"], "error")

    def test_summary_builds_checksums_and_notes(self):
        text = run_text(self.jobs["summary"])
        self.assertIn("SHA256SUMS.txt", text)
        self.assertIn("sha256sum -c", text)          # 生成后回读校验
        render = step_by_name(self.jobs["summary"], "Render release notes")
        self.assertEqual(render["env"]["TEMPLATE"], "docs/release/RELEASE_NOTES_TEMPLATE.md")
        self.assertIn("RELEASE_BODY.md", text)
        self.assertIn("check_version.py", text)

    def test_summary_uploads_single_bundle(self):
        uploads = [
            s for s in steps(self.jobs["summary"])
            if s.get("uses") == "actions/upload-artifact@v4"
        ]
        self.assertEqual(len(uploads), 1)
        self.assertEqual(uploads[0]["with"]["name"], "release-bundle")

    def test_release_publish_uses_rendered_body(self):
        publish = step_by_name(self.jobs["publish-release"], "Publish GitHub Release")
        self.assertEqual(publish["uses"], "softprops/action-gh-release@v3")
        self.assertEqual(publish["with"]["body_path"], "release/RELEASE_BODY.md")

    def test_version_check_runs_in_meta_and_summary(self):
        self.assertIn("tools/check_version.py", run_text(self.jobs["meta"]))
        self.assertIn("tools/check_version.py", run_text(self.jobs["summary"]))

    def test_release_notes_mark_beta_platforms(self):
        template = TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("{{TAG}}", template)
        self.assertIn("{{CHANGELOG}}", template)
        self.assertIn("{{SHA256SUMS}}", template)
        beta_lines = [line for line in template.splitlines() if "Beta" in line]
        joined = "\n".join(beta_lines)
        for platform in ("macOS", "Linux", "Docker"):
            self.assertIn(platform, joined, f"{platform} 未标注 Beta")
        self.assertTrue(RELEASING.is_file())

    def test_releasing_doc_mentions_manual_gate(self):
        text = RELEASING.read_text(encoding="utf-8")
        self.assertIn("environment: release", text)
        self.assertIn("publish", text)
        self.assertIn("push_docker", text)


class SecurityBoundaryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = load_workflow()
        cls.raw = WORKFLOW.read_text(encoding="utf-8")
        cls.jobs = jobs(cls.doc)

    def test_no_plaintext_secret_literals(self):
        for pattern in SECRET_LITERALS:
            self.assertIsNone(pattern.search(self.raw),
                              f"workflow 含疑似明文凭证：{pattern.pattern}")

    def test_password_values_come_from_secrets(self):
        for job_name, job in self.jobs.items():
            for step in steps(job):
                values = step.get("with") or {}
                for key in ("password", "token", "registry_password"):
                    if key in values:
                        value = str(values[key])
                        self.assertTrue(value.startswith("${{"),
                                        f"{job_name}/{step.get('name')} 的 {key} 不是表达式")

    def test_docker_login_reads_credentials_from_secrets(self):
        text = run_text(self.jobs["publish-docker"])
        login = step_by_name(self.jobs["publish-docker"], "Log in to registry")
        self.assertIn("secrets.", login["with"]["password"])
        self.assertIn("secrets.", login["with"]["username"])
        # registry 坐标来自 input / repo，而不是硬编码凭证
        self.assertEqual(login["with"]["registry"], "${{ inputs.registry }}")
        self.assertNotIn("ghcr.io", text)

    def test_no_real_signin_execution(self):
        # 允许把 run_all.py 当文件名复制，但不能在任何步骤里真正执行任务脚本。
        execute = re.compile(
            r"(^|\s)(python[0-9.]*\s+|\./|bash\s+)?(run_all|run_hidden|cmcc_[a-z_]+)\.py\b"
        )
        for job_name, job in self.jobs.items():
            for step in steps(job):
                command = step.get("run")
                if not command:
                    continue
                for line in str(command).splitlines():
                    stripped = line.strip()
                    if stripped.startswith("#"):
                        continue
                    if stripped.startswith(("python -m PyInstaller", "python -m pip", "python tools/")):
                        continue
                    self.assertIsNone(
                        execute.search(stripped),
                        f"{job_name}/{step.get('name')} 疑似执行签到脚本：{stripped}",
                    )


class VersionScriptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_version_module()

    def _repo(self, version="1.5.4", changelog=True):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "common.py").write_text(f'VERSION = "{version}"\n', encoding="utf-8")
        body = f"# 更新日志\n\n## v{version} (2026-01-01)\n\n- 测试\n\n## v0.0.1 (2025-01-01)\n\n- 旧\n"
        if not changelog:
            body = "# 更新日志\n\n## v0.0.1 (2025-01-01)\n"
        (root / "CHANGELOG.md").write_text(body, encoding="utf-8")
        return root

    def test_parse_tag_accepts_strict_versions(self):
        self.assertEqual(self.mod.parse_tag("v1.5.4"), "1.5.4")
        self.assertEqual(self.mod.parse_tag(" v10.0.12 "), "10.0.12")
        self.assertEqual(self.mod.parse_tag("v1.8.0.1"), "1.8.0.1")

    def test_parse_tag_rejects_other_forms(self):
        for bad in ("1.5.4", "v1.5", "v1.5.4-beta", "release-1.5.4", "v1.5.4.1.2"):
            with self.assertRaises(self.mod.VersionError, msg=bad):
                self.mod.parse_tag(bad)

    def test_consistent_repo_passes(self):
        self.assertEqual(self.mod.collect_errors(self._repo(), "v1.5.4"), [])

    def test_version_mismatch_fails(self):
        errors = self.mod.collect_errors(self._repo(version="1.5.3"), "v1.5.4")
        self.assertTrue(any("不一致" in error for error in errors), errors)

    def test_missing_changelog_section_fails(self):
        errors = self.mod.collect_errors(self._repo(changelog=False), "v1.5.4")
        self.assertTrue(any("CHANGELOG" in error for error in errors), errors)

    def test_current_repo_is_consistent_with_its_own_version(self):
        version = self.mod.read_runtime_version(ROOT)
        self.assertEqual(self.mod.collect_errors(ROOT, "v" + version), [])


class TestReleaseConstraints(unittest.TestCase):
    """发布产物的依赖安装必须走 constraints-release.txt，保证可复现。"""

    INSTALL = re.compile(r"pip install[^\n]*-r requirements\.txt[^\n]*")
    FILES = [
        WORKFLOW,
        ROOT / "Dockerfile",
        ROOT / "packaging" / "macos" / "build_macos.sh",
        ROOT / "packaging" / "linux" / "build.sh",
    ]

    def test_constraints_file_pins_exact_versions(self):
        text = (ROOT / "constraints-release.txt").read_text(encoding="utf-8")
        pins = [ln.strip() for ln in text.splitlines()
                if ln.strip() and not ln.strip().startswith("#")]
        self.assertTrue(pins)
        for ln in pins:
            self.assertRegex(ln, r"^[A-Za-z0-9_.-]+==[\w.]+$")

    def test_every_release_install_uses_constraints(self):
        found = 0
        for path in self.FILES:
            for cmd in self.INSTALL.findall(path.read_text(encoding="utf-8")):
                found += 1
                self.assertIn("-c constraints-release.txt", cmd, f"{path.name}: {cmd}")
        self.assertGreaterEqual(found, 4)  # release.yml×2、Dockerfile、macOS


if __name__ == "__main__":
    unittest.main()
