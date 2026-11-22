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
SAY_SLOW_WPM = 110           # ปุ่มเต่า (ปกติปล่อยให้ say ใช้ความเร็ว default)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(ROOT, 'index.html')
AUDIO_DIR = os.path.join(ROOT, 'audio')


# --------------------------------------------------------------------------
# 1. อ่านคำศัพท์ออกจาก index.html เพื่อไม่ให้ข้อมูลสองที่หลุดจากกัน
# --------------------------------------------------------------------------
def read_corpus(html):
    """อ่านทุกข้อความที่แอปจะสั่งอ่านออกเสียง ตรงจาก index.html

    เลี่ยงการ copy word list มาไว้สองที่ ส่วนข้อความที่เป็น template literal
    (มี ${...} แทรก) ประกอบขึ้นจากข้อมูลจริง แล้ว verify ว่า template ยังตรงกับ
    ในหน้าเว็บ ถ้าไม่ตรงจะหยุดทันที แทนที่จะเรนเดอร์ไฟล์ที่ไม่มีใครเรียกใช้
    """
    def block(name):
        m = re.search(r'const ' + name + r' = \[(.*?)\n        \];', html, re.S)
        if not m:
            sys.exit(f'หา {name} ใน index.html ไม่เจอ')
        return m.group(1)

    def verify(snippet, label):
        if snippet not in html:
            sys.exit(f'ข้อความ "{label}" ไม่ตรงกับ index.html แล้ว - แก้สคริปต์ก่อนรัน')

    vocab = block('vocabularyDatabase')
    words = re.findall(r"\{ thai: '([^']+)'", vocab)
    examples = re.findall(r"exTh: '([^']+)'", vocab)

    chars = re.findall(r"\{ char: '([^']+)'.*?speak: '([^']+)'", block('tracingChars'))
    sentences = [re.findall(r"'([^']+)'", m) for m in
                 re.findall(r'words: \[([^\]]+)\]', block('sentenceExercises'))]
    stickers = re.findall(r"\{ id: '[^']+', cost: (\d+), nameTh: '([^']+)'",
                          block('stickerRewards'))

    if not (words and examples and chars and sentences and stickers):
        sys.exit('อ่านข้อมูลออกมาได้ไม่ครบ')
    if len(words) != len(examples):
        sys.exit(f'คำศัพท์ {len(words)} คำ แต่ประโยคตัวอย่าง {len(examples)} ประโยค')

    opening = ('สวัสดีจ้า! เลือกกิจกรรมด้านล่างเพื่อสนุกกับการเรียนภาษาไทย-'
               'เมียนมาร์กันเลย!')
    greet = 'เก่งมากเลยคนเก่ง! สะสมดาวไปแลกสติกเกอร์สวยๆ กันนะ!'
    greet_short = 'เก่งมากเลยคนเก่ง'
    sent_wrong = 'ยังเรียงไม่ถูกนะจ๊ะ ลองกดฟังเสียงประโยคตัวอย่างแล้วเรียงใหม่ดูนะ!'
    pairs_done = 'จับคู่ครบทั้ง 4 คู่แล้ว เก่งมากๆ รับ 3 ดาว!'
    reset_done = 'รีเซ็ตข้อมูลเรียบร้อยแล้ว เริ่มต้นสะสมดาวกันใหม่นะ!'
    for s, label in [(opening, 'ข้อความเปิดแอป'), (greet, 'มาสคอตทักทาย'),
                     (greet_short, 'มาสคอตทักทายสั้น'), (sent_wrong, 'เรียงประโยคผิด'),
                     (pairs_done, 'จับคู่ครบ'), (reset_done, 'รีเซ็ตเสร็จ')]:
        verify(s, label)
    verify('''สุดยอด! เรียงประโยค "${item.words.join(' ')}" ได้ถูกต้อง รับ 3 ดาว!''',
           'เรียงประโยคถูก')
    verify('ถูกต้อง! "${item.thai}" รับไป 2 ดาว!', 'จับคู่ถูก')
    verify('ลายมือสวยมาก! คัดตัว "${c}" สำเร็จ รับไป 2 ดาว!', 'คัดลายมือเสร็จ')
    verify('เย้! ปลดล็อกสติกเกอร์ "${st.nameTh}" สำเร็จแล้ว!', 'ปลดล็อกสติกเกอร์')
    verify('ดาวไม่พอจ้า ต้องใช้ ${st.cost} ดาว ไปเล่นเกมสะสมดาวเพิ่มกันเถอะ!',
           'ดาวไม่พอ')
    verify('speakThai(`เก่งมาก ${tracingChars[currentTracingIdx].speak}`)',
           'ชมตอนคัดเสร็จ')

    # (ข้อความ, ต้องมีเสียงช้าไหม) - ปุ่มเต่ามีแค่ที่บัตรคำศัพท์กับตัวอักษร
    corpus = [(w, True) for w in words]
    corpus += [(e, False) for e in examples]
    corpus += [(speak, True) for _, speak in chars]
    corpus += [(f'เก่งมาก {speak}', False) for _, speak in chars]
    corpus += [(' '.join(s), False) for s in sentences]          # อ่านทั้งประโยค
    corpus += [(w, False) for s in sentences for w in s]         # อ่านคำเดี่ยวในคลัง
    corpus += [(opening, False), (greet, False), (greet_short, False),
               (sent_wrong, False), (pairs_done, False), (reset_done, False)]
    corpus += [(f'สุดยอด! เรียงประโยค "{" ".join(s)}" ได้ถูกต้อง รับ 3 ดาว!', False)
               for s in sentences]
    corpus += [(f'ถูกต้อง! "{w}" รับไป 2 ดาว!', False) for w in words]
    corpus += [(f'ลายมือสวยมาก! คัดตัว "{c}" สำเร็จ รับไป 2 ดาว!', False)
               for c, _ in chars]
    corpus += [(f'เย้! ปลดล็อกสติกเกอร์ "{name}" สำเร็จแล้ว!', False)
               for _, name in stickers]
    corpus += [(f'ดาวไม่พอจ้า ต้องใช้ {cost} ดาว ไปเล่นเกมสะสมดาวเพิ่มกันเถอะ!', False)
               for cost, _ in stickers]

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
        cmd = ['say', '-v', SAY_VOICE]
        if slow:
            cmd += ['-r', str(SAY_SLOW_WPM)]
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

    print(f'คำศัพท์ {n_words} คำ, พยัญชนะ {n_chars} ตัว, ข้อความทั้งหมด {len(corpus)} รายการ')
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
