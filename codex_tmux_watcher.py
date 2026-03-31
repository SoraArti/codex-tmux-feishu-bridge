#!/usr/bin/env python3
import argparse
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional


NOISE_LINE_PATTERNS = [
    re.compile(r"^\s*$"),
    re.compile(r"^›\s*"),
    re.compile(r"^\s+gpt-[\d.]+"),
    re.compile(r"^• Working \("),
    re.compile(r"^─ Worked for "),
    re.compile(r"^\s*Use /skills "),
    re.compile(r"^[\u2500-]+$"),
]

ACTIVITY_BULLET_PATTERNS = [
    re.compile(r"^\s*•\s+Ran\b"),
    re.compile(r"^\s*•\s+Edited\b"),
    re.compile(r"^\s*•\s+Waited\b"),
    re.compile(r"^\s*•\s+Explored\b"),
    re.compile(r"^\s*•\s+Read\b"),
    re.compile(r"^\s*•\s+Search\b"),
    re.compile(r"^\s*•\s+Working\b"),
]

TRANSCRIPT_LINE_PATTERNS = [
    re.compile(r"^\s*\d+\s+[+-]"),
    re.compile(r"^\s*[│└]"),
    re.compile(r"^\s*diff --git\b"),
    re.compile(r"^\s*@@\b"),
    re.compile(r"^\s*index\s+[0-9a-f]+\.\.[0-9a-f]+"),
    re.compile(r"^\s*(old mode|new mode)\b"),
    re.compile(r"^\s*=+$"),
    re.compile(r"^\s*(FAILED|OK)\b"),
    re.compile(r"^\s*Ran \d+ tests?\b"),
    re.compile(r"^\s*[.F]+\s*$"),
    re.compile(r"^\s*… \+\d+ lines\s*$"),
]

PROMPT_LINE_PATTERN = re.compile(r"^›\s*")

ERROR_PATTERNS = [
    re.compile(r"429 Too Many Requests", re.IGNORECASE),
    re.compile(r"exceeded retry limit", re.IGNORECASE),
    re.compile(r"\bAPIError\b", re.IGNORECASE),
    re.compile(r"\brate limit\b", re.IGNORECASE),
    re.compile(r"\bcontext window\b", re.IGNORECASE),
    re.compile(r"\bconnection reset\b", re.IGNORECASE),
    re.compile(r"\brequest failed\b", re.IGNORECASE),
    re.compile(r"\bcommand failed\b", re.IGNORECASE),
    re.compile(r"^\s*[!■xX].*failed", re.IGNORECASE),
]

TRANSIENT_PATTERNS = [
    re.compile(r"Reconnecting", re.IGNORECASE),
    re.compile(r"\breconnect\b", re.IGNORECASE),
    re.compile(r"stream disconnected before completion", re.IGNORECASE),
    re.compile(r"\bconnection closed\b", re.IGNORECASE),
    re.compile(r"\blost connection\b", re.IGNORECASE),
    re.compile(r"\bwebsocket\b.*\b(closed|error)\b", re.IGNORECASE),
    re.compile(r"\bresuming\b", re.IGNORECASE),
    re.compile(r"\bretrying\b", re.IGNORECASE),
]

ANSI_ESCAPE_PATTERN = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


@dataclass
class PaneSnapshot:
    pane_id: str
    session_name: str
    window_index: str
    pane_index: str
    pane_title: str
    current_command: str
    content_hash: str
    state: str
    summary_tail: str
    message_body: str
    stable_polls: int = 0
    turn_body_hash: str = ""
    pending_work: bool = False


def _tail_lines(text: str, max_lines: int) -> str:
    lines = text.splitlines()
    if max_lines <= 0 or not lines:
        return text
    return "\n".join(lines[-max_lines:])


def strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_PATTERN.sub("", text)


def readlink_safe(path: str) -> Optional[str]:
    try:
        return os.readlink(path)
    except OSError:
        return None


def read_proc_children(pid: str) -> List[str]:
    path = f"/proc/{pid}/task/{pid}/children"
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return [child for child in handle.read().strip().split() if child]
    except OSError:
        return []


