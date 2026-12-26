# Viscerift Facebook Auto Poster

สคริปต์ตั้งเวลาโพสต์ **Reels, รูปภาพ และข้อความ** ลงเพจ Facebook ของคุณเองผ่าน Meta Graph API
โพสต์จะถูก "ตั้งเวลาไว้ที่ฝั่ง Facebook" — รันคำสั่งครั้งเดียวต่อสัปดาห์ แล้วปิดคอมได้เลย

```
คิว queue.csv  ──►  fb_poster.py run  ──►  Facebook ตั้งเวลาโพสต์ให้ (สูงสุด 29 วันล่วงหน้า)
                         │
                         └─► posted.json (จำว่าอะไรโพสต์แล้ว ไม่โพสต์ซ้ำ)
```

## 1. ติดตั้ง (ครั้งเดียว)

ต้องมี Python 3.10+ และ (แนะนำ) ffmpeg สำหรับตรวจขนาดคลิป

เปิด PowerShell (หรือ Terminal บน Mac/Linux) แล้วรัน:

```bash
cd facebook
python -m pip install -r requirements.txt
cp .env.example .env
cp queue.example.csv queue.csv
```

`requirements.txt` ติดตั้ง `requests` และบน Windows จะติดตั้ง `tzdata` ให้ด้วย (Windows ไม่มีข้อมูลเขตเวลา `Asia/Bangkok` ในตัว)
ถ้าใช้ Command Prompt (cmd) ให้พิมพ์ `copy` แทน `cp`

## 2. สร้างแอป Meta และรับ Page token (ครั้งเดียว ~15 นาที)

1. ไปที่ **developers.facebook.com → My Apps → Create App** เลือกประเภท *Business* (หรือ "Other → Business")
2. ในแอป ไปที่ **App settings → Basic** คัดลอก **App ID** และ **App Secret** ใส่ใน `.env` (`FB_APP_ID`, `FB_APP_SECRET`)
   - ใส่ Privacy Policy URL เป็นหน้า `privacy.html` ของ repo นี้ได้
3. เปิด **Tools → Graph API Explorer** เลือกแอปของคุณ → *User Token* แล้วติ๊กสิทธิ์:
   - `pages_show_list`
   - `pages_read_engagement`
   - `pages_manage_posts`
4. กด **Generate Access Token** → เลือกเพจของคุณ → คัดลอกโทเค็น
5. แลกเป็น Page token แบบไม่หมดอายุ แล้วบันทึกลง `.env`:

```bash
python fb_poster.py token --user-token "วางโทเค็นตรงนี้" --save
```

6. ก่อนโพสต์จริง เปลี่ยนแอปเป็น **Live** (ปุ่ม App Mode หรือ Publish ใน App Dashboard)

