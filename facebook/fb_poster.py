#!/usr/bin/env python3
"""Viscerift Facebook Auto Poster.

Schedules the page's own Reels, photos and text posts on a Facebook Page
through the Meta Graph API. Posts are scheduled on Facebook's side
(scheduled_publish_time), so the computer does not need to stay on.

Commands:
  python fb_poster.py token --user-token <short-lived user token> [--save]
  python fb_poster.py add [--folder DIR] [--dry-run]   # queue new finished files
  python fb_poster.py check          # test the token and preview the queue
  python fb_poster.py run [--dry-run]

See README.md in this folder for setup.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import mimetypes
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

HERE = Path(__file__).resolve().parent
GRAPH = "https://graph.facebook.com"
RUPLOAD = "https://rupload.facebook.com/video-upload"

# Facebook accepts scheduled times from 10 minutes to about 30 days ahead.
MIN_LEAD = timedelta(minutes=15)
MAX_AHEAD = timedelta(days=29)

REEL_EXT = {".mp4", ".mov"}
PHOTO_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
QUEUE_COLUMNS = ["type", "file", "caption", "publish_at"]


class FbError(RuntimeError):
    pass


# --------------------------------------------------------------------------- config

def load_env(path: Path) -> None:
    """Read KEY=VALUE lines from .env without overriding real env vars."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass
class Config:
    page_id: str
    token: str
    version: str
    tz: ZoneInfo
    slots: list[tuple[int, int]]
    queue: Path
    state: Path

    @classmethod
    def from_env(cls, need_token: bool = True) -> "Config":
        page_id = os.environ.get("FB_PAGE_ID", "").strip()
        token = os.environ.get("FB_PAGE_TOKEN", "").strip()
        if need_token and (not page_id or not token):
            sys.exit("ยังไม่ได้ตั้ง FB_PAGE_ID หรือ FB_PAGE_TOKEN ในไฟล์ .env (ดู README.md)")
        slots = []
        for part in os.environ.get("POST_SLOTS", "12:00,19:30").split(","):
            part = part.strip()
            if part:
                h, m = part.split(":")
                slots.append((int(h), int(m)))
        return cls(
            page_id=page_id,
            token=token,
            version=os.environ.get("FB_GRAPH_VERSION", "v23.0").strip(),
            tz=ZoneInfo(os.environ.get("POST_TIMEZONE", "Asia/Bangkok").strip()),
            slots=sorted(slots),
            queue=HERE / os.environ.get("QUEUE_FILE", "queue.csv"),
            state=HERE / os.environ.get("STATE_FILE", "posted.json"),
        )


# --------------------------------------------------------------------------- graph api

def _raise_for(resp: requests.Response) -> dict:
    try:
        body = resp.json()
    except ValueError:
        body = {"raw": resp.text[:300]}
    if resp.status_code >= 400 or (isinstance(body, dict) and "error" in body):
        err = body.get("error", body) if isinstance(body, dict) else body
        msg = err.get("message", err) if isinstance(err, dict) else err
        raise FbError(f"HTTP {resp.status_code}: {msg}")
    return body


def _request(method: str, url: str, retries: int = 3, **kw) -> dict:
    kw.setdefault("timeout", 120)
    for attempt in range(1, retries + 1):
        try:
            resp = requests.request(method, url, **kw)
            if resp.status_code >= 500 and attempt < retries:
                raise requests.ConnectionError(f"server error {resp.status_code}")
            return _raise_for(resp)
        except (requests.ConnectionError, requests.Timeout) as exc:
            if attempt == retries:
                raise FbError(f"เชื่อมต่อ Facebook ไม่ได้: {exc}") from exc
            # File bodies cannot be re-sent after a partial read: rewind them.
            for f in (kw.get("files") or {}).values():
                if isinstance(f, tuple) and hasattr(f[1], "seek"):
                    f[1].seek(0)
            if hasattr(kw.get("data"), "seek"):
                kw["data"].seek(0)
            time.sleep(2 ** attempt)
    raise AssertionError("unreachable")