def normalize_tty_name(tty: str) -> str:
    tty = tty.strip()
    if tty.startswith("/dev/"):
        return tty[5:]
    return tty


def normalize_turn_body_for_hash(body: str) -> str:
    lines = [strip_ansi(line).rstrip() for line in body.splitlines()]
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines).strip()


def turn_body_fingerprint(body: str) -> str:
    normalized = normalize_turn_body_for_hash(body)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def tail_has_working_spinner(tail: str) -> bool:
    return bool(re.search(r"^• Working \(", tail, flags=re.MULTILINE))


def text_has_transient_noise(text: str) -> bool:
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if any(pattern.search(line) for pattern in TRANSIENT_PATTERNS):
            return True
    return False


def text_has_error_signal(text: str) -> bool:
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if any(pattern.search(line) for pattern in ERROR_PATTERNS):
            return True
    return False


def last_meaningful_line_in_tail(tail: str) -> Optional[str]:
    for raw_line in reversed(tail.splitlines()):
        line = raw_line.rstrip()
        if not line.strip():
            continue
        if PROMPT_LINE_PATTERN.search(line):
            return line
        if any(pattern.search(line) for pattern in NOISE_LINE_PATTERNS):
            continue
        return line
    return None


def looks_ready_at_prompt(full_text: str, viewport_tail: str) -> bool:
    """
    End state: bottom of the captured viewport looks like an idle prompt line,
    not a spinner / reconnect banner / streaming tail.
    """
    if tail_has_working_spinner(viewport_tail):
        return False
    if text_has_transient_noise(viewport_tail):
        return False
    line = last_meaningful_line_in_tail(viewport_tail)
    if line is not None and PROMPT_LINE_PATTERN.search(line):
        return True
    if line is None:
        return bool(PROMPT_LINE_PATTERN.search(full_text))
    return False


def assistant_turn_line_range(lines: List[str]) -> tuple[int, int]:
    """
    Line indices [start, end) for the assistant reply of the active / last completed turn.

    Codex leaves an idle input line `› ` at the bottom when a turn finishes. Using the *last*
    `› ` as the user-turn boundary makes `lines[last+1:]` empty, so error checks see no text
    while body extraction falls back to the whole pane — Feishu then shows `done` with stale
    mixed content. We treat a trailing `› ` with only blank lines after it as idle chrome and
    use the *previous* `› ` as the start of the assistant segment instead.
    """
    prompt_idxs = [i for i, ln in enumerate(lines) if PROMPT_LINE_PATTERN.search(ln.rstrip())]
    n = len(lines)
    if not prompt_idxs:
        return 0, n
    if len(prompt_idxs) == 1:
        return prompt_idxs[0] + 1, n
    last_p = prompt_idxs[-1]
    trailing_has_text = any(ln.strip() for ln in lines[last_p + 1 :])
    if not trailing_has_text:
        prev_p = prompt_idxs[-2]
        return prev_p + 1, last_p
    return last_p + 1, n


def line_is_bottom_chrome(raw_line: str) -> bool:
    line = raw_line.rstrip()
    if PROMPT_LINE_PATTERN.search(line):
        return True
    return any(pattern.search(line) for pattern in NOISE_LINE_PATTERNS)


def has_repeated_prompt_cluster_without_reply(lines: List[str]) -> bool:
    """
    Bottom-of-pane special case:
    Codex sometimes ends up showing multiple prompt lines at the bottom with only blank/model
    status chrome between them, but with no newer assistant reply. Treat that as idle so we do
    not surface the previous completed reply as if it were the latest result.
    """
    prompt_idxs = [i for i, ln in enumerate(lines) if PROMPT_LINE_PATTERN.search(ln.rstrip())]
    if len(prompt_idxs) < 2:
        return False

    cluster_size = 1
    right = prompt_idxs[-1]
    for left in reversed(prompt_idxs[:-1]):
        between = lines[left + 1 : right]
        if any(not line_is_bottom_chrome(ln) for ln in between):
            break
        cluster_size += 1
        right = left
    return cluster_size >= 2


