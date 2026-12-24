# Bot PR.SOCIAL sendiri

Bot terbuka: API resmi pr.social buat ambil/lapor task, cookie Instagram
akun kedua buat eksekusi follow/like. Cookie dan API token hanya dibaca
dari file lokal di HP kamu, tidak dikirim ke server siapa pun selain
pr.social dan instagram.com.

## Siapkan

1. API key pr.social: buka pr.social/worker/key, buat kunci
   (kalau tombolnya menolak, ajukan tiket Support topik "API key").
2. Cookie Instagram akun kedua: login instagram.com di Kiwi Browser,
   ekstensi CookieDough/Cookie-Editor, salin semua cookie.
   Tutup tab IG setelahnya biar sesi tidak bentrok.
3. Salin `config.example.json` jadi `config.json`, isi `api_token`
   dan `ig_username`.
4. Tempel cookie IG ke file `ig_cookies.txt` (format header
   `a=b; c=d` atau Netscape cookies.txt, dua-duanya bisa).

Cara paling gampang di Windows (EXE): ekspor cookie Instagram dan
pr.social pakai ekstensi Get cookies.txt LOCALLY, taruh file .txt
hasilnya (mis. `www.instagram.com_cookies.txt`) di folder yang sama
dengan EXE, buka EXE, pilih menu setup, lalu tekan Enter saat file-nya
ditawarkan. Bot menyalin isinya ke `ig_cookies.txt`/`pr_cookies.txt`.
Atau tarik (drag) file cookie .txt ke jendela CMD saat ditanya cookie,
lalu tekan Enter. Tempel manual tetap bisa: ketik `tempel` saat ditanya.

## Jalanin di Termux

pkg update && pkg upgrade -y
pkg install python git -y
pip install requests rich
python bot.py            # dry-run: cek cookie + daftar service
python bot.py --live     # eksekusi beneran

## Catatan

- Akun IG harus publik dan terkonfirmasi dulu (like pertama) sebelum
  dapat task follow/like lanjutan; bot menampilkan status confirm.
- Task comment tidak diberikan ke software oleh pr.social, jadi bot
  hanya follow/like.
- Bayaran IG dibekukan 24-48 jam sebelum cair ke saldo.
- Tampilan panel per task (bingkai hijau PR.SOCIAL, pohon cabang)
  pakai library rich; kalau rich tidak ada, fallback ANSI manual.
  Demo tanpa eksekusi: python bot.py --demo-panel
- Urutan task memakai skor gabungan reward + slot tersisa
  (left), jadi task reward tinggi tetapi slotnya tinggal sedikit
  diturunkan prioritasnya. Log menampilkan left tiap task yang
  dicoba. Start gagal SLOTS_TAKEN langsung lanjut task berikutnya;
  sesudah 5 kali beruntun baru jeda pendek 5-10 dtk.
- Jeda default (tampil hitung mundur di layar): sebelum start
  task 1-3 dtk; sesudah start, sebelum aksi IG acak 20-30 dtk;
  sesudah aksi, sebelum check/report acak 20-30 dtk; antar task
  25 dtk; istirahat panjang 5-10 menit tiap 5 task; batas keras
  15 task/jam; mode API istirahat 30 menit tiap 20 task.
  Target harian acak 50-80 task lalu berhenti.
- Menu 4 "Atur jeda" di menu utama mengubah jeda aksi/check
  min-max dan jeda antar task (Enter = tetap, validasi
  0-3600 dtk), tersimpan di config.json "delays" dan berlaku
  run berikutnya. Menu utama dan log berwarna (sukses hijau,
  gagal merah, peringatan kuning, info cyan) pakai rich/ANSI,
  fallback teks polos di CMD Windows.
- PERINGATAN: jeda pendek 20-30/25 dtk MENAIKKAN risiko
  banned/pembatasan dibanding jeda panjang. Jeda mengurangi
  risiko, BUKAN jaminan aman. Akun pemilik bot ini sendiri kena
  pembatasan pr.social 23 Des 2026, akun client kena HTTP 429.
  Pakai akun cadangan, jangan akun utama, berhenti kalau ada
  sinyal spam/checkpoint/429.
- Batas harian per aksi (default follow 40, like 60, comment 20
  per hari): ubah lewat "daily_limits" di config.json, nilai 0
  mematikan aksi itu. Hitungan persisten per tanggal di
  daily_state.json (hanya tanggal + angka, tanpa cookie/token),
  task yang jenisnya sudah mentok dilewati, sisa kuota tampil di
  panel dan log. Batas ini mengurangi risiko, bukan jaminan aman.