def graph(cfg: Config, method: str, path: str, **kw) -> dict:
    params = kw.pop("params", {}) or {}
    params.setdefault("access_token", cfg.token)
    return _request(method, f"{GRAPH}/{cfg.version}/{path}", params=params, **kw)


def schedule_fields(when: datetime | None, published_key: bool) -> dict:
    if when is None:
        return {}
    fields = {"scheduled_publish_time": str(int(when.timestamp()))}
    if published_key:
        fields["published"] = "false"
    return fields


def post_reel(cfg: Config, path: Path, caption: str, when: datetime | None) -> str:
    start = graph(cfg, "POST", f"{cfg.page_id}/video_reels", data={"upload_phase": "start"})
    video_id = start["video_id"]
    size = path.stat().st_size
    with path.open("rb") as fh:
        _request(
            "POST",
            f"{RUPLOAD}/{cfg.version}/{video_id}",
            headers={"Authorization": f"OAuth {cfg.token}", "offset": "0", "file_size": str(size)},
            data=fh,
            timeout=900,
        )
    finish = {"upload_phase": "finish", "video_id": video_id, "description": caption}
    if when is None:
        finish["video_state"] = "PUBLISHED"
    else:
        finish["video_state"] = "SCHEDULED"
        finish.update(schedule_fields(when, published_key=False))
    graph(cfg, "POST", f"{cfg.page_id}/video_reels", data=finish)
    return video_id


def post_photo(cfg: Config, path: Path, caption: str, when: datetime | None) -> str:
    mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
    with path.open("rb") as fh:
        body = graph(
            cfg, "POST", f"{cfg.page_id}/photos",
            data={"caption": caption, **schedule_fields(when, published_key=True)},
            files={"source": (path.name, fh, mime)},
        )
    return body.get("post_id") or body["id"]


def post_text(cfg: Config, link: str, caption: str, when: datetime | None) -> str:
    data = {"message": caption, **schedule_fields(when, published_key=True)}
    if link:
        data["link"] = link
    return graph(cfg, "POST", f"{cfg.page_id}/feed", data=data)["id"]


# --------------------------------------------------------------------------- queue

@dataclass
class Item:
    row: int
    kind: str
    file: str
    caption: str
    publish_at: str
    key: str
    when: datetime | None = None
    problem: str = ""


def read_caption(value: str) -> str:
    value = value.strip()
    if value.startswith("@"):
        return (HERE / value[1:]).read_text(encoding="utf-8-sig").strip()
    return value.replace("\\n", "\n")


def load_queue(cfg: Config) -> list[Item]:
    if not cfg.queue.exists():
        sys.exit(f"ไม่พบไฟล์คิว {cfg.queue.name} (คัดลอกจาก queue.example.csv)")
    items = []
    with cfg.queue.open(encoding="utf-8-sig", newline="") as fh:
        for n, row in enumerate(csv.DictReader(fh), start=2):
            kind = (row.get("type") or "").strip().lower()
            if not kind or kind.startswith("#"):
                continue
            file = (row.get("file") or "").strip()
            raw_caption = row.get("caption") or ""
            key = hashlib.sha1(f"{kind}|{file}|{raw_caption.strip()}".encode()).hexdigest()[:16]
            item = Item(n, kind, file, "", (row.get("publish_at") or "").strip(), key)
            try:
                item.caption = read_caption(raw_caption)
            except OSError as exc:
                item.problem = f"อ่านไฟล์แคปชันไม่ได้: {exc}"
            items.append(item)
    return items


def video_info(path: Path) -> tuple[float, int, int] | None:
    if not shutil.which("ffprobe"):
        return None
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height:format=duration", "-of", "json", str(path)],
        capture_output=True, text=True,
    )
    try:
        data = json.loads(out.stdout)
        stream = data["streams"][0]
        return float(data["format"]["duration"]), int(stream["width"]), int(stream["height"])
    except (ValueError, KeyError, IndexError):
        return None