def classify_viewport_state(full_text: str, tail_line_budget: int) -> str:
    """
    Human-ish order: look at the bottom of the screen first (loading/reconnect),
    then latest-turn errors, then whether we're parked on the prompt.
    """
    viewport_tail = _tail_lines(full_text, tail_line_budget)
    latest_turn_text = extract_latest_turn_text(full_text)
    lines = full_text.splitlines()

    if tail_has_working_spinner(viewport_tail):
        return "busy"
    if text_has_transient_noise(viewport_tail):
        return "busy"
    if has_repeated_prompt_cluster_without_reply(lines):
        return "idle"
    if text_has_error_signal(latest_turn_text):
        return "error"
    if looks_ready_at_prompt(full_text, viewport_tail):
        return "done"
    return "idle"


def extract_summary_tail(text: str, max_lines: int = 4) -> str:
    cleaned_lines: List[str] = []
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        if any(pattern.search(line) for pattern in NOISE_LINE_PATTERNS):
            continue
        cleaned_lines.append(line)
    return "\n".join(cleaned_lines[-max_lines:])


def extract_message_body(text: str, max_lines: int = 40, max_chars: int = 6000) -> str:
    cleaned_lines: List[str] = []
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        if any(pattern.search(line) for pattern in NOISE_LINE_PATTERNS):
            continue
        if is_transcript_noise_line(line):
            continue
        cleaned_lines.append(line)
    cleaned_lines = strip_activity_log_lines(cleaned_lines)
    body = "\n".join(cleaned_lines[-max_lines:])
    if len(body) <= max_chars:
        return body
    keep = max_chars // 2
    return f"{body[:keep].rstrip()}\n\n... [truncated] ...\n\n{body[-keep:].lstrip()}"


def truncate_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    keep = max_chars // 2
    return f"{text[:keep].rstrip()}\n\n... [truncated] ...\n\n{text[-keep:].lstrip()}"


def strip_codex_reply_hint_footer(body: str) -> str:
    """
    Codex prints a trailing hint block (how to reply in Feishu). It may wrap across lines so
    substring checks on single lines miss — drop from the first footer line to EOF.
    """
    lines = body.splitlines()
    out: List[str] = []
    for line in lines:
        if "回复我时" in line or "如果同一 session" in line:
            break
        out.append(line)
    return "\n".join(out).rstrip()


def extract_latest_turn_body(text: str, max_lines: int = 120, max_chars: int = 20000) -> str:
    """
    Body = assistant output for the last completed turn (between user `›` lines), not the
    visible viewport tail alone. Source text is tmux capture-pane scrollback (see
    capture-history-lines). Very long turns keep only the last `max_lines` assistant lines.
    """
    lines = text.splitlines()
    if has_repeated_prompt_cluster_without_reply(lines):
        return ""
    start, end = assistant_turn_line_range(lines)
    if start >= end:
        return strip_codex_reply_hint_footer(
            extract_message_body(text, max_lines=max_lines, max_chars=max_chars)
        )

    candidate_lines: List[str] = []
    for raw_line in lines[start:end]:
        line = raw_line.rstrip()
        if PROMPT_LINE_PATTERN.search(line):
            break
        if any(pattern.search(line) for pattern in NOISE_LINE_PATTERNS):
            continue
        candidate_lines.append(line)

    if len(candidate_lines) > max_lines:
        candidate_lines = candidate_lines[-max_lines:]
    candidate_lines = strip_activity_log_lines(candidate_lines)
    body = "\n".join(candidate_lines).strip()
    body = strip_codex_reply_hint_footer(body)
    if not body:
        return strip_codex_reply_hint_footer(
            extract_message_body(text, max_lines=max_lines, max_chars=max_chars)
        )
    if len(body) <= max_chars:
        return body
    keep = max_chars // 2
    return f"{body[:keep].rstrip()}\n\n... [truncated] ...\n\n{body[-keep:].lstrip()}"


