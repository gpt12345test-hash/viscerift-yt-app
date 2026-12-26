"""Tests for fb_poster.py. The Graph API is mocked; nothing is sent to Facebook.

Run from the facebook folder:  python -m unittest discover -s tests
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests
from urllib3.exceptions import MaxRetryError, NewConnectionError

FOLDER = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FOLDER))
import fb_poster as fb  # noqa: E402

TZ = ZoneInfo("Asia/Bangkok")
TOKEN = "EAAtest+token/with=symbols0123456789"
ENV = {"FB_PAGE_ID": "111", "FB_PAGE_TOKEN": TOKEN, "FB_APP_ID": "222", "FB_APP_SECRET": "app-secret-value"}


def response(status=200, body=None, text=None):
    resp = requests.Response()
    resp.status_code = status
    resp._content = (text if text is not None else json.dumps(body or {})).encode()
    return resp


def not_connected():
    reason = NewConnectionError(None, "name resolution failed")
    return requests.ConnectionError(MaxRetryError(None, f"/x?access_token={TOKEN}", reason))


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for patcher in (
            mock.patch.object(fb, "HERE", self.dir),
            mock.patch.dict(os.environ, ENV, clear=True),
            mock.patch.object(fb.time, "sleep"),
            mock.patch.object(fb, "video_info", return_value=None),
            mock.patch.object(fb, "setup_output"),
            mock.patch.object(fb, "_secrets", set()),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(fb.requests, "request")
        self.api = patcher.start()
        self.addCleanup(patcher.stop)

    def queue(self, *rows, encoding="utf-8"):
        (self.dir / "queue.csv").write_text(
            "type,file,caption,publish_at\n" + "\n".join(rows) + "\n", encoding=encoding)

    def state(self):
        path = self.dir / "posted.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def main(self, *argv):
        """Run the command line; returns (exit code or message, printed text)."""
        out = io.StringIO()
        code = 0
        with mock.patch.object(sys, "argv", ["fb_poster.py", *argv]), \
                redirect_stdout(out), redirect_stderr(out):
            try:
                fb.main()
            except SystemExit as exc:
                code = exc.code or 0
        return code, out.getvalue()

    def config(self):
        return fb.Config.from_env()


class QueueTest(Base):
    def test_reads_rows_captions_and_comments(self):
        (self.dir / "cap.txt").write_text("จากไฟล์\n", encoding="utf-8")
        self.queue("text,,บรรทัด1\\nบรรทัด2,now", "#reel,a.mp4,skipped,", ",,,", "TEXT,,@cap.txt,")
        items = fb.load_queue(self.config())
        self.assertEqual([(i.row, i.kind, i.caption) for i in items],
                         [(2, "text", "บรรทัด1\nบรรทัด2"), (5, "text", "จากไฟล์")])

    def test_excel_bom_is_accepted(self):
        self.queue("text,,สวัสดี,now", encoding="utf-8-sig")
        self.assertEqual(fb.load_queue(self.config())[0].kind, "text")

    def test_non_utf8_queue_gets_a_clear_message(self):
        self.queue("text,,สวัสดี,now", encoding="cp874")
        code, _ = self.main("run", "--dry-run")
        self.assertIn("UTF-8", code)

    def test_bad_rows_are_reported_and_not_sent(self):
        (self.dir / "clip.avi").write_bytes(b"x")
        self.queue("story,,x,now", "photo,missing.jpg,x,now", "reel,clip.avi,x,now",
                   "text,,,now", "text,,@missing.txt,now")
        items, _, _ = fb.plan(self.config())
        self.assertTrue(all(i.problem for i in items))
        self.main("run")
        self.api.assert_not_called()


class SlotTest(Base):
    NOW = datetime(2026, 12, 20, 11, 50, tzinfo=TZ)

    def times(self, rows, state=None):
        self.queue(*rows)
        cfg = self.config()
        items = fb.load_queue(cfg)
        fb.resolve_times(cfg, items, state or {}, self.NOW)
        return [i.when.strftime("%d %H:%M") if i.when else i.problem or "now" for i in items]

    def test_fills_free_slots_and_skips_ones_too_close(self):
        # 12:00 is only 10 minutes away, and row 2 takes 19:30 explicitly.
        self.assertEqual(self.times(["text,,a,", "text,,b,2026-12-20 19:30", "text,,c,"]),
                         ["21 12:00", "20 19:30", "21 19:30"])

    def test_slot_of_a_finished_post_stays_taken(self):
        state = {"other": {"publish_at": "2026-12-20T19:30:00+07:00"}}
        self.assertEqual(self.times(["text,,a,"], state), ["21 12:00"])

    def test_now_past_and_unreadable_times(self):
        now, past, bad = self.times(["text,,a,now", "text,,b,2026-12-20 11:00", "text,,c,tomorrow"])
        self.assertEqual(now, "now")
        self.assertIn("ผ่านไปแล้ว", past)
        self.assertIn("อ่านไม่ได้", bad)

    def test_missing_time_zone_data_is_explained(self):
        with mock.patch.object(fb, "ZoneInfo", side_effect=ZoneInfoNotFoundError("x")):
            with self.assertRaises(SystemExit) as ctx:
                self.config()
        self.assertIn("requirements.txt", ctx.exception.code)


class RunTest(Base):
    def test_finished_item_is_not_posted_again(self):
        self.queue("text,,a,now", "text,,a,now")
        self.api.return_value = response(body={"id": "111_1"})
        self.assertEqual(self.main("run")[0], 0)
        self.assertEqual(self.main("run")[0], 0)
        self.assertEqual(self.api.call_count, 1)

    def test_scheduled_text_is_sent_unpublished(self):
        self.queue("text,https://example.com,a,")
        self.api.return_value = response(body={"id": "111_1"})
        self.main("run")
        data = self.api.call_args.kwargs["data"]
        self.assertEqual((data["published"], data["link"]), ("false", "https://example.com"))
        self.assertGreater(int(data["scheduled_publish_time"]), datetime.now().timestamp())

    def test_dry_run_sends_and_saves_nothing_and_needs_no_token(self):
        del os.environ["FB_PAGE_TOKEN"]
        self.queue("text,,a,now")
        code, out = self.main("run", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("[dry-run]", out)
        self.api.assert_not_called()
        self.assertEqual(self.state(), {})

    def test_damaged_state_file_stops_the_run(self):
        self.queue("text,,a,now")
        (self.dir / "posted.json").write_text("{", encoding="utf-8")
        self.assertIn("posted.json", self.main("run")[0])
        self.api.assert_not_called()


class RetryTest(Base):
    def assert_unknown_and_not_resent(self):
        code, out = self.main("run")
        self.assertEqual(code, 1)
        self.assertIn("resolve --row 2", out)
        self.assertEqual([r["status"] for r in self.state().values()], ["unknown"])
        calls = self.api.call_count
        self.assertEqual(self.main("run")[0], 1)
        self.assertEqual(self.api.call_count, calls)
        return calls

    def test_text_is_not_resent_after_lost_answers(self):
        for lost in (requests.ReadTimeout("t"), requests.ConnectionError("reset"),
                     requests.exceptions.ChunkedEncodingError("cut"), response(502, text="bad gateway"),
                     response(500, {"error": {"message": "unknown"}}), response(text="<html>")):
            with self.subTest(lost=lost):
                (self.dir / "posted.json").unlink(missing_ok=True)
                self.api.reset_mock()
                self.queue("text,,a,now")
                self.api.side_effect = [lost]
                self.assertEqual(self.assert_unknown_and_not_resent(), 1)

    def test_photo_is_not_resent_after_a_timeout(self):
        (self.dir / "p.jpg").write_bytes(b"jpg")
        self.queue("photo,p.jpg,a,now")
        self.api.side_effect = [requests.ReadTimeout("t")]
        self.assertEqual(self.assert_unknown_and_not_resent(), 1)

    def test_reel_upload_retries_from_the_start_but_finish_does_not(self):
        (self.dir / "v.mp4").write_bytes(b"video-bytes")
        self.queue("reel,v.mp4,a,now")
        uploads = []

        def api(method, url, **kw):
            if "rupload" in url:
                uploads.append(kw["data"].read())
                return response(503) if len(uploads) == 1 else response(body={"success": True})
            if kw["data"]["upload_phase"] == "start":
                return response(body={"video_id": "9"})
            raise requests.ReadTimeout("t")

        self.api.side_effect = api
        self.assertEqual(self.assert_unknown_and_not_resent(), 4)
        self.assertEqual(uploads, [b"video-bytes", b"video-bytes"])

    def test_reel_that_fails_before_finish_stays_in_the_queue(self):
        (self.dir / "v.mp4").write_bytes(b"v")
        self.queue("reel,v.mp4,a,now")
        self.api.side_effect = requests.ReadTimeout("t")
        self.assertEqual(self.main("run")[0], 1)
        self.assertEqual(self.state(), {})

    def test_retries_when_no_connection_was_made(self):
        self.queue("text,,a,now")
        self.api.side_effect = [not_connected(), requests.ConnectTimeout("t"), response(body={"id": "1"})]
        self.assertEqual(self.main("run")[0], 0)
        self.assertEqual([r["post_id"] for r in self.state().values()], ["1"])

    def test_refused_post_stays_in_the_queue(self):
        self.queue("text,,a,now")
        self.api.return_value = response(400, {"error": {"message": "(#200) permission"}})
        code, out = self.main("run")
        self.assertEqual((code, self.api.call_count, self.state()), (1, 1, {}))
        self.assertIn("(#200) permission", out)

    def test_stopping_the_program_mid_post_does_not_repost(self):
        self.queue("text,,a,now")
        self.api.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.main("run")
        self.assertEqual(self.main("run")[0], 1)
        self.assertEqual(self.api.call_count, 1)

    def test_reads_are_retried(self):
        self.api.side_effect = [requests.ReadTimeout("t"), response(500), response(body={"name": "P"})]
        self.assertEqual(fb.graph(self.config(), "GET", "111"), {"name": "P"})

    def test_resolve(self):
        self.queue("text,,a,now")
        for answer, sent_again in (("--posted", 0), ("--not-posted", 1)):
            with self.subTest(answer=answer):
                (self.dir / "posted.json").unlink(missing_ok=True)
                self.api.side_effect = [requests.ReadTimeout("t")]
                self.main("run")
                self.assertEqual(self.main("resolve", "--row", "2", answer)[0], 0)
                self.api.reset_mock()
                self.api.side_effect = [response(body={"id": "1"})]
                self.assertEqual(self.main("run")[0], 0)
                self.assertEqual(self.api.call_count, sent_again)
        self.assertIn("แถว 2", self.main("resolve", "--row", "2", "--posted")[0])


class RedactionTest(Base):
    def test_connection_error_hides_the_token(self):
        self.queue("text,,a,now")
        url = requests.Request("GET", "https://graph.facebook.com/x", params={"access_token": TOKEN}).prepare().url
        self.api.side_effect = requests.ConnectionError(f"Max retries exceeded with url: {url} ({TOKEN})")
        for command in ("check", "run"):
            code, out = self.main(command)
            shown = f"{code}{out}"
            self.assertIn("Max retries", shown)
            self.assertNotIn("EAAtest", shown)
            self.assertNotIn("symbols0123456789", shown)

    def test_facebook_error_text_hides_tokens(self):
        other = "EAAB" + "x1" * 20
        self.api.return_value = response(400, {"error": {"message": f"Malformed access token {other}"}})
        code, _ = self.main("check")
        self.assertIn("Malformed access token ***", code)

    def test_token_command_hides_the_app_secret_and_user_token(self):
        self.api.side_effect = requests.ConnectionError(
            "url: /oauth?client_secret=app-secret-value&fb_exchange_token=short-user-token")
        code, out = self.main("token", "--user-token", "short-user-token")
        self.assertNotIn("app-secret-value", f"{code}{out}")
        self.assertNotIn("short-user-token", f"{code}{out}")


class RedirectedOutputTest(unittest.TestCase):
    def run_script(self, encoding_override=None):
        """Run in a real process whose piped output defaults to cp1252, like Windows."""
        code = ("import sys\n"
                "for s in (sys.stdout, sys.stderr): s.reconfigure(encoding='cp1252', errors='strict')\n"
                f"sys.path.insert(0, {str(FOLDER)!r})\n"
                "import fb_poster\n"
                "fb_poster.setup_output()\n"
                "print('✓ → ✗ … ไทย 🐙')\n"
                "sys.exit('ผิดพลาด ✗')\n")
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
        if encoding_override:
            env["PYTHONIOENCODING"] = encoding_override
        return subprocess.run([sys.executable, "-c", code], capture_output=True, env=env)

    def test_thai_and_symbols_survive_redirection(self):
        done = self.run_script()
        self.assertEqual(done.stdout.decode("utf-8").strip(), "✓ → ✗ … ไทย 🐙")
        self.assertEqual(done.stderr.decode("utf-8").strip(), "ผิดพลาด ✗")

    def test_chosen_encoding_is_kept_without_crashing(self):
        done = self.run_script("cp1252")
        self.assertEqual(done.returncode, 1)
        self.assertNotIn(b"Traceback", done.stderr)


if __name__ == "__main__":
    unittest.main()