def validate(item: Item) -> None:
    if item.problem:
        return
    if item.kind not in {"reel", "photo", "text"}:
        item.problem = f"type ต้องเป็น reel, photo หรือ text (ได้ '{item.kind}')"
        return
    if item.kind == "text":
        if not item.caption:
            item.problem = "โพสต์ข้อความต้องมี caption"
        return
    path = HERE / item.file
    if not item.file or not path.is_file():
        item.problem = f"ไม่พบไฟล์ {item.file or '(ว่าง)'}"
        return
    ext = path.suffix.lower()
    if item.kind == "photo" and ext not in PHOTO_EXT:
        item.problem = f"ไฟล์รูปต้องเป็น {', '.join(sorted(PHOTO_EXT))}"
    if item.kind == "reel":
        if ext not in REEL_EXT:
            item.problem = "ไฟล์ Reel ต้องเป็น .mp4 หรือ .mov"
            return
        info = video_info(path)
        if info:
            duration, w, h = info
            if not 3 <= duration <= 90:
                item.problem = f"Reel ต้องยาว 3–90 วินาที (ไฟล์นี้ {duration:.0f} วินาที)"
            elif h <= w:
                item.problem = f"Reel ต้องเป็นแนวตั้ง 9:16 (ไฟล์นี้ {w}x{h})"
            elif w < 540:
                item.problem = f"Reel ควรกว้างอย่างน้อย 540px (ไฟล์นี้ {w}x{h})"


def resolve_times(cfg: Config, items: list[Item], state: dict, now: datetime) -> None:
    """Give each pending item a publish time: its own, or the next free slot."""
    taken = {int(datetime.fromisoformat(v["publish_at"]).timestamp())
             for v in state.values() if v.get("publish_at")}
    pending = [i for i in items if i.key not in state and not i.problem]
    auto = []
    for item in pending:
        if not item.publish_at:
            auto.append(item)
            continue
        if item.publish_at.lower() == "now":
            continue
        try:
            when = datetime.fromisoformat(item.publish_at)
        except ValueError:
            item.problem = f"publish_at อ่านไม่ได้: '{item.publish_at}' (ใช้ 2026-12-20 19:30)"
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=cfg.tz)
        if when < now + MIN_LEAD:
            item.problem = "เวลาที่ตั้งผ่านไปแล้วหรือใกล้เกิน 15 นาที (แก้เวลา หรือใส่ now)"
            continue
        item.when = when
        taken.add(int(when.timestamp()))

    def next_slot() -> datetime | None:
        day = now.astimezone(cfg.tz).date()
        for _ in range(400):
            for h, m in cfg.slots:
                cand = datetime(day.year, day.month, day.day, h, m, tzinfo=cfg.tz)
                if cand >= now + MIN_LEAD and int(cand.timestamp()) not in taken:
                    return cand
            day += timedelta(days=1)
        return None

    for item in auto:
        slot = next_slot()
        if slot is None:
            item.problem = "ไม่มี POST_SLOTS ให้จัดเวลาอัตโนมัติ"
            continue
        item.when = slot
        taken.add(int(slot.timestamp()))


def load_state(cfg: Config) -> dict:
    if cfg.state.exists():
        return json.loads(cfg.state.read_text(encoding="utf-8"))
    return {}


def save_state(cfg: Config, state: dict) -> None:
    tmp = cfg.state.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(cfg.state)


# --------------------------------------------------------------------------- add

def file_id(path: Path) -> str:
    """One spelling per file, so relative, absolute and (on Windows) case variants match."""
    return os.path.normcase(os.path.realpath(path))


