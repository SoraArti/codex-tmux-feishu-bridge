#!/usr/bin/env python3
import argparse
import hashlib
import json
import os
import re
import socket
import subprocess
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Optional, Tuple
from urllib import error, request


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 28790
DEFAULT_STATE_FILE = os.path.expanduser("~/.cache/codex_tmux_watcher/bridge_state.json")
MAX_RECENT_EVENTS = 200
MAX_ROUTINGS = 200
REPLY_PREFIX = "回"
DEFAULT_FEISHU_POLL_INTERVAL = 3.0
DEFAULT_FEISHU_API_TIMEOUT = 15.0


@dataclass
class RoutingEntry:
    reply_code: str
    session_code: str
    pane_id: str
    session_name: str
    task: str
    body_hash: str
    ts: str


@dataclass
class BridgeState:
    recent_event_keys: List[str]
    routings: List[RoutingEntry]
    processed_message_ids: List[str]


def iso_timestamp() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def default_state() -> BridgeState:
    return BridgeState(recent_event_keys=[], routings=[], processed_message_ids=[])


def load_state(path: str) -> BridgeState:
    if not os.path.exists(path):
        return default_state()
    with open(path, "r", encoding="utf-8") as handle:
        raw = json.load(handle)
    routings = [RoutingEntry(**item) for item in raw.get("routings", [])]
    return BridgeState(
        recent_event_keys=list(raw.get("recent_event_keys", [])),
        routings=routings,
        processed_message_ids=list(raw.get("processed_message_ids", [])),
    )


def save_state(path: str, state: BridgeState) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(
            {
                "recent_event_keys": state.recent_event_keys[-MAX_RECENT_EVENTS:],
                "routings": [asdict(item) for item in state.routings[-MAX_ROUTINGS:]],
                "processed_message_ids": state.processed_message_ids[-MAX_RECENT_EVENTS:],
            },
            handle,
            ensure_ascii=False,
            indent=2,
        )


def body_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:6]


def event_dedupe_key(payload: Dict[str, str]) -> str:
    parts = [
        payload.get("host", ""),
        payload.get("session", ""),
        payload.get("pane", ""),
        payload.get("status", ""),
        hashlib.sha256(payload.get("body", "").encode("utf-8")).hexdigest(),
    ]
    return "|".join(parts)


def make_reply_code(payload: Dict[str, str]) -> str:
    session = payload.get("session", "")
    pane = payload.get("pane", "").lstrip("%")
    digest = body_hash(payload.get("body", ""))
    return f"{session}-p{pane}-{digest}"


def format_feishu_message(payload: Dict[str, str], reply_code: str) -> str:
    session_code = payload.get("session", "")
    status = payload.get("status", "")
    status_emoji = "✅" if status == "done" else "❌" if status == "error" else "ℹ️"
    body = payload.get("body", "").strip() or "(empty)"
    lines = [
        f"{status_emoji} Codex 状态更新",
        f"主机：{payload.get('host', '')}",
        f"会话：{session_code}",
        f"Pane：{payload.get('pane', '')}",
        f"任务：{payload.get('task', '')}",
        f"状态：{status}",
        f"时间：{payload.get('ts', '')}",
        f"会话码：{session_code}",
        f"回复码：{reply_code}",
        "正文：",
        body,
        f"回复我时可直接发：{REPLY_PREFIX} {session_code} 你的内容",
        f"如果同一 session 并发很多，也可以更精确地发：{REPLY_PREFIX} {reply_code} 你的内容",
    ]
    return "\n".join(lines)