- Notifikasi Telegram punya pengguna sendiri (opsional): isi
  telegram_bot_token (dari @BotFather) dan telegram_chat_id di
  config.json, atau lewat setup langkah 6-7. Kosong = mati.
  Notifikasi dikirim saat shield checkpoint/spam/429 berhenti,
  saat istirahat panjang, dan ringkasan selesai (task + reward
  bila diketahui). Token tidak pernah di-log atau ditampilkan,
  dan hanya dikirim ke api.telegram.org.
- Cookie tidak disimpan di config.json, hanya di file terpisah
  ig_cookies.txt dan pr_cookies.txt. Sesudah berhenti, bot
  membersihkan cookie yang terselip di config.json. Opsi
  "delete_cookie_files_after_stop": true di config.json membuat
  file cookie ikut dihapus sesudah berhenti (default false,
  supaya run berikutnya tidak perlu setup ulang; nyalakan kalau
  mau sesi tidak tertinggal di perangkat).
- Shield: feedback_required/checkpoint/action blocked/spam =
  berhenti total. HTTP 429 sekali = cooldown panjang menghormati
  Retry-After (atau 5-10 menit) lalu lanjut hati-hati; 429
  berulang = berhenti total. Ini pengurangan risiko, bukan
  anti-banned.
- Pengurangan risiko ditandai bot (exe-v11): header dan Client
  Hints konsisten penuh dengan User-Agent (sec-ch-ua, model,
  platform-version), sec-fetch, x-ig-app-id, x-csrftoken dan
  x-ig-www-claim disinkronkan dari respons; urutan manusiawi
  buka profil -> jeda acak -> follow, sesudah aksi tidak langsung
  request IG lain; jeda distribusi miring tidak seragam dan
  sesekali jeda panjang; satu akun satu User-Agent tersimpan di
  config ("user_agents"), tidak diacak ulang; request seperlunya
  (uid di-cache, tidak polling profil).
- Log diagnostik otomatis di history.log (folder EXE): versi,
  mode, jeda aktif, tiap task id/aksi/reward, status start,
  target, hasil eksekusi IG + kode HTTP + potongan respons, hasil
  check, shield/429 + retry-after, ringkasan akhir. Cookie dan
  token disensor, tidak pernah masuk log. Menu 5 "Lihat log
  terakhir" menampilkan 50 baris terakhir; menu 6 "Ekspor log"
  membuat satu file prsocial-log-*.txt siap dikirim ke penjual
  untuk dibedah.
- Kirim log ke server penjual (exe-v12): tiap run selesai dan
  saat shield/429, log diagnostik terkirim otomatis ke
  log.hirokiakihiko.web.id supaya penjual bisa memperbaiki
  masalah tanpa minta screenshot. Isinya versi bot, device ID,
  username IG, ringkasan task, dan baris log tersensor. Cookie,
  token Telegram, dan API key TIDAK PERNAH ikut. Matikan di
  menu 7 atau "send_logs": false di config.json.
- Pilihan task + multi akun (exe-v13): menu 8 "Pilihan task"
  nyala/matikan follow/like/comment, default follow+like NYALA
  dan comment mati, tersimpan di config.json "task_types",
  berlaku mode cookie dan API (comment memang tidak tersedia
  lewat API resmi). Menu utama menampilkan akun aktif, pilihan
  task, dan kuota akun aktif.
- Menu 9 "Akun (multi akun)": daftar profil, pilih akun aktif,
  tambah akun baru, hapus profil. Tiap akun punya cookie IG dan
  pr.social terpisah di accounts/<username>/, User-Agent sendiri
  yang konsisten, API token sendiri, dan kuota harian terpisah
  (daily_state_<username>.json). Setup akun baru tetap lewat
  file cookie .txt di folder EXE atau drag file ke jendela CMD.
  Saat menu 2/3 dipilih dan akun lebih dari satu, bot menanyakan
  akun yang dipakai (Enter = akun aktif). CLI: --account
  <nomor|username|label>. Config lama satu akun termigrasi
  otomatis dan tetap memakai ig_cookies.txt/pr_cookies.txt lama,
  jadi tidak perlu setup ulang. Satu akun jalan bergiliran,
  bukan bersamaan, dan batas harian/15 task per jam tetap per akun.
