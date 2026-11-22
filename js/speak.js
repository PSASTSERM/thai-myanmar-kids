// อ่านออกเสียงภาษาไทยด้วย Web Speech API
// เลือก voice ไทยถ้ามี; เบราว์เซอร์บางตัวโหลด voices แบบ async
let thaiVoice = null;

function pickVoice() {
  const voices = speechSynthesis.getVoices();
  thaiVoice = voices.find(v => v.lang === 'th-TH')
           || voices.find(v => v.lang && v.lang.startsWith('th'))
           || null;
}
pickVoice();
speechSynthesis.onvoiceschanged = pickVoice;

function speakThai(text, rate = 0.8) {
  if (!('speechSynthesis' in window)) return false;
  speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text);
  u.lang = 'th-TH';
  u.rate = rate;              // ช้าลงเล็กน้อยให้เด็กตามทัน
  if (thaiVoice) u.voice = thaiVoice;
  speechSynthesis.speak(u);
  return true;
}
