#!/usr/bin/env python3
"""Mirror upstream repos listed in config.yml into this repository.

Rules:
  * new / changed upstream files  -> repos/<owner>__<repo>/<path>
  * files present in the previous manifest but gone upstream
                                  -> _deleted/<YYYY-MM-DD>/<owner>__<repo>/<path>
  * upstream repo unreachable/404  -> whole repos/<owner>__<repo> moved to _deleted/
  * files matching a secret pattern are still mirrored (the upstream is public
    anyway) but listed in SKIPPED.md as a heads-up

Outputs (consumed by scripts/notify.py):
  _state/manifest.json   file list + sha256 of the last successful sync
  _state/summary.json    per-run statistics
"""

import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG = os.path.join(ROOT, "config.yml")
STATE_DIR = os.path.join(ROOT, "_state")
MANIFEST = os.path.join(STATE_DIR, "manifest.json")
SUMMARY = os.path.join(STATE_DIR, "summary.json")
REPOS_DIR = os.path.join(ROOT, "repos")
DELETED_DIR = os.path.join(ROOT, "_deleted")
SKIPPED_FILE = os.path.join(ROOT, "SKIPPED.md")
README_FILE = os.path.join(ROOT, "README.md")

CST = timezone(timedelta(hours=8))
REPO_URL = "https://github.com/ilee593/yangmao-mirror/tree/mirror"

# High-confidence secret patterns only. Keep this list narrow: a false positive
# silently drops a file from the mirror, so we do not flag generic words like
# "token" on their own.
SENSITIVE_PATTERNS = [
    ("github_token", re.compile(r"\b(?:ghp|gho|ghs|ghu)_[A-Za-z0-9]{36}\b")),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("telegram_bot_token", re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b")),
    ("hardcoded_cookie", re.compile(r"""(?i)\b(?:cookie|ck)\b\s*[:=]\s*['"]([^'"\n]{40,})['"]""")),
]

# Placeholder values used in docs / example configs. A "cookie" that only
# contains these is documentation, not a real credential.
PLACEHOLDERS = ("xxx", "yyy", "zzz", "...", "你的", "example", "your_", "****", "<", "todo")


def load_config():
    import yaml

    with open(CONFIG, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def fetch_star_list(token, list_name):
    """Return the repo list of a GitHub star list, or None if unavailable."""
    query = """
    query {
      viewer {
        lists(first: 50) {
          nodes {
            name
            slug
            items(first: 100) {
              nodes { ... on Repository { nameWithOwner } }
            }
          }
        }
      }
    }
    """
    request = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query}).encode("utf-8"),
        headers={
            "Authorization": "Bearer %s" % token,
            "Content-Type": "application/json",
            "User-Agent": "yangmao-mirror",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - fall back to config.yml
        print("star list: fetch failed (%s), falling back to config.yml" % exc)
        return None
    nodes = (((body.get("data") or {}).get("viewer") or {}).get("lists") or {}).get("nodes") or []
    for node in nodes:
        if node.get("name") == list_name or node.get("slug") == list_name:
            items = (node.get("items") or {}).get("nodes") or []
            return [item["nameWithOwner"] for item in items if item and item.get("nameWithOwner")]
    print("star list: %r not found, falling back to config.yml" % list_name)
    return None


def slug(repo):
    return repo.replace("/", "__")


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def iter_files(root, cfg):
    """Yield (relpath, abspath) for files we want to mirror, plus oversized paths."""
    excluded_dirs = set(cfg.get("exclude_dirs") or [])
    excluded_files = cfg.get("exclude_files") or []
    max_size = int(cfg.get("max_file_size") or 5 * 1024 * 1024)
    files, oversized = [], []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in excluded_dirs]
        for name in filenames:
            if any(fnmatch.fnmatch(name, pattern) for pattern in excluded_files):
                continue
            full = os.path.join(dirpath, name)
            try:
                size = os.path.getsize(full)
            except OSError:
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if size > max_size:
                oversized.append(rel)
                continue
            files.append((rel, full))
    return files, oversized


