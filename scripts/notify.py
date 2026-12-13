#!/usr/bin/env python3
"""Send the sync result to Telegram.

Notification policy:
  * always when something changed
  * always when a repo failed
  * once a day (the 00:00 UTC run, i.e. 08:00 Beijing) as a status report
  * silent otherwise
"""

import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUMMARY = os.path.join(ROOT, "_state", "summary.json")
PUSH_FAILED = "/tmp/yangmao_push_failed"

STATUS = {"ok": "✅", "gone": "⚠️ 上游消失", "error": "❌ 失败"}


def esc(value):
    return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def send(token, chat, text):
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
            else:
                print("telegram: rejected: %s" % body.get("description"))
    except Exception as exc:  # noqa: BLE001 - notification must never fail the job
        print("telegram: error: %s" % exc)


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
            "❌ <b>yangmao-mirror 同步异常</b>\n同步脚本没有产出 summary.json，请查看 Actions 日志。",
        )
        return

    with open(SUMMARY, encoding="utf-8") as fh:
        summary = json.load(fh)

    daily = datetime.now(timezone.utc).hour <= 1
    changed = bool(summary.get("changed"))
    failures = summary.get("failures") or []
    push_failed = os.path.exists(PUSH_FAILED)

    if not (changed or failures or daily or push_failed):
        print("telegram: nothing to report")
        return

    if push_failed:
        title = "❌ <b>yangmao-mirror 推送失败</b>"
    elif failures:
        title = "⚠️ <b>yangmao-mirror 部分失败</b>"
    elif changed:
        title = "✅ <b>yangmao-mirror 有更新</b>"
    else:
        title = "📊 <b>yangmao-mirror 日报</b>"

    lines = [
        title,
        "时间：%s (UTC+8)" % esc(summary.get("time", "?")),
        "新增 %d / 更新 %d / 删除 %d"
        % (
            summary.get("total_added", 0),
            summary.get("total_updated", 0),
            summary.get("total_deleted", 0),
        ),
    ]

    interesting = [
        item
        for item in summary.get("repos", [])
        if item.get("status") != "ok"
        or item.get("added")
        or item.get("updated")
        or item.get("deleted")
    ]
    if interesting:
        lines.append("")
        lines.append("<b>变化明细</b>")
        for item in interesting:
            badge = STATUS.get(item.get("status"), item.get("status"))
            lines.append(
                "• %s %s <code>+%d ~%d -%d</code>"
                % (
                    esc(item.get("repo", "?")),
                    badge,
                    item.get("added", 0),
                    item.get("updated", 0),
                    item.get("deleted", 0),
                )
            )

    if daily and not changed and not failures:
        lines.append("")
        lines.append("<b>全部仓库</b>")
        for item in summary.get("repos", []):
            lines.append(
                "• %s %s files=%d"
                % (esc(item.get("repo", "?")), STATUS.get(item.get("status"), "?"), item.get("files", 0))
            )

    if failures:
        lines.append("")
        lines.append("<b>失败</b>")
        for item in failures:
            lines.append("• %s：%s" % (esc(item.get("repo", "?")), esc(item.get("error", "")[:160])))

    skipped = summary.get("skipped") or []
    if skipped:
        lines.append("")
        lines.append("⚠️ %d 个文件含凭据特征（已照原样镜像），见 SKIPPED.md" % len(skipped))

    lines.append("")
    lines.append('<a href="%s">查看仓库</a>' % esc(summary.get("repo_url", "")))

    send(token, chat, "\n".join(lines))


if __name__ == "__main__":
    main()
