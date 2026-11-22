#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""สร้างไฟล์เสียงภาษาไทยทั้งชุดของแอป ด้วย Azure AI Speech (th-TH-PremwadeeNeural)

    export AZURE_SPEECH_KEY=xxxxxxxx
    export AZURE_SPEECH_REGION=southeastasia
    python3 tools/make-audio.py

ชื่อไฟล์มาจาก hash ของข้อความ จึงรันซ้ำได้ไม่เปลืองโควตา - ไฟล์ที่มีอยู่แล้วจะถูกข้าม
(ใช้ --force ถ้าต้องการเรนเดอร์ใหม่ทั้งหมด, --dry-run เพื่อดูรายการก่อนยิง API)
"""
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from xml.sax.saxutils import escape

VOICE = 'th-TH-PremwadeeNeural'
SLOW_RATE = '-35%'           # ปุ่มเต่า: ช้าลงแบบยังออกเสียงวรรณยุกต์ชัด
OUT_FORMAT = 'audio-24khz-48kbitrate-mono-mp3'

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(ROOT, 'index.html')
AUDIO_DIR = os.path.join(ROOT, 'audio')


# --------------------------------------------------------------------------
# 1. อ่านคำศัพท์ออกจาก index.html เพื่อไม่ให้ข้อมูลสองที่หลุดจากกัน
# --------------------------------------------------------------------------
def read_corpus(html):
    block = re.search(r'const lessonCategories = \[(.*?)\n        \];', html, re.S)
    if not block:
        sys.exit('หา lessonCategories ใน index.html ไม่เจอ')
    words = re.findall(r"\{ thai: '([^']+)'", block.group(1))

    block = re.search(r'const tracingChars = \[(.*?)\n        \];', html, re.S)
    if not block:
        sys.exit('หา tracingChars ใน index.html ไม่เจอ')
    chars = re.findall(r"\{ char: '([^']+)'.*?speak: '([^']+)' \}", block.group(1))

    if not words or not chars:
        sys.exit('อ่านคำศัพท์ออกมาได้ไม่ครบ')

    # ประโยคมาสคอต: ยืนยันว่าข้อความในสคริปต์นี้ยังตรงกับในหน้าเว็บจริง
    def verify(snippet, label):
        if snippet not in html:
            sys.exit(f'ข้อความ "{label}" ไม่ตรงกับ index.html แล้ว - แก้สคริปต์ก่อนรัน')

    greet_all = 'สู้ๆ นะคนเก่ง! มาฝึกพูดภาษาไทยด้วยกันเถอะ!'
    greet_short = 'สู้ๆ นะคนเก่ง'
    opening = 'สวัสดีจ้า! เลือกหมวดหมู่ด้านล่างเพื่อเริ่มเรียนภาษาไทยกันเลย!'
    wrong = 'ยังไม่ใช่น้า ลองกดฟังเสียงอีกครั้งแล้วเลือกใหม่นะ!'
    for s, label in [(greet_all, 'มาสคอตทักทาย'), (greet_short, 'มาสคอตทักทายสั้น'),
                     (opening, 'ข้อความเปิดแอป'), (wrong, 'ตอบผิด')]:
        verify(s, label)
    verify('เก่งมาก! คำนี้คือ "${selected.thai}" รับไปเลย 2 ดาว!', 'ตอบถูก')
    verify('ยอดเยี่ยม! คัดตัว "${char}" ได้สวยงามมาก รับไป 1 ดาว!', 'เขียนเสร็จ')
    verify('เก่งมาก ${tracingChars[currentTracingIdx].speak}', 'ชมตอนเขียนเสร็จ')

    # (ข้อความ, ต้องมีเสียงช้าไหม)
    corpus = [(w, True) for w in words]                       # คำศัพท์ + ปุ่มเต่า
    corpus += [(speak, True) for _, speak in chars]            # ชื่อพยัญชนะ
    corpus += [(opening, False), (greet_all, False),
               (greet_short, False), (wrong, False)]
    corpus += [(f'เก่งมาก! คำนี้คือ "{w}" รับไปเลย 2 ดาว!', False) for w in words]
    corpus += [(f'ยอดเยี่ยม! คัดตัว "{c}" ได้สวยงามมาก รับไป 1 ดาว!', False)
               for c, _ in chars]
    corpus += [(f'เก่งมาก {speak}', False) for _, speak in chars]

    seen, unique = set(), []
    for text, slow in corpus:
        if text in seen:
            continue
        seen.add(text)
        unique.append((text, slow))
    return unique, len(words), len(chars)


# --------------------------------------------------------------------------
# 2. ยิง Azure AI Speech
# --------------------------------------------------------------------------
def clip_name(text, slow):
    tag = f'{VOICE}|{SLOW_RATE if slow else "normal"}|{text}'
    return hashlib.sha1(tag.encode('utf-8')).hexdigest()[:12] + '.mp3'


def synthesize(text, slow, key, region):
    body = (
        '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
        'xml:lang="th-TH">'
        f'<voice name="{VOICE}">'
        + (f'<prosody rate="{SLOW_RATE}">{escape(text)}</prosody>' if slow
           else escape(text))
        + '</voice></speak>'
    ).encode('utf-8')

    req = urllib.request.Request(
        f'https://{region}.tts.speech.microsoft.com/cognitiveservices/v1',
        data=body,
        headers={
            'Ocp-Apim-Subscription-Key': key,
            'Content-Type': 'application/ssml+xml',
            'X-Microsoft-OutputFormat': OUT_FORMAT,
            'User-Agent': 'thai-myanmar-kids',
        },
    )
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as res:
                return res.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode('utf-8', 'replace')[:200]
            if e.code == 401:
                sys.exit('401 - AZURE_SPEECH_KEY ไม่ถูกต้อง หรือไม่ตรงกับ region')
            if e.code == 404:
                sys.exit(f'404 - region "{region}" ไม่ถูกต้อง')
            if e.code == 429 and attempt < 3:
                wait = 2 ** attempt
                print(f'    โดน rate limit รอ {wait}s แล้วลองใหม่')
                time.sleep(wait)
                continue
            sys.exit(f'HTTP {e.code}: {detail}')
        except urllib.error.URLError as e:
            if attempt < 3:
                time.sleep(2 ** attempt)
                continue
            sys.exit(f'ต่อ Azure ไม่ได้: {e.reason}')


# --------------------------------------------------------------------------
def main():
    force = '--force' in sys.argv
    dry_run = '--dry-run' in sys.argv

    html = open(HTML, encoding='utf-8').read()
    corpus, n_words, n_chars = read_corpus(html)
    n_files = sum(2 if slow else 1 for _, slow in corpus)
    chars_billed = sum(len(t) * (2 if slow else 1) for t, slow in corpus)

    print(f'คำศัพท์ {n_words} คำ, พยัญชนะ {n_chars} ตัว, ข้อความทั้งหมด {len(corpus)} รายการ')
    print(f'จะได้ไฟล์เสียง {n_files} ไฟล์ (~{chars_billed:,} ตัวอักษรที่ส่งให้ Azure)')
    print(f'เสียง: {VOICE}\n')

    if dry_run:
        for text, slow in corpus:
            print(('  [ช้าด้วย] ' if slow else '            ') + text)
        return

    key = os.environ.get('AZURE_SPEECH_KEY', '').strip()
    region = os.environ.get('AZURE_SPEECH_REGION', '').strip()
    if not key or not region:
        sys.exit('ต้องตั้ง AZURE_SPEECH_KEY และ AZURE_SPEECH_REGION ก่อน\n'
                 'ตัวอย่าง: export AZURE_SPEECH_REGION=southeastasia')

    os.makedirs(AUDIO_DIR, exist_ok=True)
    clips, made, skipped = {}, 0, 0

    for text, slow in corpus:
        entry = {}
        for variant, want in (('n', False), ('s', True)):
            if want and not slow:
                continue
            name = clip_name(text, want)
            entry[variant] = name
            path = os.path.join(AUDIO_DIR, name)
            if os.path.exists(path) and not force:
                skipped += 1
                continue
            audio = synthesize(text, want, key, region)
            with open(path, 'wb') as f:
                f.write(audio)
            made += 1
            kind = 'ช้า  ' if want else 'ปกติ'
            print(f'  [{made + skipped:>3}/{n_files}] {kind} {len(audio) / 1024:5.1f} KB  {text[:42]}')
        clips[text] = entry

    manifest = {'voice': VOICE, 'slowRate': SLOW_RATE, 'clips': clips}
    with open(os.path.join(AUDIO_DIR, 'manifest.json'), 'w', encoding='utf-8') as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)

    total = sum(os.path.getsize(os.path.join(AUDIO_DIR, n))
                for n in os.listdir(AUDIO_DIR) if n.endswith('.mp3'))
    print(f'\nเรนเดอร์ใหม่ {made} ไฟล์, ข้ามของเดิม {skipped} ไฟล์')
    print(f'รวมในโฟลเดอร์ audio/ {total / 1024 / 1024:.2f} MB')
    print('เขียน audio/manifest.json เรียบร้อย - refresh หน้าเว็บได้เลย')


if __name__ == '__main__':
    main()
