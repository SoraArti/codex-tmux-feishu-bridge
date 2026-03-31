import unittest

from codex_watcher.codex_tmux_watcher import (
    classify_viewport_state,
    extract_latest_turn_body,
    extract_latest_final_answer_from_session_rows,
    extract_session_progress,
    find_session_jsonl_in_fd_targets,
    normalize_tty_name,
    PaneSnapshot,
    should_emit_busy_started,
)


class CodexTmuxWatcherTests(unittest.TestCase):
    def test_done_when_single_trailing_prompt_follows_reply(self) -> None:
        text = """
Assistant line 1
Assistant line 2
›
"""
        self.assertEqual(classify_viewport_state(text, 20), "done")
        self.assertEqual(
            extract_latest_turn_body(text, max_lines=20, max_chars=2000),
            "Assistant line 1\nAssistant line 2",
        )

    def test_idle_when_bottom_has_repeated_prompt_cluster_without_new_reply(self) -> None:
        text = """
Older assistant reply
with useful content

› Summarize recent commits

› Summarize recent commits

  gpt-5.4 low · 55% left · /mnt/shared-storage-user/yangjie

"""
        self.assertEqual(classify_viewport_state(text, 20), "idle")
        self.assertEqual(
            extract_latest_turn_body(text, max_lines=20, max_chars=2000),
            "",
        )

    def test_extract_latest_turn_body_strips_activity_log_blocks(self) -> None:
        text = """
› user asks
• Ran python -m unittest codex_watcher/test_codex_tmux_watcher.py
  └ .F
    FAILED (failures=1)

• 我已经复现了这个误判，下一步会把重复 prompt 场景降成 idle。

• Edited codex_watcher/codex_tmux_watcher.py (+34 -0)
    174 +def line_is_bottom_chrome(raw_line: str) -> bool:
    175 +    return True

• 这次修改只针对 watcher 的正文提取，不改 webhook 协议。
›
"""
        self.assertEqual(
            extract_latest_turn_body(text, max_lines=80, max_chars=4000),
            "• 我已经复现了这个误判，下一步会把重复 prompt 场景降成 idle。\n• 这次修改只针对 watcher 的正文提取，不改 webhook 协议。",
        )

    def test_extract_latest_turn_body_strips_bare_transcript_lines_without_header(self) -> None:
        text = """
› user asks
    41 +if __name__ == "__main__":
    42 +    unittest.main()
  └ .F
    ======================================================================
    FAILED (failures=1)
• 失败用例已经复现了，现在开始修正文清洗规则。
›
"""
        self.assertEqual(
            extract_latest_turn_body(text, max_lines=80, max_chars=4000),
            "• 失败用例已经复现了，现在开始修正文清洗规则。",
        )

    def test_extract_latest_final_answer_from_session_rows(self) -> None:
        rows = [
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "phase": "commentary",
                    "content": [{"type": "output_text", "text": "中间过程"}],
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "phase": "final_answer",
                    "content": [{"type": "output_text", "text": "第一版结论"}],
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "phase": "final_answer",
                    "content": [
                        {"type": "output_text", "text": "最终完整回答"},
                        {"type": "other", "text": "ignored"},
                    ],
                },
            },
        ]
        self.assertEqual(
            extract_latest_final_answer_from_session_rows(rows),
            "最终完整回答",
        )

    def test_extract_session_progress_ignores_stale_previous_final_answer(self) -> None:
        rows = [
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "上一问"}],
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "phase": "final_answer",
                    "content": [{"type": "output_text", "text": "上一问答案"}],
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "新问题"}],
                },
            },
        ]
        progress = extract_session_progress(rows)
        self.assertEqual(progress["latest_user_idx"], 3)
        self.assertEqual(progress["latest_final_answer_idx"], 2)
        self.assertEqual(progress["current_final_answer"], "")

    def test_extract_session_progress_returns_current_turn_final_answer(self) -> None:
        rows = [
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "问题"}],
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "phase": "final_answer",
                    "content": [{"type": "output_text", "text": "本轮最终回答"}],
                },
            },
        ]
        progress = extract_session_progress(rows)
        self.assertEqual(progress["latest_user_idx"], 1)
        self.assertEqual(progress["latest_final_answer_idx"], 2)
        self.assertEqual(progress["current_final_answer"], "本轮最终回答")

    def test_find_session_jsonl_in_fd_targets(self) -> None:
        targets = [
            "/dev/pts/0",
            "/root/.codex/log/codex-tui.log",
            "/root/.codex/sessions/2026/03/30/rollout-abc.jsonl",
        ]
        self.assertEqual(
            find_session_jsonl_in_fd_targets(targets),
            "/root/.codex/sessions/2026/03/30/rollout-abc.jsonl",
        )

    def test_normalize_tty_name(self) -> None:
        self.assertEqual(normalize_tty_name("/dev/pts/0"), "pts/0")
        self.assertEqual(normalize_tty_name("pts/12"), "pts/12")

    def test_should_emit_busy_started_on_transition_into_busy(self) -> None:
        previous = PaneSnapshot(
            pane_id="%0",
            session_name="x1",
            window_index="0",
            pane_index="0",
            pane_title="yj1",
            current_command="node",
            content_hash="a",
            state="idle",
            summary_tail="",
            message_body="",
            pending_work=False,
        )
        current = PaneSnapshot(
            pane_id="%0",
            session_name="x1",
            window_index="0",
            pane_index="0",
            pane_title="yj1",
            current_command="node",
            content_hash="b",
            state="busy",
            summary_tail="",
            message_body="",
            pending_work=True,
        )
        self.assertTrue(should_emit_busy_started(previous, current))

    def test_should_not_emit_busy_started_when_already_busy(self) -> None:
        previous = PaneSnapshot(
            pane_id="%0",
            session_name="x1",
            window_index="0",
            pane_index="0",
            pane_title="yj1",
            current_command="node",
            content_hash="a",
            state="busy",
            summary_tail="",
            message_body="",
            pending_work=True,
        )
        current = PaneSnapshot(
            pane_id="%0",
            session_name="x1",
            window_index="0",
            pane_index="0",
            pane_title="yj1",
            current_command="node",
            content_hash="b",
            state="busy",
            summary_tail="",
            message_body="",
            pending_work=True,
        )
        self.assertFalse(should_emit_busy_started(previous, current))


if __name__ == "__main__":
    unittest.main()