- Fingerprint anti-banned (exe-v14, menu 10): DEFAULT MATI.
  Nyalakan sendiri lewat menu 10 atau "fingerprint_enabled":
  true di config.json. Saat NYALA, tiap akun punya satu profil
  sidik jari tetap yang realistis (User-Agent, Client Hints,
  model/platform, bahasa, zona waktu tersimpan di profil;
  Chrome asli tidak mengirim header zona waktu, jadi bot juga
  tidak), berbeda antar akun di mesin yang sama, tidak berubah
  tiap run, urutan header seperti Chrome Android, dan TLS
  impersonation via curl_cffi bila library-nya ada di EXE
  (bila tidak, fallback requests biasa, bot tetap jalan).
  Saat MATI perilaku bot seperti sebelumnya. RISIKO: fitur ini
  hanya mengurangi kemiripan sidik jari antar akun, BUKAN
  jaminan anti-banned. Instagram tetap melihat pola perilaku
  (volume, jeda, urutan aksi) dan alamat IP; akun tetap bisa
  kena pembatasan/checkpoint/429.
- Jangan pakai akun IG utama. Jangan buka IG manual dari akun yang
  sama selama bot jalan.

## Test pertama (wajib urut)

python bot.py                 # dry-run: cookie IG hidup? service kebaca?
python bot.py --live --max-tasks 3   # test 3 task, termasuk confirm like penanda
python bot.py --live          # produksi: target acak 50-80 task/hari

Modalnya cuma dua: API key pr.social (config.json) + cookie Instagram
akun kedua (ig_cookies.txt). Dua-duanya file lokal di HP, jangan kirim
ke chat atau ke siapa pun. Sesudah test, logout IG buat rotasi sesi
kalau cookie pernah terekspos, lalu ambil cookie fresh.
- Logic ambil task (exe-v16): parsing cab-data tahan perubahan
  bentuk (list dict/list, angka string, field berganti nama dekat),
  pagination diikuti bila server menyatakan ada halaman berikutnya
  (maks 3), akun sosial dipilih yang username-nya cocok config,
  target divalidasi per aksi sebelum eksekusi IG (target kosong/
  salah = cancel tanpa aksi), SLOTS_TAKEN/NO_COMMENTS/task
  kedaluwarsa dilewati cepat, cookie pr.social kedaluwarsa dan
  rate-limit start menghentikan run, api-check diulangi sekali
  bila jaringan/5xx. Mode API: order divalidasi sebelum aksi,
  duplikat tidak dikerjakan dua kali, report gagal tidak
  membunuh run.
- Profil target 404 (exe-v17): bukan shield. Task dicatat gagal,
  di-cancel, bot lanjut task berikutnya. Cookie IG mati dibedakan
  lewat cek akun sendiri (current_user): sesi hidup = target tidak
  ditemukan, sesi mati = berhenti total dengan alasan jelas, export
  cookie baru. Shield hanya feedback/checkpoint/challenge/spam/
  action blocked dan 429 berulang. Badan respons HTML tidak masuk
  panel/log mentah, diringkas satu baris (mis. "HTTP 404 halaman
  tidak ditemukan"), panel tetap rapi walau status panjang.
- Ambil daftar task (exe-v18): halaman /tasks diambil dengan
  header navigasi browser dan Accept-Encoding yang benar-benar
  bisa di-decode sesi (tidak mengiklankan brotli tanpa decoder,
  sebab badan terkompresi tak terbaca membuat cab-data hilang
  sesekali walau status 200). Bila data belum terbaca, dicoba
  ulang beberapa kali termasuk varian URL /tasks/ dan
  /tasks?page=1, parser cadangan membaca script JSON lain,
  atribut data-page, dan window state. Halaman login (cookie
  pr.social mati) dibedakan dari halaman task tanpa data.
  Kegagalan mencatat diagnostik tersensor (status, ukuran badan,
  encoding, judul, tanda login, potongan awal) ke log server.
- Ambil daftar task (exe-v19): sesi pr.social sekarang seperti
  browser desktop (UA Chrome Windows + Client Hints Windows),
  bukan UA Android Instagram. Bot membuka homepage dulu
  (warm-up) baru /tasks dengan Referer homepage, dan POST
  start/cancel/api-check memakai header XHR + X-XSRF-TOKEN
  seperti JS halaman task. Halaman anti-bot/Cloudflare
  (Just a moment/Turnstile, status 200 tanpa cab-data)
  dikenali dan dilaporkan apa adanya. Log run dikirim langsung
  sesudah run selesai (sebelum prompt Enter), gagal kirim
  dicoba ulang sekali lalu disimpan pending_log.json buat
  dikirim ulang run berikutnya.
