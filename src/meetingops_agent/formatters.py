from __future__ import annotations

import re
from datetime import datetime, timezone

from .models import ActionItem, MeetingAnalysis

def truncate_discord(text: str, limit: int = 1900) -> str:
    return text if len(text) <= limit else text[: limit - 20].rstrip() + "\n...truncated"


def format_meeting(analysis: MeetingAnalysis) -> str:
    summary = _bullet_lines(analysis.summary, "No summary was recorded.")
    return "\n".join(
        [
            f"📋 Meeting: {analysis.title}",
            f"📅 Date: {_format_date_ddmmyyyy(analysis.date)}",
            "",
            "📝 Summary",
            summary,
            "",
            "📌 Tasks",
            "",
            format_action_items(analysis.action_items),
        ]
    )


def format_summary_and_decisions(analysis: MeetingAnalysis) -> str:
    return "\n\n".join(
        [
            f"📋 Meeting: {analysis.title}",
            f"📅 Date: {_format_date_ddmmyyyy(analysis.date)}",
            "📝 Summary\n\n" + _bullet_block(analysis.summary, "No summary was recorded."),
            "✅ Key Decisions\n\n" + _bullet_block(analysis.decisions, "No formal decisions were recorded."),
        ]
    )


def format_action_items(items: list[ActionItem]) -> str:
    trusted = [item for item in items if item.confidence >= 0.85 and item.evidence]
    if not trusted:
        return '"No action items were assigned during this meeting."'
    groups: dict[str, list[ActionItem]] = {}
    order: list[str] = []
    for item in trusted:
        key = item.discordMention or item.owner
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(item)
    blocks = []
    for key in order:
        lines = [f"👤 {key}"]
        lines.extend(_task_line(item) for item in groups[key])
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _task_line(item: ActionItem) -> str:
    timeline = f"by {item.dueDate}" if item.dueDate and item.dueDate != "Not specified" else "no deadline"
    task = item.task.strip().rstrip(".")
    line = f"• {task} — {timeline}"
    if item.constraint and item.constraint.strip():
        line += f"; {item.constraint.strip()}"
    return line


def _bullet_lines(items: list[str], empty: str) -> str:
    values = [item.strip() for item in items if item and item.strip()]
    if not values:
        values = [empty]
    return "\n".join(f"• {item}" for item in values)


def format_transcript(analysis: MeetingAnalysis) -> str:
    if analysis.transcript_link:
        return f"Transcript: {analysis.transcript_link}"
    return "Transcript excerpt:\n" + (analysis.transcript_excerpt or "No transcript text available.")[:1500]


def _bullet_block(items: list[str], empty: str) -> str:
    values = [item.strip() for item in items if item and item.strip()]
    if not values:
        values = [empty]
    return "\n\n".join(f"• {item}" for item in values)


def _format_date_ddmmyyyy(value: str | None) -> str:
    if not value:
        return "Not specified"
    text = value.strip()
    for fmt in ("%Y-%m-%d %H:%M UTC", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(text, fmt).strftime("%d/%m/%Y")
        except ValueError:
            pass
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    if match:
        year, month, day = match.groups()
        return f"{day}/{month}/{year}"
    try:
        numeric = float(text)
        if numeric > 10_000_000_000:
            numeric /= 1000
        return datetime.fromtimestamp(numeric, tz=timezone.utc).strftime("%d/%m/%Y")
    except ValueError:
        return text