def scan_sensitive(path):
    """Return the matched pattern name, or None for clean / binary files."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(262144)
    except OSError:
        return None
    if b"\x00" in head[:8192]:
        return None
    text = head.decode("utf-8", "ignore")
    for name, pattern in SENSITIVE_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        if name == "hardcoded_cookie":
            value = match.group(1).lower()
            # a real cookie looks like "k=v; k2=v2", not a code fragment or doc
            if "=" not in value or ";" not in value:
                continue
            if any(marker in value for marker in PLACEHOLDERS):
                continue
        return name
    return None


def clone(repo, dest):
    url = "https://github.com/%s.git" % repo
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    try:
        proc = subprocess.run(
            ["git", "clone", "--depth", "1", "--quiet", url, dest],
            capture_output=True,
            text=True,
            env=env,
            timeout=600,
        )
    except subprocess.TimeoutExpired:
        return False, "clone timed out after 600s"
    if proc.returncode == 0:
        return True, ""
    return False, (proc.stderr or proc.stdout or "git clone failed").strip()


def current_branch(dest):
    try:
        proc = subprocess.run(
            ["git", "-C", dest, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        return proc.stdout.strip() or "?"
    except Exception:
        return "?"


def upstream_commit(dest):
    """上游最后一次提交的时间（转成北京时间）和短 sha。"""
    try:
        proc = subprocess.run(
            ["git", "-C", dest, "log", "-1", "--format=%cI%n%h"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        parts = proc.stdout.strip().split("\n")
        if not parts or not parts[0]:
            return "", ""
        moment = datetime.fromisoformat(parts[0].replace("Z", "+00:00"))
        return moment.astimezone(CST).strftime("%Y-%m-%d %H:%M"), (parts[1] if len(parts) > 1 else "")
    except Exception:
        return "", ""


def move_to_deleted(src, repo_slug, rel, today):
    dst = os.path.join(DELETED_DIR, today, repo_slug, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.isdir(dst):
        shutil.rmtree(dst)
    elif os.path.exists(dst):
        os.remove(dst)
    shutil.move(src, dst)
    return dst


def prune_empty_dirs(root):
    for dirpath, _dirnames, _filenames in os.walk(root, topdown=False):
        try:
            if not os.listdir(dirpath):
                os.rmdir(dirpath)
        except OSError:
            pass


def write_deleted_index(today, entries):
    if not entries:
        return
    index_path = os.path.join(DELETED_DIR, today, "INDEX.md")
    os.makedirs(os.path.dirname(index_path), exist_ok=True)
    lines = ["# 删除记录 %s" % today, "", "上游已删除、在此保留原内容的文件：", ""]
    for item in entries:
        lines.append("- `%s` — `%s`" % (item["repo"], item["path"]))
    lines.append("")
    with open(index_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def write_skipped(skipped):
    lines = [
        "# 凭据特征提示",
        "",
        "以下文件里出现了类似密钥 / 凭据的字符串。上游仓库本身就是公开的，"
        "所以这里照原样镜像，仅作提示，方便日后排查。",
        "",
    ]
    if not skipped:
        lines.append("_本次没有命中。_")
    else:
        lines.append("| 上游仓库 | 文件 | 命中规则 |")
        lines.append("|---|---|---|")
        for item in skipped:
            lines.append("| `%s` | `%s` | `%s` |" % (item["repo"], item["path"], item["reason"]))
    lines.append("")
    with open(SKIPPED_FILE, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def status_badge(status):
    return {
        "ok": "✅ 正常",
        "gone": "⚠️ 上游消失",
        "error": "❌ 失败",
    }.get(status, status)


def write_readme(now, results, totals, deleted_today):
    lines = [
        "# yangmao-mirror",
        "",
        "自动镜像我的 GitHub 星标列表 [`yangmao`](https://github.com/stars/ilee593/lists/yangmao/) 里的仓库，"
        "每 4 小时同步一次。",
        "",
        "> 内容放在 `mirror` 分支，默认分支只保留一句说明。",
        "",
        "- 上游正常的文件 → `repos/<owner>__<repo>/`",
        "- 上游删除的文件 → `_deleted/<日期>/<owner>__<repo>/`（保留原内容，不丢）",
        "- 含密钥特征的文件照原样镜像，仅在 [SKIPPED.md](SKIPPED.md) 里列一份提示",
        "",
        "**镜像同步**：%s（UTC+8）  " % now.strftime("%Y-%m-%d %H:%M:%S"),
        "**本次变化**：新增 %d / 更新 %d / 删除 %d" % (totals["added"], totals["updated"], totals["deleted"]),
        "",
        "| 仓库 | 分支 | 文件数 | 上游最后更新 | 本次变化 | 状态 |",
        "|---|---|---:|---|---|---|",
    ]
    for item in results:
        change = "+%d ~%d -%d" % (item["added"], item["updated"], item["deleted"])
        upstream_at = item.get("upstream_at") or "-"
        lines.append(
            "| [%s](https://github.com/%s) | `%s` | %d | %s | %s | %s |"
            % (
                item["repo"],
                item["repo"],
                item["branch"] or "-",
                item["files"],
                upstream_at,
                change,
                status_badge(item["status"]),
            )
        )
    lines += ["", "## 最近的删除", ""]
    if deleted_today:
        lines.append("`_deleted/%s/` 下共 %d 个文件，明细见 `_deleted/%s/INDEX.md`。" % (now.strftime("%Y-%m-%d"), len(deleted_today), now.strftime("%Y-%m-%d")))
    else:
        lines.append("本次没有删除。")
    lines += [
        "",
        "## 说明",
        "",
        "- 仅作备份与学习用途，版权归各原作者所有；如有侵权请联系删除。",
        "- 同步脚本：`scripts/sync.py`；配置：`config.yml`。",
        "- 本文件由脚本自动生成，手改会在下次同步时被覆盖。",
        "",
    ]
    with open(README_FILE, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def main():
    cfg = load_config()
    repos = cfg.get("repos") or []
    list_name = cfg.get("star_list_name") or "yangmao"
    list_token = (os.environ.get("GH_STAR_LIST_TOKEN") or "").strip()
    if list_token:
        fetched = fetch_star_list(list_token, list_name)
        if fetched:
            repos = fetched
            print("star list: syncing %d repos from list %r" % (len(repos), list_name))
        else:
            print("star list: using the %d repos from config.yml" % len(repos))
    now = datetime.now(CST)
    today = now.strftime("%Y-%m-%d")

    os.makedirs(STATE_DIR, exist_ok=True)
    os.makedirs(REPOS_DIR, exist_ok=True)
    os.makedirs(DELETED_DIR, exist_ok=True)

    manifest = {"version": 1, "synced_at": None, "repos": {}}
    if os.path.exists(MANIFEST):
        try:
            with open(MANIFEST, encoding="utf-8") as fh:
                manifest = json.load(fh)
        except (OSError, ValueError):
            manifest = {"version": 1, "synced_at": None, "repos": {}}
    previous = manifest.get("repos", {})

    new_repos = {}
    results = []
    skipped = []
    failures = []
    deleted_today = []
    totals = {"added": 0, "updated": 0, "deleted": 0}
    workdir = tempfile.mkdtemp(prefix="yangmao-sync-")

    try:
        # repos that disappeared from the star list: keep their last copy under _deleted
        for old_repo in sorted(previous):
            if old_repo in repos:
                continue
            old_target = os.path.join(REPOS_DIR, slug(old_repo))
            if not os.path.isdir(old_target):
                continue
            whole = os.path.join(DELETED_DIR, today, slug(old_repo))
            if os.path.isdir(whole):
                shutil.rmtree(whole)
            os.makedirs(os.path.dirname(whole), exist_ok=True)
            shutil.move(old_target, whole)
            for rel in (previous.get(old_repo) or {}).get("files", {}):
                deleted_today.append({"repo": old_repo, "path": rel})
            print("star list: %s removed from list, moved to _deleted" % old_repo)

        for repo in repos:
            repo_slug = slug(repo)
            dest = os.path.join(workdir, repo_slug)
            target = os.path.join(REPOS_DIR, repo_slug)
            prev_files = (previous.get(repo) or {}).get("files", {})
            result = {
                "repo": repo,
                "status": "ok",
                "branch": "",
                "added": 0,
                "updated": 0,
                "deleted": 0,
                "files": 0,
                "error": "",
                "upstream_at": "",
                "upstream_sha": "",
            }

            ok, err = clone(repo, dest)
            if not ok:
                result["status"] = "gone"
                result["error"] = err[:300]
                result["branch"] = (previous.get(repo) or {}).get("branch", "")
                result["upstream_at"] = (previous.get(repo) or {}).get("upstream_at", "")
                result["upstream_sha"] = (previous.get(repo) or {}).get("upstream_sha", "")
                if os.path.isdir(target):
                    whole = os.path.join(DELETED_DIR, today, repo_slug)
                    if os.path.isdir(whole):
                        shutil.rmtree(whole)
                    os.makedirs(os.path.dirname(whole), exist_ok=True)
                    shutil.move(target, whole)
                    result["deleted"] = len(prev_files)
                    for rel in prev_files:
                        deleted_today.append({"repo": repo, "path": rel})
                failures.append({"repo": repo, "error": err[:300]})
                totals["deleted"] += result["deleted"]
                results.append(result)
                continue

            result["branch"] = current_branch(dest)
            result["upstream_at"], result["upstream_sha"] = upstream_commit(dest)
            files, oversized = iter_files(dest, cfg)
            upstream = dict(files)
            result["files"] = len(upstream)

            # 1) files that disappeared upstream -> keep a copy under _deleted
            for rel in prev_files:
                if rel in upstream:
                    continue
                src = os.path.join(target, rel)
                if os.path.isfile(src):
                    move_to_deleted(src, repo_slug, rel, today)
                    result["deleted"] += 1
                    deleted_today.append({"repo": repo, "path": rel})

            # 2) copy new / changed files
            repo_manifest = {
                "branch": result["branch"],
                "upstream_at": result["upstream_at"],
                "upstream_sha": result["upstream_sha"],
                "files": {},
            }
            for rel, full in upstream.items():
                new_sha = sha256(full)
                repo_manifest["files"][rel] = new_sha
                reason = scan_sensitive(full)
                if reason:
                    # 上游本来就是公开的，所以照原样镜像；这里只做提示，不跳过。
                    skipped.append({"repo": repo, "path": rel, "reason": reason})
                dst = os.path.join(target, rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                if os.path.exists(dst) and sha256(dst) == new_sha:
                    continue
                existed = os.path.exists(dst)
                shutil.copy2(full, dst)
                if existed:
                    result["updated"] += 1
                else:
                    result["added"] += 1

            for rel in oversized:
                skipped.append({"repo": repo, "path": rel, "reason": "超过单文件大小上限"})

            prune_empty_dirs(target)
            if os.path.isdir(target) and not os.listdir(target):
                os.rmdir(target)

            new_repos[repo] = repo_manifest
            totals["added"] += result["added"]
            totals["updated"] += result["updated"]
            totals["deleted"] += result["deleted"]
            results.append(result)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    # keep manifest entries for repos that are configured but failed only if we
    # still have their files on disk; otherwise the next run would report every
    # file as deleted twice.
    for repo in repos:
        if repo in new_repos:
            continue
        prev = previous.get(repo) or {}
        target = os.path.join(REPOS_DIR, slug(repo))
        if os.path.isdir(target) and prev.get("files"):
            new_repos[repo] = prev

    manifest = {
        "version": 1,
        "synced_at": now.isoformat(timespec="seconds"),
        "repos": new_repos,
    }
    with open(MANIFEST, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2, sort_keys=True)

    write_deleted_index(today, deleted_today)
    write_skipped(skipped)
    write_readme(now, results, totals, deleted_today)

    changed = totals["added"] + totals["updated"] + totals["deleted"] > 0
    summary = {
        "time": now.strftime("%Y-%m-%d %H:%M"),
        "date": today,
        "repo_url": REPO_URL,
        "total_added": totals["added"],
        "total_updated": totals["updated"],
        "total_deleted": totals["deleted"],
        "changed": changed,
        "repos": results,
        "skipped": skipped,
        "failures": failures,
        "deleted": deleted_today,
    }
    with open(SUMMARY, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2)

    print(
        "sync done: +%d ~%d -%d, %d repos, %d skipped, %d failures"
        % (totals["added"], totals["updated"], totals["deleted"], len(results), len(skipped), len(failures))
    )
    for item in results:
        print(
            "  %-42s %-6s files=%-5d +%-3d ~%-3d -%-3d %s"
            % (item["repo"], item["status"], item["files"], item["added"], item["updated"], item["deleted"], item["error"])
        )


if __name__ == "__main__":
    main()
