#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
把 login.py 存下的 credentials.json 导出成环境变量行。

用法：
  python3 export_env.py                    # 打印 WORKBUDDY_ACCOUNTS（含明文 token）
  python3 export_env.py --refresh          # 打印 手机号:AT:RT
  python3 export_env.py --json             # 打印脱敏 JSON（不含 token 原文）
  python3 export_env.py --write-config     # 写入 ../config.yaml（本地跑 daily.py 用）
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
CRED_FILE = SCRIPT_DIR / "credentials.json"
CONFIG_FILE = SCRIPT_DIR.parent / "config.yaml"


def load() -> list[dict[str, Any]]:
    if not CRED_FILE.is_file():
        print(f"❌ 找不到 {CRED_FILE}，先跑 python3 login.py", file=sys.stderr)
        sys.exit(1)
    try:
        data = json.loads(CRED_FILE.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"❌ 解析 {CRED_FILE} 失败：{exc}", file=sys.stderr)
        sys.exit(1)
    records = data if isinstance(data, list) else [data]
    return [r for r in records if isinstance(r, dict) and r.get("access_token")]


def mask(token: str) -> str:
    token = str(token or "")
    if len(token) <= 12:
        return f"{token[:3]}***"
    return f"{token[:6]}...{token[-4:]}（{len(token)} 位）"


def accounts_line(records: list[dict[str, Any]]) -> str:
    parts = []
    for r in records:
        name = r.get("name") or r.get("phone") or "account"
        parts.append(f"{name}#{r['access_token']}#{r.get('uid') or ''}")
    return "&".join(parts)


def refresh_lines(records: list[dict[str, Any]]) -> str:
    return "\n".join(
        f"{r.get('phone') or ''}:{r['access_token']}:{r.get('refresh_token') or ''}"
        for r in records
    )


def write_config(records: list[dict[str, Any]]) -> None:
    lines = [
        "# 由 workbuddy/login/export_env.py --write-config 生成，请勿提交",
        "accounts:",
    ]
    for r in records:
        name = r.get("name") or r.get("phone") or "account"
        lines.append(f'  - name: "{name}"')
        lines.append(f'    token: "{r["access_token"]}"')
        lines.append(f'    uid: "{r.get("uid") or ""}"')
    lines += [
        "",
        "run:",
        '  mode: "run"',
        "  growth: true",
        "",
    ]
    CONFIG_FILE.write_text("\n".join(lines), encoding="utf-8")
    try:
        CONFIG_FILE.chmod(0o600)
    except Exception:
        pass
    print(f"✅ 已写入 {CONFIG_FILE}")
    print("   接着跑：python3 ../daily.py --check-config && python3 ../daily.py --dry-run")


def main() -> int:
    parser = argparse.ArgumentParser(description="导出 WorkBuddy 登录凭据")
    parser.add_argument("--refresh", action="store_true", help="输出 手机号:AT:RT 格式")
    parser.add_argument("--json", action="store_true", help="输出脱敏 JSON")
    parser.add_argument("--write-config", action="store_true", help="写入 ../config.yaml")
    args = parser.parse_args()

    records = load()
    if not records:
        print("❌ credentials.json 里没有可用凭据", file=sys.stderr)
        return 1

    if args.json:
        safe = [
            {
                "name": r.get("name"),
                "phone": r.get("phone"),
                "uid": r.get("uid"),
                "access_token": mask(r.get("access_token", "")),
                "refresh_token": mask(r.get("refresh_token", "")),
                "at_exp": r.get("at_exp"),
                "login_at": r.get("login_at"),
            }
            for r in records
        ]
        print(json.dumps(safe, ensure_ascii=False, indent=2))
        return 0

    if args.write_config:
        write_config(records)
        return 0

    if args.refresh:
        print(refresh_lines(records))
        return 0

    print(f"WORKBUDDY_ACCOUNTS={accounts_line(records)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
