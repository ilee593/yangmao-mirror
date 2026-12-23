#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""校验发布标签与仓库内版本号、CHANGELOG 是否一致。

版本源（按优先级，全部必须一致）：
  · git tag / workflow_dispatch 传入的 tag：``vX.Y.Z`` 或 ``vX.Y.Z.W``
  · ``common.py`` 的 ``VERSION = "X.Y.Z"`` 或 ``"X.Y.Z.W"``（控制台显示与更新检查用的版本）
  · ``CHANGELOG.md`` 中存在的 ``## vX.Y.Z`` / ``## vX.Y.Z.W`` 段落

用法：
    python tools/check_version.py --tag v1.5.4
    python tools/check_version.py --tag v1.5.4 --repo-root .

失败时返回非 0，并逐条打印原因。只用标准库，兼容 Python 3.9+。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import List, Optional

TAG_RE = re.compile(r"^v(\d+\.\d+\.\d+(?:\.\d+)?)$")
VERSION_RE = re.compile(r"""^VERSION\s*=\s*["']([^"']+)["']""", re.MULTILINE)


class VersionError(Exception):
    """版本不一致或格式错误。"""


def repo_root_default() -> Path:
    """tools/check_version.py → 仓库根目录。"""
    return Path(__file__).resolve().parents[1]


def read_runtime_version(root: Path) -> str:
    """从 common.py 读取 VERSION（不 import，避免拉进运行依赖）。"""
    path = root / "common.py"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise VersionError(f"无法读取 {path}: {exc}") from exc
    match = VERSION_RE.search(text)
    if not match:
        raise VersionError(f"{path} 中找不到 VERSION = \"X.Y.Z[.W]\"")
    return match.group(1)


def parse_tag(tag: str) -> str:
    """校验 tag 形如 vX.Y.Z 或 vX.Y.Z.W，返回去掉 v 的版本号。"""
    value = (tag or "").strip()
    match = TAG_RE.match(value)
    if not match:
        raise VersionError(f"tag 必须是 vX.Y.Z 或 vX.Y.Z.W 形式，收到：{value!r}")
    return match.group(1)


def changelog_has_version(root: Path, version: str) -> bool:
    """CHANGELOG.md 中是否有 ``## v<version>`` 段落。"""
    path = root / "CHANGELOG.md"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise VersionError(f"无法读取 {path}: {exc}") from exc
    pattern = re.compile(r"^##\s+v" + re.escape(version) + r"(\s|$)")
    return any(pattern.match(line) for line in lines)


def collect_errors(root: Path, tag: str) -> List[str]:
    """返回所有校验失败原因；空列表表示通过。"""
    errors: List[str] = []
    try:
        version = parse_tag(tag)
    except VersionError as exc:
        return [str(exc)]

    try:
        runtime = read_runtime_version(root)
    except VersionError as exc:
        return [str(exc)]

    if runtime != version:
        errors.append(
            f"tag v{version} 与 common.py VERSION={runtime} 不一致"
        )

    try:
        if not changelog_has_version(root, version):
            errors.append(f"CHANGELOG.md 缺少 ## v{version} 段落")
    except VersionError as exc:
        errors.append(str(exc))

    return errors


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="校验发布 tag 与仓库版本是否一致")
    parser.add_argument("--tag", required=True, help="发布标签，例如 v1.5.4")
    parser.add_argument(
        "--repo-root",
        default="",
        help="仓库根目录（默认按脚本位置推断）",
    )
    args = parser.parse_args(argv)

    root = Path(args.repo_root).resolve() if args.repo_root else repo_root_default()
    errors = collect_errors(root, args.tag)
    if errors:
        for item in errors:
            print(f"错误：{item}", file=sys.stderr)
        return 1

    version = parse_tag(args.tag)
    print(f"OK：tag {args.tag} == common.py VERSION {version}，CHANGELOG 段落存在")
    print(f"version={version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
