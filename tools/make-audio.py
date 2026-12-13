#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""สร้างไฟล์เสียงภาษาไทยทั้งชุดของแอป

มีสอง engine ให้เลือก

  --engine say     ใช้ `say` ของ macOS (เสียง Kanya) เรนเดอร์ในเครื่อง
                   ไม่ต้องมีบัญชี ไม่ต้องต่อเน็ต ได้ไฟล์ .m4a
                       python3 tools/make-audio.py --engine say

  --engine azure   ใช้ Azure AI Speech เสียง th-TH-PremwadeeNeural (ชัดกว่า)
                   ต้องมี Speech resource ได้ไฟล์ .mp3
                       export AZURE_SPEECH_KEY=xxxxxxxx
                       export AZURE_SPEECH_REGION=southeastasia
                       python3 tools/make-audio.py --engine azure

ชื่อไฟล์มาจาก hash ของ engine + เสียง + ข้อความ จึงรันซ้ำได้โดยข้ามไฟล์ที่มีอยู่แล้ว
และสลับ engine ได้โดยไฟล์ไม่ทับกัน (--force เพื่อเรนเดอร์ใหม่หมด, --dry-run เพื่อดู
รายการก่อนเรนเดอร์)

อยากให้เสียง say ชัดขึ้น: โหลดเสียงไทยคุณภาพสูงก่อน ที่ System Settings >
Accessibility > Spoken Content > System Voice > Manage Voices > Thai แล้วรันซ้ำด้วย
--force
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from xml.sax.saxutils import escape

AZURE_VOICE = 'th-TH-PremwadeeNeural'
AZURE_SLOW_RATE = '-35%'     # ปุ่มเต่า: ช้าลงแบบยังออกเสียงวรรณยุกต์ชัด
AZURE_FORMAT = 'audio-24khz-48kbitrate-mono-mp3'

SAY_VOICE = 'Kanya'          # เสียงไทยที่ติดมากับ macOS
SAY_NORMAL_WPM = 150         # ช้ากว่าปกติเล็กน้อย ให้เด็กฟังทัน
SAY_SLOW_WPM = 110           # สำรองไว้เผื่อมีปุ่มฟังช้าในอนาคต

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(ROOT, 'index.html')
AUDIO_DIR = os.path.join(ROOT, 'audio')


# --------------------------------------------------------------------------
# 1. อ่านคำศัพท์ออกจาก index.html เพื่อไม่ให้ข้อมูลสองที่หลุดจากกัน
# --------------------------------------------------------------------------
def read_corpus(html):
    """อ่านทุกข้อความภาษาไทยที่แอปจะสั่งอ่านออกเสียง ตรงจาก index.html

    ข้อความภาษาพม่าเรนเดอร์ด้วย say ไม่ได้ เพราะ macOS ไม่มีเสียงภาษาพม่า
    ปุ่มฟังภาษาพม่าจึงยังต้องพึ่งเสียงสังเคราะห์ของเครื่องผู้ใช้ต่อไป

    ข้อความบทสนทนาเปลี่ยนคำลงท้ายและสรรพนามตามเพศของเด็ก จึงประกอบไว้ทั้งสองแบบ
    """
    def verify(snippet, label):
        if snippet not in html:
            sys.exit(f'ข้อความ "{label}" ไม่ตรงกับ index.html แล้ว - แก้สคริปต์ก่อนรัน')

    words = re.findall(r"soundTh: '([^']+)'", html)
    tracing = re.findall(r"\{ word: '([^']+)', my:", html)
    if not words or not tracing:
        sys.exit('อ่านคำศัพท์หรือคำฝึกคัดออกมาไม่ได้')

    fixed = [
        'เลือกโปรไฟล์ของคุณเพื่อเริ่มเรียนรู้เลยค่ะ',
        'ยอดเยี่ยมมากค่ะ ลายมือสวยมาก',
        'ถูกต้องแล้วค่ะ เก่งมาก',
        'ยังไม่ถูกต้อง ลองใหม่อีกครั้งนะคะ',
    ]
    for s in fixed:
        verify(s, s[:24])

    verify('สวัสดี${politeEnding} วันนี้ทานข้าวหรือยัง${politeEnding}?', 'พี่ช้างทักทาย')
    verify('ทานแล้ว${politeEnding} ขอบคุณ${politeEnding}', 'คำตอบที่ 1')
    verify('ยังไม่ได้ทาน${politeEnding} กำลังหิวเลย${politeEnding}', 'คำตอบที่ 2')
    verify('${pronoun}ดื่มน้ำแล้ว${politeEnding}', 'คำตอบที่ 3')

    dialogue = []
    for polite, pron in (('ครับ', 'ผม'), ('ค่ะ', 'หนู')):
        dialogue += [
            f'สวัสดี{polite} วันนี้ทานข้าวหรือยัง{polite}?',
            f'ทานแล้ว{polite} ขอบคุณ{polite}',
            f'ยังไม่ได้ทาน{polite} กำลังหิวเลย{polite}',
            f'{pron}ดื่มน้ำแล้ว{polite}',
        ]

    # เวอร์ชันนี้ไม่มีปุ่มฟังช้าแยก จึงทำไฟล์ความเร็วเดียว
    corpus, seen = [], set()
    for text in words + tracing + fixed + dialogue:
        if text not in seen:
            seen.add(text)
            corpus.append((text, False))

    skipped = len(re.findall(r"soundMy: '", html))
    if skipped:
        print(f'ข้ามข้อความภาษาพม่า {skipped} รายการ - macOS ไม่มีเสียงพม่า '
              f'ปุ่มเหล่านั้นใช้เสียงของเครื่องผู้ใช้ต่อไป')
    return corpus, len(words), len(tracing)


