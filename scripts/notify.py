#!/usr/bin/env python3
"""Send the sync result to Telegram.

Notification policy:
  * always when something changed
  * always when a repo failed
  * once a day (the first run of each UTC day) as a status report
  * silent otherwise
"""

import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_DIR = os.path.join(ROOT, "_state")
SUMMARY = os.path.join(STATE_DIR, "summary.json")
LAST_NOTIFY = os.path.join(STATE_DIR, "last_notify.txt")
PUSH_FAILED = "/tmp/yangmao_push_failed"

STATUS_ICON = {"ok": "✅", "gone": "⚠️", "error": "❌"}
STATUS_TEXT = {"ok": "正常", "gone": "上游消失", "error": "失败"}

RULE = "━━━━━━━━━━━━━━"


def esc(value):
    return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def short_time(value):
    """2026-12-13 06:20 -> 12-13 06:20"""
    if not value:
        return "—"
    return value[5:] if len(value) >= 16 else value


def send(token, chat, text):
    if os.environ.get("DRY_RUN"):
        print("----- preview -----")
        print(text)
        print("----- end (%d chars) -----" % len(text))
        return True
    payload = urllib.parse.urlencode(
        {
            "chat_id": chat,
            "text": text[:4000],
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        "https://api.telegram.org/bot%s/sendMessage" % token,
        data=payload,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = json.loads(response.read().decode("utf-8"))
            if body.get("ok"):
                print("telegram: sent message_id=%s" % body.get("result", {}).get("message_id"))
                return True
            print("telegram: rejected: %s" % body.get("description"))
            return False
    except Exception as exc:  # noqa: BLE001 - notification must never fail the job
        print("telegram: error: %s" % exc)
        return False


def repo_block(item, show_change):
    """One repo card: name, file count, upstream commit time, and change counters."""
    repo = item.get("repo", "?")
    icon = STATUS_ICON.get(item.get("status"), "•")
    head = '%s <a href="https://github.com/%s">%s</a>' % (icon, esc(repo), esc(repo))

    bits = ["%d 个文件" % item.get("files", 0)]
    upstream = short_time(item.get("upstream_at"))
    if upstream != "—":
        bits.append("上游 %s" % upstream)
    if item.get("status") in ("gone", "error"):
        bits.append(STATUS_TEXT[item["status"]])
    if show_change:
        bits.append("+%d ~%d -%d" % (item.get("added", 0), item.get("updated", 0), item.get("deleted", 0)))
    return "%s\n<blockquote>%s</blockquote>" % (head, esc(" · ".join(bits)))


def main():
    token = (os.environ.get("TG_BOT_TOKEN") or "").strip()
    chat = (os.environ.get("TG_CHAT_ID") or "").strip()
    if not token or not chat:
        print("telegram: TG_BOT_TOKEN / TG_CHAT_ID not configured, skipping")
        return

    if not os.path.exists(SUMMARY):
        send(
            token,
            chat,
            "❌ <b>yangmao-mirror 同步异常</b>\n\n"
            "<blockquote>同步脚本没有产出 summary.json，请查看 Actions 日志。</blockquote>",
        )
        return

    with open(SUMMARY, encoding="utf-8") as fh:
        summary = json.load(fh)

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    last_notify = ""
    try:
        with open(LAST_NOTIFY, encoding="utf-8") as fh:
            last_notify = fh.read().strip()
    except OSError:
        pass
    daily = last_notify != today
    changed = bool(summary.get("changed"))
    failures = summary.get("failures") or []
    push_failed = os.path.exists(PUSH_FAILED)

    if not (changed or failures or daily or push_failed):
        print("telegram: nothing to report")
        return

    if push_failed:
        title = "❌ <b>推送失败</b>"
    elif failures:
        title = "⚠️ <b>部分仓库同步失败</b>"
    elif changed:
        title = "🔄 <b>镜像有更新</b>"
    else:
        title = "📊 <b>每日状态报告</b>"

    repos = summary.get("repos", [])
    total_files = sum(item.get("files", 0) for item in repos)
    totals = "新增 %d · 更新 %d · 删除 %d" % (
        summary.get("total_added", 0),
        summary.get("total_updated", 0),
        summary.get("total_deleted", 0),
    )

    lines = [
        "%s · yangmao-mirror" % title,
        "",
        "🕗 <code>%s</code>（UTC+8）" % esc(summary.get("time", "?")),
        "📦 <code>%d</code> 个仓库 · <code>%d</code> 个文件" % (len(repos), total_files),
        "📈 %s" % esc(totals),
    ]

    interesting = [
        item
        for item in repos
        if item.get("status") != "ok"
        or item.get("added")
        or item.get("updated")
        or item.get("deleted")
    ]

    if interesting:
        lines += ["", RULE, "", "<b>📝 本次变化</b>", ""]
        for item in interesting:
            lines.append(repo_block(item, show_change=True))

    if daily or not interesting:
        changed_names = {item.get("repo") for item in interesting}
        rest = [item for item in repos if item.get("repo") not in changed_names]
        if rest:
            heading = "<b>📚 其他仓库</b>" if interesting else "<b>📚 仓库状态</b>"
            lines += ["", RULE, "", heading, ""]
            for item in rest:
                lines.append(repo_block(item, show_change=False))

    if failures:
        lines += ["", RULE, "", "<b>❌ 失败详情</b>", ""]
        for item in failures:
            lines.append(
                "• <b>%s</b>\n<blockquote>%s</blockquote>"
                % (esc(item.get("repo", "?")), esc(item.get("error", "")[:200]))
            )

    skipped = summary.get("skipped") or []
    if skipped:
        lines += ["", "⚠️ <code>%d</code> 个文件含凭据特征（已照原样镜像），见 SKIPPED.md" % len(skipped)]

    lines += ["", '🔗 <a href="%s">打开仓库</a>' % esc(summary.get("repo_url", ""))]

    if send(token, chat, "\n".join(lines)):
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            with open(LAST_NOTIFY, "w", encoding="utf-8") as fh:
                fh.write(today + "\n")
        except OSError as exc:  # noqa: BLE001
            print("telegram: state write failed: %s" % exc)


if __name__ == "__main__":
    main()