def strip_activity_log_lines(lines: List[str]) -> List[str]:
    """
    Codex panes mix natural-language commentary with operation transcript blocks such as:
    - `• Ran ...`
    - `• Edited ...`
    - indented command output / diff hunks under those bullets

    Feishu updates should carry the human-readable message, not the execution transcript.
    """
    cleaned: List[str] = []
    skipping_activity_block = False

    for raw_line in lines:
        line = raw_line.rstrip()
        stripped = line.strip()

        if any(pattern.search(line) for pattern in ACTIVITY_BULLET_PATTERNS):
            skipping_activity_block = True
            continue

        if skipping_activity_block:
            if not stripped:
                continue
            if line.startswith(" ") or line.startswith("\t") or line.startswith("│") or line.startswith("└"):
                continue
            if stripped.startswith("• "):
                skipping_activity_block = False
            else:
                skipping_activity_block = False

        if any(pattern.search(line) for pattern in NOISE_LINE_PATTERNS):
            continue
        if is_transcript_noise_line(line):
            continue
        cleaned.append(line)

    while cleaned and not cleaned[-1].strip():
        cleaned.pop()
    return cleaned


def is_transcript_noise_line(line: str) -> bool:
    return any(pattern.search(line) for pattern in TRANSCRIPT_LINE_PATTERNS)


def extract_text_from_message_content(content: List[dict]) -> str:
    parts: List[str] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        if item.get("type") != "output_text":
            continue
        text = item.get("text")
        if isinstance(text, str):
            parts.append(text)
    return "".join(parts).strip()


def extract_latest_final_answer_from_session_rows(rows: List[dict]) -> str:
    for row in reversed(rows):
        if row.get("type") != "response_item":
            continue
        payload = row.get("payload")
        if not isinstance(payload, dict):
            continue
        if payload.get("type") != "message":
            continue
        if payload.get("role") != "assistant":
            continue
        if payload.get("phase") != "final_answer":
            continue
        content = payload.get("content")
        if not isinstance(content, list):
            continue
        text = extract_text_from_message_content(content)
        if text:
            return text
    return ""


def extract_session_progress(rows: List[dict]) -> Dict[str, object]:
    latest_user_idx = 0
    latest_final_answer_idx = 0
    latest_final_answer_text = ""

    for idx, row in enumerate(rows, 1):
        if row.get("type") != "response_item":
            continue
        payload = row.get("payload")
        if not isinstance(payload, dict):
            continue
        if payload.get("type") != "message":
            continue

        role = payload.get("role")
        if role == "user":
            latest_user_idx = idx
            continue

        if role != "assistant" or payload.get("phase") != "final_answer":
            continue

        content = payload.get("content")
        if not isinstance(content, list):
            continue
        text = extract_text_from_message_content(content)
        if not text:
            continue
        latest_final_answer_idx = idx
        latest_final_answer_text = text

    current_final_answer = ""
    if latest_final_answer_idx > latest_user_idx:
        current_final_answer = latest_final_answer_text

    return {
        "latest_user_idx": latest_user_idx,
        "latest_final_answer_idx": latest_final_answer_idx,
        "latest_final_answer_text": latest_final_answer_text,
        "current_final_answer": current_final_answer,
    }