# --------------------------------------------------------------------------
# 2. ยิง Azure AI Speech
# --------------------------------------------------------------------------
def clip_name(text, slow, engine):
    if engine == 'say':
        voice, rate, ext = SAY_VOICE, SAY_SLOW_WPM, '.m4a'
    else:
        voice, rate, ext = AZURE_VOICE, AZURE_SLOW_RATE, '.mp3'
    tag = f'{engine}|{voice}|{rate if slow else "normal"}|{text}'
    return hashlib.sha1(tag.encode('utf-8')).hexdigest()[:12] + ext


def synthesize_say(text, slow):
    """เรนเดอร์ด้วย `say` แล้วแปลง AIFF -> AAC/m4a ด้วย afconvert (ติดมากับ macOS

    ทั้งคู่ ไม่ต้องลงอะไรเพิ่ม) เบราว์เซอร์ทุกตัวเล่น AAC ใน .m4a ได้
    """
    with tempfile.TemporaryDirectory() as tmp:
        aiff = os.path.join(tmp, 'clip.aiff')
        m4a = os.path.join(tmp, 'clip.m4a')
        cmd = ['say', '-v', SAY_VOICE, '-r',
               str(SAY_SLOW_WPM if slow else SAY_NORMAL_WPM)]
        cmd += ['-o', aiff, text]
        try:
            subprocess.run(cmd, check=True, capture_output=True)
        except FileNotFoundError:
            sys.exit('ไม่มีคำสั่ง say - engine นี้ใช้ได้บน macOS เท่านั้น')
        except subprocess.CalledProcessError as e:
            sys.exit(f'say ล้มเหลว: {e.stderr.decode("utf-8", "replace")[:200]}')

        try:
            subprocess.run(['afconvert', '-f', 'm4af', '-d', 'aac', '-b', '48000',
                            aiff, m4a], check=True, capture_output=True)
        except subprocess.CalledProcessError as e:
            sys.exit(f'afconvert ล้มเหลว: {e.stderr.decode("utf-8", "replace")[:200]}')

        with open(m4a, 'rb') as f:
            return f.read()