def send_feishu_webhook(webhook_url: str, text: str, timeout_seconds: float) -> None:
    data = json.dumps(
        {"msg_type": "text", "content": {"text": text}},
        ensure_ascii=False,
    ).encode("utf-8")
    req = request.Request(
        webhook_url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with request.urlopen(req, timeout=timeout_seconds) as resp:
        resp.read()


def parse_reply_command(text: str) -> Optional[Tuple[str, str]]:
    text = text.strip()
    if not text.startswith(REPLY_PREFIX):
        return None
    match = re.match(rf"^{REPLY_PREFIX}\s+(\S+)\s+([\s\S]+)$", text)
    if not match:
        return None
    return match.group(1), match.group(2).strip()


def extract_route_text_for_session(text: str, session_code: str) -> Optional[str]:
    if session_code not in text:
        return None
    cleaned = text.strip()
    cleaned = re.sub(rf"^\s*{REPLY_PREFIX}\s*@?{re.escape(session_code)}", "", cleaned).strip()
    cleaned = re.sub(rf"^\s*@?{re.escape(session_code)}", "", cleaned).strip()
    if cleaned == text.strip():
        cleaned = cleaned.replace(session_code, "", 1).strip()
    cleaned = re.sub(r"^\s*[:：,\-]+\s*", "", cleaned).strip()
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned or None


def extract_route_for_known_sessions(text: str, session_codes: List[str]) -> Optional[Tuple[str, str]]:
    for session_code in session_codes:
        routed = extract_route_text_for_session(text, session_code)
        if routed is not None:
            return session_code, routed
    return None


def extract_text_from_feishu_event(payload: Dict[str, object]) -> Optional[str]:
    if "text" in payload and isinstance(payload["text"], str):
        return payload["text"].strip()

    event = payload.get("event")
    if not isinstance(event, dict):
        return None
    message = event.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if not isinstance(content, str):
        return None
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return None
    text = parsed.get("text")
    if isinstance(text, str):
        return text.strip()
    return None


def find_routing_target(state: BridgeState, code: str) -> Optional[RoutingEntry]:
    for item in reversed(state.routings):
        if item.reply_code == code:
            return item
    for item in reversed(state.routings):
        if item.session_code == code:
            return item
    return None


def list_known_session_codes(state: BridgeState) -> List[str]:
    seen = set()
    out: List[str] = []
    for item in reversed(state.routings):
        if item.session_code in seen:
            continue
        seen.add(item.session_code)
        out.append(item.session_code)
    return out


def normalize_reply_text(text: str) -> str:
    return text.rstrip("\r\n")


def build_tmux_send_sequence(pane_id: str, text: str) -> List[List[str]]:
    normalized = normalize_reply_text(text)
    return [
        ["tmux", "send-keys", "-t", pane_id, "-l", normalized],
        ["tmux", "send-keys", "-t", pane_id, "C-m"],
        ["tmux", "send-keys", "-t", pane_id, "C-j"],
    ]


def send_text_to_tmux_pane(pane_id: str, text: str) -> None:
    commands = build_tmux_send_sequence(pane_id, text)
    for idx, cmd in enumerate(commands):
        subprocess.run(cmd, check=True)
        if idx == 0:
            time.sleep(0.15)
        elif idx == 1:
            time.sleep(0.05)


class BridgeHandler(BaseHTTPRequestHandler):
    server_version = "FeishuCodexBridge/0.1"

    def log_message(self, fmt: str, *args) -> None:
        return

    def _read_json(self) -> Dict[str, object]:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def _write_json(self, status: int, payload: Dict[str, object]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    @property
    def bridge(self) -> "BridgeServer":
        return self.server.bridge  # type: ignore[attr-defined]

    def do_GET(self) -> None:
        if self.path == "/health":
            self._write_json(200, {"ok": True, "host": socket.gethostname()})
            return
        self._write_json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        if self.path == "/codex-event":
            self.handle_codex_event()
            return
        if self.path == "/feishu/event":
            self.handle_feishu_event()
            return
        if self.path == "/reply":
            self.handle_reply_event()
            return
        self._write_json(404, {"ok": False, "error": "not found"})

    def handle_codex_event(self) -> None:
        payload = self._read_json()
        if not isinstance(payload, dict):
            self._write_json(400, {"ok": False, "error": "invalid json"})
            return
        result = self.bridge.process_codex_event(payload)
        self._write_json(200, result)

    def handle_feishu_event(self) -> None:
        payload = self._read_json()
        if not isinstance(payload, dict):
            self._write_json(400, {"ok": False, "error": "invalid json"})
            return
        if "challenge" in payload:
            self._write_json(200, {"challenge": payload["challenge"]})
            return
        result = self.bridge.process_reply_payload(payload)
        self._write_json(200, result)

    def handle_reply_event(self) -> None:
        payload = self._read_json()
        if not isinstance(payload, dict):
            self._write_json(400, {"ok": False, "error": "invalid json"})
            return
        result = self.bridge.process_reply_payload(payload)
        self._write_json(200, result)


class BridgeServer:
    def __init__(
        self,
        state_file: str,
        feishu_webhook_url: str,
        webhook_timeout: float,
        feishu_app_id: str,
        feishu_app_secret: str,
        feishu_poll_chat_id: str,
        feishu_poll_interval: float,
        feishu_api_timeout: float,
    ) -> None:
        self.state_file = state_file
        self.feishu_webhook_url = feishu_webhook_url
        self.webhook_timeout = webhook_timeout
        self.feishu_app_id = feishu_app_id
        self.feishu_app_secret = feishu_app_secret
        self.feishu_poll_chat_id = feishu_poll_chat_id
        self.feishu_poll_interval = feishu_poll_interval
        self.feishu_api_timeout = feishu_api_timeout
        self.lock = threading.Lock()
        self._token = ""
        self._token_expire_at = 0.0

    def process_codex_event(self, payload: Dict[str, object]) -> Dict[str, object]:
        normalized = {k: str(v) for k, v in payload.items()}
        key = event_dedupe_key(normalized)
        reply_code = make_reply_code(normalized)
        session_code = normalized.get("session", "")
        text = format_feishu_message(normalized, reply_code)
        with self.lock:
            state = load_state(self.state_file)
            if key in state.recent_event_keys:
                return {"ok": True, "deduped": True, "reply_code": reply_code}
            state.recent_event_keys.append(key)
            state.routings.append(
                RoutingEntry(
                    reply_code=reply_code,
                    session_code=session_code,
                    pane_id=normalized.get("pane", ""),
                    session_name=session_code,
                    task=normalized.get("task", ""),
                    body_hash=body_hash(normalized.get("body", "")),
                    ts=normalized.get("ts", iso_timestamp()),
                )
            )
            save_state(self.state_file, state)

        if self.feishu_webhook_url:
            send_feishu_webhook(self.feishu_webhook_url, text, self.webhook_timeout)
        elif self.feishu_poll_chat_id and self.feishu_app_id and self.feishu_app_secret:
            self.send_feishu_chat_message(text)

        return {"ok": True, "reply_code": reply_code, "session_code": session_code}

    def process_reply_payload(self, payload: Dict[str, object]) -> Dict[str, object]:
        text = extract_text_from_feishu_event(payload)
        if not text:
            return {"ok": True, "ignored": True, "reason": "no_text"}
        code = None
        reply_text = None
        parsed = parse_reply_command(text)
        with self.lock:
            state = load_state(self.state_file)
        if parsed:
            code, reply_text = parsed
        else:
            routed = extract_route_for_known_sessions(text, list_known_session_codes(state))
            if routed is None:
                return {"ok": True, "ignored": True, "reason": "no_route_command"}
            code, reply_text = routed

        target = find_routing_target(state, code)
        if target is None:
            return {"ok": False, "error": "route_not_found", "code": code}
        send_text_to_tmux_pane(target.pane_id, reply_text)
        return {"ok": True, "pane": target.pane_id, "session": target.session_name, "code": code}

    def get_tenant_access_token(self) -> str:
        now = time.time()
        if self._token and now < self._token_expire_at - 60:
            return self._token

        url = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
        data = json.dumps(
            {"app_id": self.feishu_app_id, "app_secret": self.feishu_app_secret},
            ensure_ascii=False,
        ).encode("utf-8")
        req = request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        with request.urlopen(req, timeout=self.feishu_api_timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        token = payload.get("tenant_access_token")
        if not isinstance(token, str) or not token:
            raise RuntimeError(f"failed to get tenant_access_token: {payload}")
        expire = payload.get("expire", 7200)
        self._token = token
        self._token_expire_at = now + float(expire)
        return token

    def list_chat_messages(self) -> List[Dict[str, object]]:
        token = self.get_tenant_access_token()
        params = (
            f"container_id_type=chat&container_id={self.feishu_poll_chat_id}"
            "&page_size=20&sort_type=ByCreateTimeDesc"
        )
        url = f"https://open.feishu.cn/open-apis/im/v1/messages?{params}"
        req = request.Request(
            url,
            headers={"Authorization": f"Bearer {token}"},
            method="GET",
        )
        with request.urlopen(req, timeout=self.feishu_api_timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        data = payload.get("data")
        if not isinstance(data, dict):
            return []
        items = data.get("items")
        if not isinstance(items, list):
            return []
        out: List[Dict[str, object]] = []
        for item in items:
            if isinstance(item, dict):
                out.append(item)
        return out

    def send_feishu_chat_message(self, text: str) -> None:
        token = self.get_tenant_access_token()
        url = "https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type=chat_id"
        payload = {
            "receive_id": self.feishu_poll_chat_id,
            "msg_type": "text",
            "content": json.dumps({"text": text}, ensure_ascii=False),
        }
        req = request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=utf-8",
            },
            method="POST",
        )
        with request.urlopen(req, timeout=self.feishu_api_timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if data.get("code") not in (0, "0", None):
            raise RuntimeError(f"failed to send feishu chat message: {data}")

    def extract_message_text(self, item: Dict[str, object]) -> Optional[str]:
        body = item.get("body")
        if not isinstance(body, dict):
            return None
        content = body.get("content")
        if not isinstance(content, str):
            return None
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            return None
        text = parsed.get("text")
        if isinstance(text, str):
            return text.strip()
        return None

    def is_message_from_app(self, item: Dict[str, object]) -> bool:
        sender = item.get("sender")
        if not isinstance(sender, dict):
            return False
        sender_type = sender.get("sender_type")
        return sender_type == "app"

    def poll_feishu_messages_once(self) -> None:
        if not (self.feishu_app_id and self.feishu_app_secret and self.feishu_poll_chat_id):
            return
        items = self.list_chat_messages()
        items = list(reversed(items))
        for item in items:
            message_id = str(item.get("message_id", "")).strip()
            if not message_id:
                continue
            with self.lock:
                state = load_state(self.state_file)
                if message_id in state.processed_message_ids:
                    continue
            if self.is_message_from_app(item):
                with self.lock:
                    state = load_state(self.state_file)
                    state.processed_message_ids.append(message_id)
                    save_state(self.state_file, state)
                continue
            text = self.extract_message_text(item)
            if text:
                self.process_reply_payload({"text": text})
            with self.lock:
                state = load_state(self.state_file)
                state.processed_message_ids.append(message_id)
                save_state(self.state_file, state)

    def run_poll_loop(self) -> None:
        while True:
            try:
                self.poll_feishu_messages_once()
            except Exception as exc:
                print(f"feishu poll failed: {type(exc).__name__}: {exc}", flush=True)
            time.sleep(self.feishu_poll_interval)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Bridge Codex watcher events to Feishu and route replies back to tmux.")
    parser.add_argument("--host", default=os.environ.get("BRIDGE_HOST", DEFAULT_HOST))
    parser.add_argument("--port", type=int, default=int(os.environ.get("BRIDGE_PORT", str(DEFAULT_PORT))))
    parser.add_argument("--state-file", default=os.environ.get("BRIDGE_STATE_FILE", DEFAULT_STATE_FILE))
    parser.add_argument("--feishu-webhook-url", default=os.environ.get("FEISHU_WEBHOOK_URL", ""))
    parser.add_argument("--webhook-timeout", type=float, default=float(os.environ.get("FEISHU_WEBHOOK_TIMEOUT", "3.0")))
    parser.add_argument("--feishu-app-id", default=os.environ.get("FEISHU_APP_ID", ""))
    parser.add_argument("--feishu-app-secret", default=os.environ.get("FEISHU_APP_SECRET", ""))
    parser.add_argument("--feishu-poll-chat-id", default=os.environ.get("FEISHU_POLL_CHAT_ID", ""))
    parser.add_argument(
        "--feishu-poll-interval",
        type=float,
        default=float(os.environ.get("FEISHU_POLL_INTERVAL", str(DEFAULT_FEISHU_POLL_INTERVAL))),
    )
    parser.add_argument(
        "--feishu-api-timeout",
        type=float,
        default=float(os.environ.get("FEISHU_API_TIMEOUT", str(DEFAULT_FEISHU_API_TIMEOUT))),
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    bridge = BridgeServer(
        state_file=args.state_file,
        feishu_webhook_url=args.feishu_webhook_url,
        webhook_timeout=args.webhook_timeout,
        feishu_app_id=args.feishu_app_id,
        feishu_app_secret=args.feishu_app_secret,
        feishu_poll_chat_id=args.feishu_poll_chat_id,
        feishu_poll_interval=args.feishu_poll_interval,
        feishu_api_timeout=args.feishu_api_timeout,
    )
    if args.feishu_app_id and args.feishu_app_secret and args.feishu_poll_chat_id:
        threading.Thread(target=bridge.run_poll_loop, daemon=True).start()
    server = ThreadingHTTPServer((args.host, args.port), BridgeHandler)
    server.bridge = bridge  # type: ignore[attr-defined]
    print(
        f"feishu bridge listening on http://{args.host}:{args.port} "
        f"state_file={args.state_file} webhook={'set' if args.feishu_webhook_url else 'unset'}",
        flush=True,
    )
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