> โพสต์ที่สร้างตอนแอปอยู่ใน **Development mode** จะ[เห็นได้เฉพาะคนที่มีบทบาทในแอป](https://developers.facebook.com/docs/development/build-and-test/app-modes) ผู้ติดตามจะไม่เห็น
> หลังโพสต์แรก ให้เปิดเพจแบบไม่ล็อกอิน (หน้าต่างไม่ระบุตัวตน) เพื่อเช็กว่าคนทั่วไปเห็นจริง
> ถ้า Meta ขอ App Review ตอนเปลี่ยนเป็น Live ให้ทำตามขั้นตอนที่หน้านั้นแจ้ง
> **ห้าม** commit ไฟล์ `.env` (มี `.gitignore` กันไว้แล้ว)

## 3. ใส่คอนเทนต์ลงคิว

วิธีที่ง่ายที่สุดคือให้คำสั่ง `add` เติมคิวให้ (ดูข้อ 4) หรือจะเพิ่มแถวใน `queue.csv` เองก็ได้ (เปิดด้วย Excel / Google Sheets ได้ แต่ต้อง Save เป็น CSV UTF-8)

| คอลัมน์ | ความหมาย |
|---|---|
| `type` | `reel`, `photo` หรือ `text` |
| `file` | path ของไฟล์ เช่น `media/clip01.mp4` (โพสต์ `text` ใส่ลิงก์ได้ หรือเว้นว่าง) |
| `caption` | ข้อความ ใช้ `\n` ขึ้นบรรทัดใหม่ หรือใส่ `@captions/ชื่อไฟล์.txt` เพื่อดึงจากไฟล์ |
| `publish_at` | `2026-12-20 19:30` (เวลาไทย), `now` = โพสต์ทันที, **ว่าง** = จัดลงช่องเวลาว่างถัดไปจาก `POST_SLOTS` |

ข้อกำหนด Reels ที่สคริปต์ตรวจให้: `.mp4/.mov`, แนวตั้ง 9:16, ยาว 3–90 วินาที, กว้าง ≥ 540px

## 4. ใช้งานประจำสัปดาห์

1. วางคลิปหรือรูปที่เสร็จแล้วใน `media/`
2. สร้างไฟล์แคปชันชื่อเดียวกันไว้ข้างกัน เช่น `clip01.mp4` คู่กับ `clip01.txt` (บันทึกเป็น UTF-8)
3. รันคำสั่งตามลำดับ:

```bash
python fb_poster.py add --dry-run  # ดูว่าจะเพิ่มไฟล์ไหนลงคิว ยังไม่แก้อะไร
python fb_poster.py add            # เพิ่มไฟล์ใหม่ลง queue.csv
python fb_poster.py check          # ทดสอบโทเค็น + ดูว่าแต่ละโพสต์จะขึ้นเวลาไหน
python fb_poster.py run --dry-run  # ซ้อมโดยไม่อัปโหลด
python fb_poster.py run            # อัปโหลดและตั้งเวลาจริง
```

`add` และ `run --dry-run` ใช้ได้เลยโดยยังไม่ต้องมีโทเค็น

ถ้าแอปทำคลิปบันทึกไฟล์ไว้ที่อื่น ไม่ต้องย้ายไฟล์ ให้ชี้ไปที่โฟลเดอร์นั้นได้เลย
(ห้ามย้ายหรือลบไฟล์จนกว่าจะรัน `run` เสร็จ):

```bash
python fb_poster.py add --folder "E:\Work\MyReels"
```

สิ่งที่ `add` ทำ:

- เว้น `publish_at` ว่างไว้ โพสต์จึงลงช่องเวลาว่างถัดไปจาก `POST_SLOTS`
- รันซ้ำได้ ไฟล์ที่อยู่ในคิวหรือโพสต์แล้วจะไม่ถูกเพิ่มอีก และแถวเดิมไม่ถูกแก้ (จำจากที่อยู่ไฟล์ ถ้าคัดลอกไฟล์ไปที่ใหม่หรือเปลี่ยนชื่อ จะนับเป็นไฟล์ใหม่)
- ไฟล์ที่ไม่มีแคปชัน ไม่ผ่านเงื่อนไข Reels หรือยังเรนเดอร์ไม่เสร็จ จะแจ้งชื่อไว้และไม่เข้าคิว แก้แล้วรัน `add` ใหม่ได้
- ถ้ารูปชื่อเดียวกับคลิป เช่น `clip01.jpg` จะถือว่าเป็นภาพปก และไม่เข้าคิว
- สแกนเฉพาะไฟล์ในโฟลเดอร์นั้น ไม่รวมโฟลเดอร์ย่อย
- ปิด `queue.csv` ใน Excel ก่อนรัน `add`

ตรวจผลได้ที่ **Meta Business Suite → Planner** (โพสต์ที่ตั้งเวลาจะขึ้นที่นั่น แก้/ลบได้)

### ถ้าขึ้น `?` ไม่แน่ใจว่าขึ้นแล้วหรือยัง

เกิดเมื่อส่งโพสต์ไปแล้วแต่เน็ตหลุดหรือ Facebook ไม่ตอบ สคริปต์จะ**ไม่ส่งซ้ำเอง** เพราะอาจได้โพสต์ซ้ำสองอัน
ให้ดูบนเพจหรือใน Planner แล้วบอกผล (เลขแถวดูจากข้อความที่ขึ้น):

```bash
python fb_poster.py resolve --row 5 --posted      # เห็นโพสต์แล้ว ไม่ต้องส่งอีก
python fb_poster.py resolve --row 5 --not-posted  # ไม่มีโพสต์ ให้ส่งใหม่ตอน run ครั้งถัดไป
```

สคริปต์จำโพสต์จาก `type`, `file` และ `caption` ในคิว ถ้าแก้แคปชันของแถวที่โพสต์ไปแล้ว จะนับเป็นโพสต์ใหม่
ถ้าแค่จะแก้คำผิด ให้แก้ใน Business Suite และอย่าลบ `posted.json`

## แก้ปัญหาที่พบบ่อย

| ข้อความ | วิธีแก้ |
|---|---|
| `(#200) ... permission` | สร้างโทเค็นใหม่และติ๊กครบ 3 สิทธิ์ แล้วรัน `token --save` อีกครั้ง |
| `Error validating access token` | รหัสผ่านถูกเปลี่ยน/ถอนสิทธิ์ → ทำขั้นตอนที่ 2 ข้อ 3–5 ใหม่ |
| `scheduled_publish_time` | ต้องห่างจากตอนนี้ 15 นาทีถึง 29 วัน |
| `ไม่พบเขตเวลา` | รัน `python -m pip install -r requirements.txt` อีกครั้ง |
| `queue.csv ไม่ใช่ UTF-8` | ใน Excel เลือก Save As → *CSV UTF-8 (Comma delimited)* |
| ภาษาไทยเพี้ยนเมื่อบันทึกผลด้วย `>` ใน PowerShell | รัน `[Console]::OutputEncoding = [Text.Encoding]::UTF8` ก่อน |
| Reel ขึ้นว่าประมวลผลนาน | ปกติ Facebook ใช้เวลาไม่กี่นาที ดูสถานะใน Business Suite |

## รันเทสต์ (สำหรับคนแก้โค้ด)

```bash
python -m unittest discover -s tests
```

เทสต์จำลอง Graph API ทั้งหมด ไม่มีการส่งอะไรไป Facebook

## สำคัญ: ใช้กับคอนเทนต์ของคุณเองเท่านั้น

Facebook ลดการมองเห็นและตัดสิทธิ์สร้างรายได้ของเพจที่โพสต์คลิปของคนอื่นซ้ำ ("unoriginal content")
สคริปต์นี้ทำมาเพื่อโพสต์คลิป Viscerift ที่คุณทำเองให้สม่ำเสมอ ไม่ใช่ดึงคลิปจากที่อื่นมาลง
