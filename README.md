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

## Jalanin di Termux

pkg update && pkg upgrade -y
pkg install python git -y
pip install requests
python bot.py            # dry-run: cek cookie + daftar service
python bot.py --live     # eksekusi beneran

## Catatan

- Akun IG harus publik dan terkonfirmasi dulu (like pertama) sebelum
  dapat task follow/like lanjutan; bot menampilkan status confirm.
- Task comment tidak diberikan ke software oleh pr.social, jadi bot
  hanya follow/like.
- Bayaran IG dibekukan 24-48 jam sebelum cair ke saldo.
- Jeda acak: follow 55-85 dtk, like 25-42 dtk. Istirahat 30 menit
  tiap 20 task. Target harian acak 50-80 task lalu berhenti.
- Shield: bot berhenti total kalau IG memberi feedback_required,
  checkpoint, atau action blocked. Tunggu 1-2 jam, ganti IP
  (mode pesawat 10 detik) sebelum jalan lagi.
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
