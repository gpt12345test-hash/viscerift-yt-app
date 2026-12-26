"""Tests for `fb_poster.py add`. Run from facebook/: python -m unittest discover tests

Nothing here reaches Facebook: any HTTP request fails the test.
"""
import contextlib
import csv
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fb_poster  # noqa: E402

HEADER = "type,file,caption,publish_at\n"


class AddTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.here = root / "facebook"
        self.media = self.here / "media"
        self.outside = root / "My Reels"
        for folder in (self.media, self.here / "captions", self.outside):
            folder.mkdir(parents=True)
        self.queue = self.here / "queue.csv"
        self.info = (30.0, 1080, 1920)
        env = {k: v for k, v in os.environ.items() if not k.startswith("FB_")}
        env |= {"QUEUE_FILE": "queue.csv", "STATE_FILE": "posted.json",
                "POST_SLOTS": "12:00,19:30", "POST_TIMEZONE": "Asia/Bangkok"}
        for patch in (
            mock.patch.object(fb_poster, "HERE", self.here),
            mock.patch.object(fb_poster, "video_info", lambda path: self.info),
            mock.patch.object(fb_poster.shutil, "which", lambda name: name),
            mock.patch.object(fb_poster.requests, "request", side_effect=AssertionError("HTTP")),
            mock.patch.dict(os.environ, env, clear=True),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def put(self, folder, name, caption="แคปชัน"):
        path = folder / name
        path.write_bytes(b"data")
        if caption is not None:
            path.with_suffix(".txt").write_text(caption, encoding="utf-8")
        return path

    def cli(self, *args):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["fb_poster.py", *map(str, args)]), \
                contextlib.redirect_stdout(out):
            fb_poster.main()
        return out.getvalue()

    def rows(self):
        if not self.queue.exists():
            return []
        with self.queue.open(encoding="utf-8-sig", newline="") as fh:
            return list(csv.DictReader(fh))

    def files(self):
        return [r["file"] for r in self.rows()]

    def test_adds_each_file_once(self):
        for name in ("a.mp4", "b.MOV", "c.jpg"):
            self.put(self.media, name)
        self.cli("add")
        first = self.queue.read_bytes()
        self.cli("add")
        self.assertEqual(self.queue.read_bytes(), first)
        self.assertEqual(
            [(r["type"], r["file"], r["caption"], r["publish_at"]) for r in self.rows()],
            [("reel", "media/a.mp4", "@media/a.txt", ""),
             ("reel", "media/b.MOV", "@media/b.txt", ""),
             ("photo", "media/c.jpg", "@media/c.txt", "")])

    def test_dry_run_writes_nothing(self):
        self.put(self.media, "a.mp4")
        self.assertIn("media/a.mp4", self.cli("add", "--dry-run"))
        self.assertFalse(self.queue.exists())

    def test_missing_or_bad_caption_is_reported(self):
        self.put(self.media, "none.mp4", caption=None)
        self.put(self.media, "empty.mp4", caption=" \n")
        self.put(self.media, "thai874.mp4", caption=None)
        (self.media / "thai874.txt").write_bytes("สวัสดี".encode("cp874"))
        out = self.cli("add")
        for name in ("none.mp4", "empty.mp4", "thai874.mp4"):
            self.assertIn(name, out)
        self.assertEqual(self.rows(), [])
        (self.media / "none.txt").write_text("มาแล้ว", encoding="utf-8")
        self.cli("add")
        self.assertEqual(self.files(), ["media/none.mp4"])

    def test_captions_folder_serves_media(self):
        self.put(self.media, "sky.mp4", caption=None)
        (self.here / "captions" / "sky.txt").write_text("ฟ้า", encoding="utf-8")
        self.cli("add")
        self.assertEqual(self.rows()[0]["caption"], "@captions/sky.txt")

    def test_existing_validation_applies(self):
        self.put(self.media, "wide.mp4")
        self.info = (30.0, 1920, 1080)
        self.assertIn("แนวตั้ง", self.cli("add"))
        self.assertEqual(self.rows(), [])

    def test_unreadable_video_is_not_queued(self):
        self.put(self.media, "rendering.mp4")
        self.info = None
        self.assertIn("rendering.mp4", self.cli("add"))
        self.assertEqual(self.rows(), [])

    def test_cover_image_beside_its_video_is_not_queued(self):
        self.put(self.media, "clip.mp4")
        self.put(self.media, "clip.jpg")
        self.cli("add")
        self.cli("add")
        self.assertEqual(self.files(), ["media/clip.mp4"])

    def test_existing_bytes_are_kept(self):
        # Excel style: BOM, CRLF, columns moved, an extra column, no final newline.
        old = "\ufefffile,type,note,caption,publish_at\r\n,text,x,\"สวัสดี, ครับ\",now".encode()
        self.queue.write_bytes(old)
        self.put(self.media, "a.mp4")
        self.cli("add")
        self.assertEqual(self.queue.read_bytes(),
                         old + b"\r\nmedia/a.mp4,reel,,@media/a.txt,\r\n")

    def test_known_files_are_skipped(self):
        for name in ("absolute.mp4", "disabled.mp4", "posted.mp4"):
            self.put(self.media, name)
        self.queue.write_text(
            HEADER + f"reel,{self.media / 'absolute.mp4'},x,\n#reel,media/disabled.mp4,x,\n",
            encoding="utf-8")
        (self.here / "posted.json").write_text(
            json.dumps({"k": {"file": "media/posted.mp4", "publish_at": ""}}), encoding="utf-8")
        before = self.queue.read_bytes()
        self.cli("add")
        self.assertEqual(self.queue.read_bytes(), before)

    def test_unusable_queue_is_left_alone(self):
        self.put(self.media, "a.mp4")
        for content in (b"type;file;caption;publish_at\n", HEADER.encode() + b"text,,\xca\xc7,\n"):
            self.queue.write_bytes(content)
            with self.assertRaises(SystemExit):
                self.cli("add")
            self.assertEqual(self.queue.read_bytes(), content)

    def test_missing_folder(self):
        with self.assertRaises(SystemExit):
            self.cli("add", "--folder", self.outside / "nope")

    def test_run_posts_files_from_another_folder(self):
        clip = self.put(self.outside, "ep 1, final.mp4", caption="\ufeffตอนที่ 1")
        self.cli("add", "--folder", self.outside)
        self.cli("add", "--folder", self.outside)
        self.assertEqual(len(self.rows()), 1)
        with mock.patch.dict(os.environ, {"FB_PAGE_ID": "1", "FB_PAGE_TOKEN": "test"}), \
                mock.patch.object(fb_poster, "post_reel", return_value="42") as post:
            self.cli("run")
            self.cli("run")
        post.assert_called_once()
        _, path, caption, when, _ = post.call_args.args
        self.assertTrue(path.samefile(clip))
        self.assertEqual(caption, "ตอนที่ 1")
        self.assertIn((when.hour, when.minute), {(12, 0), (19, 30)})


if __name__ == "__main__":
    unittest.main()