def synthesize_azure(text, slow, key, region):
    body = (
        '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
        'xml:lang="th-TH">'
        f'<voice name="{AZURE_VOICE}">'
        + (f'<prosody rate="{AZURE_SLOW_RATE}">{escape(text)}</prosody>' if slow
           else escape(text))
        + '</voice></speak>'
    ).encode('utf-8')

    req = urllib.request.Request(
        f'https://{region}.tts.speech.microsoft.com/cognitiveservices/v1',
        data=body,
        headers={
            'Ocp-Apim-Subscription-Key': key,
            'Content-Type': 'application/ssml+xml',
            'X-Microsoft-OutputFormat': AZURE_FORMAT,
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
    engine = 'azure'
    if '--engine' in sys.argv:
        engine = sys.argv[sys.argv.index('--engine') + 1]
    if engine not in ('say', 'azure'):
        sys.exit(f'ไม่รู้จัก engine "{engine}" - เลือก say หรือ azure')

    html = open(HTML, encoding='utf-8').read()
    corpus, n_words, n_chars = read_corpus(html)
    n_files = sum(2 if slow else 1 for _, slow in corpus)

    print(f'คำศัพท์ {n_words} คำ, คำฝึกคัด {n_chars} คำ, ข้อความไทยทั้งหมด {len(corpus)} รายการ')
    print(f'จะได้ไฟล์เสียง {n_files} ไฟล์')
    if engine == 'say':
        print(f'engine: say (macOS) เสียง {SAY_VOICE} -> .m4a\n')
    else:
        chars = sum(len(t) * (2 if slow else 1) for t, slow in corpus)
        print(f'engine: Azure เสียง {AZURE_VOICE} -> .mp3 '
              f'(~{chars:,} ตัวอักษร)\n')

    if dry_run:
        for text, slow in corpus:
            print(('  [ช้าด้วย] ' if slow else '            ') + text)
        return

    key = region = None
    if engine == 'azure':
        key = os.environ.get('AZURE_SPEECH_KEY', '').strip()
        region = os.environ.get('AZURE_SPEECH_REGION', '').strip()
        if not key or not region:
            sys.exit('ต้องตั้ง AZURE_SPEECH_KEY และ AZURE_SPEECH_REGION ก่อน\n'
                     'ตัวอย่าง: export AZURE_SPEECH_REGION=southeastasia\n'
                     'หรือใช้ --engine say ซึ่งไม่ต้องมีบัญชีอะไรเลย')

    os.makedirs(AUDIO_DIR, exist_ok=True)
    clips, made, skipped = {}, 0, 0

    for text, slow in corpus:
        entry = {}
        for variant, want in (('n', False), ('s', True)):
            if want and not slow:
                continue
            name = clip_name(text, want, engine)
            entry[variant] = name
            path = os.path.join(AUDIO_DIR, name)
            if os.path.exists(path) and not force:
                skipped += 1
                continue
            if engine == 'say':
                audio = synthesize_say(text, want)
            else:
                audio = synthesize_azure(text, want, key, region)
            with open(path, 'wb') as f:
                f.write(audio)
            made += 1
            kind = 'ช้า  ' if want else 'ปกติ'
            print(f'  [{made + skipped:>3}/{n_files}] {kind} {len(audio) / 1024:5.1f} KB  {text[:42]}')
        clips[text] = entry

    if engine == 'say':
        manifest = {'engine': 'say', 'voice': SAY_VOICE,
                    'slowWpm': SAY_SLOW_WPM, 'clips': clips}
    else:
        manifest = {'engine': 'azure', 'voice': AZURE_VOICE,
                    'slowRate': AZURE_SLOW_RATE, 'clips': clips}
    with open(os.path.join(AUDIO_DIR, 'manifest.json'), 'w', encoding='utf-8') as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)

    total = sum(os.path.getsize(os.path.join(AUDIO_DIR, n))
                for n in os.listdir(AUDIO_DIR)
                if n.endswith(('.mp3', '.m4a')))
    print(f'\nเรนเดอร์ใหม่ {made} ไฟล์, ข้ามของเดิม {skipped} ไฟล์')
    print(f'รวมในโฟลเดอร์ audio/ {total / 1024 / 1024:.2f} MB')
    print('เขียน audio/manifest.json เรียบร้อย - refresh หน้าเว็บได้เลย')


if __name__ == '__main__':
    main()
