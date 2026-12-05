"""Exercise QQMailChat routing and notifications without a live mailbox."""

import contextlib
import importlib.util
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import Mock, call, patch


SOURCE = Path(__file__).resolve().parents[1] / "codex_qq_inbox.py"
SPEC = importlib.util.spec_from_file_location("qq_inbox_under_test", SOURCE)
inbox = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = inbox
SPEC.loader.exec_module(inbox)
mail = inbox.mail

THREAD = "01234567-89ab-4def-8123-456789abcdef"
SENDER = "author@example.com"
MAILBOX = "bot@example.com"
ROOT_ID = "<original.0123456789abcdef01234567@example.com>"
PARENT_ID = "<reply@example.com>"
SUBJECT = "[完成通知][测试项目][测试会话][续聊码 0123456789abcdef01234567]"
ID_SUBJECT = f"[完成通知][测试项目][测试会话][{THREAD}]"


class ReplyNotificationTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.multiple(inbox, DIRECTORY=root, CONFIG=root / "inbox-settings.json"))
        self.enterContext(patch.multiple(
            mail, CODEX_PROFILE=root, INBOX_STATE=root / "inbox-state.sqlite3",
            SETTINGS=root / "settings.json", TURN_NOTICES=root / "turn-notices.sqlite3",
            NOTICE_PREFERENCES=root / "notice-preferences.sqlite3",
            REPLY_ROUTES=root / "reply-routes.sqlite3", ROUTES=root / "routes",
        ))
        self.db = self.enterContext(contextlib.closing(sqlite3.connect(mail.INBOX_STATE)))
        inbox.init_state(self.db)
        self.transcript = root / f"rollout-2026-01-01-{THREAD}.jsonl"
        with contextlib.closing(sqlite3.connect(root / "state_5.sqlite")) as state, state:
            state.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, name TEXT)")
            state.execute("INSERT INTO threads (id, rollout_path) VALUES (?, ?)", (THREAD, str(self.transcript)))
        mail.remember_reply_route(ROOT_ID, MAILBOX, SENDER, SUBJECT, THREAD)
        mail.write_json(mail.SETTINGS, {"sender": MAILBOX, "recipient": MAILBOX, "protected_code": "YQ=="})
        self.enterContext(patch.object(mail, "windows_protect", side_effect=lambda data, **_: data))
        self.config = {"mailbox": MAILBOX, "project_root": str(root)}

    def raw_email(self, subject, body, *, in_reply_to=None, references=None, message_id=PARENT_ID, sender=SENDER):
        message = EmailMessage()
        message["From"] = sender
        message["To"] = MAILBOX
        message["Subject"] = subject
        message["Message-ID"] = message_id
        if in_reply_to:
            message["In-Reply-To"] = in_reply_to
        if references:
            message["References"] = references
        message.set_content(body)
        return message.as_bytes()

    def command_email(self, subject, body, *, in_reply_to=None, references=None, device_name=""):
        raw = self.raw_email(subject, body, in_reply_to=in_reply_to, references=references)
        return inbox.parse_mail(raw, MAILBOX, device_name=device_name)

    def command(self):
        command, _ = self.command_email("回复：" + SUBJECT, "请继续。\n> 上一轮正文", in_reply_to=ROOT_ID)
        self.assertEqual(command.text, "请继续。")
        return command

    def queue_reply(self, *, busy=False):
        command = self.command()
        with (patch.object(inbox, "connect_codex") as connect,
              patch.object(inbox, "resolve_chat") as resolve,
              contextlib.redirect_stdout(io.StringIO())):
            server = connect.return_value.__enter__.return_value
            resolve.return_value = THREAD
            if busy:
                resolve.side_effect = inbox.BusyThread(THREAD)
            inbox.submit_command(self.db, self.config, command, 1)
            inbox.submit_command(self.db, self.config, command, 1)
            server.call.assert_called_once()
        method, args = server.call.call_args.args
        self.assertEqual(method, "thread/queue/add")
        self.assertEqual(args["input"], [{"type": "text", "text": "请继续。"}])
        return args["clientUserMessageId"]

    def append(self, **event):
        with self.transcript.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"type": "event_msg", "payload": event}) + "\n")

    def record_turn(self, client_id):
        self.append(type="item_completed", turn_id="reply-turn", item={"type": "UserMessage", "client_id": client_id})

    def submit_prompt(self, text, turn_id):
        event = {
            "hook_event_name": "UserPromptSubmit", "session_id": THREAD, "turn_id": turn_id,
            "transcript_path": str(self.transcript), "prompt": text,
        }
        stdin = io.TextIOWrapper(io.BytesIO(json.dumps(event).encode("utf-8")))
        output = io.StringIO()
        with patch.object(mail.sys, "stdin", stdin), contextlib.redirect_stdout(output):
            mail.run_prompt_hook()
        return mail.turn_key(event), json.loads(output.getvalue())

    def rename_chat(self, title):
        with contextlib.closing(sqlite3.connect(mail.latest_state_db())) as state, state:
            state.execute("UPDATE threads SET name=? WHERE id=?", (title, THREAD))

    def stop_turn(self, turn_id):
        event = {
            "hook_event_name": "Stop", "session_id": THREAD, "turn_id": turn_id,
            "transcript_path": str(self.transcript), "last_assistant_message": "任务已完成。",
        }
        stdin = io.TextIOWrapper(io.BytesIO(json.dumps(event).encode("utf-8")))
        with patch.object(mail.sys, "stdin", stdin), contextlib.redirect_stdout(io.StringIO()):
            mail.run_hook()

    def test_title_marker_uses_default_once_per_turn_and_stops_after_rename(self):
        with (patch.object(mail, "prompt_default_recipient", return_value=SENDER) as dialog,
              patch.object(mail, "send_notice") as send):
            mail.get_default_recipient()
            self.submit_prompt("检查第一项。", "first")
            self.rename_chat("构建排查 [通知]")
            self.stop_turn("first")
            self.stop_turn("first")
            self.submit_prompt("检查第二项。", "second")
            self.stop_turn("second")
            self.rename_chat("构建排查 ［通知］")
            self.submit_prompt("检查第三项。", "third")
            self.stop_turn("third")
            dialog.assert_called_once()
        self.assertEqual([request.kwargs["recipient"] for request in send.call_args_list], [SENDER, SENDER])
        self.assertIn("检查第一项。", send.call_args_list[0].kwargs["body"])
        self.assertIn("任务已完成。", send.call_args_list[1].kwargs["body"])

    def test_title_marker_is_fallback_to_explicit_recipient_and_subscription(self):
        self.rename_chat("[通知title@example.com] 构建排查")
        with (patch.object(mail, "prompt_default_recipient", return_value=SENDER),
              patch.object(mail, "send_notice") as send, contextlib.redirect_stdout(io.StringIO())):
            mail.get_default_recipient()
            mail.change_route(THREAD, "subscription@example.com")
            self.submit_prompt("检查测试。\n结束后邮件通知 override@example.com", "explicit")
            self.stop_turn("explicit")
            self.submit_prompt("检查构建。", "subscribed")
            self.stop_turn("subscribed")
        self.assertEqual([request.kwargs["recipient"] for request in send.call_args_list], [
            "override@example.com", "subscription@example.com",
        ])

    def test_title_address_sends_without_saved_default_and_stops_after_rename(self):
        recipient = "Build.Alert+test@example.com"
        self.rename_chat(f"构建排查 [通知] [通知{recipient}] [通知{recipient}]")
        with (patch.object(mail, "read_default_recipient") as default,
              patch.object(mail, "prompt_default_recipient") as dialog,
              patch.object(mail, "send_notice") as send):
            self.submit_prompt("检查构建。", "first")
            self.stop_turn("first")
            self.stop_turn("first")
            self.rename_chat("构建排查")
            self.submit_prompt("再次检查构建。", "second")
            self.stop_turn("second")
        default.assert_not_called()
        dialog.assert_not_called()
        send.assert_called_once()
        self.assertEqual(send.call_args.kwargs["recipient"], recipient)
        self.assertIn("检查构建。", send.call_args.kwargs["body"])
        self.assertFalse(mail.NOTICE_PREFERENCES.exists())

    def test_invalid_or_conflicting_title_addresses_do_not_send(self):
        titles = (
            "[通知bad@example.com extra]",
            "［通知valid@example.com］",
            "[通知one@example.com] [通知two@example.com] [通知]",
        )
        with (patch.object(mail, "read_default_recipient", return_value=SENDER),
              patch.object(mail, "send_notice") as send):
            for index, title in enumerate(titles):
                with self.subTest(title=title):
                    self.rename_chat(title)
                    self.stop_turn(str(index))
        send.assert_not_called()

    def test_title_marker_prompts_for_default_and_sends_on_the_same_turn(self):
        self.rename_chat("构建排查 [通知]")
        with (patch.object(mail, "prompt_default_recipient", return_value=SENDER) as dialog,
              patch.object(mail, "send_notice") as send):
            _, result = self.submit_prompt("检查测试。", "first")
            self.assertIn("已保存", result["systemMessage"])
            self.stop_turn("first")
            self.submit_prompt("继续检查。", "second")
            self.stop_turn("second")
        dialog.assert_called_once()
        self.assertEqual([request.kwargs["recipient"] for request in send.call_args_list], [SENDER, SENDER])
        self.assertIn("检查测试。", send.call_args_list[0].kwargs["body"])

    def test_cancel_title_default_allows_retry_and_rename_still_applies_at_stop(self):
        self.rename_chat("构建排查 [通知]")
        with (patch.object(mail, "prompt_default_recipient", side_effect=[None, SENDER]) as dialog,
              patch.object(mail, "send_notice") as send, contextlib.redirect_stderr(io.StringIO())):
            _, result = self.submit_prompt("检查测试。", "cancel")
            self.assertIn("已取消", result["systemMessage"])
            self.stop_turn("cancel")
            self.assertIsNone(mail.read_default_recipient())
            self.submit_prompt("继续检查。", "retry")
            self.rename_chat("构建排查")
            self.stop_turn("retry")
        self.assertEqual(dialog.call_count, 2)
        self.assertEqual(mail.read_default_recipient(), SENDER)
        send.assert_not_called()

    def test_title_default_dialog_yields_to_existing_recipients(self):
        self.rename_chat("构建排查 [通知]")
        with (patch.object(mail, "prompt_default_recipient") as dialog, patch.object(mail, "send_notice") as send,
              contextlib.redirect_stdout(io.StringIO())):
            self.submit_prompt("检查测试。\n结束后邮件通知 override@example.com", "explicit")
            self.submit_prompt("请也检查构建。", "explicit")
            self.stop_turn("explicit")
            mail.change_route(THREAD, "subscription@example.com")
            self.submit_prompt("检查构建。", "subscribed")
            self.stop_turn("subscribed")
        dialog.assert_not_called()
        self.assertEqual([request.kwargs["recipient"] for request in send.call_args_list], [
            "override@example.com", "subscription@example.com",
        ])

    def test_stop_does_not_open_default_dialog_when_title_is_changed_mid_turn(self):
        stderr = io.StringIO()
        with (patch.object(mail, "prompt_default_recipient") as dialog, patch.object(mail, "send_notice") as send,
              contextlib.redirect_stderr(stderr)):
            self.submit_prompt("检查测试。", "missing-default")
            self.rename_chat("构建排查 [通知]")
            self.stop_turn("missing-default")
        dialog.assert_not_called()
        send.assert_not_called()
        self.assertFalse(mail.NOTICE_PREFERENCES.exists())
        self.assertIn("还没有可用的默认收件邮箱", stderr.getvalue())

    def test_title_marker_does_not_duplicate_reply_to_same_address(self):
        self.rename_chat("构建排查 [通知]")
        self.record_turn(self.queue_reply())
        with (patch.object(mail, "prompt_default_recipient", return_value=SENDER),
              patch.object(mail, "send_notice") as send):
            mail.get_default_recipient()
            self.stop_turn("reply-turn")
        send.assert_not_called()
        self.assertEqual(self.db.execute("SELECT status FROM reply_notifications").fetchone(), ("pending",))

    def test_default_recipient_is_saved_and_reused_only_when_requested(self):
        with patch.object(mail, "prompt_default_recipient", return_value=SENDER) as dialog:
            first, result = self.submit_prompt("请完成任务。\n完成后邮件通知", "first")
            self.assertIn("hookSpecificOutput", result)
            self.assertEqual(mail.take_turn_notice(first), (SENDER, "请完成任务。"))
            self.assertEqual(mail.take_turn_notice(first), (None, ""))
            later, _ = self.submit_prompt("完成后邮件通知。", "later")
            ordinary, _ = self.submit_prompt("继续下一项任务。", "ordinary")
            self.assertEqual(mail.take_turn_notice(later), (SENDER, ""))
            self.assertEqual(mail.take_turn_notice(ordinary), (None, ""))
            dialog.assert_called_once()

    def test_explicit_recipients_take_priority_without_replacing_the_default(self):
        explicit = "override@example.com"
        with patch.object(mail, "prompt_default_recipient", return_value=SENDER) as dialog:
            first, _ = self.submit_prompt(f"完成后邮件通知{explicit}\n完成后邮件通知", "explicit")
            dialog.assert_not_called()
            self.assertFalse(mail.NOTICE_PREFERENCES.exists())
            self.submit_prompt("完成后邮件通知", "explicit")
            self.assertEqual(mail.take_turn_notice(first), (explicit, ""))
            later, _ = self.submit_prompt("完成后邮件通知", "default")
            self.assertEqual(mail.take_turn_notice(later), (SENDER, ""))
            dialog.assert_called_once()

    def test_cancel_leaves_the_default_unset_for_the_next_request(self):
        with patch.object(mail, "prompt_default_recipient", side_effect=[None, SENDER]):
            first, result = self.submit_prompt("完成后邮件通知", "cancel")
            self.assertIn("systemMessage", result)
            self.assertEqual(mail.take_turn_notice(first), (None, ""))
            later, _ = self.submit_prompt("完成后邮件通知", "retry")
            self.assertEqual(mail.take_turn_notice(later), (SENDER, ""))

    def test_edit_default_prefills_and_updates_only_future_notifications(self):
        updated = "updated@example.com"
        with patch.object(mail, "prompt_default_recipient", side_effect=[SENDER, updated, None]) as dialog:
            first, _ = self.submit_prompt("完成后邮件通知", "first")
            edit, result = self.submit_prompt("修改默认接收通知邮件地址", "edit")
            self.assertIn("已保存", result["systemMessage"])
            self.assertEqual(dialog.call_args.kwargs, {"edit": True, "current": SENDER})
            self.assertEqual(mail.take_turn_notice(edit), (None, ""))
            self.assertEqual(mail.take_turn_notice(first), (SENDER, ""))
            self.submit_prompt("修改默认接收通知邮件地址", "cancel")
            self.assertEqual(dialog.call_args.kwargs, {"edit": True, "current": updated})
            later, _ = self.submit_prompt("完成后邮件通知", "later")
            self.assertEqual(mail.take_turn_notice(later), (updated, ""))
            self.assertEqual(dialog.call_count, 3)

    def test_examples_and_invalid_addresses_do_not_open_the_dialog(self):
        samples = (
            "“完成后邮件通知”", "`完成后邮件通知`", "> 完成后邮件通知", "```\n完成后邮件通知\n```",
            "例如：\n完成后邮件通知", "完成后邮件通知 xxx", "完成后邮件通知 `invalid`",
            "完成后邮件通知a@example.com\n完成后邮件通知b@example.com\n完成后邮件通知",
            "「修改默认接收通知邮件地址」", "```\n修改默认接收通知邮件地址\n```",
        )
        with patch.object(mail, "prompt_default_recipient") as dialog:
            for index, prompt in enumerate(samples):
                with self.subTest(prompt=prompt):
                    turn, _ = self.submit_prompt(prompt, str(index))
                    self.assertEqual(mail.take_turn_notice(turn), (None, ""))
            dialog.assert_not_called()

    def test_incoming_email_with_bare_notice_still_only_replies_to_sender(self):
        command, _ = self.command_email("回复：" + SUBJECT, "请继续。\n完成后邮件通知", in_reply_to=ROOT_ID)
        with (patch.object(inbox, "connect_codex") as connect,
              patch.object(inbox, "resolve_chat", return_value=THREAD), contextlib.redirect_stdout(io.StringIO())):
            inbox.submit_command(self.db, self.config, command, 1)
        method, args = connect.return_value.__enter__.return_value.call.call_args.args
        self.assertEqual(method, "thread/queue/add")
        self.assertEqual(args["input"], [{"type": "text", "text": "请继续。"}])
        self.assertEqual(self.db.execute("SELECT recipient FROM reply_notifications").fetchone(), (SENDER,))

    def test_edit_command_from_email_stays_out_of_the_local_hook(self):
        command, _ = self.command_email("回复：" + SUBJECT, "修改默认接收通知邮件地址", in_reply_to=ROOT_ID)
        with (patch.object(inbox, "connect_codex") as connect,
              patch.object(inbox, "resolve_chat", return_value=THREAD), contextlib.redirect_stdout(io.StringIO())):
            inbox.submit_command(self.db, self.config, command, 1)
        _, args = connect.return_value.__enter__.return_value.call.call_args.args
        with patch.object(mail, "prompt_default_recipient") as dialog:
            self.submit_prompt(args["input"][0]["text"], "inbox")
            dialog.assert_not_called()
        self.assertEqual(self.db.execute("SELECT recipient FROM reply_notifications").fetchone(), (SENDER,))

    def test_completion_replies_in_thread_once(self):
        client_id = self.queue_reply(busy=True)
        self.append(type="task_complete", turn_id="previous-turn", last_agent_message="其他轮的结果")
        self.record_turn(client_id)
        with patch.object(mail.smtplib, "SMTP_SSL") as connection, contextlib.redirect_stdout(io.StringIO()):
            smtp = connection.return_value.__enter__.return_value
            inbox.deliver_completed_replies(self.db, MAILBOX)
            smtp.send_message.assert_not_called()
            self.append(type="task_complete", turn_id="reply-turn", last_agent_message="本轮已完成。")
            inbox.deliver_completed_replies(self.db, MAILBOX)
            inbox.deliver_completed_replies(self.db, MAILBOX)
            smtp.send_message.assert_called_once()
        response = smtp.send_message.call_args.args[0]
        self.assertEqual(str(response["To"]), SENDER)
        self.assertEqual(str(response["In-Reply-To"]), PARENT_ID)
        self.assertEqual(str(response["References"]), f"{ROOT_ID} {PARENT_ID}")
        self.assertEqual(str(response["Subject"]), "Re: " + SUBJECT)
        self.assertIn("本轮已完成。", response.get_body(("plain",)).get_content())
        self.assertIn("本轮已完成。", response.get_body(("html",)).get_content())
        self.assertEqual(inbox.parse_mail(response.as_bytes(), MAILBOX)[0], None)
        for headers in ((str(response["Message-ID"]),), ()):
            self.assertEqual(mail.find_reply_chat(MAILBOX, SENDER, "Re: " + SUBJECT, headers, ()), THREAD)

    def test_completion_mail_offers_safe_html_and_plain_text(self):
        body = (
            "问题\n<img src=external>\n\n结论\n# 使用手册\n"
            "1. 阅读 **操作指南**。\n2. [仓库](https://example.com/guide)\n\n"
            "| 选项 | 用途 |\n| --- | --- |\n| `run` | 开始监听 |\n\n"
            "```powershell\nWrite-Output '<测试>'\n```\n\n"
            "> 使用原邮件地址回复。\n[不安全](javascript:bad)\n"
        )
        with patch.object(mail.smtplib, "SMTP_SSL") as connection:
            smtp = connection.return_value.__enter__.return_value
            mail.send_notice(test=False, recipient=SENDER, subject="流程测试", body=body)
        message = smtp.send_message.call_args.args[0]
        self.assertEqual(message.get_content_type(), "multipart/alternative")
        self.assertEqual(message.get_body(("plain",)).get_content(), body)
        html = message.get_body(("html",)).get_content()
        for expected in (
            '<meta name="viewport"', "&lt;img src=external&gt;", "</h1>", "<ol ", "<strong>操作指南</strong>",
            'href="https://example.com/guide"', "<table ", "<blockquote ", "white-space:pre-wrap", "&lt;测试&gt;",
        ):
            self.assertIn(expected, html)
        self.assertNotIn("<img", html)
        self.assertNotIn('href="javascript:', html)

    def test_new_completion_mail_binds_thread_id_before_smtp(self):
        def verify_link(message):
            self.assertEqual(str(message["Subject"]), ID_SUBJECT)
            self.assertEqual(mail.find_reply_chat(MAILBOX, SENDER, "Re: " + ID_SUBJECT,
                                                  (str(message["Message-ID"]),), ()), THREAD)
            return {}

        with patch.object(mail.smtplib, "SMTP_SSL") as connection:
            smtp = connection.return_value.__enter__.return_value
            smtp.send_message.side_effect = verify_link
            mail.send_notice(test=False, recipient=SENDER, subject="Re: " + SUBJECT, body="完成", thread_id=THREAD)
            with self.assertRaisesRegex(ValueError, "请指定本机 Codex 会话 ID"):
                mail.send_notice(test=False, recipient=SENDER, subject="[完成通知][项目][会话]", body="完成")
            smtp.send_message.assert_called_once()

    def test_follow_desktop_does_not_start_mailbox_when_desktop_is_closed(self):
        flag = inbox.DIRECTORY / "inbox-follow-codex.enabled"
        flag.touch()
        with (patch.object(inbox, "FOLLOW_FLAG", flag), patch.object(inbox, "codex_desktop_state", return_value=(False, None)),
              patch.object(inbox, "run") as listen):
            inbox.run_following_desktop(self.config, None)
        listen.assert_not_called()

    def test_desktop_exit_leaves_unprocessed_mail_for_the_next_run(self):
        inbox.checkpoint(self.db, MAILBOX, 42, 3)
        box = Mock()
        box.response.return_value = ("UIDVALIDITY", [b"42"])
        box.uid.return_value = ("OK", [b"4 5"])
        with (patch.object(inbox, "inbox_connection", return_value=contextlib.nullcontext(box)),
              patch.object(inbox, "read_message", return_value=None) as read):
            inbox.poll(self.db, self.config, keep_receiving=Mock(side_effect=[True, True, False]))
        read.assert_called_once_with(box, 4)
        self.assertEqual(self.db.execute("SELECT last_uid FROM checkpoint WHERE mailbox=?", (MAILBOX,)).fetchone(), (4,))

    def test_new_subject_id_uses_registered_route_with_missing_or_unknown_headers(self):
        mail.remember_reply_route("<notice@example.com>", MAILBOX, SENDER, ID_SUBJECT, THREAD)
        for header in (None, "<unknown@example.com>"):
            with self.subTest(header=header):
                command, message = self.command_email("Re: " + ID_SUBJECT, "继续。\n> 上一封邮件", in_reply_to=header)
                self.assertEqual((command.thread_id, command.text, command.unregistered_reply), (THREAD, "继续。", False))
                with patch.object(inbox, "qq_dmarc_passes", return_value=True):
                    self.assertTrue(inbox.authenticated(None, {**self.config, "senders": []}, command, message))

    def test_unregistered_subject_id_requires_standalone_sender_permissions(self):
        command, message = self.command_email("Re: [office-pc]" + ID_SUBJECT, "继续。\n> 上一封邮件",
                                              in_reply_to="<unknown@example.com>", device_name="office-pc")
        self.assertTrue(command.is_reply)
        self.assertEqual((command.thread_id, command.text, command.unregistered_reply), (THREAD, "继续。", True))
        with (patch.object(inbox, "qq_dmarc_passes", return_value=True) as dmarc,
              patch.object(inbox, "qq_spf_passes", return_value=True) as spf):
            self.assertFalse(inbox.authenticated(None, {**self.config, "senders": []}, command, message))
            allowed = {**self.config, "senders": [SENDER]}
            self.assertTrue(inbox.authenticated(None, allowed, command, message))
            dmarc.return_value = False
            self.assertFalse(inbox.authenticated(None, allowed, command, message))
            spf.assert_not_called()
            self.assertTrue(inbox.authenticated(None, {**allowed, "spf_senders": [SENDER]}, command, message))

    def test_known_reply_header_takes_precedence_over_subject_id(self):
        other = "12345678-89ab-4def-8123-456789abcdef"
        command, _ = self.command_email("Re: " + ID_SUBJECT.replace(THREAD, other), "继续。", in_reply_to=ROOT_ID)
        self.assertEqual((command.thread_id, command.unregistered_reply), (THREAD, False))

    def test_subject_id_cannot_override_a_registered_reply_device(self):
        mail.remember_reply_route("<notice@example.com>", MAILBOX, SENDER, "[office-pc]" + ID_SUBJECT, THREAD)
        with self.assertRaisesRegex(inbox.RejectedMail, "设备名"):
            self.command_email("Re: [home-pc]" + ID_SUBJECT, "继续。", in_reply_to="<notice@example.com>", device_name="home-pc")

    def test_stop_only_suppresses_matching_turn_and_recipient(self):
        self.record_turn(self.queue_reply())
        event = {"hook_event_name": "Stop", "session_id": THREAD, "transcript_path": str(self.transcript)}
        outcomes = (("reply-turn", SENDER, False), ("reply-turn", "other@example.com", True),
                    ("desktop-turn", SENDER, True))
        # Each case represents a separate hook invocation with its own configured recipient.
        for turn_id, recipient, expected in outcomes:
            payload = {**event, "turn_id": turn_id}
            stdin = io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode("utf-8")))
            with (patch.object(mail.sys, "stdin", stdin), contextlib.redirect_stdout(io.StringIO()),
                  patch.object(mail, "take_turn_notice", return_value=(recipient, "问题")),
                  patch.object(mail, "send_notice") as send):
                mail.run_hook()
                self.assertEqual(send.called, expected)

    def test_smtp_rejection_retries_existing_completion(self):
        self.record_turn(self.queue_reply())
        self.append(type="task_complete", turn_id="reply-turn", last_agent_message="已完成。")
        with patch.object(mail.smtplib, "SMTP_SSL") as connection, contextlib.redirect_stdout(io.StringIO()):
            smtp = connection.return_value.__enter__.return_value
            smtp.send_message.side_effect = [mail.smtplib.SMTPDataError(451, b"Try again"), {}]
            inbox.deliver_completed_replies(self.db, MAILBOX)
            inbox.deliver_completed_replies(self.db, MAILBOX)
            inbox.deliver_completed_replies(self.db, MAILBOX)
            deliveries = smtp.send_message.call_args_list
        self.assertEqual(len(deliveries), 2)
        self.assertEqual(deliveries[0].args[0]["Message-ID"], deliveries[1].args[0]["Message-ID"])

    def test_explicit_id_mail_resumes_idle_chat_and_waits_for_completion(self):
        command, _ = self.command_email(f"[AI会话][{THREAD.upper()}]", "请继续。\n> 这是指令的一部分")
        self.assertEqual(command.thread_id, THREAD)
        self.assertFalse(command.is_reply)
        self.assertIn("> 这是指令的一部分", command.text)
        with patch.object(inbox, "connect_codex") as connect, contextlib.redirect_stdout(io.StringIO()):
            server = connect.return_value.__enter__.return_value
            server.call.side_effect = [
                {"thread": {"id": THREAD}}, {"thread": {"id": THREAD}}, {"turn": {"id": "test-turn"}},
            ]
            server.wait_turn.return_value = "completed"
            inbox.submit_command(self.db, self.config, command, 1)
        self.assertEqual(server.call.call_args_list[:2], [
            call("thread/read", {"threadId": THREAD, "includeTurns": False}),
            call("thread/resume", {"threadId": THREAD, "excludeTurns": True}),
        ])
        method, params = server.call.call_args.args
        self.assertEqual((method, params["threadId"]), ("turn/start", THREAD))
        server.wait_turn.assert_called_once_with(THREAD, "test-turn")
        server.pages.assert_not_called()
        self.assertEqual(self.db.execute("SELECT recipient, thread_id FROM reply_notifications").fetchone(), (SENDER, THREAD))

    def test_explicit_id_mail_queues_when_target_chat_is_busy(self):
        command, _ = self.command_email(f"[AI会话][{THREAD}]", "请继续。")
        with patch.object(inbox, "connect_codex") as connect, contextlib.redirect_stdout(io.StringIO()):
            server = connect.return_value.__enter__.return_value
            server.call.side_effect = [{"thread": {"id": THREAD, "status": {"type": "active"}}}, {}]
            inbox.submit_command(self.db, self.config, command, 1)
        self.assertEqual([request.args[0] for request in server.call.call_args_list], ["thread/read", "thread/queue/add"])
        self.assertEqual(self.db.execute("SELECT recipient, thread_id FROM reply_notifications").fetchone(), (SENDER, THREAD))

    def test_named_mail_queues_once_when_target_chat_is_busy(self):
        command, _ = self.command_email("[AI会话][测试项目][测试会话]", "请继续。")
        project = {"id": "tools", "name": "测试项目", "roots": [{"path": self.config["project_root"]}]}
        chat = {"id": THREAD, "name": "测试会话", "cwd": self.config["project_root"]}
        busy_resume = inbox.RpcError("thread/resume", {"code": -32600, "message": "thread already has an active writer"})
        busy_start = inbox.RpcError("turn/start", {"code": -32600, "message": "thread has an active or pending turn"})
        cases = (
            ({**chat, "status": {"type": "active"}}, [{}], ["thread/queue/add"]),
            (chat, [busy_resume, {}], ["thread/resume", "thread/queue/add"]),
            (chat, [{"thread": chat}, busy_start, {}], ["thread/resume", "turn/start", "thread/queue/add"]),
        )
        # Run each busy path through name resolution and the same deduplication as the listener.
        for listed_chat, responses, methods in cases:
            with self.subTest(methods=methods), contextlib.closing(sqlite3.connect(":memory:")) as db:
                inbox.init_state(db)
                with patch.object(inbox, "connect_codex") as connect, contextlib.redirect_stdout(io.StringIO()):
                    server = connect.return_value.__enter__.return_value
                    server.pages.side_effect = [[project], [listed_chat]]
                    server.call.side_effect = responses
                    inbox.submit_or_record_failure(db, self.config, command, 1)
                    inbox.submit_or_record_failure(db, self.config, command, 1)
                requests = server.call.call_args_list
                self.assertEqual([request.args[0] for request in requests], methods)
                self.assertEqual(requests[-1].args[1]["threadId"], THREAD)
                self.assertEqual(db.execute("SELECT thread_id, status FROM submissions").fetchall(), [(THREAD, "queued")])
                self.assertEqual(db.execute("SELECT client_id, parent_id FROM reply_notifications").fetchall(), [
                    (requests[-1].args[1]["clientUserMessageId"], PARENT_ID),
                ])

    def test_new_email_chat_replies_on_completion_and_accepts_followup(self):
        subject = "[AI会话][测试目录][新会话]"
        command, _ = self.command_email(subject, "请开始。")
        project = {"id": "tools", "name": "测试目录", "roots": [{"path": self.config["project_root"]}]}
        with patch.object(inbox, "connect_codex") as connect, contextlib.redirect_stdout(io.StringIO()):
            server = connect.return_value.__enter__.return_value
            server.pages.side_effect = [[project], [], []]
            server.call.side_effect = [{"thread": {"id": THREAD}}, {}, {"turn": {"id": "reply-turn"}}]
            server.wait_turn.return_value = "completed"
            inbox.submit_or_record_failure(self.db, self.config, command, 1)
            inbox.submit_or_record_failure(self.db, self.config, command, 1)
            connect.assert_called_once()
        requests = server.call.call_args_list
        self.assertEqual([request.args[0] for request in requests], ["thread/start", "thread/name/set", "turn/start"])
        self.record_turn(requests[-1].args[1]["clientUserMessageId"])
        self.append(type="task_complete", turn_id="reply-turn", last_agent_message="已经完成。")
        with patch.object(mail.smtplib, "SMTP_SSL") as connection, contextlib.redirect_stdout(io.StringIO()):
            smtp = connection.return_value.__enter__.return_value
            inbox.deliver_completed_replies(self.db, MAILBOX)
            inbox.deliver_completed_replies(self.db, MAILBOX)
            smtp.send_message.assert_called_once()
        response = smtp.send_message.call_args.args[0]
        self.assertEqual(str(response["To"]), SENDER)
        self.assertEqual(str(response["Subject"]), "Re: " + subject)
        self.assertEqual(str(response["In-Reply-To"]), PARENT_ID)
        self.assertIn("已经完成。", response.get_body(("plain",)).get_content())
        self.assertIn("已经完成。", response.get_body(("html",)).get_content())
        followup, _ = inbox.parse_mail(self.raw_email(
            str(response["Subject"]), "请继续。\n> 已经完成。", in_reply_to=str(response["Message-ID"]),
            message_id="<followup@example.com>",
        ), MAILBOX)
        self.assertEqual((followup.thread_id, followup.is_reply, followup.text), (THREAD, True, "请继续。"))

    def test_rejected_turn_start_only_enqueues_failure_receipt(self):
        command, _ = self.command_email(f"[AI会话][{THREAD}]", "请继续。")
        with patch.object(inbox, "connect_codex") as connect, contextlib.redirect_stdout(io.StringIO()):
            server = connect.return_value.__enter__.return_value
            server.call.side_effect = [
                {"thread": {"id": THREAD}}, {"thread": {"id": THREAD}},
                inbox.RpcError("turn/start", {"code": -32602, "message": "invalid params"}),
            ]
            inbox.submit_or_record_failure(self.db, self.config, command, 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM reply_notifications").fetchone(), (0,))
        self.assertEqual(self.db.execute("SELECT status FROM failed_replies").fetchone(), ("pending",))

    def test_poll_queues_verified_replies_from_recipient_outside_allowlist(self):
        # Cover both registered reply routes and the mail server's authentication paths.
        received = b"Received: from outbound.example.com by mx.qq.com\n"
        dmarc = b"Authentication-Results: mx.qq.com; dmarc=pass header.from=example.com\n" + received
        spf = (received + b"X-QQ-MID: trace\nX-QQ-XMAILINFO: trace\n"
               b"Authentication-Results: mx.qq.com; spf=pass smtp.mailfrom=author@example.com\n")
        messages = {
            1: dmarc + self.raw_email("Re: " + SUBJECT, "按回复头继续。", in_reply_to=ROOT_ID),
            2: spf + self.raw_email("回复：" + SUBJECT, "按主题继续。", message_id="<topic@example.com>"),
            3: dmarc + self.raw_email("Re: " + SUBJECT, "其他发件人。", in_reply_to=ROOT_ID,
                                      message_id="<other@example.com>", sender="other@example.com"),
            4: self.raw_email("Re: " + SUBJECT, "未验证的发件人。", in_reply_to=ROOT_ID,
                              message_id="<unverified@example.com>"),
        }
        box = Mock()
        box.response.return_value = ("UIDVALIDITY", [b"42"])
        box.uid.return_value = ("OK", [b"1 2 3 4"])
        inbox.checkpoint(self.db, MAILBOX, 42, 0)
        config = {**self.config, "senders": [MAILBOX]}
        with (patch.object(inbox, "connect_codex") as connect,
              patch.object(inbox, "inbox_connection", return_value=contextlib.nullcontext(box)),
              patch.object(inbox, "read_message", side_effect=lambda _, uid: messages[uid]),
              contextlib.redirect_stdout(io.StringIO())):
            server = connect.return_value.__enter__.return_value
            server.call.return_value = {"thread": {"id": THREAD}}
            inbox.poll(self.db, config)
        queued = [args[1] for args, _ in server.call.call_args_list if args[0] == "thread/queue/add"]
        self.assertEqual([(item["threadId"], item["input"][0]["text"]) for item in queued],
                         [(THREAD, "按回复头继续。"), (THREAD, "按主题继续。")])
        self.assertEqual(connect.call_count, 2)

    def test_explicit_id_does_not_inherit_reply_permissions(self):
        command, message = self.command_email(f"[AI会话][{THREAD}]", "请继续。")
        self.assertFalse(command.is_reply)
        with (patch.object(inbox, "qq_dmarc_passes", return_value=True) as dmarc,
              patch.object(inbox, "qq_spf_passes", return_value=True) as spf):
            disallowed = {**self.config, "senders": [MAILBOX], "spf_senders": [SENDER]}
            self.assertFalse(inbox.authenticated(None, disallowed, command, message))
            allowed = {**self.config, "senders": [SENDER]}
            self.assertTrue(inbox.authenticated(None, allowed, command, message))
            dmarc.return_value = False
            self.assertFalse(inbox.authenticated(None, allowed, command, message))
            spf.assert_not_called()
            self.assertTrue(inbox.authenticated(None, {**allowed, "spf_senders": [SENDER]}, command, message))
            spf.assert_called_once_with(message, SENDER)

    def test_command_subject_with_reply_headers_can_only_resume_registered_thread(self):
        other = "12345678-89ab-4def-8123-456789abcdef"
        command, _ = self.command_email(f"[AI会话][{other}]", "继续。\n> 原来的任务。", in_reply_to=ROOT_ID)
        self.assertTrue(command.is_reply)
        self.assertEqual((command.thread_id, command.text), (THREAD, "继续。"))
        unresolved, _ = self.command_email(f"[AI会话][{other}]", "继续。", in_reply_to="<unknown@example.com>")
        self.assertIsNone(unresolved)

    def test_subject_formats_default_names_to_global_and_keep_full_ids(self):
        command, _ = self.command_email("[AI会话][测试项目][测试会话]", "请继续。")
        self.assertEqual((command.workspace, command.chat, command.thread_id), ("测试项目", "测试会话", None))
        for prefix in ("AI会话", "AIChat", "aichat", "AiChAt"):
            with self.subTest(prefix=prefix):
                for target in ("[测试会话]", "[Global][测试会话]"):
                    named, _ = self.command_email(f"[{prefix}]{target}", "请继续。")
                    self.assertEqual((named.workspace, named.chat, named.thread_id), ("Global", "测试会话", None))
                    self.assertIsNone(named.rejection_reason)
                by_id, _ = self.command_email(f"[{prefix}][{THREAD.upper()}]", "请继续。")
                self.assertEqual((by_id.workspace, by_id.chat, by_id.thread_id), ("", "", THREAD))
                self.assertIsNone(by_id.rejection_reason)
        numeric, _ = self.command_email("[AIChat][123]", "请继续。")
        self.assertEqual((numeric.workspace, numeric.chat, numeric.thread_id), ("Global", "123", None))
        invalid, _ = self.command_email("[AIChat][]", "请继续。")
        self.assertIn("缺少有效的会话名", invalid.rejection_reason)

    def test_device_subjects_preserve_name_and_id_formats(self):
        cases = (
            ("[OFFICE-PC][AICHAT][构建排查]", "office-pc", ("Global", "构建排查", None)),
            ("[办公室][AI会话][工具][构建排查]", "办公室", ("工具", "构建排查", None)),
            (f"[office-pc][AI会话][{THREAD.upper()}]", "office-pc", ("", "", THREAD)),
            ("[AICHAT][AICHAT][构建排查]", "office-pc", ("AICHAT", "构建排查", None)),
            ("[office-pc][AICHAT][构建排查]", "", None),
            ("[office-pc][AICHAT][构建排查]", "home-pc", None),
            ("[-office][AICHAT][构建排查]", "office-pc", None),
        )
        for subject, device_name, expected in cases:
            with self.subTest(subject=subject, device_name=device_name):
                command, _ = self.command_email(subject, "请继续。", device_name=device_name)
                parsed = (command.workspace, command.chat, command.thread_id) if command else None
                self.assertEqual(parsed, expected)

    def test_two_listeners_keep_separate_cursors_and_process_only_matching_or_unaddressed_mail(self):
        messages = {
            1: self.raw_email("[OFFICE-PC][AICHAT][构建排查]", "办公室任务。"),
            2: self.raw_email("[home-pc][AI会话][构建排查]", "家里任务。", message_id="<home@example.com>"),
            3: self.raw_email("[AICHAT][构建排查]", "两台都处理。", message_id="<shared@example.com>"),
            4: self.raw_email("[office-pc][AICHAT][构建排查]", "未授权。",
                              sender="unknown@example.com", message_id="<unknown@example.com>"),
        }
        messages[5] = messages[3]
        box = Mock()
        box.response.return_value = ("UIDVALIDITY", [b"42"])
        box.uid.return_value = ("OK", [b"1 2 3 4 5"])
        for name, targets in (("office-pc", ["办公室任务。", "两台都处理。"]),
                              ("home-pc", ["家里任务。", "两台都处理。"])):
            with (self.subTest(name=name), contextlib.closing(sqlite3.connect(":memory:")) as db,
                  patch.object(inbox, "inbox_connection", return_value=contextlib.nullcontext(box)),
                  patch.object(inbox, "read_message", side_effect=lambda _, uid: messages[uid]),
                  patch.object(inbox, "qq_dmarc_passes", return_value=True),
                  patch.object(inbox, "connect_codex") as connect,
                  patch.object(inbox, "resolve_chat", side_effect=inbox.BusyThread(THREAD)),
                  contextlib.redirect_stdout(io.StringIO())):
                inbox.init_state(db)
                inbox.checkpoint(db, MAILBOX, 42, 0)
                config = {**self.config, "senders": [SENDER], "device_name": name}
                inbox.poll(db, config)
                inbox.poll(db, config)
                server = connect.return_value.__enter__.return_value
                self.assertEqual([request.args[1]["input"][0]["text"] for request in server.call.call_args_list], targets)
                self.assertEqual(db.execute("SELECT last_uid FROM checkpoint").fetchone(), (5,))
                self.assertEqual(db.execute("SELECT COUNT(*) FROM failed_replies").fetchone(), (0,))

    def test_device_prefixed_self_mail_uses_matching_sent_copy(self):
        raw = self.raw_email("[office-pc][AICHAT][构建排查]", "请继续。", sender=MAILBOX)
        wrong = self.raw_email("[home-pc][AICHAT][构建排查]", "请继续。", sender=MAILBOX)
        command, message = inbox.parse_mail(raw, MAILBOX, device_name="office-pc")
        config = {**self.config, "senders": [MAILBOX], "device_name": "office-pc"}
        box = Mock()
        box.list.return_value = ("OK", [b'(\\Sent) "/" "Sent"'])
        box.select.return_value = ("OK", [])
        box.uid.return_value = ("OK", [b"51"])
        with patch.object(inbox, "read_message", side_effect=[raw, wrong]):
            self.assertTrue(inbox.authenticated(box, config, command, message))
            self.assertFalse(inbox.authenticated(box, config, command, message))
        self.assertEqual(box.select.call_args_list, [
            call(b'"Sent"', readonly=True), call("INBOX", readonly=True),
            call(b'"Sent"', readonly=True), call("INBOX", readonly=True),
        ])

    def test_device_reply_requires_matching_local_route_and_prioritizes_direct_parent(self):
        tagged = "[office-pc]" + SUBJECT
        lookalike = tagged.replace("0123456789abcdef01234567", "abcdef0123456789abcdef01")
        mail.remember_reply_route(PARENT_ID, MAILBOX, SENDER, tagged, THREAD)
        mail.remember_reply_route("<lookalike@example.com>", MAILBOX, SENDER, lookalike, THREAD)
        cases = (
            (tagged, "office-pc", PARENT_ID, None, True),
            (tagged, "office-pc", None, PARENT_ID, True),
            (tagged, "office-pc", None, None, True),
            (tagged, "office-pc", "<unknown@example.com>", PARENT_ID, False),
            (tagged, "office-pc", "invalid message id", None, False),
            (tagged, "office-pc", None, "invalid message id", False),
            (tagged, "office-pc", ROOT_ID, PARENT_ID, False),
            (tagged, "home-pc", PARENT_ID, None, False),
            (tagged, "", PARENT_ID, None, False),
            (SUBJECT, "office-pc", ROOT_ID, None, True),
            (lookalike, "office-pc", None, None, False),
        )
        for subject, name, direct, references, expected in cases:
            with self.subTest(subject=subject, device=name, direct=direct, references=references):
                reply, _ = self.command_email("Re: " + subject, "请继续。", in_reply_to=direct,
                                              references=references, device_name=name)
                self.assertEqual(reply.thread_id if reply else None, THREAD if expected else None)

    def test_unaddressed_command_creates_distinct_device_reply_ids_stable_across_retries(self):
        subject = "[AICHAT][构建排查]"
        command, _ = self.command_email(subject, "请开始。")
        with (patch.object(mail.smtplib, "SMTP_SSL") as connection,
              patch.object(inbox, "connect_codex"),
              patch.object(inbox, "resolve_chat", side_effect=inbox.BusyThread(THREAD)),
              contextlib.redirect_stdout(io.StringIO())):
            smtp = connection.return_value.__enter__.return_value
            smtp.send_message.side_effect = [mail.smtplib.SMTPDataError(451, b"Try again"), {}, {}, {}]
            for name in ("office-pc", "home-pc"):
                with contextlib.closing(sqlite3.connect(":memory:")) as db:
                    inbox.init_state(db)
                    inbox.submit_command(db, {**self.config, "device_name": name}, command, 1)
                    client_id, = db.execute("SELECT client_id FROM reply_notifications").fetchone()
                    self.transcript.write_text("", encoding="utf-8")
                    self.record_turn(client_id)
                    self.append(type="task_complete", turn_id="reply-turn", last_agent_message="已完成。")
                    inbox.deliver_completed_replies(db, MAILBOX)
                    inbox.deliver_completed_replies(db, MAILBOX)
            attempts = [request.args[0] for request in smtp.send_message.call_args_list]
        self.assertEqual([str(reply["Subject"]) for reply in attempts], [
            f"Re: [office-pc]{subject}", f"Re: [office-pc]{subject}", f"Re: [home-pc]{subject}",
        ])
        self.assertEqual([str(reply["In-Reply-To"]) for reply in attempts], [PARENT_ID] * 3)
        self.assertEqual(str(attempts[0]["Message-ID"]), str(attempts[1]["Message-ID"]))
        self.assertNotEqual(str(attempts[1]["Message-ID"]), str(attempts[2]["Message-ID"]))

    def test_route_sets_device_name_without_credentials_and_setup_keeps_it(self):
        original = {**self.config, "protected_code": "YQ==", "senders": [MAILBOX], "spf_senders": [MAILBOX]}
        mail.write_json(inbox.CONFIG, original)
        args = ["codex_qq_inbox.py", "route", "--device-name", "办公室"]
        with (patch.object(inbox.sys, "argv", args), patch.object(inbox.getpass, "getpass") as ask_code,
              patch.object(inbox, "inbox_connection") as connect, contextlib.redirect_stdout(io.StringIO())):
            self.assertEqual(inbox.main(), 0)
            ask_code.assert_not_called()
            connect.assert_not_called()
        updated = {**original, "device_name": "办公室"}
        self.assertEqual(json.loads(inbox.CONFIG.read_text(encoding="utf-8")), updated)
        with (patch.object(inbox.sys.stdin, "isatty", return_value=True),
              patch("builtins.input", side_effect=lambda prompt: original["project_root"] if "新项目" in prompt else ""),
              patch.object(inbox.getpass, "getpass", return_value=""), contextlib.redirect_stdout(io.StringIO())):
            inbox.setup()
        self.assertEqual(json.loads(inbox.CONFIG.read_text(encoding="utf-8")), updated)

    def test_legacy_pending_replies_keep_their_message_ids_after_migration(self):
        with contextlib.closing(sqlite3.connect(":memory:")) as db:
            db.executescript("""
                CREATE TABLE reply_notifications (
                    client_id TEXT PRIMARY KEY, mailbox TEXT NOT NULL, thread_id TEXT NOT NULL, recipient TEXT NOT NULL,
                    subject TEXT NOT NULL, parent_id TEXT NOT NULL, refs TEXT NOT NULL, question BLOB,
                    status TEXT NOT NULL DEFAULT 'pending'
                );
                CREATE TABLE failed_replies (
                    client_id TEXT PRIMARY KEY, mailbox TEXT NOT NULL, recipient TEXT NOT NULL,
                    subject TEXT NOT NULL, parent_id TEXT NOT NULL, refs TEXT NOT NULL, reason TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending'
                );
            """)
            with db:
                db.execute("INSERT INTO reply_notifications VALUES (?, ?, ?, ?, ?, ?, '[]', NULL, 'pending')",
                           ("legacy-complete", MAILBOX, THREAD, SENDER, SUBJECT, PARENT_ID))
                db.execute("INSERT INTO failed_replies VALUES (?, ?, ?, ?, ?, '[]', ?, 'pending')",
                           ("legacy-failed", MAILBOX, SENDER, "[AI会话][原任务]", PARENT_ID, "会话不存在。"))
            inbox.init_state(db)
            inbox.init_state(db)
            self.record_turn("legacy-complete")
            self.append(type="task_complete", turn_id="reply-turn", last_agent_message="已完成。")
            with patch.object(mail.smtplib, "SMTP_SSL") as connection, contextlib.redirect_stdout(io.StringIO()):
                smtp = connection.return_value.__enter__.return_value
                inbox.deliver_completed_replies(db, MAILBOX)
                inbox.deliver_failed_replies(db, MAILBOX)
        self.assertEqual([str(request.args[0]["Message-ID"]) for request in smtp.send_message.call_args_list], [
            "<codex-qqmailchat.legacy-complete@example.com>", "<codex-qqmailchat.legacy-failed@example.com>",
        ])

    def test_missing_id_is_rejected_without_attempting_to_resume_or_create(self):
        command, _ = self.command_email(f"[AI会话][{THREAD}]", "请继续。")
        server = Mock()
        server.call.side_effect = inbox.RpcError("thread/read", {"code": -32600, "message": f"thread not loaded: {THREAD}"})
        with self.assertRaisesRegex(inbox.RejectedMail, "未找到该本地 Codex 会话"):
            inbox.resolve_chat(server, Path(self.config["project_root"]), command)
        server.call.assert_called_once_with("thread/read", {"threadId": THREAD, "includeTurns": False})
        server.pages.assert_not_called()

    def test_failed_commands_reply_in_original_threads_and_advance_the_inbox(self):
        # The fifth UID repeats the first Message-ID. The fourth sender is unauthorized.
        by_id = f"[AI会话][{THREAD}]"
        by_name = "[AI会话][测试项目][测试会话]"
        named_id, malformed_id = "<named@example.com>", "<malformed@example.com>"
        messages = {
            1: self.raw_email(by_id, "测试找不到的会话。"),
            2: self.raw_email(by_name, "测试重名的会话。", message_id=named_id),
            3: self.raw_email("[AIChat][]", "测试空会话名。", message_id=malformed_id),
            4: self.raw_email(by_id, "未授权。", sender="unknown@example.com", message_id="<unknown@example.com>"),
        }
        messages[5] = messages[1]
        box = Mock()
        box.response.return_value = ("UIDVALIDITY", [b"42"])
        box.uid.return_value = ("OK", [b"1 2 3 4 5"])
        inbox.checkpoint(self.db, MAILBOX, 42, 0)
        config = {**self.config, "senders": [SENDER]}
        with (patch.object(inbox, "connect_codex") as connect,
              patch.object(inbox, "inbox_connection", return_value=contextlib.nullcontext(box)),
              patch.object(inbox, "read_message", side_effect=lambda _, uid: messages[uid]),
              patch.object(inbox, "qq_dmarc_passes", return_value=True),
              contextlib.redirect_stdout(io.StringIO())):
            server = connect.return_value.__enter__.return_value
            server.call.side_effect = inbox.RpcError("thread/read", {"code": -32600, "message": f"thread not loaded: {THREAD}"})
            workspace = r"X:\Work\测试项目"
            server.pages.side_effect = [
                [{"id": "project", "name": "测试项目", "roots": [{"path": workspace}]}],
                [{"id": "first", "name": "测试会话", "cwd": workspace},
                 {"id": "second", "name": "测试会话", "cwd": workspace}],
            ]
            inbox.poll(self.db, config)
        self.assertEqual(connect.call_count, 2)
        self.assertEqual(self.db.execute("SELECT last_uid FROM checkpoint").fetchone(), (5,))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM failed_replies").fetchone(), (3,))

        with patch.object(mail.smtplib, "SMTP_SSL") as connection, contextlib.redirect_stdout(io.StringIO()):
            smtp = connection.return_value.__enter__.return_value
            smtp.send_message.side_effect = [mail.smtplib.SMTPDataError(451, b"Try again"), {}, {}, {}]
            for _ in range(3):
                inbox.deliver_failed_replies(self.db, MAILBOX)
            attempts = [attempt.args[0] for attempt in smtp.send_message.call_args_list]
        self.assertEqual(len(attempts), 4)
        self.assertEqual(attempts[0]["Message-ID"], attempts[3]["Message-ID"])
        replies = {str(message["In-Reply-To"]): message for message in attempts}
        self.assertEqual(set(replies), {PARENT_ID, named_id, malformed_id})
        for parent_id, subject, explanation in (
            (PARENT_ID, by_id, "未找到该本地 Codex 会话"),
            (named_id, by_name, "有多个同名会话"),
            (malformed_id, "[AIChat][]", "缺少有效的会话名"),
        ):
            response = replies[parent_id]
            self.assertEqual(str(response["To"]), SENDER)
            self.assertEqual(str(response["Subject"]), "Re: " + subject)
            self.assertEqual(str(response["Auto-Submitted"]), "auto-replied")
            self.assertIn(explanation, response.get_body(("plain",)).get_content())
            self.assertIn(explanation, response.get_body(("html",)).get_content())
            self.assertIsNone(inbox.parse_mail(response.as_bytes(), MAILBOX)[0])
        self.assertEqual(str(replies[PARENT_ID]["References"]), PARENT_ID)
        self.assertFalse(mail.find_reply_chat(MAILBOX, SENDER, "", (str(replies[PARENT_ID]["Message-ID"]),), ()))

    def test_busy_rpc_is_retried_without_a_failure_receipt(self):
        command, _ = self.command_email("[AI会话][测试项目][测试会话]", "请继续。")
        error = inbox.RpcError("thread/resume", {"code": -32600, "message": "thread already has an active writer"})
        with patch.object(inbox, "submit_command", side_effect=error), self.assertRaises(inbox.RpcError):
            inbox.submit_or_record_failure(self.db, self.config, command, 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM failed_replies").fetchone(), (0,))

    def test_workspace_display_name_and_basename_beat_a_legacy_project_match(self):
        project = {"id": "tools", "name": "工具工程", "roots": [{"path": "X:/Projects/Tools"}]}
        wanted = {"id": THREAD, "name": "测试会话", "cwd": r"\\?\X:\Projects\Tools"}
        older = {"id": "legacy", "name": wanted["name"], "cwd": r"X:\Elsewhere", "projectId": project["id"]}
        for workspace in ("工具工程", "TOOLS"):
            with self.subTest(workspace=workspace):
                command, _ = self.command_email(f"[AI会话][{workspace}][测试会话]", "请继续。")
                server = Mock()
                server.pages.side_effect = [[project], [older, wanted]]
                server.call.return_value = {"thread": wanted}
                self.assertEqual(inbox.resolve_chat(server, Path(self.config["project_root"]), command), THREAD)
                server.call.assert_called_once_with("thread/resume", {"threadId": THREAD, "excludeTurns": True})

    def test_archived_workspace_match_beats_active_legacy_project(self):
        command, _ = self.command_email("[AI会话][工具工程][测试会话]", "请继续。")
        project = {"id": "tools", "name": "工具工程", "roots": [{"path": "X:/Projects/Tools"}]}
        wanted = {"id": THREAD, "name": "测试会话", "cwd": r"X:\Projects\Tools"}
        older = {"id": "legacy", "name": wanted["name"], "cwd": r"X:\Elsewhere", "projectId": project["id"]}
        server = Mock()
        server.pages.side_effect = [[project], [older], [wanted]]
        server.call.side_effect = [{"thread": wanted}, {"thread": wanted}]
        self.assertEqual(inbox.resolve_chat(server, Path(self.config["project_root"]), command), THREAD)
        self.assertEqual([request.args[0] for request in server.call.call_args_list], ["thread/unarchive", "thread/resume"])

    def test_unregistered_folder_and_legacy_project_still_resolve(self):
        project = {"id": "tools", "name": "旧项目名", "roots": [{"path": "X:/Projects/Tools"}]}
        wanted = {"id": THREAD, "name": "测试会话", "cwd": r"X:\Projects\Standalone", "projectId": project["id"]}
        for workspace, projects in (("Standalone", []), ("旧项目名", [project])):
            with self.subTest(workspace=workspace):
                command, _ = self.command_email(f"[AI会话][{workspace}][测试会话]", "请继续。")
                server = Mock()
                server.pages.side_effect = [projects, [wanted], []]
                server.call.return_value = {"thread": wanted}
                self.assertEqual(inbox.resolve_chat(server, Path(self.config["project_root"]), command), THREAD)
                server.call.assert_called_once_with("thread/resume", {"threadId": THREAD, "excludeTurns": True})

    def test_new_chat_uses_the_requested_secondary_folder(self):
        root = Path(self.config["project_root"])
        primary, secondary = root / "Primary", root / "Secondary"
        primary.mkdir()
        secondary.mkdir()
        project = {"id": "tools", "name": "工具工程", "roots": [{"path": str(primary)}, {"path": str(secondary)}]}
        command, _ = self.command_email("[AI会话][Secondary][新会话]", "请开始。")
        server = Mock()
        server.pages.side_effect = [[project], [], []]
        server.call.side_effect = [{"thread": {"id": THREAD}}, {}]
        self.assertEqual(inbox.resolve_chat(server, root, command), THREAD)
        method, params = server.call.call_args_list[0].args
        self.assertEqual((method, params["cwd"], params["projectId"]), ("thread/start", str(secondary), "tools"))


class NoticeProjectNameTest(unittest.TestCase):
    def setUp(self):
        profile = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.multiple(mail, CODEX_PROFILE=profile, SETTINGS=profile / "settings.json"))
        self.db = self.enterContext(contextlib.closing(sqlite3.connect(profile / "state_5.sqlite")))
        self.db.executescript("""
            CREATE TABLE threads (id TEXT PRIMARY KEY, name TEXT, project_id TEXT, cwd TEXT);
            CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT);
            CREATE TABLE project_roots (project_id TEXT, path TEXT);
        """)
        with self.db:
            self.db.execute("INSERT INTO threads VALUES (?, ?, NULL, ?)", (
                THREAD, "测试会话", r"\\?\X:\Projects\Tools",
            ))
            self.db.execute("INSERT INTO projects VALUES ('tools', '工具工程')")
            self.db.execute("INSERT INTO project_roots VALUES ('tools', 'x:/projects/tools/')")
        self.event = {"session_id": THREAD}

    def test_subject_uses_unique_workspace_project_for_legacy_chat(self):
        subject, _ = mail.notice_content(self.event, "测试问题")
        self.assertEqual(subject, "[完成通知][工具工程][测试会话]")

    def test_notice_subject_reads_the_configured_device_name(self):
        mail.write_json(mail.SETTINGS.with_name("inbox-settings.json"), {"device_name": "办公室"})
        subject, _ = mail.notice_content(self.event, "测试问题")
        self.assertEqual(subject, "[办公室][完成通知][工具工程][测试会话]")

    def test_registered_workspace_name_beats_explicit_assignment(self):
        with self.db:
            self.db.execute("INSERT INTO projects VALUES ('explicit', '指定工程')")
            self.db.execute("UPDATE threads SET project_id='explicit'")
        self.assertEqual(mail.project_and_chat(self.event), ("工具工程", "测试会话"))

    def test_ambiguous_workspace_uses_the_actual_folder_name(self):
        with self.db:
            self.db.execute("INSERT INTO projects VALUES ('other', '另一工程')")
            self.db.execute("INSERT INTO project_roots VALUES ('other', 'X:/Projects/Tools')")
        self.assertEqual(mail.project_and_chat(self.event), ("Tools", "测试会话"))

    def test_unavailable_workspace_lookup_uses_the_actual_folder_name(self):
        with self.db:
            self.db.execute("DROP TABLE project_roots")
        self.assertEqual(mail.project_and_chat(self.event), ("Tools", "测试会话"))

    def test_extended_unc_root_matches_standard_unc(self):
        self.assertEqual(mail.workspace_key(r"\\?\UNC\Server\Share\Tools"), mail.workspace_key(r"\\server\share\tools"))


if __name__ == "__main__":
    unittest.main()