def load_session_rows(session_path: str) -> List[dict]:
    with open(session_path, "r", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def find_session_jsonl_in_fd_targets(targets: List[str]) -> Optional[str]:
    for target in targets:
        if "/.codex/sessions/" not in target or not target.endswith(".jsonl"):
            continue
        return target
    return None


def list_fd_targets(pid: str) -> List[str]:
    fd_dir = f"/proc/{pid}/fd"
    if not os.path.isdir(fd_dir):
        return []
    targets: List[str] = []
    for fd_name in os.listdir(fd_dir):
        target = readlink_safe(os.path.join(fd_dir, fd_name))
        if target:
            targets.append(target)
    return targets


def list_pids_for_tty(tty: str) -> List[str]:
    normalized = normalize_tty_name(tty)
    if not normalized:
        return []
    result = subprocess.run(
        ["ps", "-eo", "pid=,tty="],
        check=True,
        capture_output=True,
        text=True,
    )
    pids: List[str] = []
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        pid, proc_tty = parts
        if proc_tty == normalized:
            pids.append(pid)
    return pids


def find_session_jsonl_for_pane(pane_pid: str, pane_tty: str) -> Optional[str]:
    candidates: List[str] = []
    candidates.extend(list_pids_for_tty(pane_tty))
    if pane_pid and pane_pid not in candidates:
        candidates.append(pane_pid)

    if not candidates:
        return None

    queue = list(candidates)
    visited = set()
    while queue:
        pid = queue.pop(0)
        if pid in visited:
            continue
        visited.add(pid)

        target = find_session_jsonl_in_fd_targets(list_fd_targets(pid))
        if target:
            return target

        queue.extend(read_proc_children(pid))
    return None


def extract_latest_turn_text(text: str) -> str:
    lines = text.splitlines()
    start, end = assistant_turn_line_range(lines)
    return "\n".join(lines[start:end])


def detect_error_summary(text: str, max_lines: int = 3) -> str:
    matched_lines: List[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if any(pattern.search(line) for pattern in ERROR_PATTERNS):
            matched_lines.append(line)
    return "\n".join(matched_lines[-max_lines:])


def detect_transient_summary(text: str, max_lines: int = 3) -> str:
    matched_lines: List[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if any(pattern.search(line) for pattern in TRANSIENT_PATTERNS):
            matched_lines.append(line)
    return "\n".join(matched_lines[-max_lines:])


def should_emit_event(
    previous: Optional[PaneSnapshot],
    current: PaneSnapshot,
    min_stable_polls: int,
) -> bool:
    """
    Emit only for a completed interaction:
    - This pane must have entered a real busy phase earlier (pending_work).
    - Terminal UI must stay stable for consecutive polls (turn_body_hash).
    - Avoid firing on reconnect/transient bottoms (handled by classify_viewport_state).
    """
    if current.state not in {"done", "error"}:
        return False
    if previous is None:
        return False
    if not current.pending_work:
        return False
    if current.stable_polls < min_stable_polls:
        return False
    if previous.stable_polls >= min_stable_polls:
        return False
    return True


def should_emit_busy_started(
    previous: Optional[PaneSnapshot],
    current: PaneSnapshot,
) -> bool:
    if current.state != "busy":
        return False
    if previous is None:
        return True
    if previous.state == "busy":
        return False
    if previous.pending_work:
        return False
    return True


def looks_like_codex_pane(current_command: str, text: str) -> bool:
    if current_command in {"node", "codex"}:
        return True
    codex_markers = [
        "Use /skills to list available skills",
        "esc to interrupt",
        "gpt-5.",
        "• Working (",
    ]
    return any(marker in text for marker in codex_markers)


def build_event_payload(snapshot: PaneSnapshot, host: str, timestamp: str) -> Dict[str, str]:
    task = snapshot.pane_title or f"{snapshot.session_name}:{snapshot.window_index}.{snapshot.pane_index}"
    return {
        "host": host,
        "session": snapshot.session_name,
        "window": snapshot.window_index,
        "pane": snapshot.pane_id,
        "task": task,
        "status": snapshot.state,
        "ts": timestamp,
        "tail": snapshot.summary_tail,
        "body": snapshot.message_body,
    }


def build_busy_payload(snapshot: PaneSnapshot, host: str, timestamp: str) -> Dict[str, str]:
    payload = build_event_payload(snapshot, host=host, timestamp=timestamp)
    payload["status"] = "busy"
    payload["tail"] = "Codex 正在处理这一轮消息。"
    payload["body"] = "Codex 正在处理这一轮消息，完成后会再次推送最终答复。"
    return payload


def run_tmux(args: List[str]) -> str:
    result = subprocess.run(
        ["tmux", *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def list_candidate_panes(session_filter: Optional[str], pane_filter: Optional[str]) -> List[Dict[str, str]]:
    output = run_tmux(
        [
            "list-panes",
            "-a",
            "-F",
            "#{session_name}\t#{window_index}\t#{pane_index}\t#{pane_id}\t#{pane_current_command}\t#{pane_title}\t#{pane_pid}\t#{pane_tty}",
        ]
    )
    panes: List[Dict[str, str]] = []
    for line in output.splitlines():
        parts = line.split("\t")
        if len(parts) != 8:
            continue
        pane = {
            "session_name": parts[0],
            "window_index": parts[1],
            "pane_index": parts[2],
            "pane_id": parts[3],
            "current_command": parts[4],
            "pane_title": parts[5],
            "pane_pid": parts[6],
            "pane_tty": parts[7],
        }
        if session_filter and session_filter not in pane["session_name"]:
            continue
        if pane_filter and pane_filter not in pane["pane_id"] and pane_filter not in pane["pane_title"]:
            continue
        panes.append(pane)
    return panes


def capture_snapshot(
    pane: Dict[str, str],
    summary_lines: int,
    capture_history_lines: int,
    body_lines: int,
    body_chars: int,
    ui_tail_lines: int,
) -> tuple[PaneSnapshot, str]:
    content = run_tmux(["capture-pane", "-p", "-S", f"-{capture_history_lines}", "-t", pane["pane_id"]])
    content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
    state = classify_viewport_state(content, ui_tail_lines)
    latest_turn_text = extract_latest_turn_text(content)
    session_path = find_session_jsonl_for_pane(pane.get("pane_pid", ""), pane.get("pane_tty", ""))
    final_answer = ""
    latest_final_answer_idx = 0
    if session_path:
        try:
            progress = extract_session_progress(load_session_rows(session_path))
            final_answer = str(progress.get("current_final_answer", ""))
            latest_final_answer_idx = int(progress.get("latest_final_answer_idx", 0))
        except (OSError, json.JSONDecodeError):
            final_answer = ""
            latest_final_answer_idx = 0

    if state == "error":
        summary_tail = detect_error_summary(latest_turn_text, max_lines=summary_lines)
        message_body = detect_error_summary(latest_turn_text, max_lines=8)
    else:
        session_summary = extract_summary_tail(final_answer, max_lines=summary_lines) if final_answer else ""
        summary_tail = session_summary or extract_summary_tail(latest_turn_text, max_lines=summary_lines)
        message_body = (
            truncate_text(final_answer, body_chars)
            if final_answer
            else extract_latest_turn_body(content, max_lines=body_lines, max_chars=body_chars)
        )
        if not final_answer and state == "done":
            # Prompt can appear before the current turn's final_answer is flushed to session JSONL.
            # Avoid emitting the previous turn's answer under a new done event.
            state = "busy"
            summary_tail = ""
            message_body = ""
    turn_body_hash = turn_body_fingerprint(message_body)
    return PaneSnapshot(
        pane_id=pane["pane_id"],
        session_name=pane["session_name"],
        window_index=pane["window_index"],
        pane_index=pane["pane_index"],
        pane_title=pane["pane_title"],
        current_command=pane["current_command"],
        content_hash=content_hash,
        state=state,
        summary_tail=summary_tail,
        message_body=message_body,
        turn_body_hash=turn_body_hash,
    ), content


def load_state(path: str) -> Dict[str, PaneSnapshot]:
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as handle:
        raw = json.load(handle)
    snapshots: Dict[str, PaneSnapshot] = {}
    for pane_id, snapshot in raw.items():
        snapshot.setdefault("message_body", snapshot.get("summary_tail", ""))
        snapshot.setdefault("stable_polls", 0)
        snapshot.setdefault("turn_body_hash", "")
        snapshot.setdefault("pending_work", False)
        snapshots[pane_id] = PaneSnapshot(**snapshot)
    return snapshots


def save_state(path: str, snapshots: Dict[str, PaneSnapshot]) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({pane_id: asdict(snapshot) for pane_id, snapshot in snapshots.items()}, handle, ensure_ascii=False, indent=2)


def post_event(webhook_url: str, payload: Dict[str, str], timeout_seconds: float) -> None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        webhook_url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout_seconds) as response:
        response.read()


def iso_timestamp() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def default_state_path() -> str:
    return os.path.expanduser("~/.cache/codex_tmux_watcher/state.json")


def scan_once(args: argparse.Namespace) -> int:
    previous_snapshots = load_state(args.state_file)
    current_snapshots: Dict[str, PaneSnapshot] = {}
    host = args.host or socket.gethostname()

    try:
        panes = list_candidate_panes(args.session_filter, args.pane_filter)
    except subprocess.CalledProcessError as exc:
        print(f"failed to list tmux panes: {exc.stderr.strip()}", file=sys.stderr)
        return 2

    for pane in panes:
        try:
            snapshot, content = capture_snapshot(
                pane,
                summary_lines=args.summary_lines,
                capture_history_lines=args.capture_history_lines,
                body_lines=args.body_lines,
                body_chars=args.body_chars,
                ui_tail_lines=args.ui_tail_lines,
            )
        except subprocess.CalledProcessError:
            continue
        if not args.include_all_panes and not looks_like_codex_pane(snapshot.current_command, content):
            continue
        previous = previous_snapshots.get(snapshot.pane_id)

        if snapshot.state in ("done", "error"):
            if (
                previous
                and previous.state in ("done", "error")
                and previous.state == snapshot.state
                and previous.turn_body_hash == snapshot.turn_body_hash
            ):
                snapshot.stable_polls = previous.stable_polls + 1
            else:
                snapshot.stable_polls = 1
        else:
            snapshot.stable_polls = 0

        pending_work = bool(previous.pending_work) if previous else False
        if snapshot.state == "busy":
            pending_work = True
        snapshot.pending_work = pending_work

        current_snapshots[snapshot.pane_id] = snapshot
        if should_emit_busy_started(previous, snapshot):
            payload = build_busy_payload(snapshot, host=host, timestamp=iso_timestamp())
            try:
                post_event(args.webhook_url, payload, timeout_seconds=args.webhook_timeout)
                if args.verbose:
                    print(json.dumps(payload, ensure_ascii=False), flush=True)
            except Exception as exc:
                print(f"failed to post busy event for {snapshot.pane_id}: {exc}", file=sys.stderr)
        if should_emit_event(previous, snapshot, args.min_stable_polls):
            payload = build_event_payload(snapshot, host=host, timestamp=iso_timestamp())
            try:
                post_event(args.webhook_url, payload, timeout_seconds=args.webhook_timeout)
                if args.verbose:
                    print(json.dumps(payload, ensure_ascii=False), flush=True)
            except Exception as exc:
                print(f"failed to post event for {snapshot.pane_id}: {exc}", file=sys.stderr)
            snapshot.pending_work = False
            current_snapshots[snapshot.pane_id] = snapshot

    save_state(args.state_file, current_snapshots)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Watch tmux panes running Codex and emit done events.")
    parser.add_argument("--webhook-url", default="http://127.0.0.1:28790/codex-event")
    parser.add_argument("--host", default=None)
    parser.add_argument("--session-filter", default=None)
    parser.add_argument("--pane-filter", default=None)
    parser.add_argument("--summary-lines", type=int, default=4)
    parser.add_argument("--body-lines", type=int, default=120)
    parser.add_argument("--body-chars", type=int, default=20000)
    parser.add_argument("--capture-history-lines", type=int, default=300)
    parser.add_argument(
        "--ui-tail-lines",
        type=int,
        default=36,
        help="How many bottom lines of the captured pane classify loading/reconnect vs idle prompt.",
    )
    parser.add_argument("--interval", type=float, default=0.8)
    parser.add_argument("--webhook-timeout", type=float, default=3.0)
    parser.add_argument("--state-file", default=default_state_path())
    parser.add_argument("--include-all-panes", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--min-stable-polls", type=int, default=2)
    parser.add_argument("--once", action="store_true")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.verbose:
        print(
            f"watching tmux codex panes: webhook={args.webhook_url} interval={args.interval}s "
            f"session_filter={args.session_filter or '*'} pane_filter={args.pane_filter or '*'}",
            flush=True,
        )
    if args.once:
        return scan_once(args)

    while True:
        scan_once(args)
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
