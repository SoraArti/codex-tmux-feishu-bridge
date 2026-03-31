import unittest

from codex_watcher.feishu_codex_bridge import (
    build_tmux_send_sequence,
    extract_route_text_for_session,
    extract_route_for_known_sessions,
    extract_text_from_feishu_event,
    format_feishu_message,
    make_reply_code,
    normalize_reply_text,
    parse_reply_command,
)


class FeishuCodexBridgeTests(unittest.TestCase):
    def test_parse_reply_command(self) -> None:
        self.assertEqual(parse_reply_command("回 x1 你好"), ("x1", "你好"))
        self.assertEqual(parse_reply_command("回 x1-p0-abc test"), ("x1-p0-abc", "test"))
        self.assertIsNone(parse_reply_command("hello"))

    def test_extract_text_from_feishu_event(self) -> None:
        payload = {
            "event": {
                "message": {
                    "content": "{\"text\":\"回 x1 你好\"}",
                }
            }
        }
        self.assertEqual(extract_text_from_feishu_event(payload), "回 x1 你好")

    def test_format_feishu_message(self) -> None:
        payload = {
            "host": "yj1",
            "session": "x1",
            "pane": "%0",
            "task": "yj1",
            "status": "done",
            "ts": "2026-03-30T20:00:00+08:00",
            "body": "完整回答",
        }
        reply_code = make_reply_code(payload)
        text = format_feishu_message(payload, reply_code)
        self.assertIn("✅ Codex 状态更新", text)
        self.assertIn("会话码：x1", text)
        self.assertIn("回复码：", text)
        self.assertIn("完整回答", text)

    def test_extract_route_text_for_session(self) -> None:
        self.assertEqual(extract_route_text_for_session("回 x1 继续", "x1"), "继续")
        self.assertEqual(extract_route_text_for_session("x1 继续看", "x1"), "继续看")
        self.assertEqual(extract_route_text_for_session("@x1 继续", "x1"), "继续")
        self.assertEqual(extract_route_text_for_session("帮我转给 x1 继续看报错", "x1"), "帮我转给 继续看报错")
        self.assertIsNone(extract_route_text_for_session("只提到 x2", "x1"))

    def test_extract_route_for_known_sessions(self) -> None:
        sessions = ["x1", "x2", "x3"]
        self.assertEqual(extract_route_for_known_sessions("x2 继续看", sessions), ("x2", "继续看"))
        self.assertEqual(extract_route_for_known_sessions("回 x3 看报错", sessions), ("x3", "看报错"))
        self.assertIsNone(extract_route_for_known_sessions("hello", sessions))

    def test_normalize_reply_text(self) -> None:
        self.assertEqual(normalize_reply_text("你好\n"), "你好")
        self.assertEqual(normalize_reply_text("你好\r\n"), "你好")

    def test_build_tmux_send_sequence_uses_ctrl_m_and_ctrl_j(self) -> None:
        cmds = build_tmux_send_sequence("%0", "你好\n")
        self.assertEqual(
            cmds,
            [
                ["tmux", "send-keys", "-t", "%0", "-l", "你好"],
                ["tmux", "send-keys", "-t", "%0", "C-m"],
                ["tmux", "send-keys", "-t", "%0", "C-j"],
            ],
        )


if __name__ == "__main__":
    unittest.main()