def queue_path(path: Path) -> str:
    """Relative to this folder when inside it, absolute otherwise. HERE / value finds both."""
    try:
        return path.resolve().relative_to(HERE).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def read_queue_layout(cfg: Config) -> tuple[list[str], set[str]]:
    """Column order of the queue and every file it names, disabled (#) rows included."""
    if not cfg.queue.exists() or not cfg.queue.stat().st_size:
        return [], set()
    try:
        with cfg.queue.open(encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            columns = list(reader.fieldnames or [])
            files = {(row.get("file") or "").strip() for row in reader}
    except UnicodeDecodeError:
        sys.exit(f"{cfg.queue.name} ไม่ใช่ UTF-8: เปิดใน Excel แล้ว Save As เป็น CSV UTF-8 ก่อน")
    if not set(QUEUE_COLUMNS) <= set(columns):
        sys.exit(f"หัวตารางของ {cfg.queue.name} ต้องมี {','.join(QUEUE_COLUMNS)} (คั่นด้วยจุลภาค)")
    return columns, {file_id(HERE / f) for f in files if f}


def append_rows(cfg: Config, columns: list[str], rows: list[dict]) -> None:
    """Append only: the bytes already in the queue are never rewritten."""
    old = cfg.queue.read_bytes() if cfg.queue.exists() else b""
    eol = "\r\n" if b"\r\n" in old else "\n"
    out = io.StringIO()
    writer = csv.DictWriter(out, columns or QUEUE_COLUMNS, restval="", lineterminator=eol)
    if not old:
        writer.writeheader()
    elif not old.endswith(b"\n"):
        out.write(eol)
    writer.writerows(rows)
    try:
        with cfg.queue.open("ab") as fh:
            # Excel only recognises Thai text in a CSV that starts with a BOM.
            fh.write(out.getvalue().encode("utf-8" if old else "utf-8-sig"))
    except PermissionError:
        sys.exit(f"เขียน {cfg.queue.name} ไม่ได้: ปิดไฟล์ใน Excel แล้วรันใหม่")


def find_caption(path: Path, folder_files: list[Path]) -> Path | None:
    for f in folder_files:
        if f.suffix.lower() == ".txt" and f.stem.casefold() == path.stem.casefold():
            return f
    shared = HERE / "captions" / f"{path.stem}.txt"
    if path.parent == HERE / "media" and shared.is_file():
        return shared
    return None


def media_rank(path: Path) -> tuple[bool, str]:
    """Videos before images, then by extension."""
    ext = path.suffix.lower()
    return ext not in REEL_EXT, ext


def new_item(path: Path, folder_files: list[Path]) -> Item:
    """Build and check the queue item for one file; item.problem says why it cannot be queued."""
    kind = "reel" if path.suffix.lower() in REEL_EXT else "photo"
    item = Item(0, kind, queue_path(path), "", "", "")
    twins = [f for f in folder_files
             if f.suffix.lower() in REEL_EXT | PHOTO_EXT
             and f.stem.casefold() == path.stem.casefold() and media_rank(f) < media_rank(path)]
    if twins:
        item.problem = f"ชื่อซ้ำกับ {min(twins, key=media_rank).name} (ถ้าจะโพสต์แยก ให้เปลี่ยนชื่อ)"
        return item
    caption = find_caption(path, folder_files)
    if caption is None:
        item.problem = f"ไม่มีแคปชัน: สร้างไฟล์ {path.stem}.txt ไว้ข้างกัน"
        return item
    item.caption = f"@{queue_path(caption)}"
    try:
        if not read_caption(item.caption):
            item.problem = f"ไฟล์แคปชัน {caption.name} ว่างเปล่า"
    except UnicodeDecodeError:
        item.problem = f"ไฟล์แคปชัน {caption.name} ไม่ใช่ UTF-8 (Save As เป็น UTF-8)"
    except OSError as exc:
        item.problem = f"อ่านไฟล์แคปชันไม่ได้: {exc}"
    validate(item)
    if not item.problem and (not path.stat().st_size or (
            kind == "reel" and shutil.which("ffprobe") and video_info(path) is None)):
        item.problem = "เปิดไฟล์ไม่ได้: อาจยังเรนเดอร์ไม่เสร็จหรือไฟล์เสีย"
    return item


# --------------------------------------------------------------------------- commands

def cmd_add(cfg: Config, args) -> None:
    folder = Path(args.folder).expanduser().resolve() if args.folder else HERE / "media"
    if not folder.is_dir():
        sys.exit(f"ไม่พบโฟลเดอร์ {folder}")
    columns, known = read_queue_layout(cfg)
    known |= {file_id(HERE / v["file"]) for v in load_state(cfg).values() if v.get("file")}
    files = sorted(f for f in folder.iterdir() if f.is_file() and not f.name.startswith("."))
    media = [f for f in files if f.suffix.lower() in REEL_EXT | PHOTO_EXT]
    if any(f.suffix.lower() in REEL_EXT for f in media) and not shutil.which("ffprobe"):
        print("คำเตือน: ไม่พบ ffprobe (ffmpeg) จึงตรวจความยาวและขนาดคลิปไม่ได้")

    rows, skipped, old = [], 0, 0
    for path in media:
        if file_id(path) in known:
            old += 1
            continue
        item = new_item(path, files)
        if item.problem:
            skipped += 1
            print(f"  ✗ {path.name}: {item.problem}")
            continue
        rows.append({"type": item.kind, "file": item.file, "caption": item.caption})
        print(f"  + {item.kind:<5} {item.file}" + ("  [dry-run]" if args.dry_run else ""))
    if rows and not args.dry_run:
        append_rows(cfg, columns, rows)
    verb = "จะเพิ่ม" if args.dry_run else "เพิ่ม"
    print(f"\n{verb} {len(rows)} ไฟล์, ข้าม {skipped} ไฟล์, อยู่ในคิวหรือโพสต์แล้ว {old} ไฟล์")


def plan(cfg: Config) -> tuple[list[Item], dict, datetime]:
    state = load_state(cfg)
    items = load_queue(cfg)
    for item in items:
        if item.key not in state:
            validate(item)
    now = datetime.now(cfg.tz)
    resolve_times(cfg, items, state, now)
    return items, state, now


def describe(item: Item, state: dict, now: datetime, tz: ZoneInfo) -> str:
    label = f"แถว {item.row:<3} {item.kind:<5} {(item.file or item.caption[:30])!s:<34}"
    if item.key in state:
        return f"  ✓ {label} โพสต์/ตั้งเวลาแล้ว ({state[item.key]['publish_at'] or 'ทันที'})"
    if item.problem:
        return f"  ✗ {label} {item.problem}"
    if item.when is None:
        return f"  → {label} โพสต์ทันที"
    if item.when > now + MAX_AHEAD:
        return f"  … {label} {item.when.astimezone(tz):%Y-%m-%d %H:%M} (ไกลเกิน 29 วัน รอรอบถัดไป)"
    return f"  → {label} ตั้งเวลา {item.when.astimezone(tz):%Y-%m-%d %H:%M}"


def cmd_check(cfg: Config, _args) -> None:
    page = graph(cfg, "GET", cfg.page_id, params={"fields": "name,followers_count,fan_count"})
    print(f"เชื่อมต่อเพจสำเร็จ: {page.get('name')}  ผู้ติดตาม {page.get('followers_count', '?')}")
    items, state, now = plan(cfg)
    print(f"\nคิว {cfg.queue.name}: {len(items)} รายการ")
    for item in items:
        print(describe(item, state, now, cfg.tz))


def cmd_run(cfg: Config, args) -> None:
    items, state, now = plan(cfg)
    done = failed = 0
    for item in items:
        line = describe(item, state, now, cfg.tz)
        if item.key in state or item.problem or (item.when and item.when > now + MAX_AHEAD):
            print(line)
            continue
        if args.dry_run:
            print(line + "  [dry-run]")
            continue
        try:
            if item.kind == "reel":
                post_id = post_reel(cfg, HERE / item.file, item.caption, item.when)
            elif item.kind == "photo":
                post_id = post_photo(cfg, HERE / item.file, item.caption, item.when)
            else:
                post_id = post_text(cfg, item.file, item.caption, item.when)
        except FbError as exc:
            failed += 1
            print(f"  ✗ แถว {item.row}: {exc}")
            continue
        state[item.key] = {
            "type": item.kind,
            "file": item.file,
            "post_id": post_id,
            "publish_at": item.when.isoformat() if item.when else "",
            "done_at": datetime.now(cfg.tz).isoformat(timespec="seconds"),
        }
        save_state(cfg, state)
        done += 1
        print(line.replace("→", "✓", 1) + f"  (id {post_id})")
    if not args.dry_run:
        print(f"\nสำเร็จ {done} รายการ, ล้มเหลว {failed} รายการ")
    if failed:
        sys.exit(1)


def cmd_token(cfg: Config, args) -> None:
    app_id = os.environ.get("FB_APP_ID", "").strip()
    secret = os.environ.get("FB_APP_SECRET", "").strip()
    if not app_id or not secret:
        sys.exit("ตั้ง FB_APP_ID และ FB_APP_SECRET ใน .env ก่อน")
    long_user = _request("GET", f"{GRAPH}/{cfg.version}/oauth/access_token", params={
        "grant_type": "fb_exchange_token",
        "client_id": app_id,
        "client_secret": secret,
        "fb_exchange_token": args.user_token,
    })["access_token"]
    pages = _request("GET", f"{GRAPH}/{cfg.version}/me/accounts", params={
        "fields": "id,name,access_token", "access_token": long_user,
    }).get("data", [])
    if not pages:
        sys.exit("ไม่พบเพจ: ตรวจว่าตอนสร้างโทเค็นได้เลือกเพจและสิทธิ์ pages_show_list แล้ว")
    chosen = None
    for p in pages:
        mark = ""
        if p["id"] == cfg.page_id or len(pages) == 1:
            chosen, mark = p, "  ← ใช้เพจนี้"
        print(f"  {p['id']}  {p['name']}{mark}")
    if not chosen:
        sys.exit("มีหลายเพจ: ใส่ FB_PAGE_ID ของเพจที่ต้องการใน .env แล้วรันคำสั่งนี้อีกครั้ง")
    if args.save:
        env = HERE / ".env"
        values = {"FB_PAGE_ID": chosen["id"], "FB_PAGE_TOKEN": chosen["access_token"]}
        lines = env.read_text(encoding="utf-8").splitlines() if env.exists() else []
        out = []
        for line in lines:
            key = line.split("=", 1)[0].strip()
            out.append(f"{key}={values.pop(key)}" if key in values else line)
        out += [f"{k}={v}" for k, v in values.items()]
        env.write_text("\n".join(out) + "\n", encoding="utf-8")
        print(f"\nบันทึก Page token ลง {env.name} แล้ว (โทเค็นเพจแบบนี้ไม่หมดอายุ เว้นแต่เปลี่ยนรหัสหรือถอนสิทธิ์)")
    else:
        print(f"\nPage token:\n{chosen['access_token']}\n(ใส่ใน .env เป็น FB_PAGE_TOKEN หรือรันซ้ำพร้อม --save)")


def main() -> None:
    load_env(HERE / ".env")
    parser = argparse.ArgumentParser(description="Viscerift Facebook Auto Poster")
    sub = parser.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("token", help="แลกโทเค็นผู้ใช้เป็น Page token ที่ไม่หมดอายุ")
    t.add_argument("--user-token", required=True)
    t.add_argument("--save", action="store_true", help="เขียน FB_PAGE_ID/FB_PAGE_TOKEN ลง .env")
    a = sub.add_parser("add", help="เพิ่มคลิปและรูปที่เสร็จแล้วจากโฟลเดอร์ลงคิว")
    a.add_argument("--folder", help="โฟลเดอร์ที่จะสแกน (ค่าเริ่มต้น: media)")
    a.add_argument("--dry-run", action="store_true", help="แสดงผลโดยไม่แก้ไฟล์คิว")
    sub.add_parser("check", help="ทดสอบโทเค็นและดูแผนการโพสต์")
    r = sub.add_parser("run", help="อัปโหลดและตั้งเวลาโพสต์ทั้งหมดในคิว")
    r.add_argument("--dry-run", action="store_true", help="แสดงแผนโดยไม่อัปโหลดจริง")
    args = parser.parse_args()

    cfg = Config.from_env(need_token=args.cmd not in {"token", "add"})
    try:
        {"token": cmd_token, "add": cmd_add, "check": cmd_check, "run": cmd_run}[args.cmd](cfg, args)
    except FbError as exc:
        sys.exit(f"ผิดพลาด: {exc}")


if __name__ == "__main__":
    main()
