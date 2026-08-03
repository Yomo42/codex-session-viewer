#!/usr/bin/env python3
"""Convert ChatGPT Codex rollout JSONL session files into a standalone HTML viewer.

Accepts one or more .jsonl files, directories, or .zip archives. Text files are
ignored. The resulting HTML has a dedicated Auto reviews view that pairs each
approval request with its decision, command, justification, and rationale.

No third-party Python packages are required.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import html
import io
import json
import os
import re
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional, TextIO

APPROVAL_START = ">>> APPROVAL REQUEST START"
APPROVAL_END = ">>> APPROVAL REQUEST END"


@dataclass
class SourceFile:
    display_name: str
    stream_factory: Any

    def open(self) -> TextIO:
        return self.stream_factory()


def eprint(*args: Any) -> None:
    print(*args, file=sys.stderr)


def discover_sources(paths: list[str]) -> list[SourceFile]:
    """Find JSONL files in files, folders, and zip archives."""
    sources: list[SourceFile] = []

    for raw in paths:
        path = Path(raw).expanduser()
        if not path.exists():
            eprint(f"Warning: input does not exist: {path}")
            continue

        if path.is_dir():
            for child in sorted(path.rglob("*.jsonl")):
                sources.append(
                    SourceFile(
                        display_name=str(child),
                        stream_factory=lambda p=child: p.open(
                            "r", encoding="utf-8-sig", errors="replace"
                        ),
                    )
                )
        elif path.suffix.lower() == ".jsonl":
            sources.append(
                SourceFile(
                    display_name=str(path),
                    stream_factory=lambda p=path: p.open(
                        "r", encoding="utf-8-sig", errors="replace"
                    ),
                )
            )
        elif path.suffix.lower() == ".zip":
            try:
                with zipfile.ZipFile(path) as zf:
                    members = [
                        info.filename
                        for info in zf.infolist()
                        if not info.is_dir() and info.filename.lower().endswith(".jsonl")
                    ]
            except zipfile.BadZipFile as exc:
                eprint(f"Warning: invalid zip archive {path}: {exc}")
                continue

            for member in sorted(members):
                display = f"{path}!{member}"

                @contextlib.contextmanager
                def open_member(p=path, m=member):
                    # Stream the archive member instead of loading a potentially
                    # very large session into memory all at once.
                    with zipfile.ZipFile(p) as zf:
                        with zf.open(m) as raw_stream:
                            with io.TextIOWrapper(
                                raw_stream, encoding="utf-8-sig", errors="replace"
                            ) as text_stream:
                                yield text_stream

                sources.append(SourceFile(display_name=display, stream_factory=open_member))
        else:
            # The user explicitly asked to disregard .txt files. Other formats
            # are skipped rather than guessed at.
            eprint(f"Skipping unsupported input: {path}")

    # Preserve path/member order but avoid exact duplicates.
    unique: list[SourceFile] = []
    seen: set[str] = set()
    for source in sources:
        if source.display_name not in seen:
            unique.append(source)
            seen.add(source.display_name)
    return unique


def content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    pieces: list[str] = []
    for item in content:
        if not isinstance(item, dict):
            pieces.append(str(item))
            continue
        text = item.get("text")
        if isinstance(text, str):
            pieces.append(text)
        elif item.get("type"):
            pieces.append(json.dumps(item, ensure_ascii=False, indent=2))
    return "".join(pieces)


def output_text(output: Any) -> str:
    if isinstance(output, str):
        return output
    if isinstance(output, list):
        return content_text(output)
    if output is None:
        return ""
    return json.dumps(output, ensure_ascii=False, indent=2)


def truncate(text: str, max_chars: int) -> tuple[str, bool]:
    if max_chars <= 0 or len(text) <= max_chars:
        return text, False
    removed = len(text) - max_chars
    return (
        text[:max_chars]
        + f"\n\n[Viewer truncated {removed:,} characters from this entry. "
        + "Re-run with --max-entry-chars 0 to retain every character.]",
        True,
    )


def extract_json_after_label(text: str, label: str) -> tuple[Optional[Any], Optional[str]]:
    """Decode the first JSON value after label without fragile regex matching."""
    pos = text.find(label)
    if pos < 0:
        return None, f"label not found: {label}"
    tail = text[pos + len(label) :].lstrip()
    decoder = json.JSONDecoder()
    try:
        value, _ = decoder.raw_decode(tail)
        return value, None
    except json.JSONDecodeError as exc:
        return None, f"JSON parse error: {exc}"


def extract_first_json_object(text: str) -> Optional[dict[str, Any]]:
    stripped = text.strip()
    decoder = json.JSONDecoder()
    starts = [0] if stripped.startswith("{") else []
    starts.extend(i for i, char in enumerate(stripped) if char == "{")
    checked: set[int] = set()
    for start in starts:
        if start in checked:
            continue
        checked.add(start)
        try:
            value, _ = decoder.raw_decode(stripped[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


def review_context(text: str) -> dict[str, Any]:
    session_match = re.search(r"Reviewed Codex session id:\s*([^\s]+)", text)
    wording = ""
    for pattern in (
        r"The Codex agent has requested the following next action:",
        r"The Codex agent has requested the following action:",
    ):
        match = re.search(pattern, text)
        if match:
            wording = match.group(0)
            break
    return {
        "reviewed_session_id": session_match.group(1) if session_match else None,
        "request_wording": wording,
    }


def clean_metadata(payload: dict[str, Any]) -> dict[str, Any]:
    keep = (
        "session_id",
        "id",
        "parent_thread_id",
        "timestamp",
        "cwd",
        "originator",
        "cli_version",
        "source",
        "thread_source",
        "model_provider",
    )
    return {key: payload.get(key) for key in keep if payload.get(key) is not None}


def event_from_response_item(
    timestamp: str, payload: dict[str, Any], max_entry_chars: int
) -> Optional[dict[str, Any]]:
    kind = payload.get("type", "response_item")
    turn_id = None
    metadata = payload.get("internal_chat_message_metadata_passthrough")
    if isinstance(metadata, dict):
        turn_id = metadata.get("turn_id")

    base: dict[str, Any] = {
        "timestamp": timestamp,
        "kind": kind,
        "turn_id": turn_id,
        "id": payload.get("id"),
    }

    if kind == "message":
        text = content_text(payload.get("content"))
        text, was_truncated = truncate(text, max_entry_chars)
        base.update(
            {
                "category": "message",
                "role": payload.get("role", "unknown"),
                "title": str(payload.get("role", "message")).title(),
                "text": text,
                "phase": payload.get("phase"),
                "truncated": was_truncated,
            }
        )
        return base

    if kind == "reasoning":
        summaries = []
        for item in payload.get("summary") or []:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                summaries.append(item["text"])
        text = "\n".join(summaries).strip()
        if not text:
            text = "Reasoning content is encrypted or unavailable; no readable summary was stored."
        base.update(
            {
                "category": "reasoning",
                "role": "assistant",
                "title": "Reasoning summary",
                "text": text,
            }
        )
        return base

    if kind == "custom_tool_call":
        text, was_truncated = truncate(str(payload.get("input", "")), max_entry_chars)
        base.update(
            {
                "category": "tool_call",
                "role": "tool",
                "title": f"Tool call: {payload.get('name', 'unknown')}",
                "tool_name": payload.get("name"),
                "call_id": payload.get("call_id"),
                "text": text,
                "truncated": was_truncated,
            }
        )
        return base

    if kind == "custom_tool_call_output":
        text, was_truncated = truncate(output_text(payload.get("output")), max_entry_chars)
        base.update(
            {
                "category": "tool_output",
                "role": "tool",
                "title": "Tool output",
                "call_id": payload.get("call_id"),
                "text": text,
                "truncated": was_truncated,
            }
        )
        return base

    if kind == "function_call":
        args = payload.get("arguments", "")
        if isinstance(args, str):
            try:
                args = json.dumps(json.loads(args), ensure_ascii=False, indent=2)
            except json.JSONDecodeError:
                pass
        else:
            args = json.dumps(args, ensure_ascii=False, indent=2)
        text, was_truncated = truncate(str(args), max_entry_chars)
        base.update(
            {
                "category": "tool_call",
                "role": "tool",
                "title": f"Function call: {payload.get('name', 'unknown')}",
                "tool_name": payload.get("name"),
                "call_id": payload.get("call_id"),
                "text": text,
                "truncated": was_truncated,
            }
        )
        return base

    if kind == "function_call_output":
        text, was_truncated = truncate(output_text(payload.get("output")), max_entry_chars)
        base.update(
            {
                "category": "tool_output",
                "role": "tool",
                "title": "Function output",
                "call_id": payload.get("call_id"),
                "text": text,
                "truncated": was_truncated,
            }
        )
        return base

    # Keep unfamiliar response-item variants legible so future schema additions
    # do not silently disappear.
    generic = dict(payload)
    generic.pop("encrypted_content", None)
    text, was_truncated = truncate(
        json.dumps(generic, ensure_ascii=False, indent=2), max_entry_chars
    )
    base.update(
        {
            "category": "other",
            "role": "system",
            "title": f"Response item: {kind}",
            "text": text,
            "truncated": was_truncated,
        }
    )
    return base


def complete_pending_review(
    pending_reviews: list[dict[str, Any]],
    reviews: list[dict[str, Any]],
    decision_text: str,
    timestamp: str,
    line_number: int,
) -> bool:
    """Attach a stored reviewer decision to the oldest outstanding request."""
    if not pending_reviews:
        return False
    decision = extract_first_json_object(decision_text)
    if not decision or not any(
        key in decision for key in ("outcome", "rationale", "risk_level")
    ):
        return False

    review = pending_reviews.pop(0)
    outcome = str(decision.get("outcome", "")).lower()
    if outcome in {"allow", "approved", "approve"}:
        status = "approved"
    elif outcome in {"deny", "denied", "reject", "rejected"}:
        status = "denied"
    else:
        # Preserve the raw outcome inside decision while keeping filtering and
        # summary counts deterministic.
        status = "pending"
    review.update(
        {
            "decision_timestamp": timestamp,
            "decision": decision,
            "status": status,
            "decision_line": line_number,
        }
    )
    reviews.append(review)
    return True


def parse_source(source: SourceFile, max_entry_chars: int) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    events: list[dict[str, Any]] = []
    reviews: list[dict[str, Any]] = []
    pending_reviews: list[dict[str, Any]] = []
    errors: list[str] = []
    line_count = 0

    with source.open() as stream:
        for line_number, line in enumerate(stream, 1):
            line_count = line_number
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                errors.append(f"Line {line_number}: {exc}")
                continue
            if not isinstance(record, dict):
                errors.append(f"Line {line_number}: top-level JSON value is not an object")
                continue

            record_type = record.get("type")
            payload = record.get("payload")
            if not isinstance(payload, dict):
                payload = {}
            timestamp = str(record.get("timestamp") or "")

            if record_type == "session_meta":
                metadata.update(clean_metadata(payload))
                continue

            if record_type == "response_item":
                kind = payload.get("type")
                role = payload.get("role")
                if kind == "message":
                    full_text = content_text(payload.get("content"))

                    if role == "user" and APPROVAL_START in full_text:
                        action, action_error = extract_json_after_label(
                            full_text, "Planned action JSON:"
                        )
                        context = review_context(full_text)
                        review = {
                            "request_timestamp": timestamp,
                            "decision_timestamp": None,
                            "source_file": source.display_name,
                            "reviewer_session_id": metadata.get("id")
                            or metadata.get("session_id"),
                            "reviewed_session_id": context.get("reviewed_session_id")
                            or metadata.get("parent_thread_id"),
                            "action": action if isinstance(action, dict) else {},
                            "action_parse_error": action_error,
                            "decision": None,
                            "status": "pending",
                            "request_line": line_number,
                            "decision_line": None,
                        }
                        pending_reviews.append(review)

                    elif role == "assistant":
                        complete_pending_review(
                            pending_reviews,
                            reviews,
                            full_text,
                            timestamp,
                            line_number,
                        )

                event = event_from_response_item(timestamp, payload, max_entry_chars)
                if event:
                    event["line"] = line_number
                    events.append(event)
                continue

            if record_type == "event_msg" and payload.get("type") == "agent_message":
                message = payload.get("message")
                if isinstance(message, str):
                    complete_pending_review(
                        pending_reviews,
                        reviews,
                        message,
                        timestamp,
                        line_number,
                    )
                # agent_message duplicates the response_item assistant message.
                continue

            if record_type == "compacted":
                # Replacement history often repeats records already present in the
                # file. Show a compact marker instead of duplicating megabytes.
                events.append(
                    {
                        "timestamp": timestamp,
                        "kind": "compacted",
                        "category": "system",
                        "role": "system",
                        "title": "Context compacted",
                        "text": "Codex stored a compacted replacement history at this point.",
                        "line": line_number,
                    }
                )
                continue

            # event_msg records mostly duplicate response_item messages. Retain
            # only structural events that add useful context.
            if record_type == "event_msg" and payload.get("type") in {
                "task_started",
                "task_complete",
                "context_compacted",
            }:
                subtype = payload.get("type")
                detail = {
                    k: v
                    for k, v in payload.items()
                    if k
                    not in {
                        "type",
                        "last_agent_message",
                        "model_context_window",
                    }
                }
                events.append(
                    {
                        "timestamp": timestamp,
                        "kind": subtype,
                        "category": "system",
                        "role": "system",
                        "title": subtype.replace("_", " ").title(),
                        "text": json.dumps(detail, ensure_ascii=False, indent=2),
                        "line": line_number,
                    }
                )

    # Anything still pending was a genuine trigger without a stored response.
    reviews.extend(pending_reviews)

    session_id = metadata.get("id") or metadata.get("session_id")
    if not session_id:
        match = re.search(r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})", source.display_name, re.I)
        session_id = match.group(1) if match else source.display_name

    source_info = metadata.get("source")
    is_auto_review = False
    if isinstance(source_info, dict):
        is_auto_review = "guardian" in json.dumps(source_info).lower()
    is_auto_review = is_auto_review or bool(reviews)

    return {
        "id": session_id,
        "session_id": metadata.get("session_id"),
        "parent_thread_id": metadata.get("parent_thread_id"),
        "source_file": source.display_name,
        "metadata": metadata,
        "is_auto_review": is_auto_review,
        "events": events,
        "reviews": reviews,
        "line_count": line_count,
        "errors": errors,
    }


def choose_default_output(inputs: list[str]) -> Path:
    if len(inputs) == 1:
        path = Path(inputs[0]).expanduser()
        if path.is_file():
            return path.with_name(path.stem + "-viewer.html")
        if path.is_dir():
            return path.resolve().parent / (path.name + "-viewer.html")
    return Path.cwd() / "codex-sessions-viewer.html"


def json_for_script(value: Any) -> str:
    # Prevent embedded data from terminating the application/json script tag.
    return (
        json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def build_html(data: dict[str, Any]) -> str:
    embedded = json_for_script(data)
    generated = html.escape(data["generated_at"])
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Codex Session Viewer</title>
<style>
:root {{
  color-scheme: light dark;
  --bg: #f5f7fb; --panel: #ffffff; --panel2: #eef2f8; --text: #172033;
  --muted: #607089; --line: #d8dfeb; --accent: #365fbd; --accentText: #fff;
  --ok: #16784b; --okBg: #e6f5ed; --bad: #b42318; --badBg: #fdebea;
  --pending: #8a5a00; --pendingBg: #fff3d6; --code: #111827; --codeText: #e5e7eb;
  --shadow: 0 8px 30px rgba(30, 50, 90, .08);
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --bg:#0e1420; --panel:#151d2b; --panel2:#1c2636; --text:#e6edf7;
    --muted:#a1afc4; --line:#334157; --accent:#7fa7ff; --accentText:#07101f;
    --ok:#69d8a1; --okBg:#153829; --bad:#ff938c; --badBg:#421f22;
    --pending:#ffd074; --pendingBg:#473718; --code:#080d15; --codeText:#e5e7eb;
    --shadow:none;
  }}
}}
* {{ box-sizing: border-box; }}
body {{ margin:0; font: 15px/1.48 system-ui, -apple-system, "Segoe UI", sans-serif; background:var(--bg); color:var(--text); }}
button, input, select {{ font:inherit; }}
header {{ position:sticky; top:0; z-index:10; background:color-mix(in srgb, var(--panel) 94%, transparent); backdrop-filter:blur(10px); border-bottom:1px solid var(--line); }}
.header-inner {{ max-width:1500px; margin:auto; padding:14px 20px; display:flex; align-items:center; gap:18px; flex-wrap:wrap; }}
h1 {{ font-size:20px; margin:0; }}
.subtitle {{ color:var(--muted); font-size:12px; }}
.tabs {{ display:flex; gap:7px; margin-left:auto; }}
button {{ border:1px solid var(--line); background:var(--panel); color:var(--text); border-radius:9px; padding:8px 12px; cursor:pointer; }}
button:hover {{ border-color:var(--accent); }}
button.active {{ background:var(--accent); color:var(--accentText); border-color:var(--accent); }}
main {{ max-width:1500px; margin:auto; padding:20px; }}
.summary-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(155px,1fr)); gap:12px; margin-bottom:18px; }}
.stat {{ background:var(--panel); border:1px solid var(--line); border-radius:13px; padding:14px; box-shadow:var(--shadow); }}
.stat strong {{ display:block; font-size:25px; }} .stat span {{ color:var(--muted); }}
.toolbar {{ display:flex; gap:10px; flex-wrap:wrap; align-items:center; background:var(--panel); border:1px solid var(--line); padding:12px; border-radius:13px; margin-bottom:14px; }}
.toolbar input {{ flex:1 1 320px; min-width:180px; }}
input, select {{ color:var(--text); background:var(--panel2); border:1px solid var(--line); border-radius:8px; padding:8px 10px; }}
.check {{ display:flex; gap:6px; align-items:center; color:var(--muted); white-space:nowrap; }}
.view {{ display:none; }} .view.active {{ display:block; }}
.review-list, .event-list {{ display:grid; gap:12px; }}
.card {{ background:var(--panel); border:1px solid var(--line); border-radius:13px; box-shadow:var(--shadow); overflow:hidden; }}
.card-head {{ padding:12px 14px; display:flex; gap:10px; align-items:flex-start; border-bottom:1px solid var(--line); }}
.card-head-main {{ flex:1; min-width:0; }}
.card-title {{ font-weight:700; overflow-wrap:anywhere; }}
.meta {{ color:var(--muted); font-size:12px; overflow-wrap:anywhere; }}
.card-body {{ padding:14px; }}
.badge {{ display:inline-flex; border-radius:999px; padding:3px 8px; font-weight:700; font-size:12px; white-space:nowrap; }}
.badge.approved {{ color:var(--ok); background:var(--okBg); }}
.badge.denied {{ color:var(--bad); background:var(--badBg); }}
.badge.pending, .badge.unknown {{ color:var(--pending); background:var(--pendingBg); }}
.badge.neutral {{ color:var(--muted); background:var(--panel2); }}
.review-grid {{ display:grid; grid-template-columns:minmax(150px, 240px) 1fr; gap:8px 16px; }}
.review-grid dt {{ font-weight:700; color:var(--muted); }} .review-grid dd {{ margin:0; min-width:0; overflow-wrap:anywhere; }}
pre {{ margin:8px 0 0; padding:12px; border-radius:9px; background:var(--code); color:var(--codeText); white-space:pre-wrap; overflow-wrap:anywhere; max-height:620px; overflow:auto; tab-size:2; }}
details {{ border-top:1px solid var(--line); }} details > summary {{ cursor:pointer; padding:10px 14px; color:var(--muted); }} details > .detail-body {{ padding:0 14px 14px; }}
.event.message.user {{ border-left:4px solid #5c7cfa; }} .event.message.assistant {{ border-left:4px solid #2f9e44; }}
.event.tool_call {{ border-left:4px solid #e67700; }} .event.tool_output {{ border-left:4px solid #868e96; }}
.event.reasoning {{ border-left:4px solid #9c36b5; }} .event.system {{ border-left:4px solid #748ffc; }}
.event .card-body {{ padding:0; }} .event details {{ border:0; }} .event details > summary {{ padding:12px 14px; list-style:none; }}
.event details > summary::-webkit-details-marker {{ display:none; }}
.event .preview {{ color:var(--muted); font-weight:400; margin-left:8px; }}
.empty {{ padding:35px; text-align:center; color:var(--muted); background:var(--panel); border:1px dashed var(--line); border-radius:13px; }}
.load-more {{ display:block; margin:16px auto; }}
.session-info {{ background:var(--panel); border:1px solid var(--line); border-radius:13px; padding:12px 14px; margin-bottom:12px; overflow-wrap:anywhere; }}
.error-box {{ background:var(--badBg); color:var(--bad); border:1px solid var(--bad); border-radius:9px; padding:10px; margin-top:8px; }}
@media (max-width:700px) {{ .tabs {{ margin-left:0; width:100%; }} .tabs button {{ flex:1; }} .review-grid {{ grid-template-columns:1fr; gap:2px; }} .review-grid dt {{ margin-top:8px; }} }}
@media print {{ header,.toolbar,.load-more {{ display:none!important; }} body {{ background:white; color:black; }} .card {{ break-inside:avoid; box-shadow:none; }} pre {{ max-height:none; overflow:visible; }} }}
</style>
</head>
<body>
<header><div class="header-inner">
  <div><h1>Codex Session Viewer</h1><div class="subtitle">Generated {generated}</div></div>
  <nav class="tabs">
    <button id="reviewsTab" class="active" type="button">Auto reviews</button>
    <button id="sessionsTab" type="button">Session timeline</button>
  </nav>
</div></header>
<main>
  <section id="summary" class="summary-grid"></section>

  <section id="reviewsView" class="view active">
    <div class="toolbar">
      <input id="reviewSearch" type="search" placeholder="Search commands, rationale, paths, or session IDs">
      <select id="reviewStatus">
        <option value="all">All decisions</option>
        <option value="approved">Approved</option>
        <option value="denied">Denied</option>
        <option value="pending">Pending / unknown</option>
      </select>
      <select id="reviewRisk"><option value="all">All risk levels</option></select>
      <button id="expandReviews" type="button">Expand commands</button>
    </div>
    <div id="reviewList" class="review-list"></div>
  </section>

  <section id="sessionsView" class="view">
    <div class="toolbar">
      <select id="sessionSelect"></select>
      <input id="eventSearch" type="search" placeholder="Search this session">
      <select id="eventCategory">
        <option value="all">All entry types</option>
        <option value="message">Messages</option>
        <option value="tool_call">Tool calls</option>
        <option value="tool_output">Tool outputs</option>
        <option value="reasoning">Reasoning summaries</option>
        <option value="system">System markers</option>
      </select>
      <label class="check"><input id="showDeveloper" type="checkbox"> Show developer messages</label>
    </div>
    <div id="sessionInfo" class="session-info"></div>
    <div id="eventList" class="event-list"></div>
    <button id="loadMore" class="load-more" type="button">Load more</button>
  </section>
</main>
<script id="viewerData" type="application/json">{embedded}</script>
<script>
"use strict";
const DATA = JSON.parse(document.getElementById("viewerData").textContent);
const allReviews = DATA.sessions.flatMap(s => s.reviews.map(r => ({{...r, _session:s}})));
const byId = id => document.getElementById(id);
const esc = value => String(value ?? "").replace(/[&<>\"']/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'\"':"&quot;","'":"&#39;"}}[c]));
const fmtTime = value => {{ if (!value) return "Unknown time"; const d=new Date(value); return Number.isNaN(d.valueOf()) ? value : d.toLocaleString(); }};
const statusLabel = s => s === "approved" ? "Approved" : s === "denied" ? "Denied" : "Pending / unknown";
const actionCommand = action => {{
  const cmd = action?.command;
  if (Array.isArray(cmd)) return cmd.length ? String(cmd[cmd.length-1]) : "";
  return cmd == null ? "" : String(cmd);
}};
const fullArgv = action => Array.isArray(action?.command) ? action.command.join(" ") : String(action?.command ?? "");
const textBlob = r => [r.status, r.reviewed_session_id, r.reviewer_session_id, r.action?.justification, actionCommand(r.action), fullArgv(r.action), r.action?.cwd, r.action?.tool, r.decision?.rationale, r.decision?.risk_level, r.decision?.user_authorization].join("\\n").toLowerCase();

function renderSummary() {{
  const counts = {{approved:0, denied:0, pending:0}};
  allReviews.forEach(r => counts[r.status] = (counts[r.status]||0)+1);
  const eventCount = DATA.sessions.reduce((n,s)=>n+s.events.length,0);
  byId("summary").innerHTML = [
    [DATA.sessions.length,"Session files"], [eventCount.toLocaleString(),"Readable entries"],
    [allReviews.length,"Auto-review triggers"], [counts.approved||0,"Approved"],
    [counts.denied||0,"Denied"], [counts.pending||0,"Pending / unknown"]
  ].map(([n,label])=>`<div class="stat"><strong>${{esc(n)}}</strong><span>${{esc(label)}}</span></div>`).join("");
}}

function reviewCard(r, index) {{
  const d = r.decision || {{}};
  const a = r.action || {{}};
  const command = actionCommand(a) || "No command was parsed.";
  const title = a.justification || `Auto-review request #${{index+1}}`;
  const parseError = r.action_parse_error ? `<div class="error-box">Action parse warning: ${{esc(r.action_parse_error)}}</div>` : "";
  return `<article class="card review" data-status="${{esc(r.status)}}">
    <div class="card-head"><div class="card-head-main">
      <div class="card-title">${{esc(title)}}</div>
      <div class="meta">Requested ${{esc(fmtTime(r.request_timestamp))}} · Reviewed session ${{esc(r.reviewed_session_id || "unknown")}}</div>
    </div><span class="badge ${{esc(r.status)}}">${{esc(statusLabel(r.status))}}</span></div>
    <div class="card-body"><dl class="review-grid">
      <dt>Decision</dt><dd>${{esc(d.outcome || (r.status === "pending" ? "No recorded decision" : r.status))}}</dd>
      <dt>Reviewer rationale</dt><dd>${{esc(d.rationale || "No rationale was recorded before the file ended.")}}</dd>
      <dt>Risk</dt><dd>${{esc(d.risk_level || "Unknown")}}</dd>
      <dt>User authorization</dt><dd>${{esc(d.user_authorization || "Unknown")}}</dd>
      <dt>Tool</dt><dd>${{esc(a.tool || "Unknown")}}</dd>
      <dt>Working directory</dt><dd>${{esc(a.cwd || "Not recorded")}}</dd>
      <dt>Agent request</dt><dd>${{esc(a.justification || "Not recorded")}}</dd>
    </dl>${{parseError}}</div>
    <details class="command-detail"><summary>Command requested</summary><div class="detail-body"><pre>${{esc(command)}}</pre></div></details>
    <details><summary>Full action JSON and provenance</summary><div class="detail-body"><pre>${{esc(JSON.stringify({{action:a, decision:r.decision, source_file:r.source_file, reviewer_session_id:r.reviewer_session_id, request_line:r.request_line, decision_line:r.decision_line}}, null, 2))}}</pre></div></details>
  </article>`;
}}

function renderReviews() {{
  const q = byId("reviewSearch").value.trim().toLowerCase();
  const status = byId("reviewStatus").value;
  const risk = byId("reviewRisk").value;
  const filtered = allReviews.filter(r => (status === "all" || r.status === status) && (risk === "all" || (r.decision?.risk_level || "unknown") === risk) && (!q || textBlob(r).includes(q)));
  byId("reviewList").innerHTML = filtered.length ? filtered.map(reviewCard).join("") : `<div class="empty">No auto-review requests match these filters.</div>`;
}}

function initRiskFilter() {{
  const risks = [...new Set(allReviews.map(r=>r.decision?.risk_level || "unknown"))].sort();
  byId("reviewRisk").innerHTML += risks.map(r=>`<option value="${{esc(r)}}">Risk: ${{esc(r)}}</option>`).join("");
}}

let visibleEvents = 200;
function selectedSession() {{ return DATA.sessions.find(s=>s.id===byId("sessionSelect").value) || DATA.sessions[0]; }}
function eventSearchBlob(e) {{ return [e.title,e.text,e.role,e.category,e.tool_name,e.call_id,e.turn_id,e.timestamp].join("\\n").toLowerCase(); }}
function eventCard(e) {{
  const isOpen = e.category === "message" && ["user","assistant"].includes(e.role);
  const oneLine = String(e.text||"").replace(/\\s+/g," ").slice(0,150);
  return `<article class="card event ${{esc(e.category)}} ${{esc(e.role)}}"><div class="card-body"><details ${{isOpen?"open":""}}>
    <summary><strong>${{esc(e.title || e.kind)}}</strong><span class="preview">${{esc(oneLine)}}${{oneLine.length>=150?"…":""}}</span><div class="meta">${{esc(fmtTime(e.timestamp))}} · line ${{esc(e.line || "?")}}${{e.turn_id?" · turn "+esc(e.turn_id):""}}</div></summary>
    <div class="detail-body"><pre>${{esc(e.text || "")}}</pre></div></details></div></article>`;
}}
function renderSession() {{
  const s=selectedSession(); if(!s) return;
  const q=byId("eventSearch").value.trim().toLowerCase();
  const cat=byId("eventCategory").value;
  const showDev=byId("showDeveloper").checked;
  const filtered=s.events.filter(e => (cat==="all"||e.category===cat) && (showDev||e.role!=="developer") && (!q||eventSearchBlob(e).includes(q)));
  const shown=filtered.slice(0,visibleEvents);
  const meta=s.metadata||{{}};
  byId("sessionInfo").innerHTML=`<strong>${{esc(s.is_auto_review?"Auto-review session":"Codex session")}}</strong> · ${{esc(s.id)}}<br><span class="meta">${{esc(s.source_file)}}${{meta.cwd?" · cwd: "+esc(meta.cwd):""}} · ${{s.events.length.toLocaleString()}} entries · ${{s.line_count.toLocaleString()}} JSONL lines</span>${{s.errors.length?`<div class="error-box">${{s.errors.length}} malformed line(s) were skipped.</div>`:""}}`;
  byId("eventList").innerHTML=shown.length?shown.map(eventCard).join(""):`<div class="empty">No session entries match these filters.</div>`;
  byId("loadMore").style.display=shown.length<filtered.length?"block":"none";
  byId("loadMore").textContent=`Load more (${{(filtered.length-shown.length).toLocaleString()}} remaining)`;
}}
function initSessions() {{
  const opts=DATA.sessions.map(s=>`<option value="${{esc(s.id)}}">${{esc(s.is_auto_review?"[Auto review] ":"")}}${{esc(s.id)}} — ${{s.events.length.toLocaleString()}} entries</option>`).join("");
  byId("sessionSelect").innerHTML=opts;
}}
function switchView(which) {{
  const reviews=which==="reviews";
  byId("reviewsView").classList.toggle("active",reviews); byId("sessionsView").classList.toggle("active",!reviews);
  byId("reviewsTab").classList.toggle("active",reviews); byId("sessionsTab").classList.toggle("active",!reviews);
  if(!reviews) renderSession();
}}

renderSummary(); initRiskFilter(); initSessions(); renderReviews();
byId("reviewsTab").addEventListener("click",()=>switchView("reviews"));
byId("sessionsTab").addEventListener("click",()=>switchView("sessions"));
["reviewSearch","reviewStatus","reviewRisk"].forEach(id=>byId(id).addEventListener("input",renderReviews));
byId("expandReviews").addEventListener("click",()=>{{ const ds=[...document.querySelectorAll(".command-detail")]; const open=ds.some(d=>!d.open); ds.forEach(d=>d.open=open); byId("expandReviews").textContent=open?"Collapse commands":"Expand commands"; }});
byId("sessionSelect").addEventListener("change",()=>{{visibleEvents=200;renderSession();}});
["eventSearch","eventCategory","showDeveloper"].forEach(id=>byId(id).addEventListener("input",()=>{{visibleEvents=200;renderSession();}}));
byId("loadMore").addEventListener("click",()=>{{visibleEvents+=300;renderSession();}});
</script>
</body>
</html>
"""


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Convert Codex rollout JSONL sessions to a standalone HTML viewer."
    )
    parser.add_argument(
        "inputs",
        nargs="+",
        help="One or more .zip archives, directories, or .jsonl files",
    )
    parser.add_argument("-o", "--output", help="Output HTML path")
    parser.add_argument(
        "--max-entry-chars",
        type=int,
        default=250_000,
        help="Maximum characters retained per timeline entry (0 = unlimited; default: 250000)",
    )
    args = parser.parse_args(argv)

    sources = discover_sources(args.inputs)
    if not sources:
        eprint("No .jsonl session files were found.")
        return 2

    sessions: list[dict[str, Any]] = []
    for index, source in enumerate(sources, 1):
        eprint(f"[{index}/{len(sources)}] Reading {source.display_name}")
        sessions.append(parse_source(source, args.max_entry_chars))

    # Sort by the metadata timestamp when possible, then by source name.
    sessions.sort(
        key=lambda s: (
            str((s.get("metadata") or {}).get("timestamp") or ""),
            str(s.get("source_file") or ""),
        )
    )

    review_count = sum(len(s["reviews"]) for s in sessions)
    approved = sum(
        1 for s in sessions for r in s["reviews"] if r.get("status") == "approved"
    )
    denied = sum(
        1 for s in sessions for r in s["reviews"] if r.get("status") == "denied"
    )
    pending = review_count - approved - denied

    data = {
        "format_version": 1,
        "generated_at": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(),
        "inputs": args.inputs,
        "sessions": sessions,
    }
    output = Path(args.output).expanduser() if args.output else choose_default_output(args.inputs)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(build_html(data))

    print(f"Created: {output.resolve()}")
    print(
        f"Sessions: {len(sessions)} | Auto-review triggers: {review_count} "
        f"({approved} approved, {denied} denied, {pending} pending/unknown)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
