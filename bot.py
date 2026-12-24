#!/usr/bin/env python3
"""Bot PR.SOCIAL milik sendiri: cookie pr.social + cookie Instagram.

Kode terbuka, cookie tidak pernah dikirim ke mana pun selain pr.social
dan instagram.com. Log diagnostik (tanpa cookie/token) terkirim ke
server penjual tiap run selesai, bisa dimatikan di menu 7. Mode default DRY-RUN (tidak eksekusi apa pun).
Jalankan beneran: python bot.py --live
"""
import argparse, getpass, html as _html, json, os, random, re, sys, time, traceback
from datetime import datetime

try:
    import requests
except ImportError:
    sys.exit("Install dulu: pip install requests")

# BASE: EXE PyInstaller one-file mengekstrak ke folder temp (_MEIPASS),
# jadi __file__ menunjuk temp dan file lisensi/config/cookie hilang tiap
# jalan. Bila frozen, pakai folder EXE-nya sendiri; selain itu folder bot.py.
def _base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))

BASE = _base_dir()
BOT_VERSION = "exe-v19"
CFG_PATH = os.path.join(BASE, "config.json")
LOG_PATH = os.path.join(BASE, "history.log")
STATE_PATH = os.path.join(BASE, "daily_state.json")
ERROR_LOG_PATH = os.path.join(BASE, "error.log")
PENDING_LOG_PATH = os.path.join(BASE, "pending_log.json")
# Penerima log diagnostik penjual (Cloudflare Worker + KV).
# Yang dikirim hanya ringkasan + baris log yang sudah disensor;
# cookie, token Telegram, dan API key TIDAK PERNAH ikut.
# Token di bawah hanya izin menulis log, bukan akses membaca.
LOG_SERVER_URL = "https://log.hirokiakihiko.web.id/log"
LOG_INGEST_TOKEN = "fx32WzLue7bAqvzcukUAvcM0KGNCJelqIntMb53_lNw"
# Batas harian per aksi (default konservatif, bisa diubah di config.json
# lewat "daily_limits": {"follow": 40, "like": 60, "comment": 20}).
# Nilai 0 = aksi itu dimatikan hari itu.
DEFAULT_DAILY_LIMITS = {"follow": 40, "like": 60, "comment": 20}
# Pilihan jenis task (menu 8): default like + follow nyala,
# comment mati. Comment lebih mencolok dan reward-nya tidak
# sebanding risiko; pengguna bisa menyalakannya sendiri.
DEFAULT_TASK_TYPES = {"follow": True, "like": True, "comment": False}
TASK_ACTIONS = ("follow", "like", "comment")

# Jeda default (detik) sesuai permintaan pemilik 24 Des 2026:
# sebelum aksi IG dan sebelum check/report acak 20-30, antar task 25,
# sebelum start task hanya 1-3 agar tidak kalah rebutan slot.
# Jeda aksi/check dan antar task bisa diubah lewat menu 4
# "Atur jeda" (tersimpan di config.json "delays").
# PERINGATAN: jeda pendek ini MENAIKKAN risiko banned/pembatasan
# dibanding jeda panjang sebelumnya. Jeda mengurangi risiko,
# BUKAN jaminan aman. Akun pemilik sendiri kena pembatasan
# 23 Des 2026 walau sudah pakai jeda.
DEFAULT_DELAYS = {"action_min": 20, "action_max": 30,
                  "between_tasks": 25}
PRE_TASK_DELAY = (1, 3)       # jeda sebelum start task, anti kalah slot
SLOTS_TAKEN_RETRY_LIMIT = 5   # coba task lain langsung sebelum jeda pendek
SLOTS_TAKEN_PAUSE = (5, 10)   # jeda pendek sesudah SLOTS_TAKEN beruntun
LONG_REST_EVERY = 5           # istirahat panjang tiap N task selesai
LONG_REST = (300, 600)        # 5-10 menit
MAX_TASKS_PER_HOUR = 15       # batas keras task selesai per jam
REST_EVERY = 20
REST_SECONDS = 30 * 60
DAILY_TARGET = (50, 80)

# Jeda aktif run berjalan (diisi apply_delays dari config).
_DELAYS = dict(DEFAULT_DELAYS)

def _clamp_delay(v, default):
    try:
        return max(0, min(3600, int(v)))
    except (TypeError, ValueError):
        return default

def get_delays(cfg=None):
    """Jeda dari config.json ("delays": {...} atau kunci datar
    delay_action_min/delay_action_max/delay_between_tasks),
    divalidasi dan di-clamp 0-3600 detik. Min>max ditukar."""
    d = dict(DEFAULT_DELAYS)
    raw = (cfg or {}).get("delays") or {}
    if isinstance(raw, dict):
        for k in d:
            if k in raw:
                d[k] = _clamp_delay(raw[k], d[k])
    for k in d:
        v = (cfg or {}).get(f"delay_{k}")
        if v is not None:
            d[k] = _clamp_delay(v, d[k])
    if d["action_min"] > d["action_max"]:
        d["action_min"], d["action_max"] = d["action_max"], d["action_min"]
    return d

def apply_delays(cfg=None):
    global _DELAYS
    _DELAYS = get_delays(cfg)
    return _DELAYS

def delays_summary(d=None):
    d = d or _DELAYS
    return (f"aksi/check {d['action_min']}-{d['action_max']} dtk, "
            f"antar task {d['between_tasks']} dtk, "
            f"sebelum ambil task {PRE_TASK_DELAY[0]}-{PRE_TASK_DELAY[1]} dtk")

_last_delay = {}

def _skewed(lo, hi):
    """Acak tidak rata: kebanyakan di sepertiga bawah rentang,
    sesekali mendekati atas. Pola seragam randint gampang terbaca
    sebagai mesin; manusia tidak menunggu dengan distribusi rata."""
    lo, hi = int(lo), int(hi)
    if hi <= lo:
        return lo
    mode = lo + (hi - lo) * random.uniform(0.15, 0.45)
    return int(round(random.triangular(lo, hi, mode)))

def _human_delay(key, lo, hi, long_chance=0.08, long_extra=(25, 75)):
    """Jeda manusiawi: distribusi miring, tidak mengulang angka yang
    sama persis berturut-turut, dan sesekali (long_chance) jeda
    panjang ekstra seperti orang terdistraksi. Basis tetap rentang
    yang diatur pengguna (default aksi/check 20-30, antar task 25)."""
    v = _skewed(lo, hi)
    if random.random() < long_chance:
        v += _skewed(*long_extra)
    if _last_delay.get(key) == v:
        v += random.choice((1, 2, 3))
        v = max(lo, v)
    _last_delay[key] = v
    return v

def action_delay():
    """Jeda sebelum aksi IG / sebelum check-report: basis
    action_min-action_max (default 20-30 dtk), distribusi miring,
    sesekali jeda panjang ekstra."""
    return _human_delay("action", _DELAYS["action_min"],
                        _DELAYS["action_max"])

def between_delay():
    """Jeda antar task: basis between_tasks (default 25 dtk) plus
    jitter miring 0-12 dtk, sesekali jeda panjang ekstra. Angka
    persis sama tiap task adalah pola mesin."""
    base = _DELAYS["between_tasks"]
    return _human_delay("between", base, base + 12,
                        long_chance=0.08, long_extra=(30, 90))

def pre_task_delay():
    """Jeda 1-3 detik sebelum start. Sengaja tidak memakai jeda
    panjang sesekali: task populer habis dalam hitungan detik,
    sedangkan jeda manusiawi tetap berlaku sebelum aksi IG."""
    return random.randint(*PRE_TASK_DELAY)

def _task_number(value):
    """Angka dari field task yang kadang datang sebagai string."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    m = re.search(r"-?\d+(?:[.,]\d+)?", str(value).replace(" ", ""))
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", "."))
    except ValueError:
        return None

def task_left(task):
    """Slot tersisa task; None bila pr.social tidak mengirimnya."""
    for key in ("left", "slots_left", "remaining", "places_left"):
        value = _task_number((task or {}).get(key))
        if value is not None:
            return max(0, int(value))
    return None

def task_score(task):
    """Skor urutan task: reward layak x peluang slot masih ada.

    Faktor slot left/(left+20) menurunkan task sisa 1-3 jauh di
    bawah task reward sedikit lebih kecil tetapi slotnya puluhan.
    Contoh: $0.0024 sisa 2 kalah dari $0.0019 sisa 100. Left tidak
    diketahui diberi faktor 0,35, bukan dianggap melimpah.
    """
    reward = _task_number((task or {}).get("reward")) or 0.0
    left = task_left(task)
    slot_factor = 0.35 if left is None else left / (left + 20.0)
    # Tie-breaker sangat kecil untuk slot, tanpa mengalahkan reward.
    return reward * slot_factor + min(left or 0, 500) * 1e-9

def sort_tasks(rows):
    """Urutkan task dari skor gabungan reward + slot tersisa."""
    return sorted(
        rows,
        key=lambda x: (task_score(x), task_left(x) or -1,
                       _task_number(x.get("reward")) or 0.0),
        reverse=True)


# ---------- Parsing task pr.social (tahan perubahan bentuk data) ----------
# Bentuk terbukti 23-24 Des 2026: halaman /tasks memuat JSON di
# <script id="cab-data">, page.accounts + page.list.rows, row berisi
# id/platform/action/target/reward/left/level. Helper di bawah tidak
# mengasumsikan tipe persis: angka bisa string, list bisa list/dict,
# field bisa berganti nama dekat, target bisa URL/@username/kode.
_ACTION_ALIASES = {"follow": "follow", "subscribe": "follow",
                   "follower": "follow", "like": "like",
                   "comment": "comment",
                   "comment_custom": "comment_custom"}
_IG_RESERVED = {"p", "reel", "reels", "explore", "accounts",
                "stories", "tv", "direct", "about", "developer"}

def task_action(task):
    raw = ""
    if isinstance(task, dict):
        raw = str(task.get("action") or task.get("type")
                  or task.get("kind") or "")
    raw = raw.strip().lower().replace("-", "_").replace(" ", "_")
    return _ACTION_ALIASES.get(raw, raw)

def task_platform(task):
    raw = ""
    if isinstance(task, dict):
        raw = str(task.get("platform") or task.get("network")
                  or task.get("social") or "")
    raw = raw.strip().lower()
    return "instagram" if raw in ("instagram", "ig", "insta") else raw

def task_id_of(task):
    if not isinstance(task, dict):
        return None
    for k in ("id", "order_id", "task_id"):
        v = task.get(k)
        if v is not None and str(v).strip() != "":
            return str(v).strip()
    return None

def normalize_task_row(row):
    """Row mentah -> dict ternormalisasi, atau None bila bukan task."""
    if not isinstance(row, dict):
        return None
    tid = task_id_of(row)
    if tid is None:
        return None
    t = dict(row)
    t["id"] = tid
    t["action"] = task_action(row)
    t["platform"] = task_platform(row)
    reward = _task_number(row.get("reward"))
    if reward is not None:
        t["reward"] = reward
    return t

def parse_cab_data(text):
    """JSON cab-data dari HTML /tasks. raw_decode membaca satu objek
    JSON utuh, tidak berhenti di '}</script>' pertama seperti regex
    non-greedy lama (rapuh bila string di dalam JSON memuat pola itu,
    urutan atribut berubah, atau kutip tunggal)."""
    if not text:
        return None
    for src in (text, _html.unescape(text)):
        m = re.search(r"id\s*=\s*[\"']cab-data[\"']", src)
        starts = []
        if m:
            brace = src.find("{", m.end())
            if brace >= 0:
                starts.append(brace)
        for brace in starts:
            try:
                data, _ = json.JSONDecoder().raw_decode(src[brace:])
            except ValueError:
                continue
            if isinstance(data, dict):
                return data
    return None

def _rows_from(obj, depth=0):
    if depth > 3 or obj is None:
        return []
    if isinstance(obj, list):
        return [x for x in obj if isinstance(x, dict)]
    if isinstance(obj, dict):
        for k in ("rows", "tasks", "items", "data", "list"):
            if k in obj:
                rows = _rows_from(obj[k], depth + 1)
                if rows:
                    return rows
    return []

def extract_task_page(data):
    """(page, accounts, rows_mentah, pagination) dari cab-data.
    page.list boleh dict{rows:[...]} (terbukti) atau list langsung;
    accounts boleh di page.accounts/social_accounts."""
    page = {}
    if isinstance(data, dict):
        page = data.get("page") if isinstance(data.get("page"), dict) else data
    accounts = []
    for k in ("accounts", "social_accounts", "socials"):
        v = page.get(k)
        if isinstance(v, list):
            accounts = [a for a in v if isinstance(a, dict)]
            break
    lst = page.get("list")
    rows = _rows_from(lst) or _rows_from(page.get("tasks")) \
        or _rows_from(page.get("items"))
    pagination = {}
    for src in (page, lst if isinstance(lst, dict) else {}):
        if isinstance(src, dict):
            for k in ("pagination", "meta", "pager"):
                if isinstance(src.get(k), dict):
                    pagination.update(src[k])
            for k in ("current_page", "page", "last_page", "total_pages",
                      "has_more", "next_page_url", "next", "cursor",
                      "next_cursor", "total"):
                if k in src and k not in pagination:
                    pagination[k] = src[k]
    return page, accounts, rows, pagination

def _looks_like_task_data(data):
    """Kandidat JSON cadangan hanya diterima bila benar-benar
    berbentuk data halaman task (ada row task, akun sosial, atau
    page.list), bukan JSON analytics/konfigurasi acak di halaman."""
    if not isinstance(data, dict):
        return False
    page, accounts, rows, _pag = extract_task_page(data)
    if rows or accounts:
        return True
    return isinstance(page, dict) and isinstance(
        page.get("list"), (list, dict)) and bool(page.get("list"))

def parse_task_page_data(text):
    """Data halaman task dari HTML /tasks. Jalur utama cab-data
    (terbukti); cadangan bila bentuk halaman berubah sesekali:
    script JSON lain (id/type berbau data), atribut data-page/
    data-props/dll, dan window.<nama> = {...}. Kandidat cadangan
    wajib lolos _looks_like_task_data, tidak menebak berlebihan."""
    data = parse_cab_data(text)
    if data is not None:
        return data
    if not text:
        return None
    decoder = json.JSONDecoder()
    for src in (text, _html.unescape(text)):
        # <script id="...data..."> / type="application/json"
        for m in re.finditer(r"<script\b([^>]*)>(.*?)</script>",
                             src, re.S | re.I):
            attrs, body = m.group(1).lower(), m.group(2).strip()
            if not body or len(body) > 3000000:
                continue
            if not ("json" in attrs or any(
                    k in attrs for k in ("data", "state", "props",
                                         "page", "cab", "initial"))):
                continue
            brace = min([i for i in (body.find("{"), body.find("["))
                         if i >= 0], default=-1)
            if brace < 0:
                continue
            try:
                cand, _ = decoder.raw_decode(body[brace:])
            except ValueError:
                continue
            if isinstance(cand, list):
                cand = {"page": {"list": {"rows": cand}}}
            if _looks_like_task_data(cand):
                return cand
        # Atribut data-* berisi JSON (gaya Inertia data-page="...")
        for m in re.finditer(
                r"""data-(?:page|props|cab|tasks|initial|state)"""
                r"""\s*=\s*(["'])(.*?)\1""", src, re.S | re.I):
            raw = _html.unescape(m.group(2)).strip()
            if not raw.startswith(("{", "[")):
                continue
            try:
                cand, _ = decoder.raw_decode(raw)
            except ValueError:
                continue
            if isinstance(cand, list):
                cand = {"page": {"list": {"rows": cand}}}
            if _looks_like_task_data(cand):
                return cand
        # window.<namaData> = {...};
        for m in re.finditer(r"window\.([A-Za-z_$][\w$]*)\s*=\s*",
                             src):
            if not any(k in m.group(1).lower() for k in
                       ("data", "state", "page", "cab", "props",
                        "initial")):
                continue
            brace = src.find("{", m.end(), m.end() + 8)
            if brace < 0:
                continue
            try:
                cand, _ = decoder.raw_decode(src[brace:])
            except ValueError:
                continue
            if _looks_like_task_data(cand):
                return cand
    return None

def page_title(text):
    m = re.search(r"<title[^>]*>(.*?)</title>", text or "",
                  re.S | re.I)
    return clean_one_line(m.group(1), 80) if m else "-"

def login_page_signs(text, url=""):
    """Tanda halaman login pr.social. Kuat: URL akhir /login,
    field password, form action login. Judul saja tidak cukup
    (halaman task normal bisa memuat kata login di menu)."""
    body = (text or "")[:200000]
    low = body.lower()
    signs = []
    path = re.sub(r"^https?://[^/]+", "", str(url or ""))
    if re.match(r"/login\b", path):
        signs.append("url-login")
    if re.search(r"<input[^>]+type\s*=\s*[\"']password[\"']", low):
        signs.append("field-password")
    if re.search(r"<form[^>]+action\s*=\s*[\"'][^\"']*login", low):
        signs.append("form-login")
    if "not-logged-in" in low[:8000]:
        signs.append("not-logged-in")
    return signs

def challenge_page_signs(text):
    """Tanda halaman anti-bot/Cloudflare (status 200 tapi bukan
    halaman task): judul Just a moment, cf-chl, Turnstile.
    Halaman seperti ini tidak memuat cab-data, jadi gejalanya
    persis 'status 200 cab-data tidak ketemu' yang berubah-ubah,
    padahal di browser client halaman tampil normal karena
    browsernya lolos pemeriksaan."""
    low = (text or "")[:200000].lower()
    signs = []
    for needle, label in (
            ("just a moment", "just-a-moment"),
            ("attention required", "attention-required"),
            ("cf-chl", "cf-chl"),
            ("challenges.cloudflare.com", "cf-turnstile"),
            ("turnstile", "turnstile"),
            ("verify you are human", "verify-human"),
            ("checking your browser", "checking-browser")):
        if needle in low:
            signs.append(label)
    return signs

def task_page_diag(r, text):
    """Diagnostik satu baris saat daftar task gagal dibaca, buat
    log layar + history.log + log server: status, ukuran badan,
    encoding, URL akhir, judul, tanda login, potongan awal badan
    yang sudah dibersihkan dari tag dan disensor."""
    try:
        ctype = r.headers.get("Content-Type") or "-"
        cenc = r.headers.get("Content-Encoding") or "-"
    except Exception:
        ctype = cenc = "-"
    body = text or ""
    signs = login_page_signs(body, getattr(r, "url", ""))
    chal = challenge_page_signs(body)
    return (f"status={r.status_code} bytes={len(body.encode('utf-8', 'replace'))} "
            f"content-type={clean_one_line(ctype, 40)} "
            f"encoding={clean_one_line(cenc, 20)} "
            f"url={clean_one_line(getattr(r, 'url', '-'), 80)} "
            f"judul={page_title(body)!r} "
            f"tanda-login={','.join(signs) or '-'} "
            f"tanda-challenge={','.join(chal) or '-'} "
            f"ada-cab-data={'cab-data' in body} "
            f"awal={clean_one_line(body, 180)!r}")

def response_body_text(r):
    """Teks badan respons, dengan decode cadangan bila server
    mengirim brotli/gzip yang tidak ter-decode library (badan
    sampah terkompresi adalah sebab cab-data 'tidak ketemu'
    sesekali walau status 200)."""
    text = getattr(r, "text", "") or ""
    content = getattr(r, "content", b"") or b""
    try:
        cenc = (r.headers.get("Content-Encoding") or "").lower()
    except Exception:
        cenc = ""
    raw = None
    try:
        if "br" in cenc and content:
            import brotli
            raw = brotli.decompress(content)
        elif content[:2] == b"\x1f\x8b":
            import gzip
            raw = gzip.decompress(content)
    except Exception:
        raw = None
    if raw:
        decoded = raw.decode("utf-8", "replace")
        if "cab-data" in decoded or len(decoded) > len(text):
            return decoded
    return text

_TASK_PAGE_HEADERS = {
    "Accept": ("text/html,application/xhtml+xml,application/xml;"
               "q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8"),
    "sec-fetch-dest": "document",
    "sec-fetch-mode": "navigate",
    "sec-fetch-site": "same-origin",
    "sec-fetch-user": "?1",
    "Upgrade-Insecure-Requests": "1",
}

def fetch_task_page(pr, url):
    """Ambil satu halaman daftar task dengan retry. Bentuk halaman
    pr.social berubah-ubah sesekali (client v17: status 200 tapi
    cab-data tidak ketemu, padahal di browser tampil normal), jadi
    jangan menyerah sekali gagal: coba ulang URL yang sama, lalu
    varian sah (trailing slash / ?page=1), jeda pendek antar
    percobaan. Kembalikan (data, kind, diag): kind ok/auth/rate/
    fail. auth = halaman login/401/403, cookie pr.social mati,
    dibedakan dari halaman task tanpa data."""
    variants = [url, url]
    if url == "https://pr.social/tasks":
        variants += ["https://pr.social/tasks/",
                     "https://pr.social/tasks?page=1"]
    else:
        variants += [url, url]
    diag = "-"
    pr_warm_up(pr)
    for attempt, try_url in enumerate(variants, 1):
        try:
            hdrs = dict(_TASK_PAGE_HEADERS)
            hdrs["Referer"] = "https://pr.social/"
            r = pr.get(try_url, timeout=30, headers=hdrs)
        except Exception as e:
            diag = f"jaringan {type(e).__name__}: {e}"
            log(f"Ambil daftar task percobaan {attempt}/"
                f"{len(variants)} gagal: {diag}")
            if attempt < len(variants):
                time.sleep(random.uniform(2, 4))
            continue
        text = response_body_text(r)
        if r.status_code in (401, 403):
            return None, "auth", task_page_diag(r, text)
        data = parse_task_page_data(text) \
            if r.status_code == 200 else None
        if data is not None:
            if attempt > 1:
                log(f"Daftar task terbaca pada percobaan {attempt} "
                    f"({try_url}).")
            return data, "ok", task_page_diag(r, text)
        diag = task_page_diag(r, text)
        signs = login_page_signs(text, getattr(r, "url", ""))
        if signs and r.status_code == 200:
            return None, "auth", diag
        chal = challenge_page_signs(text)
        if chal:
            log(f"Ambil daftar task percobaan {attempt}/"
                f"{len(variants)} kena halaman anti-bot "
                f"({','.join(chal)}): {diag}")
            if attempt < len(variants):
                time.sleep(random.uniform(8, 15))
            continue
        log(f"Ambil daftar task percobaan {attempt}/"
            f"{len(variants)} belum terbaca: {diag}")
        if attempt < len(variants):
            time.sleep(random.uniform(5, 10)
                       if r.status_code == 429
                       else random.uniform(2, 4))
    if "tanda-challenge=" in diag and \
            "tanda-challenge=-" not in diag:
        return None, "challenge", diag
    return None, "fail", diag

def pagination_next(pagination, fetched_pages):
    """URL halaman berikutnya atau None. Hanya mengikuti petunjuk
    eksplisit server (next_page_url/has_more/total_pages), maksimal
    3 halaman, dan hanya path pr.social."""
    if fetched_pages >= 3 or not pagination:
        return None
    nxt = pagination.get("next_page_url") or pagination.get("next")
    if isinstance(nxt, str) and nxt.strip():
        nxt = nxt.strip()
        if nxt.startswith("https://pr.social/"):
            return nxt
        if nxt.startswith("/"):
            return "https://pr.social" + nxt
        return None
    cur = _task_number(pagination.get("current_page")
                       or pagination.get("page")) or fetched_pages
    total = _task_number(pagination.get("total_pages")
                         or pagination.get("last_page"))
    has_more = pagination.get("has_more")
    if (total and cur < total) or has_more is True:
        return f"https://pr.social/tasks?page={int(cur) + 1}"
    return None

def pick_social_account(accounts, ig_username):
    """Akun sosial IG yang cocok dengan username config; akun pertama
    saja bisa salah bila pr.social menautkan >1 akun Instagram.
    Kembalikan (akun, cocok_persis)."""
    ig = [a for a in accounts
          if task_platform(a) == "instagram" or not task_platform(a)]
    want = str(ig_username or "").strip().lstrip("@").lower()
    if want:
        for a in ig:
            for k in ("username", "login", "name", "title", "account"):
                v = str(a.get(k) or "").strip().lstrip("@").lower()
                if v == want:
                    return a, True
    return (ig[0], False) if ig else (None, False)

def _find_field(obj, keys, depth=0):
    if depth > 4:
        return None
    if isinstance(obj, dict):
        for k in keys:
            v = obj.get(k)
            if v is not None and str(v).strip() != "":
                return v
        for v in obj.values():
            found = _find_field(v, keys, depth + 1)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for v in obj[:10]:
            found = _find_field(v, keys, depth + 1)
            if found is not None:
                return found
    return None

def response_code(detail, text=""):
    """Kode error dari respons start/check berbagai bentuk."""
    if isinstance(detail, dict):
        for k in ("code", "error_code", "error", "status", "message"):
            v = _find_field(detail, (k,))
            if isinstance(v, str) and v.strip():
                return v.strip()
            if isinstance(v, dict) and v.get("code"):
                return str(v["code"])
    return ""

def classify_start_failure(status, detail, text=""):
    """Kelas kegagalan start: slots/no_comments/gone/auth/rate/other.
    SLOTS_TAKEN + NO_COMMENTS terbukti live; gone = task kedaluwarsa/
    sudah dikerjakan; auth = cookie pr.social mati (berhenti, jangan
    membakar task lain); rate = 429 pr.social."""
    code = response_code(detail, text).upper()
    blob = (code + " " + str(text or "")[:500]).upper()
    if "SLOTS_TAKEN" in blob or "ALL PLACES ARE TAKEN" in blob \
            or "NO_SLOTS" in blob or "PLACES ARE TAKEN" in blob:
        return "slots"
    if "NO_COMMENTS" in blob or "NO COMMENT" in blob:
        return "no_comments"
    if status in (401, 403) or "UNAUTHORIZED" in blob \
            or "UNAUTHENTICATED" in blob:
        return "auth"
    if status == 429 or "RATE_LIMIT" in blob or "TOO_MANY" in blob:
        return "rate"
    if status in (404, 410) or "EXPIRED" in blob or "NOT_FOUND" in blob \
            or "ALREADY" in blob or "TASK_GONE" in blob \
            or "NOT_AVAILABLE" in blob:
        return "gone"
    return "other"

def start_looks_failed(detail):
    """Start HTTP 200 tapi badan respons menyatakan gagal."""
    if not isinstance(detail, dict) or not detail:
        return False
    for k in ("success", "ok"):
        if detail.get(k) is False:
            return True
    code = response_code(detail).upper()
    return any(x in code for x in
               ("SLOTS_TAKEN", "NO_COMMENTS", "ERROR", "FAILED",
                "EXPIRED", "NOT_FOUND", "ALREADY"))

def normalize_target(raw, act):
    """Target mentah -> (url, username_atau_shortcode) tervalidasi,
    atau (None, None). Menerima URL IG, @username, username polos,
    shortcode polos. Follow menolak URL postingan/reserved; like/
    comment menolak URL profil."""
    if raw is None:
        return None, None
    s = str(raw).strip().strip("\"'<>").replace("\\/", "/")
    s = s.rstrip(".,;)")
    if not s:
        return None, None
    if act == "follow":
        m = re.search(r"instagram\.com/([A-Za-z0-9._]+)", s)
        name = m.group(1) if m else s.lstrip("@").split("/")[0].split("?")[0]
        if name.lower() in _IG_RESERVED or not re.fullmatch(
                r"[A-Za-z0-9._]{1,30}", name or ""):
            return None, None
        return f"https://www.instagram.com/{name}/", name
    m = re.search(r"instagram\.com/(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)", s)
    code = m.group(1) if m else None
    if code is None and re.fullmatch(r"[A-Za-z0-9_-]{5,30}", s):
        code = s
    if not code:
        return None, None
    return f"https://www.instagram.com/p/{code}/", code

def extract_target(detail, task, act):
    """Target dari respons start dulu, baru row task, baru URL IG
    pertama yang valid untuk aksi ini. URL acak di blob (profil
    sendiri/bantuan) tidak lagi asal diambil."""
    keys = ("target", "target_url", "url", "link", "username",
            "account", "post_url", "media_url")
    for src in (detail, task):
        for k in keys:
            v = _find_field(src, (k,)) if isinstance(src, (dict, list)) else None
            url, name = normalize_target(v, act)
            if url:
                return url, name
    for src in (detail, task):
        try:
            blob = json.dumps(src)
        except (TypeError, ValueError):
            continue
        for cand in re.findall(
                r"https?://(?:www\.)?instagram\.com/[^\"\s]+", blob):
            url, name = normalize_target(cand, act)
            if url:
                return url, name
    return None, None

def extract_comment_text(detail, task):
    for src in (detail, task):
        v = _find_field(src, ("comment_text", "text_to_comment",
                              "comment")) if isinstance(src, dict) else None
        if isinstance(v, str) and v.strip():
            return v.strip()
    return random.choice(COMMENTS)

def profile_pause():
    """Jeda buka profil -> klik follow, seperti orang membaca
    profil dulu. Pendek tapi tidak nol dan tidak seragam."""
    return _human_delay("profile", 3, 10,
                        long_chance=0.10, long_extra=(8, 25))

def load_config():
    try:
        cfg = json.load(open(CFG_PATH, encoding="utf-8"))
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}

def save_config(cfg):
    with open(CFG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=1)
    try:
        os.chmod(CFG_PATH, 0o600)
    except OSError:
        pass


# ---------- Pilihan task + multi akun ----------
def _as_bool(v, default=False):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        low=v.strip().lower()
        if low in ("1","true","on","nyala","ya","yes"): return True
        if low in ("0","false","off","mati","tidak","no"): return False
    return default

def get_task_types(cfg=None):
    """Jenis task aktif dari config. Bentuk diterima:
    "task_types": {"follow": true, "like": true, "comment": false},
    "task_types": ["follow","like"], atau kunci datar task_follow dst.
    Default follow+like nyala, comment mati."""
    cfg=cfg or {}
    types=dict(DEFAULT_TASK_TYPES)
    raw=cfg.get("task_types")
    if isinstance(raw, dict):
        for k in TASK_ACTIONS:
            if k in raw: types[k]=_as_bool(raw[k], types[k])
    elif isinstance(raw, (list, tuple, set)):
        enabled={str(x).strip().lower() for x in raw}
        types={k:(k in enabled) for k in TASK_ACTIONS}
    for k in TASK_ACTIONS:
        for key in (f"task_{k}", f"task_type_{k}", f"enable_{k}"):
            if key in cfg: types[k]=_as_bool(cfg[key], types[k])
    return types

def enabled_task_actions(cfg=None):
    types=get_task_types(cfg)
    return [k for k in TASK_ACTIONS if types.get(k)]

def task_types_summary(cfg=None):
    types=get_task_types(cfg)
    return ", ".join(f"{k} {'NYALA' if types[k] else 'mati'}"
                     for k in TASK_ACTIONS)

def _account_slug(value):
    slug=re.sub(r"[^A-Za-z0-9_.-]+","-",str(value or "akun").strip().lstrip("@"))
    slug=slug.strip(".-_") or "akun"
    return slug[:64]

def _profile_key(profile):
    return _account_slug((profile or {}).get("ig_username")
                         or (profile or {}).get("label") or "akun")

def _normalize_profile(raw, cfg=None):
    if not isinstance(raw, dict): return None
    username=str(raw.get("ig_username") or raw.get("username") or "").strip().lstrip("@")
    label=str(raw.get("label") or raw.get("name") or username).strip()
    if not username and not label: return None
    slug=_account_slug(username or label)
    prof=dict(raw)
    prof.update({
        "label": label or username,
        "ig_username": username,
        "api_token": str(raw.get("api_token") or ""),
        "ig_cookie_file": str(raw.get("ig_cookie_file")
                              or f"accounts/{slug}/ig_cookies.txt"),
        "pr_cookie_file": str(raw.get("pr_cookie_file")
                              or f"accounts/{slug}/pr_cookies.txt"),
        "user_agent": str(raw.get("user_agent") or ""),
    })
    if isinstance(raw.get("fingerprint"), dict):
        prof["fingerprint"] = raw["fingerprint"]
    return prof

def ensure_accounts(cfg):
    """Daftar profil akun dari config, migrasi config lama satu akun.
    Profil lama tetap memakai ig_cookies.txt/pr_cookies.txt yang ada,
    jadi client lama tidak perlu setup ulang."""
    cfg=cfg if isinstance(cfg, dict) else {}
    profiles=[]; seen=set()
    raw_accounts=cfg.get("accounts")
    if isinstance(raw_accounts, list):
        for raw in raw_accounts:
            prof=_normalize_profile(raw, cfg)
            if not prof: continue
            key=_profile_key(prof).lower()
            if key in seen: continue
            seen.add(key); profiles.append(prof)
    if not profiles and (cfg.get("ig_username") or cfg.get("api_token")
                         or cfg.get("ig_cookie_file")):
        username=str(cfg.get("ig_username") or "").strip().lstrip("@")
        ua=(cfg.get("user_agents") or {}).get(username) or cfg.get("user_agent") or ""
        profiles=[_normalize_profile({
            "label": username or "Akun utama",
            "ig_username": username,
            "api_token": cfg.get("api_token") or "",
            "ig_cookie_file": cfg.get("ig_cookie_file") or "ig_cookies.txt",
            "pr_cookie_file": cfg.get("pr_cookie_file") or "pr_cookies.txt",
            "user_agent": ua,
        }, cfg)]
    cfg["accounts"]=profiles
    active=str(cfg.get("active_account") or "").strip()
    keys=[_profile_key(p) for p in profiles]
    if profiles and active not in keys:
        # active_account boleh username/label; samakan ke slug profil.
        match=next((p for p in profiles
                    if active.lower() in (str(p.get("ig_username","")).lower(),
                                          str(p.get("label","")).lower())), None)
        cfg["active_account"]=_profile_key(match or profiles[0])
    elif not profiles:
        cfg["active_account"]=""
    return profiles

def find_account(cfg, selector=None):
    profiles=ensure_accounts(cfg)
    if not profiles: return None
    if selector is None or str(selector).strip()=="":
        selector=cfg.get("active_account")
    sel=str(selector).strip().lstrip("@")
    if sel.isdigit():
        idx=int(sel)-1
        if 0 <= idx < len(profiles): return profiles[idx]
    low=sel.lower()
    for prof in profiles:
        if low in (_profile_key(prof).lower(),
                   str(prof.get("ig_username","")).lower(),
                   str(prof.get("label","")).lower()):
            return prof
    return None

def mirror_active_account(cfg, profile):
    """Cerminkan profil aktif ke kunci lama config supaya jalur lama
    dan client lama tetap konsisten."""
    if not profile: return cfg
    cfg["active_account"]=_profile_key(profile)
    cfg["ig_username"]=profile.get("ig_username") or ""
    cfg["api_token"]=profile.get("api_token") or ""
    cfg["ig_cookie_file"]=profile.get("ig_cookie_file") or "ig_cookies.txt"
    cfg["pr_cookie_file"]=profile.get("pr_cookie_file") or "pr_cookies.txt"
    if profile.get("user_agent"):
        cfg["user_agent"]=profile["user_agent"]
        cfg.setdefault("user_agents", {})[profile.get("ig_username") or _profile_key(profile)]=profile["user_agent"]
    return cfg

def resolve_account_config(cfg=None, selector=None, make_active=False):
    """Config efektif untuk satu akun: pengaturan global (jeda, batas,
    pilihan task, Telegram, kirim log) + profil akun terpilih."""
    base=dict(cfg if isinstance(cfg, dict) else load_config())
    profiles=ensure_accounts(base)
    profile=find_account(base, selector)
    effective=dict(base)
    if profile:
        for k in ("ig_username","api_token","ig_cookie_file",
                  "pr_cookie_file","user_agent"):
            if profile.get(k) not in (None, ""):
                effective[k]=profile[k]
        # Override per akun bila memang diisi di profil.
        for k in ("daily_limits","task_types","delays",
                  "fingerprint_enabled"):
            if k in profile: effective[k]=profile[k]
        if isinstance(profile.get("fingerprint"), dict):
            effective["fingerprint"]=profile["fingerprint"]
        effective["_account_key"]=_profile_key(profile)
        effective["_account_label"]=profile.get("label") or profile.get("ig_username") or "-"
        effective["_account_profile"]=profile
        if make_active:
            mirror_active_account(base, profile)
            try: save_config(base)
            except OSError: pass
            effective["accounts"]=base.get("accounts", profiles)
            effective["active_account"]=base.get("active_account")
    else:
        effective.setdefault("ig_cookie_file","ig_cookies.txt")
        effective.setdefault("pr_cookie_file","pr_cookies.txt")
        effective["_account_key"]=_account_slug(effective.get("ig_username") or "akun")
        effective["_account_label"]=effective.get("ig_username") or "-"
    return effective

def account_state_path(cfg=None):
    key=_account_slug((cfg or {}).get("_account_key")
                      or (cfg or {}).get("ig_username") or "akun")
    return os.path.join(BASE, f"daily_state_{key}.json")

def _safe_base_path(name):
    raw=str(name or "")
    path=raw if os.path.isabs(raw) else os.path.join(BASE, raw)
    path=os.path.normpath(path)
    base=os.path.normpath(BASE)
    if path != base and not path.startswith(base+os.sep):
        return os.path.join(BASE, os.path.basename(raw))
    return path

UA = ("Mozilla/5.0 (Linux; Android 13; SM-S918B) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.6099.230 Mobile Safari/537.36")


# ---------- Warna terminal (ANSI, aman fallback teks polos) ----------
_C = {"reset": "\033[0m", "green": "\033[92m", "cyan": "\033[96m",
      "magenta": "\033[95m", "bold": "\033[1m", "red": "\033[91m",
      "yellow": "\033[93m", "dim": "\033[2m", "blue": "\033[94m"}

def _enable_windows_ansi():
    """CMD Windows lama: nyalakan VT processing biar ANSI berwarna.
    Gagal = diam saja, fallback teks polos tetap jalan."""
    if os.name != "nt":
        return
    try:
        import ctypes
        k = ctypes.windll.kernel32
        for handle_id in (-11, -12):  # STD_OUTPUT_HANDLE, STD_ERROR_HANDLE
            h = k.GetStdHandle(handle_id)
            mode = ctypes.c_ulong()
            if k.GetConsoleMode(h, ctypes.byref(mode)):
                k.SetConsoleMode(h, mode.value | 0x0004)  # VT processing
    except Exception:
        pass

def _ansi(code, text):
    try:
        if not sys.stdout.isatty():
            return text
    except Exception:
        return text
    return _C[code] + text + _C["reset"]

def _log_kind(msg):
    """Klasifikasi warna log: sukses hijau, gagal merah,
    peringatan kuning, info cyan."""
    m = msg.lower()
    if any(s in m for s in ("shield", "gagal", "error", "kedaluwarsa",
                            "tidak valid", "berhenti total")):
        return "red"
    if any(s in m for s in ("peringatan", "mentok", "istirahat",
                            "tidak ada task", "batas ", "jeda",
                            "tersaring", "slot", "tidak jadi")):
        return "yellow"
    if any(s in m for s in ("eksekusi ig: ok", "berhasil", "selesai",
                            "aktif", "ringkasan", "http 200")):
        return "green"
    return "cyan"

_SECRET_PATTERNS = [
    # cookie sesi / csrf / token apa pun bentuknya: nama=nilai
    (re.compile(r"(?i)\b(sessionid|csrftoken|ds_user_id|mid|ig_did|datr|"
                r"rur|shbid|shbts|laravel_session|xsrf-token|"
                r"remember_web(?:_\w+)?|cf_clearance|__cf_bm|phpsessid|"
                r"csrf[-_]?token|_token|access_token|refresh_token|"
                r"auth_token|api_token|telegram_bot_token|password|"
                r"cookie)\s*[:=]\s*[^\s;,\"]+"), r"\1=<disensor>"),
    (re.compile(r"\bprsa_[A-Za-z0-9_\-]{8,}"), "prsa_<disensor>"),
    (re.compile(r"\bbot\d{6,}:[A-Za-z0-9_\-]{20,}"), "bot<disensor>"),
    (re.compile(r"(?i)\b(sessionid|csrftoken)\b\s+"
                r"[A-Za-z0-9%]{16,}"), r"\1 <disensor>"),
]

def redact(text):
    """Sensor cookie/token dari teks sebelum masuk layar/log/ekspor.
    Log diagnostik harus aman dikirim client ke penjual."""
    out = str(text)
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out

def clean_one_line(text, limit=160):
    """Satu baris ringkas buat panel/log: buang tag HTML, ratakan
    spasi/baris baru, potong. Badan HTML mentah tidak boleh masuk
    panel atau log (kasus client v16: halaman 404 Instagram
    memenuhi panel sampai berantakan)."""
    out = re.sub(r"<[^>]+>", " ", "" if text is None else str(text))
    out = re.sub(r"\s+", " ", out).strip()
    out = redact(out)
    if len(out) > limit:
        out = out[:max(0, limit - 3)].rstrip() + "..."
    return out

def summarize_response(status, text, headers=None):
    """Ringkasan satu baris badan respons HTTP buat log/panel.
    HTML diringkas jadi keterangan, JSON diambil pesan errornya,
    teks lain diratakan dan dipotong. Tidak pernah HTML mentah."""
    body = text or ""
    ctype = ""
    try:
        ctype = (headers.get("Content-Type") or "") if headers else ""
    except Exception:
        ctype = ""
    head = body[:512].lstrip().lower()
    if "text/html" in ctype or head.startswith(("<!doctype", "<html")):
        if status == 404:
            # IG menyajikan 404 berkelas not-logged-in juga untuk
            # profil yang tidak ada; sebut apa adanya: tidak
            # ditemukan. Cookie mati dibuktikan cek akun sendiri.
            hint = "halaman tidak ditemukan"
        elif "not-logged-in" in body[:4000]:
            hint = "halaman belum login"
        elif status in (401, 403):
            hint = "halaman ditolak/login"
        else:
            hint = "halaman HTML"
        return f"HTTP {status} {hint}"
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        data = None
    if isinstance(data, dict):
        for key in ("message", "error_message", "error", "status",
                    "code", "detail"):
            val = data.get(key)
            if isinstance(val, dict):
                val = val.get("code") or val.get("message")
            if val not in (None, "", "ok", "fail"):
                return clean_one_line(f"HTTP {status} {val}", 160)
        keys = ",".join(sorted(str(k) for k in data)[:6])
        return clean_one_line(f"HTTP {status} JSON ({keys})", 160)
    return clean_one_line(f"HTTP {status} {body}", 160) or f"HTTP {status}"

_RUN_LINES = []  # baris log run berjalan, buat kirim ke server

def log(msg, kind=None):
    # Selalu satu baris ringkas: HTML mentah / teks multi-baris dari
    # respons server tidak boleh memenuhi layar, history.log, ekspor,
    # atau log yang terkirim ke server penjual.
    msg = clean_one_line(msg, 600)
    stamp = f"[{datetime.now():%Y-%m-%d %H:%M:%S}]"
    line = f"{stamp} {msg}"
    print(_ansi("dim", stamp) + " " + _ansi(kind or _log_kind(msg), msg),
          flush=True)
    if globals().get('_RUN_STATS') is not None:
        _RUN_LINES.append(line)
        del _RUN_LINES[:-500]
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")  # file log tetap teks polos
    except OSError:
        pass  # folder tidak bisa ditulis: log layar saja, jangan crash


# ---------- Batas harian, notifikasi Telegram, bersih cookie ----------
def _daily_limits(cfg):
    limits = dict(DEFAULT_DAILY_LIMITS)
    raw = (cfg or {}).get("daily_limits") or {}
    if isinstance(raw, dict):
        for k in limits:
            try:
                if k in raw:
                    limits[k] = max(0, int(raw[k]))
            except (TypeError, ValueError):
                pass
    for k in limits:  # bentuk datar juga diterima: daily_limit_follow, dst.
        v = (cfg or {}).get(f"daily_limit_{k}")
        if v is not None:
            try:
                limits[k] = max(0, int(v))
            except (TypeError, ValueError):
                pass
    return limits

class DailyQuota:
    """Hitungan aksi per tanggal, persisten di daily_state.json.
    File state hanya berisi tanggal + angka, tidak ada cookie/token."""
    def __init__(self, cfg):
        self.cfg = cfg or {}
        self.limits = _daily_limits(cfg)
        self.account = _account_slug(self.cfg.get("_account_key")
                                     or self.cfg.get("ig_username") or "akun")
        self.state_path = account_state_path(self.cfg)
        self.today = datetime.now().strftime("%Y-%m-%d")
        self.counts = {k: 0 for k in self.limits}
        # Migrasi: file per akun belum ada, baca daily_state.json lama
        # sekali supaya kuota client lama tidak reset di tengah hari.
        candidates = [self.state_path]
        if STATE_PATH not in candidates:
            candidates.append(STATE_PATH)
        for path in candidates:
            try:
                data = json.load(open(path, encoding="utf-8"))
                if data.get("date") == self.today:
                    for k in self.counts:
                        self.counts[k] = max(0, int(data.get("counts", {}).get(k, 0)))
                    break
            except Exception:
                continue
        self._save()

    def _save(self):
        try:
            with open(self.state_path, "w", encoding="utf-8") as f:
                json.dump({"date": self.today, "account": self.account,
                           "counts": self.counts,
                           "limits": self.limits}, f, indent=1)
            os.chmod(self.state_path, 0o600)
        except OSError:
            pass

    def _rollover(self):
        today = datetime.now().strftime("%Y-%m-%d")
        if today != self.today:
            self.today = today
            self.counts = {k: 0 for k in self.limits}
            self._save()

    def remaining(self, action):
        self._rollover()
        action = (action or "").lower()
        if action not in self.limits:
            return 0
        return max(0, self.limits[action] - self.counts.get(action, 0))

    def can(self, action):
        return self.remaining(action) > 0

    def record(self, action):
        self._rollover()
        action = (action or "").lower()
        if action in self.counts:
            self.counts[action] += 1
            self._save()

    def summary(self):
        self._rollover()
        return " | ".join(
            f"{k} {self.counts[k]}/{self.limits[k]} (sisa {self.remaining(k)})"
            for k in ("follow", "like", "comment"))

class TelegramNotifier:
    """Notifikasi ke bot Telegram PUNYA PENGGUNA sendiri (opsional).
    Token/chat ID dari config lokal; token tidak pernah di-log/ditampilkan.
    Kosong salah satu = mati. Gagal kirim tidak menghentikan bot."""
    def __init__(self, cfg):
        cfg = cfg or {}
        self.token = str(cfg.get("telegram_bot_token") or "").strip()
        self.chat_id = str(cfg.get("telegram_chat_id") or "").strip()

    @property
    def enabled(self):
        return bool(self.token and self.chat_id)

    def send(self, text):
        if not self.enabled:
            return False
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{self.token}/sendMessage",
                json={"chat_id": self.chat_id, "text": text}, timeout=15)
            return r.status_code == 200
        except Exception:
            return False

# State run berjalan (diisi begin_run, ditutup finish_run di main).
_QUOTA = None
_NOTIFIER = None
_RUN_CFG = {}
_RUN_STATS = None

def begin_run(cfg, mode="-"):
    global _QUOTA, _NOTIFIER, _RUN_CFG, _RUN_STATS
    _RUN_CFG = cfg or {}
    _QUOTA = DailyQuota(_RUN_CFG)
    _NOTIFIER = TelegramNotifier(_RUN_CFG)
    _RUN_STATS = {"done": 0, "reward": 0.0, "reward_known": False,
                  "stopped": None, "attempted": 0, "failed": 0,
                  "shield": 0, "rate_limited": 0, "mode": mode,
                  "started": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    # Kepala log diagnostik: cukup buat membedah masalah client
    # tanpa cookie/token. File: history.log di folder EXE.
    # Clear SEBELUM kepala run: dulu clear sesudahnya, jadi kepala
    # run tidak pernah ikut terkirim ke server.
    _RUN_LINES.clear()
    log(f"=== RUN MULAI versi={BOT_VERSION} mode={mode} "
        f"akun={_RUN_CFG.get('ig_username') or '-'} ===")
    log(f"Akun aktif: {_RUN_CFG.get('_account_label') or _RUN_CFG.get('ig_username') or '-'}; "
        f"pilihan task: {task_types_summary(_RUN_CFG)}")
    log(f"Jeda aktif: {delays_summary()}; batas "
        f"{MAX_TASKS_PER_HOUR} task/jam, istirahat panjang tiap "
        f"{LONG_REST_EVERY} task")
    log(f"Fingerprint: {fingerprint_summary(_RUN_CFG)} "
        "(menu 10; bukan jaminan anti-banned)")
    log(f"Kuota hari ini: {_QUOTA.summary()}")
    if log_sending_enabled():
        log("Log diagnostik run ini terkirim ke server penjual "
            "sesudah selesai (tanpa cookie/token). "
            "Matikan di menu 7.")
    if _NOTIFIER.enabled:
        log("Notifikasi Telegram: aktif (bot punya pengguna).")
    return _QUOTA

def notify(text):
    if _NOTIFIER is not None:
        _NOTIFIER.send(text)

def stat_bump(key, n=1):
    if _RUN_STATS is not None:
        _RUN_STATS[key] = _RUN_STATS.get(key, 0) + n

def note_done(reward=None):
    if _RUN_STATS is None:
        return
    _RUN_STATS["done"] += 1
    try:
        if reward is not None:
            _RUN_STATS["reward"] += float(reward)
            _RUN_STATS["reward_known"] = True
    except (TypeError, ValueError):
        pass

def _scrub_config_cookies():
    """Pastikan config.json tidak menyimpan cookie. Cookie hanya boleh
    ada di file cookie terpisah (ig_cookies.txt / pr_cookies.txt)."""
    try:
        cfg = json.load(open(CFG_PATH, encoding="utf-8"))
    except Exception:
        return
    bad = [k for k in cfg if "cookie" in k.lower()
           and k not in ("ig_cookie_file", "pr_cookie_file",
                         "delete_cookie_files_after_stop")]
    if bad:
        for k in bad:
            cfg.pop(k, None)
        with open(CFG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=1)
        os.chmod(CFG_PATH, 0o600)
        log("Cookie yang terselip di config.json sudah dibersihkan.")

def cleanup_after_run():
    """Sesudah berhenti: config bersih dari cookie. File cookie hanya
    dihapus bila pengguna menyalakan delete_cookie_files_after_stop
    (default mati, supaya run berikutnya tidak perlu setup ulang)."""
    _scrub_config_cookies()
    if _RUN_CFG.get("delete_cookie_files_after_stop"):
        names = {_RUN_CFG.get("ig_cookie_file", "ig_cookies.txt"),
                 _RUN_CFG.get("pr_cookie_file", "pr_cookies.txt")}
        for name in names:
            path = _safe_base_path(name)
            try:
                if os.path.isfile(path):
                    os.remove(path)
                    log(f"File cookie dihapus sesudah berhenti: {os.path.basename(path)}")
            except OSError:
                pass


def log_sending_enabled(cfg=None):
    cfg = cfg if cfg is not None else _RUN_CFG
    return bool((cfg or {}).get("send_logs", True))

def send_run_log(event, stats):
    """Kirim log diagnostik run ini ke server penjual.
    Isi: versi, device ID, waktu, ringkasan, baris log tersensor.
    Cookie/token/API key tidak pernah ikut (redact dua lapis).
    Gagal kirim tidak menghentikan bot."""
    if not log_sending_enabled():
        log("Kirim log ke server penjual: MATI (menu 7).")
        return False
    payload = {
        "device_id": device_id(),
        "version": BOT_VERSION,
        "event": event,
        "ig_username": _RUN_CFG.get("ig_username") or "-",
        "started": stats.get("started"),
        "finished": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "summary": {k: stats.get(k) for k in
                    ("mode", "done", "attempted", "failed", "shield",
                     "rate_limited", "stopped")},
        "reward": round(stats.get("reward", 0.0), 4)
                  if stats.get("reward_known") else None,
        "lines": [redact(x) for x in _RUN_LINES[-500:]],
    }
    flush_pending_log()
    last = "-"
    for attempt in (1, 2):
        try:
            r = requests.post(LOG_SERVER_URL, json=payload, timeout=20,
                              headers={"X-Log-Token": LOG_INGEST_TOKEN})
            if r.status_code == 200:
                log("Log diagnostik terkirim ke server penjual "
                    "(tanpa cookie/token). Matikan di menu 7 bila "
                    "tidak mau.")
                return True
            last = (f"HTTP {r.status_code} "
                    f"{clean_one_line(getattr(r, 'text', ''), 120)}")
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
        log(f"Kirim log ke server gagal percobaan {attempt}/2: "
            f"{redact(last)}")
        if attempt == 1:
            time.sleep(3)
    # Gagal dua kali: simpan payload tersensor buat dikirim ulang
    # run berikutnya, jangan hilang diam-diam. Isi file ini sama
    # dengan yang akan dikirim, tanpa cookie/token.
    try:
        with open(PENDING_LOG_PATH, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.chmod(PENDING_LOG_PATH, 0o600)
        log(f"Log belum terkirim, disimpan di "
            f"{os.path.basename(PENDING_LOG_PATH)} dan dicoba "
            "lagi run berikutnya. Log lokal tetap di history.log "
            "(menu 5/6).")
    except OSError as e:
        log(f"Gagal simpan log pending: {e}. Log lokal tetap di "
            "history.log (menu 5/6).")
    return False

def flush_pending_log():
    """Kirim ulang log run sebelumnya yang gagal terkirim.
    Dipanggil sebelum kirim log baru dan saat menu dibuka.
    Kegagalan tampil di layar, file pending dipertahankan."""
    if not os.path.isfile(PENDING_LOG_PATH):
        return False
    try:
        payload = json.load(open(PENDING_LOG_PATH, encoding="utf-8"))
    except Exception:
        return False
    try:
        r = requests.post(LOG_SERVER_URL, json=payload, timeout=20,
                          headers={"X-Log-Token": LOG_INGEST_TOKEN})
        if r.status_code == 200:
            os.remove(PENDING_LOG_PATH)
            log("Log pending run sebelumnya terkirim ke server "
                "penjual.")
            return True
        log(f"Kirim ulang log pending gagal: HTTP {r.status_code} "
            f"{clean_one_line(getattr(r, 'text', ''), 120)}. "
            "Dicoba lagi run berikutnya.")
    except Exception as e:
        log(f"Kirim ulang log pending gagal: "
            f"{type(e).__name__}: {e}. Dicoba lagi run berikutnya.")
    return False

def toggle_log_sending_menu():
    """Menu 7: nyala/mati kirim log diagnostik ke server penjual."""
    cfg = load_config()
    now = log_sending_enabled(cfg)
    print()
    print(_ansi("bold", _ansi("cyan",
                "=== Kirim log ke server penjual ===")))
    print("Tiap run selesai dan saat shield/429, bot mengirim log "
          "diagnostik ke log.hirokiakihiko.web.id supaya penjual "
          "bisa memperbaiki masalah tanpa minta screenshot.")
    print("Isinya: versi bot, device ID, username IG, ringkasan "
          "task, dan baris log. Cookie, token Telegram, dan API "
          "key TIDAK PERNAH ikut.")
    print(f"Sekarang: {'NYALA' if now else 'MATI'}")
    raw = input("Ketik off untuk mematikan, on untuk menyalakan, "
                "Enter = tetap: ").strip().lower()
    if raw in ("off", "mati", "0"):
        cfg["send_logs"] = False
    elif raw in ("on", "nyala", "1"):
        cfg["send_logs"] = True
    else:
        print("Tidak berubah.")
        return
    try:
        save_config(cfg)
    except OSError as e:
        print(_ansi("red", f"Gagal simpan config.json: {e}"))
        return
    print(_ansi("green", "Kirim log sekarang: "
                + ("NYALA" if cfg["send_logs"] else "MATI")))

def finish_run():
    """Ringkasan akhir + notifikasi + bersih cookie. Sekali saja."""
    global _RUN_STATS
    if _RUN_STATS is None:
        return
    stats, _RUN_STATS = _RUN_STATS, None
    reward = (f"${stats['reward']:.4f}" if stats["reward_known"]
              else "tidak diketahui")
    quota = _QUOTA.summary() if _QUOTA else "-"
    log(f"Ringkasan: {stats['done']} task, reward {reward}. Kuota: {quota}")
    log(f"=== RUN SELESAI versi={BOT_VERSION} mode={stats.get('mode')} "
        f"mulai={stats.get('started')} dicoba={stats.get('attempted', 0)} "
        f"selesai={stats['done']} gagal={stats.get('failed', 0)} "
        f"shield={stats.get('shield', 0)} "
        f"429={stats.get('rate_limited', 0)} "
        f"berhenti={stats.get('stopped') or '-'} ===")
    log(f"Log diagnostik tersimpan di {LOG_PATH}. Menu 5 lihat log, "
        "menu 6 ekspor log, menu 7 atur kirim log ke server.")
    msg = (f"Bot PR.SOCIAL selesai. Task dikerjakan: {stats['done']}. "
           f"Reward: {reward}. Kuota hari ini: {quota}.")
    if stats.get("stopped"):
        msg = f"Bot PR.SOCIAL BERHENTI: {stats['stopped']}\n" + msg
    notify(msg)
    send_run_log("shield" if stats.get("shield") or
                 stats.get("rate_limited") else "run_selesai", stats)
    cleanup_after_run()


# ---------- Tampilan panel (rich bila ada, fallback ANSI manual) ----------
try:
    from rich.console import Console as _RichConsole
    from rich.panel import Panel as _RichPanel
    from rich.text import Text as _RichText
    _console = _RichConsole()
except Exception:
    _console = None

WARNING = ("PERINGATAN RISIKO: jeda pendek (aksi/check 20-30 dtk, "
           "antar task 25 dtk) MENAIKKAN risiko banned/pembatasan "
           "Instagram dan pr.social dibanding jeda panjang. Jeda "
           "mengurangi risiko, BUKAN jaminan aman. Akun pemilik bot "
           "ini sendiri kena pembatasan 23 Des 2026, dan akun client "
           "kena HTTP 429. Pakai akun cadangan, jangan akun utama, "
           "spam/checkpoint = berhenti total, 429 = cooldown panjang "
           "dan berhenti bila berulang. Ini pengurangan risiko, "
           "bukan anti-banned.")

def show_warning():
    if _console is not None:
        try:
            _console.print(_RichPanel(
                _RichText(WARNING, style="bold yellow"),
                title="[bold red]\u26a0 PERINGATAN[/bold red]",
                border_style="yellow", expand=False))
            return
        except Exception:
            pass
    print(_ansi("bold", _ansi("yellow", WARNING)), flush=True)

def countdown(seconds, label):
    """Tunggu dengan hitung mundur di layar (aman di non-TTY)."""
    seconds = int(seconds)
    if seconds <= 0:
        return
    log(f"{label}: {seconds} detik...")
    if not sys.stdout.isatty():
        time.sleep(seconds)
        return
    end = time.time() + seconds
    while True:
        left = int(round(end - time.time()))
        if left <= 0:
            break
        m, sec = divmod(left, 60)
        sys.stdout.write("\r" + _ansi("yellow",
                         f"\U0001f916 {label}: {m:02d}:{sec:02d}") + "   ")
        sys.stdout.flush()
        time.sleep(min(1, max(0.05, end - time.time())))
    sys.stdout.write("\r" + " " * 60 + "\r")
    sys.stdout.flush()

_task_times = []

def wait_hourly_limit():
    """Batas MAX_TASKS_PER_HOUR task selesai per jam berjalan."""
    now = time.time()
    _task_times[:] = [t for t in _task_times if now - t < 3600]
    if len(_task_times) >= MAX_TASKS_PER_HOUR:
        wait = int(3600 - (now - _task_times[0])) + random.randint(30, 120)
        countdown(wait, f"Batas {MAX_TASKS_PER_HOUR} task/jam tercapai, istirahat")

def mark_task_done(done_count):
    _task_times.append(time.time())
    if done_count and done_count % LONG_REST_EVERY == 0:
        rest = random.randint(*LONG_REST)
        notify(f"Bot PR.SOCIAL istirahat panjang {rest // 60} menit "
               f"sesudah {done_count} task.")
        countdown(rest, f"Istirahat panjang sesudah {done_count} task")

def show_task_panel(tugas, reward, link, username, status="-", eligible="-",
                    account="-", wait="-", action_label="Auto Instagram",
                    ok=None, detail_label="Following", detail_value="-",
                    user_id=None, quota=None):
    """Panel per task ala screenshot: bingkai hijau, pohon cabang.
    Semua nilai dibersihkan jadi satu baris pendek supaya panel tetap
    rapi walau statusnya panjang atau berisi HTML mentah."""
    hasil = ("\u2714 BERHASIL" if ok else "\u2718 GAGAL") if ok is not None else "-"
    rows = [
        ("head", "\u2714 TASK BERHASIL DIAMBIL"),
        ("kv", "Tugas", clean_one_line(tugas, 48)),
        ("kv", "Reward", clean_one_line(reward, 24)),
        ("kv", "Link", clean_one_line(link, 72) or "-"),
        ("kv", "Username",
         clean_one_line(("@" + username.lstrip("@")) if username else "-", 40)),
        ("sub", "API Check"),
        ("kv2", "Status", clean_one_line(status, 64)),
        ("kv2", "Eligible", clean_one_line(eligible, 24)),
        ("kv2", "Account", clean_one_line(account, 40)),
        ("kv2", "Wait", clean_one_line(wait, 24)),
        ("sub2", "\U0001f916 " + clean_one_line(action_label, 48)),
        ("result", hasil),
        ("kv2", clean_one_line(detail_label, 24),
         clean_one_line(detail_value, 24)),
    ]
    if user_id:
        rows.append(("kv2", "User ID", clean_one_line(user_id, 24)))
    if quota is None and _QUOTA is not None:
        quota = _QUOTA.summary()
    if quota:
        rows.append(("kv2", "Kuota", clean_one_line(quota, 88)))
    if _console is not None:
      try:
          t = _RichText()
          for kind, *v in rows:
              if kind == "head":
                  t.append(v[0] + "\n", style="bold green")
              elif kind == "kv":
                  t.append("\u251c\u2500 ", style="green")
                  t.append(f"{v[0]:<9}", style="cyan")
                  t.append(f" {v[1]}\n")
              elif kind == "sub":
                  t.append("\u251c\u2500 ", style="green")
                  t.append(v[0] + "\n", style="bold cyan")
              elif kind == "kv2":
                  t.append("\u2502  \u251c\u2500 ", style="green")
                  t.append(f"{v[0]:<9}", style="cyan")
                  t.append(f": {v[1]}\n")
              elif kind == "sub2":
                  t.append("\u251c\u2500 ", style="green")
                  t.append(v[0] + "\n", style="bold magenta")
              elif kind == "result":
                  t.append("\u2502  \u251c\u2500 ", style="green")
                  t.append(v[0] + "\n",
                           style="bold green" if ok else "bold red")
          _console.print(_RichPanel(t, title="[bold cyan]PR.SOCIAL[/bold cyan]",
                                    border_style="green", expand=False))
          return
      except Exception:
        pass  # panel rich gagal (mis. encoding CMD): lanjut fallback teks
    # Fallback ANSI manual
    lines = []
    for kind, *v in rows:
        if kind == "head":
            lines.append(_ansi("bold", _ansi("green", v[0])))
        elif kind == "kv":
            lines.append("\u251c\u2500 " + _ansi("cyan", f"{v[0]:<9}") + f" {v[1]}")
        elif kind == "sub":
            lines.append("\u251c\u2500 " + _ansi("bold", _ansi("cyan", v[0])))
        elif kind == "kv2":
            lines.append("\u2502  \u251c\u2500 " + _ansi("cyan", f"{v[0]:<9}") + f": {v[1]}")
        elif kind == "sub2":
            lines.append("\u251c\u2500 " + _ansi("bold", _ansi("magenta", v[0])))
        elif kind == "result":
            lines.append("\u2502  \u251c\u2500 " +
                         _ansi("bold", _ansi("green" if ok else "red", v[0])))
    try:
        width = max(len(re.sub(r"\033\[[0-9;]*m", "", x)) for x in lines) + 2
        title = " PR.SOCIAL "
        top = "\u250c\u2500" + title + "\u2500" * max(0, width - len(title) - 1) + "\u2510"
        print(_ansi("green", top))
        for x in lines:
            print(_ansi("green", "\u2502 ") + x)
        print(_ansi("green", "\u2514" + "\u2500" * width + "\u2518"), flush=True)
    except Exception:
        for kind, *v in rows:
            print("PR.SOCIAL | " + " | ".join(str(x) for x in v), flush=True)


def _quota_summary_readonly(cfg=None):
    """Ringkasan kuota akun aktif hari ini tanpa menulis state."""
    cfg = resolve_account_config(cfg) if cfg is not None else resolve_account_config()
    limits = _daily_limits(cfg or {})
    counts = {k: 0 for k in limits}
    for path in (account_state_path(cfg), STATE_PATH):
        try:
            data = json.load(open(path, encoding="utf-8"))
            if data.get("date") == datetime.now().strftime("%Y-%m-%d"):
                for k in counts:
                    counts[k] = max(0, int(data.get("counts", {}).get(k, 0)))
                break
        except Exception:
            continue
    return " | ".join(
        f"{k} {counts[k]}/{limits[k]} (sisa {max(0, limits[k] - counts[k])})"
        for k in ("follow", "like", "comment"))

def show_main_menu(cfg=None):
    """Menu utama berwarna: panel rich bila ada, fallback ANSI/polos."""
    cfg = cfg if cfg is not None else load_config()
    profiles = ensure_accounts(cfg)
    active = find_account(cfg)
    effective = resolve_account_config(cfg)
    d = get_delays(effective)
    quota = _quota_summary_readonly(effective)
    options = [
        ("1", "Setup", "isi username + cookie", "cyan"),
        ("2", "Jalan mode cookie", "3 task, test aman", "green"),
        ("3", "Jalan mode cookie", "tanpa batas task", "magenta"),
        ("4", "Atur jeda", delays_summary(d), "yellow"),
        ("5", "Lihat log terakhir", "50 baris, buat cek masalah", "blue"),
        ("6", "Ekspor log", "satu file teks buat dikirim ke penjual", "blue"),
        ("7", "Kirim log ke server",
         "NYALA, log diagnostik terkirim ke penjual tiap run selesai"
         if log_sending_enabled(cfg) else
         "MATI, log hanya tersimpan lokal", "blue"),
        ("8", "Pilihan task", task_types_summary(effective), "magenta"),
        ("9", "Akun (multi akun)",
         (f"aktif {active.get('ig_username') or active.get('label')}, "
          f"{len(profiles)} akun tersimpan" if active else
          "belum ada akun, setup dulu di menu 1"), "cyan"),
        ("10", "Fingerprint anti-banned",
         fingerprint_summary(effective)
         + ", bukan jaminan anti-banned", "yellow"),
        ("0", "Keluar", "", "red"),
    ]
    if _console is not None:
        try:
            t = _RichText()
            t.append(f"\U0001f916 BOT PR.SOCIAL {BOT_VERSION}\n", style="bold green")
            t.append("Akun aktif: ", style="bold cyan")
            t.append((f"{active.get('ig_username') or active.get('label')} "
                      f"({len(profiles)} akun)\n" if active else
                      "belum ada, setup di menu 1\n"))
            t.append("Pilihan task: ", style="bold cyan")
            t.append(task_types_summary(effective) + "\n")
            t.append("Kuota hari ini: ", style="bold cyan")
            t.append(quota + "\n")
            t.append("Jeda: ", style="bold cyan")
            t.append(delays_summary(d) + "\n")
            t.append("Fingerprint: ", style="bold cyan")
            t.append(fingerprint_summary(effective) + "\n")
            t.append(f"Batas: {MAX_TASKS_PER_HOUR} task/jam, "
                     "istirahat panjang tiap "
                     f"{LONG_REST_EVERY} task\n\n", style="dim")
            for num, name, desc, color in options:
                t.append(f"  {num}. ", style=f"bold {color}")
                t.append(name, style=f"bold {color}")
                if desc:
                    t.append(f"  ({desc})", style="dim")
                t.append("\n")
            _console.print(_RichPanel(
                t, title="[bold cyan]PR.SOCIAL[/bold cyan]",
                border_style="green", expand=False))
            return
        except Exception:
            pass
    # Fallback ANSI / teks polos
    print()
    print(_ansi("bold", _ansi("green", f"=== \U0001f916 Bot PR.SOCIAL {BOT_VERSION} ===")))
    print(_ansi("cyan", "Akun aktif: ") +
          (f"{active.get('ig_username') or active.get('label')} "
           f"({len(profiles)} akun)" if active else "belum ada"))
    print(_ansi("cyan", "Pilihan task: ") + task_types_summary(effective))
    print(_ansi("cyan", "Kuota hari ini: ") + quota)
    print(_ansi("cyan", "Jeda: ") + delays_summary(d))
    print(_ansi("cyan", "Fingerprint: ")
          + fingerprint_summary(effective))
    for num, name, desc, color in options:
        line = _ansi("bold", _ansi(color, f"{num}. {name}"))
        if desc:
            line += f" ({desc})"
        print(line)

def _ask_delay(label, current):
    """Tanya satu nilai jeda. Enter = tetap. Validasi 0-3600."""
    while True:
        raw = input(f"{label} [{current}]: ").strip()
        if not raw:
            return current
        try:
            v = int(raw)
        except ValueError:
            print(_ansi("red", "  Harus angka bulat detik, coba lagi."))
            continue
        if not 0 <= v <= 3600:
            print(_ansi("red", "  Di luar rentang masuk akal 0-3600 detik."))
            continue
        return v

def edit_delays_menu():
    """Menu 4: ubah jeda, simpan ke config.json, berlaku run berikut."""
    cfg = load_config()
    d = get_delays(cfg)
    print()
    print(_ansi("bold", _ansi("yellow", "=== Atur jeda (detik) ===")))
    print(f"Sekarang: {delays_summary(d)}")
    print("Enter = nilai tetap. Jeda makin pendek = risiko banned "
          "makin naik.")
    d["action_min"] = _ask_delay(
        "Jeda aksi/check minimum", d["action_min"])
    d["action_max"] = _ask_delay(
        "Jeda aksi/check maksimum", d["action_max"])
    d["between_tasks"] = _ask_delay(
        "Jeda antar task", d["between_tasks"])
    if d["action_min"] > d["action_max"]:
        d["action_min"], d["action_max"] = d["action_max"], d["action_min"]
        print(_ansi("yellow",
                    "  Min > max, ditukar otomatis biar masuk akal."))
    cfg["delays"] = d
    try:
        save_config(cfg)
    except OSError as e:
        print(_ansi("red", f"Gagal simpan config.json: {e}"))
        print("Pindahkan EXE ke folder yang bisa ditulis "
              "(mis. Documents), lalu coba lagi.")
        return d
    apply_delays(cfg)
    print(_ansi("green", f"Jeda tersimpan: {delays_summary(d)}"))
    print("Berlaku untuk run berikutnya. Batas harian dan "
          f"{MAX_TASKS_PER_HOUR} task/jam tetap.")
    if d["action_max"] < 20 or d["between_tasks"] < 25:
        print(_ansi("bold", _ansi("yellow",
                    "PERINGATAN: jeda di bawah default 20-30/25 dtk "
                    "menaikkan risiko banned/pembatasan.")))
    return d



def edit_task_types_menu():
    """Menu 8: nyala/matikan jenis task. Default follow+like nyala,
    comment mati. Tersimpan config.json, berlaku cookie + API."""
    cfg = load_config()
    types = get_task_types(cfg)
    print()
    print(_ansi("bold", _ansi("magenta", "=== Pilihan task ===")))
    print("Default: follow NYALA, like NYALA, comment mati.")
    print("Comment lebih mencolok; nyalakan hanya bila memang mau.")
    print("Enter = tetap. Ketik on/off, nyala/mati, atau 1/0.")
    for action in TASK_ACTIONS:
        while True:
            raw = input(f"Task {action} "
                        f"[{'NYALA' if types[action] else 'mati'}]: "
                        ).strip().lower()
            if not raw:
                break
            if raw in ("on", "nyala", "1", "ya", "yes", "true"):
                types[action] = True; break
            if raw in ("off", "mati", "0", "tidak", "no", "false"):
                types[action] = False; break
            print(_ansi("red", "  Ketik on/off atau Enter saja."))
    if not any(types.values()):
        print(_ansi("yellow", "Semua task mati tidak masuk akal, "
                    "follow+like dinyalakan lagi."))
        types = dict(DEFAULT_TASK_TYPES)
    cfg["task_types"] = types
    try:
        save_config(cfg)
    except OSError as e:
        print(_ansi("red", f"Gagal simpan config.json: {e}"))
        return types
    print(_ansi("green", "Pilihan task tersimpan: "
                + task_types_summary(cfg)))
    print("Berlaku mode cookie dan API pada run berikutnya. "
          "Batas harian per aksi tetap.")
    return types

def _print_accounts(cfg):
    profiles = ensure_accounts(cfg)
    active = find_account(cfg)
    if not profiles:
        print("Belum ada akun tersimpan. Setup dulu di menu 1.")
        return profiles
    for i, prof in enumerate(profiles, 1):
        mark = "*" if active and _profile_key(prof) == _profile_key(active) else " "
        eff = resolve_account_config(cfg, _profile_key(prof))
        ig_ok = os.path.isfile(_safe_base_path(prof.get("ig_cookie_file")))
        pr_ok = os.path.isfile(_safe_base_path(prof.get("pr_cookie_file")))
        print(f" {mark}{i}. {prof.get('label') or '-'} "
              f"(@{prof.get('ig_username') or '-'})")
        print(f"     cookie IG: {'ada' if ig_ok else 'BELUM ADA'} "
              f"({prof.get('ig_cookie_file')}) | pr.social: "
              f"{'ada' if pr_ok else 'belum ada'} "
              f"({prof.get('pr_cookie_file')})")
        print(f"     kuota hari ini: {_quota_summary_readonly(eff)}")
        print(f"     fingerprint: {fingerprint_summary(eff)}")
    print(" * = akun aktif")
    return profiles

def choose_account_for_run(cfg=None):
    """Pilih akun sebelum jalan bila lebih dari satu. Enter = aktif.
    Pilihan dijadikan akun aktif dan tersimpan."""
    cfg = cfg if isinstance(cfg, dict) else load_config()
    profiles = ensure_accounts(cfg)
    if len(profiles) <= 1:
        return resolve_account_config(cfg, make_active=bool(profiles))
    print()
    print(_ansi("bold", _ansi("cyan", "=== Pilih akun untuk jalan ===")))
    _print_accounts(cfg)
    while True:
        raw = input("Nomor/username akun, Enter = akun aktif: ").strip()
        prof = find_account(cfg, raw or None)
        if prof:
            mirror_active_account(cfg, prof)
            try: save_config(cfg)
            except OSError: pass
            print(_ansi("green", "Akun dipakai: "
                        f"{prof.get('ig_username') or prof.get('label')}"))
            return resolve_account_config(cfg, _profile_key(prof),
                                          make_active=True)
        print(_ansi("red", "Akun tidak ketemu, ulangi."))

def accounts_menu():
    """Menu 9: daftar, pilih aktif, tambah, hapus profil akun.
    Cookie dan kuota harian terpisah per akun."""
    while True:
        cfg = load_config()
        print()
        print(_ansi("bold", _ansi("cyan", "=== Akun (multi akun) ===")))
        profiles = _print_accounts(cfg)
        print("1. Pilih akun aktif")
        print("2. Tambah akun baru (setup cookie file/drag)")
        print("3. Hapus profil akun (file cookie tidak ikut dihapus)")
        print("0. Kembali")
        pilih = input("Pilih 1/2/3/0: ").strip()
        if pilih == "0":
            return
        if pilih == "1" and profiles:
            raw = input("Nomor/username akun: ").strip()
            prof = find_account(cfg, raw)
            if not prof:
                print(_ansi("red", "Akun tidak ketemu.")); continue
            mirror_active_account(cfg, prof)
            save_config(cfg)
            print(_ansi("green", "Akun aktif: "
                        f"{prof.get('ig_username') or prof.get('label')}"))
            continue
        if pilih == "2":
            run_setup(new_account=True)
            continue
        if pilih == "3" and profiles:
            raw = input("Nomor/username akun yang dihapus: ").strip()
            prof = find_account(cfg, raw)
            if not prof:
                print(_ansi("red", "Akun tidak ketemu.")); continue
            sure = input(f"Hapus profil {prof.get('ig_username') or prof.get('label')}? "
                         "File cookie tetap ada. Ketik HAPUS: ").strip()
            if sure != "HAPUS":
                print("Batal."); continue
            cfg["accounts"] = [x for x in profiles
                               if _profile_key(x) != _profile_key(prof)]
            if cfg["accounts"]:
                mirror_active_account(cfg, cfg["accounts"][0])
            else:
                cfg["active_account"] = ""
            save_config(cfg)
            print(_ansi("green", "Profil akun dihapus."))
            continue
        print(_ansi("red", "Pilihan tidak dikenal."))

def _read_log_lines(path=None, limit=None):
    path = path or LOG_PATH
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    return lines[-limit:] if limit else lines

def show_recent_log(n=50):
    """Menu 5: 50 baris log terakhir, sudah disensor."""
    lines = _read_log_lines(limit=n)
    print()
    print(_ansi("bold", _ansi("cyan",
                f"=== Log terakhir ({len(lines)} baris) ===")))
    if not lines:
        print("Belum ada log. Jalankan bot dulu (menu 2/3), "
              f"log tersimpan di {LOG_PATH}")
        return
    for line in lines:
        print(redact(line))
    print(_ansi("yellow",
                "Mau kirim ke penjual buat dibedah? Pilih menu 6 "
                "(Ekspor log), lalu kirim file hasilnya. "
                "Cookie/token sudah disensor dari log."))

def export_log():
    """Menu 6: satu file teks berisi log diagnostik (history.log
    maks 2000 baris terakhir + error.log bila ada), disensor,
    siap dikirim client ke penjual."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_path = os.path.join(BASE, f"prsocial-log-{stamp}.txt")
    lines = _read_log_lines(limit=2000)
    err_lines = _read_log_lines(ERROR_LOG_PATH, limit=200)
    body = [f"Log diagnostik Bot PR.SOCIAL {BOT_VERSION}",
            f"Diekspor: {datetime.now():%Y-%m-%d %H:%M:%S}",
            "Cookie dan token disensor otomatis. "
            "Kirim file ini ke penjual untuk dibedah.",
            "", "=== history.log ==="]
    body += [redact(x) for x in lines] or ["(kosong)"]
    if err_lines:
        body += ["", "=== error.log ==="]
        body += [redact(x) for x in err_lines]
    try:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write("\n".join(body) + "\n")
    except OSError as e:
        print(_ansi("red", f"Gagal ekspor log: {e}"))
        print("Pindahkan EXE ke folder yang bisa ditulis "
              "(mis. Documents), lalu coba lagi.")
        return None
    print(_ansi("green", f"Log diekspor: {out_path}"))
    print("Kirim file itu ke penjual. Isinya riwayat task, kode HTTP, "
          "shield/429, dan ringkasan. Cookie/token tidak ada di dalamnya.")
    log(f"Log diekspor ke {os.path.basename(out_path)}")
    return out_path


IG_COOKIE_NAMES = [
    "sessionid", "csrftoken", "ds_user_id", "mid", "ig_did", "datr",
    "rur", "shbid", "shbts", "ps_l", "ps_n", "wd", "ig_nrcb", "dpr",
    "ig_direct_region_hint", "ds_user", "ig_lang", "ig_cb",
]
PR_COOKIE_NAMES = [
    "laravel_session", "XSRF-TOKEN", "remember_web", "prsocial_session",
    "pr_session", "cf_clearance", "__cf_bm", "_cfuvid", "PHPSESSID",
    "ci_session", "connect.sid", "auth_token", "sessionid", "session",
    "token", "user_id", "locale", "lang", "theme", "_ga", "_gid",
    "__gads", "__gpi",
]

# Pola nilai per nama, buat memotong nilai dari blob tempelan yang
# tab/newline-nya hilang (paste Netscape ke CMD Windows).
_COOKIE_VALUE_PATTERNS = {
    "sessionid": r"\d+(?:%3A|:)[A-Za-z0-9_\-]+(?:%3A|:)\d+"
                 r"(?:(?:%3A|:)[A-Za-z0-9_\-]+)?",
    "csrftoken": r"[A-Za-z0-9]{16,64}",
    "ds_user_id": r"\d+",
    "ig_did": r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-"
              r"[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}",
    "ps_l": r"[01]", "ps_n": r"[01]", "ig_nrcb": r"[01]", "ig_cb": r"[01]",
    "wd": r"\d+x\d+",
    "dpr": r"\d+(?:\.\d+)?",
    "shbid": r"[0-9]+(?:%2C[0-9]+)+",
    "shbts": r"[0-9]+(?:%2C[0-9]+)+",
    "laravel_session": r"[A-Za-z0-9%+/=_\-]+",
    "XSRF-TOKEN": r"[A-Za-z0-9%+/=_\-]+",
    "remember_web": r"[A-Za-z0-9%+/=_\-|]+",
    "cf_clearance": r"[A-Za-z0-9._\-]+",
    "__cf_bm": r"[A-Za-z0-9._\-]+",
    "_cfuvid": r"[A-Za-z0-9._\-]+",
}


def _trim_cookie_value(name, raw):
    raw = raw.strip().strip(";").strip()
    if raw.endswith("END") and len(raw) > 12:
        raw = raw[:-3]
    pat = _COOKIE_VALUE_PATTERNS.get(name)
    if pat:
        m = re.match(pat, raw)
        if m:
            return m.group(0)
    # nilai umum: sampai spasi/titik-koma, buang sisa penanda domain
    raw = re.split(r"[\s;]", raw, maxsplit=1)[0]
    raw = re.sub(r"\.?(?:instagram\.com|pr\.social).*$", "", raw)
    return raw.strip("\"'")


def parse_cookie_text(text, known_names=()):
    """Baca cookie dari teks tempelan apa pun.

    Terima: Netscape rapi (tab), header satu baris (a=b; c=d), dan blob
    menyatu hasil paste ke CMD Windows (tab hilang, baris Netscape
    menempel jadi satu: .instagram.comTRUE/TRUE183...sessionid<VALUE>
    .instagram.comTRUE/...). Blob dibaca dengan mencari nama cookie
    yang dikenal lalu mengambil nilainya sampai penanda berikutnya.
    """
    jar = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t") if "\t" in line else line.split()
        if len(parts) >= 7 and "." in parts[0] and "=" not in parts[0]:
            jar.setdefault(parts[5], parts[6])
            continue
        for pair in line.split(";"):
            if "=" in pair:
                k, v = pair.split("=", 1)
                k, v = k.strip(), v.strip()
                if k and v and " " not in k:
                    jar.setdefault(k, v)
    if known_names:
        blob = text or ""
        for m in re.finditer(r"(remember_web_[A-Za-z0-9]+)[ \t=]+"
                             r"([A-Za-z0-9%+/=_\-|]+)", blob):
            jar.setdefault(m.group(1), m.group(2))
        events = []
        for name in known_names:
            # nilai boleh menempel langsung sesudah nama (blob CMD),
            # jadi tidak ada batas kata di belakang nama
            for m in re.finditer(r"(?<![A-Za-z_])" + re.escape(name), blob):
                events.append((m.start(), m.end(), name))
        # nama pendek yang jadi awalan nama panjang di posisi sama
        # (session vs sessionid, ds_user vs ds_user_id) dibuang
        events = [e for e in events if not any(
            o[0] == e[0] and o[1] > e[1] for o in events)]
        events.sort()
        domains = [m.start() for m in
                   re.finditer(r"\.?(?:instagram\.com|pr\.social)", blob)]
        for i, (pos, end_name, name) in enumerate(events):
            if name in jar:
                continue
            start = end_name
            while start < len(blob) and blob[start] in " \t=":
                start += 1
            ends = [len(blob)]
            if i + 1 < len(events):
                ends.append(events[i + 1][0])
            ends += [d for d in domains if d > start]
            for sep in (";", "\n", "\r", "\t", " "):
                j = blob.find(sep, start)
                if j != -1:
                    ends.append(j)
            value = _trim_cookie_value(name, blob[start:min(ends)])
            if value:
                jar[name] = value
    return jar


def load_cookies(path):
    """Baca cookie format header, Netscape, atau blob tempelan CMD."""
    if not os.path.isfile(path):
        sys.exit(f"File cookie tidak ada: {path}")
    text = open(path, encoding="utf-8").read().strip()
    jar = parse_cookie_text(text, IG_COOKIE_NAMES + PR_COOKIE_NAMES)
    if not jar:
        sys.exit(f"Tidak ada cookie terbaca dari {path}")
    return jar



ANDROID_UAS = [
    "Mozilla/5.0 (Linux; Android 13; SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.6099.230 Mobile Safari/537.36",
    "Mozilla/5.0 (Linux; Android 14; SM-A546E) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.6367.82 Mobile Safari/537.36",
    "Mozilla/5.0 (Linux; Android 13; 2211133C) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.6045.193 Mobile Safari/537.36",
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.6422.165 Mobile Safari/537.36",
    "Mozilla/5.0 (Linux; Android 12; Redmi Note 11 Pro 5G) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/118.0.5993.80 Mobile Safari/537.36",
]

def random_android_ua():
    try:
        from j4useragent import UserAgent
        ua = UserAgent().random
        if "Android" in ua:
            return ua
    except Exception:
        pass
    return random.choice(ANDROID_UAS)

def client_hints(ua):
    """Client Hints konsisten penuh dengan User-Agent: versi Chrome,
    platform, versi Android, dan model perangkat diambil dari UA
    yang sama. UA Chrome 120 tapi sec-ch-ua 124 = tanda bot."""
    m = re.search(r"Chrome/(\d+(?:\.\d+)*)", ua or "")
    if not m:
        return {}
    full = m.group(1)
    v = full.split(".")[0]
    mobile = "Mobile" in ua or "Android" in ua
    hints = {
        "sec-ch-ua": (f'"Chromium";v="{v}", "Google Chrome";v="{v}", '
                      '"Not-A.Brand";v="99"'),
        "sec-ch-ua-mobile": "?1" if mobile else "?0",
        "sec-ch-ua-full-version-list": (
            f'"Chromium";v="{full}", "Google Chrome";v="{full}", '
            '"Not-A.Brand";v="99.0.0.0"'),
    }
    if "Android" in ua:
        hints["sec-ch-ua-platform"] = '"Android"'
        am = re.search(r"Android (\d+(?:\.\d+)*)", ua)
        if am:
            hints["sec-ch-ua-platform-version"] = f'"{am.group(1)}.0"'
        mm = re.search(r"Android [^;]+;\s*([^)]+)\)", ua)
        if mm:
            hints["sec-ch-ua-model"] = f'"{mm.group(1).strip()}"'
        hints["sec-ch-ua-arch"] = '""'
        hints["sec-ch-ua-bitness"] = '"64"'
    elif "Windows" in ua:
        hints["sec-ch-ua-platform"] = '"Windows"'
    elif "Macintosh" in ua:
        hints["sec-ch-ua-platform"] = '"macOS"'
    return hints

_BROTLI_OK = None

def _accept_encoding(tls_mode=""):
    """Accept-Encoding yang benar-benar bisa di-decode sesi ini.
    Mengiklankan 'br' tanpa decoder brotli (requests polos di EXE)
    membuat server sesekali mengirim badan terkompresi yang tidak
    terbaca: status 200 tapi cab-data 'tidak ketemu' (client v17).
    curl_cffi men-decode sendiri, jadi 'br' aman di sana."""
    global _BROTLI_OK
    if "curl_cffi" in str(tls_mode or ""):
        return "gzip, deflate, br"
    if _BROTLI_OK is None:
        try:
            import brotli  # noqa: F401
            _BROTLI_OK = True
        except Exception:
            _BROTLI_OK = False
    return "gzip, deflate, br" if _BROTLI_OK else "gzip, deflate"

def _ordered_browser_headers(ua, referer, fingerprint=None,
                             tls_mode=""):
    """Header dengan urutan seperti Chrome Android asli: Client
    Hints dulu, lalu User-Agent, Accept, Referer, encoding,
    bahasa. requests/urllib3 mengirim header mengikuti urutan
    dict ini; urutan acak khas library Python adalah tanda bot."""
    fp = fingerprint or {}
    hints = client_hints(ua)
    headers = {}
    for k in ("sec-ch-ua", "sec-ch-ua-full-version-list",
              "sec-ch-ua-mobile", "sec-ch-ua-model",
              "sec-ch-ua-platform", "sec-ch-ua-platform-version",
              "sec-ch-ua-arch", "sec-ch-ua-bitness"):
        if k in hints:
            headers[k] = hints[k]
    headers["User-Agent"] = ua
    headers["Accept"] = ("text/html,application/xhtml+xml,"
                         "application/xml;q=0.9,image/avif,image/webp,"
                         "image/apng,*/*;q=0.8")
    if referer:
        headers["Referer"] = referer
    headers["Accept-Encoding"] = _accept_encoding(tls_mode)
    headers["Accept-Language"] = fp.get(
        "accept_language", "id-ID,id;q=0.9,en;q=0.8")
    return headers

def _cookie_items(session):
    """Isi cookie jar sebagai dict, untuk requests maupun
    curl_cffi (API jar-nya beda)."""
    jar = getattr(session, "cookies", None)
    if jar is None:
        return {}
    if isinstance(jar, dict):
        return {k: v for k, v in jar.items() if v}
    get_dict = getattr(jar, "get_dict", None)
    if callable(get_dict):
        try:
            return {k: v for k, v in get_dict().items() if v}
        except Exception:
            pass
    out = {}
    try:
        for c in jar:
            name = getattr(c, "name", None)
            value = getattr(c, "value", None)
            if name and value:
                out[name] = value
    except Exception:
        pass
    return out

def _make_session(fingerprint=None):
    """Sesi HTTP. Fingerprint NYALA + curl_cffi tersedia =
    TLS impersonation Chrome (JA3/JA4 + HTTP2 seperti browser).
    Tidak tersedia/gagal = requests biasa. Tidak pernah crash
    hanya karena library opsional ini absen."""
    if fingerprint:
        try:
            from curl_cffi import requests as _cffi_requests
            target = fingerprint.get("impersonate") or "chrome120"
            try:
                s = _cffi_requests.Session(impersonate=target)
            except Exception:
                s = _cffi_requests.Session(impersonate="chrome120")
                target = "chrome120"
            s._tls_mode = f"curl_cffi {target}"
            return s
        except Exception:
            pass
    s = requests.Session()
    s._tls_mode = "requests"
    return s

def session_with(cookies, referer, ua=None, fingerprint=None):
    ua = ua or (fingerprint or {}).get("user_agent") or UA
    s = _make_session(fingerprint)
    if fingerprint:
        headers = _ordered_browser_headers(ua, referer, fingerprint,
                                           tls_mode=getattr(s, "_tls_mode", ""))
        try:
            s.headers.clear()
        except Exception:
            pass
        s.headers.update(headers)
    else:
        headers = {"User-Agent": ua, "Referer": referer,
                   "Accept": ("text/html,application/xhtml+xml,"
                              "application/xml;q=0.9,*/*;q=0.8"),
                   "Accept-Language": "id-ID,id;q=0.9,en;q=0.8",
                   "Accept-Encoding": _accept_encoding(
                       getattr(s, "_tls_mode", ""))}
        headers.update(client_hints(ua))
        s.headers.update(headers)
    for k, v in cookies.items():
        try:
            s.cookies.set(k, v)
        except Exception:
            try:
                s.cookies.update({k: v})
            except Exception:
                pass
    s._fingerprint = fingerprint
    return s

def pr_desktop_ua(ua):
    """User-Agent desktop untuk pr.social. Di browser client
    pr.social dibuka dari Chrome Windows, sedangkan bot selama
    ini memakai UA Android (buat Instagram) ke pr.social:
    UA mobile + TLS library Python dari IP Windows adalah
    kombinasi yang gampang kena halaman anti-bot sesekali
    (200 tanpa cab-data). Versi Chrome disamakan dengan UA IG
    akun supaya tetap konsisten, platformnya desktop."""
    m = re.search(r"Chrome/(\d+(?:\.\d+)*)", ua or "")
    ver = m.group(1) if m else "124.0.6367.82"
    return ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            f"Chrome/{ver} Safari/537.36")

def pr_session(cookies, ua, fingerprint=None):
    """Sesi pr.social seperti browser desktop client: UA Windows,
    Client Hints Windows, tanpa Referer diri sendiri pada
    navigasi pertama. Fingerprint Android tetap hanya untuk IG."""
    dua = pr_desktop_ua(ua)
    s = _make_session(fingerprint)
    headers = _ordered_browser_headers(
        dua, "", None, tls_mode=getattr(s, "_tls_mode", ""))
    try:
        s.headers.clear()
    except Exception:
        pass
    s.headers.update(headers)
    for k, v in cookies.items():
        try:
            s.cookies.set(k, v)
        except Exception:
            try:
                s.cookies.update({k: v})
            except Exception:
                pass
    s._fingerprint = fingerprint
    s._pr_ua = dua
    s._warmed_up = False
    return s

def pr_warm_up(pr):
    """Buka homepage dulu seperti orang mengetik alamat lalu
    klik menu Tugas: cookie yang diset server (sesi/CSRF/
    Cloudflare) masuk jar, lalu /tasks diminta dengan Referer
    homepage dan sec-fetch-site same-origin. Sekali per sesi.
    Gagal warm-up tidak menghentikan run, /tasks tetap dicoba
    dan diagnostiknya yang menentukan."""
    if getattr(pr, "_warmed_up", False):
        return
    pr._warmed_up = True
    headers = dict(_TASK_PAGE_HEADERS)
    headers["sec-fetch-site"] = "none"
    headers.pop("Referer", None)
    try:
        r = pr.get("https://pr.social/", timeout=30, headers=headers)
        text = response_body_text(r)
        log(f"Warm-up pr.social: HTTP {r.status_code} "
            f"judul={page_title(text)!r} "
            f"tanda-login={','.join(login_page_signs(text, getattr(r, 'url', ''))) or '-'} "
            f"tanda-challenge={','.join(challenge_page_signs(text)) or '-'}")
    except Exception as e:
        log(f"Warm-up pr.social gagal: {type(e).__name__}: {e}. "
            "Lanjut ambil daftar task.")
    time.sleep(random.uniform(1, 2))

def pr_post(pr, url, body=None):
    """POST /api/tasks/... seperti ask() di JS halaman task:
    XHR JSON, X-XSRF-TOKEN dari cookie XSRF-TOKEN (di-decode),
    Referer halaman task, sec-fetch empty/cors/same-origin.
    Selama ini bot POST tanpa header itu; start memang pernah
    berhasil, tapi bentuknya tidak sama dengan browser."""
    import urllib.parse as _up
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "X-Requested-With": "XMLHttpRequest",
        "Referer": "https://pr.social/tasks",
        "Origin": "https://pr.social",
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "same-origin",
    }
    xsrf = _cookie_items(pr).get("XSRF-TOKEN")
    if xsrf:
        headers["X-XSRF-TOKEN"] = _up.unquote(xsrf)
    return pr.post(url, json=body or {}, timeout=30, headers=headers)

def ensure_user_agent(cfg):
    """Satu akun satu User-Agent konsisten. UA yang sudah tersimpan
    di config dipakai terus; belum ada = buat sekali lalu simpan
    per akun (config "user_agents"), tidak diacak ulang tiap run.
    Ganti UA di tengah sesi akun yang sama adalah pola bot."""
    cfg = cfg if isinstance(cfg, dict) else {}
    acct = str(cfg.get("ig_username") or cfg.get("_account_key") or "_default")
    profile = cfg.get("_account_profile") or {}
    if profile.get("user_agent"):
        cfg["user_agent"] = profile["user_agent"]
        return profile["user_agent"]
    per_acct = cfg.get("user_agents")
    if isinstance(per_acct, dict) and per_acct.get(acct):
        return per_acct[acct]
    on_disk0 = load_config()
    saved = (on_disk0.get("user_agents") or {}).get(acct)
    if saved:
        cfg.setdefault("user_agents", {})[acct] = saved
        cfg["user_agent"] = saved
        return saved
    if cfg.get("user_agent"):
        ua = cfg["user_agent"]
    else:
        ua = random_android_ua()
    cfg.setdefault("user_agents", {})[acct] = ua
    cfg["user_agent"] = ua
    try:
        on_disk = load_config()
        profiles = ensure_accounts(on_disk)
        for prof in profiles:
            if _profile_key(prof).lower() == _account_slug(acct).lower():
                prof["user_agent"] = ua
        on_disk["accounts"] = profiles
        on_disk.setdefault("user_agents", {})[acct] = ua
        active = find_account(on_disk)
        if active and _profile_key(active).lower() == _account_slug(acct).lower():
            on_disk["user_agent"] = ua
        save_config(on_disk)
        log(f"User-Agent akun {acct} disimpan di config, "
            "dipakai konsisten tiap run.")
    except Exception:
        pass  # gagal simpan bukan alasan crash; UA run ini tetap sama
    return ua


# ---------- Fingerprint per akun (menu 10, default MATI) ----------
# NYALA: satu akun satu profil sidik jari tetap (User-Agent, Client
# Hints, model/platform, bahasa, zona waktu) yang realistis dan
# berbeda antar akun di mesin yang sama, urutan header seperti
# Chrome Android, TLS impersonation via curl_cffi bila tersedia.
# MATI (default): perilaku lama persis.
# RISIKO: ini hanya mengurangi kemiripan sidik jari antar akun.
# BUKAN jaminan anti-banned. Instagram tetap melihat pola perilaku
# (volume, jeda, urutan aksi) dan alamat IP; akun tetap bisa kena
# pembatasan/checkpoint/429. Nyalakan hanya dengan sadar risiko itu.
FINGERPRINT_RISK = (
    "RISIKO FINGERPRINT: fitur ini hanya mengurangi kemiripan "
    "sidik jari antar akun di mesin yang sama. Ini BUKAN jaminan "
    "anti-banned. Instagram tetap melihat pola perilaku (volume, "
    "jeda, urutan aksi) dan alamat IP kamu; akun tetap bisa kena "
    "pembatasan, checkpoint, atau HTTP 429. Default-nya MATI; "
    "nyalakan hanya kalau paham risikonya.")

# Perangkat Android + versi Chrome yang realistis dan saling cocok.
# Chrome dibatasi <=131 supaya target impersonate curl_cffi ada.
_FP_DEVICES = [
    ("SM-S918B", "13", "120.0.6099.230"),
    ("SM-A546E", "14", "124.0.6367.82"),
    ("SM-S928B", "14", "131.0.6778.135"),
    ("SM-A356E", "14", "128.0.6613.88"),
    ("Pixel 8", "14", "125.0.6422.165"),
    ("Pixel 7a", "13", "119.0.6045.193"),
    ("2211133C", "13", "119.0.6045.193"),
    ("Redmi Note 11 Pro 5G", "12", "118.0.5993.80"),
    ("23049RAD8C", "13", "122.0.6261.64"),
    ("CPH2557", "14", "126.0.6478.122"),
    ("V2312", "14", "127.0.6533.103"),
    ("XQ-DQ72", "13", "121.0.6167.164"),
]
_FP_LANGUAGES = [
    ("id-ID", "id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7"),
    ("id-ID", "id-ID,id;q=0.9,en;q=0.8"),
    ("id", "id,id-ID;q=0.9,en-US;q=0.8,en;q=0.7"),
    ("en-US", "en-US,en;q=0.9,id;q=0.8"),
]
# Zona waktu disimpan di profil supaya konsisten per akun.
# Chrome asli TIDAK mengirim header zona waktu, jadi bot juga
# tidak mengirim header nonstandar (itu justru tanda bot).
_FP_TIMEZONES = ["Asia/Jakarta", "Asia/Jakarta", "Asia/Makassar"]
# Target impersonate curl_cffi yang dikenal, dari tua ke baru.
_FP_IMPERSONATE = [99, 100, 101, 104, 107, 110, 116, 119, 120,
                   123, 124, 131]

def _impersonate_target(chrome_full):
    try:
        major = int(str(chrome_full).split(".")[0])
    except (TypeError, ValueError):
        return "chrome120"
    ok = [v for v in _FP_IMPERSONATE if v <= major]
    return f"chrome{ok[-1]}" if ok else "chrome120"

def _ua_parts(ua):
    """Model, versi Android, versi Chrome dari User-Agent."""
    chrome = re.search(r"Chrome/(\d+(?:\.\d+)*)", ua or "")
    android = re.search(r"Android (\d+(?:\.\d+)*)", ua or "")
    model = re.search(r"Android [^;]+;\s*([^)]+)\)", ua or "")
    return (model.group(1).strip() if model else "",
            android.group(1) if android else "",
            chrome.group(1) if chrome else "")

def fingerprint_enabled(cfg=None):
    """Default MATI. Hanya nyala bila config eksplisit menyalakan
    ("fingerprint_enabled": true atau "fingerprint": {"enabled":
    true}), global atau override per akun."""
    cfg = cfg or {}
    if "fingerprint_enabled" in cfg:
        return _as_bool(cfg.get("fingerprint_enabled"), False)
    raw = cfg.get("fingerprint")
    if isinstance(raw, dict) and "enabled" in raw:
        return _as_bool(raw.get("enabled"), False)
    return False

def generate_fingerprint(account_key, existing_ua="", taken=()):
    """Profil sidik jari satu akun. Deterministik dari kunci akun
    + device ID (config hilang pun profil yang sama terbentuk
    lagi), berbeda antar akun, dan menghindari kombinasi
    UA+bahasa yang sudah dipakai akun lain di mesin ini.
    UA lama akun dipertahankan bila ada: ganti perangkat di
    tengah riwayat akun justru mencolok."""
    import hashlib
    taken = set(taken or ())
    salt = 0
    while True:
        seed = hashlib.sha256(
            f"{account_key}|{device_id()}|{salt}".encode()
        ).hexdigest()
        rng = random.Random(int(seed[:16], 16))
        lang, accept_lang = _FP_LANGUAGES[
            rng.randrange(len(_FP_LANGUAGES))]
        tz = _FP_TIMEZONES[rng.randrange(len(_FP_TIMEZONES))]
        if existing_ua and "Chrome/" in existing_ua:
            ua = existing_ua
            model, android, chrome = _ua_parts(ua)
            platform = "Android" if "Android" in ua else ""
        else:
            model, android, chrome = _FP_DEVICES[
                rng.randrange(len(_FP_DEVICES))]
            ua = (f"Mozilla/5.0 (Linux; Android {android}; {model}) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  f"Chrome/{chrome} Mobile Safari/537.36")
            platform = "Android"
        combo = (ua, accept_lang)
        # Akun tanpa UA lama wajib beda perangkat dari akun lain.
        # UA lama yang sama di dua akun tidak bisa dihindari tanpa
        # ganti perangkat; bedakan lewat bahasa/zona waktu saja.
        ua_taken = any(ua == t[0] for t in taken)
        if salt > 20 or (combo not in taken
                         and (existing_ua or not ua_taken)):
            break
        salt += 1
    return {
        "user_agent": ua,
        "model": model,
        "platform": platform,
        "platform_version": android,
        "chrome_version": chrome,
        "language": lang,
        "accept_language": accept_lang,
        "timezone": tz,
        "impersonate": _impersonate_target(chrome),
    }

def _valid_fingerprint(fp):
    return (isinstance(fp, dict)
            and bool(fp.get("user_agent"))
            and "Chrome/" in str(fp.get("user_agent")))

def ensure_fingerprint(cfg):
    """Profil fingerprint akun ini bila fitur NYALA, else None.
    Profil dibuat sekali lalu tersimpan di config.json (per akun
    di "accounts" + cermin "fingerprints"), dipakai tetap tiap
    run. Sekalian jadikan UA profil sebagai UA akun."""
    if not fingerprint_enabled(cfg):
        cfg["_fingerprint"] = None
        return None
    acct = str(cfg.get("_account_key") or cfg.get("ig_username")
               or "_default")
    profile = cfg.get("_account_profile") or {}
    fp = profile.get("fingerprint") or cfg.get("fingerprint")
    if not _valid_fingerprint(fp):
        on_disk = load_config()
        disk_profiles = ensure_accounts(on_disk)
        disk_prof = find_account(on_disk, acct) or {}
        fp = disk_prof.get("fingerprint") or (
            on_disk.get("fingerprints") or {}).get(acct)
        if not _valid_fingerprint(fp):
            taken = []
            for p in disk_profiles:
                other = p.get("fingerprint") or {}
                if _profile_key(p).lower() != acct.lower() \
                        and _valid_fingerprint(other):
                    taken.append((other.get("user_agent"),
                                  other.get("accept_language")))
            # UA lama hanya milik akun ini: dari profilnya atau
            # user_agents[username]. cfg["user_agent"] adalah
            # cermin akun aktif, jangan wariskan ke akun lain.
            existing_ua = (profile.get("user_agent")
                           or (cfg.get("user_agents") or {}).get(
                               cfg.get("ig_username") or "")
                           or (cfg.get("user_agent")
                               if not profile else "")
                           or "")
            fp = generate_fingerprint(acct, existing_ua, taken)
        # Simpan: profil akun + cermin per akun + UA akun.
        for p in disk_profiles:
            if _profile_key(p).lower() == acct.lower():
                p["fingerprint"] = fp
                p["user_agent"] = fp["user_agent"]
        on_disk["accounts"] = disk_profiles
        on_disk.setdefault("fingerprints", {})[acct] = fp
        on_disk.setdefault("user_agents", {})[
            cfg.get("ig_username") or acct] = fp["user_agent"]
        active = find_account(on_disk)
        if active and _profile_key(active).lower() == acct.lower():
            on_disk["user_agent"] = fp["user_agent"]
        try:
            save_config(on_disk)
            log(f"Profil fingerprint akun {acct} tersimpan di "
                "config, dipakai tetap tiap run.")
        except OSError:
            pass  # gagal simpan bukan alasan crash
    cfg["_fingerprint"] = fp
    cfg["fingerprint"] = fp
    cfg["user_agent"] = fp["user_agent"]
    return fp

def fingerprint_summary(cfg=None):
    cfg = cfg or {}
    if not fingerprint_enabled(cfg):
        return "MATI (default)"
    fp = cfg.get("_fingerprint") or cfg.get("fingerprint")
    if _valid_fingerprint(fp):
        return (f"NYALA ({fp.get('model') or '-'}, "
                f"Chrome {str(fp.get('chrome_version') or '-').split('.')[0]}, "
                f"{fp.get('language') or '-'}, "
                f"{fp.get('timezone') or '-'})")
    return "NYALA (profil dibuat saat run pertama)"

def fingerprint_menu():
    """Menu 10: nyala/matikan fingerprint per akun. Default MATI,
    tulisan risiko selalu tampil sebelum user memutuskan."""
    cfg = load_config()
    effective = resolve_account_config(cfg)
    now = fingerprint_enabled(effective)
    print()
    print(_ansi("bold", _ansi("yellow",
                "=== Fingerprint anti-banned ===")))
    print(_ansi("bold", _ansi("yellow", FINGERPRINT_RISK)))
    print("Saat NYALA: satu akun satu profil sidik jari tetap "
          "(User-Agent, Client Hints, model/platform, bahasa, "
          "zona waktu), berbeda antar akun di mesin yang sama, "
          "urutan header seperti Chrome Android, dan TLS "
          "impersonation (curl_cffi) bila library-nya tersedia "
          "di EXE; bila tidak, requests biasa.")
    print("Saat MATI: perilaku bot seperti sebelumnya.")
    print(f"Sekarang: {fingerprint_summary(effective)}")
    raw = input("Ketik on untuk menyalakan, off untuk mematikan, "
                "Enter = tetap: ").strip().lower()
    if raw in ("on", "nyala", "1"):
        cfg["fingerprint_enabled"] = True
    elif raw in ("off", "mati", "0"):
        cfg["fingerprint_enabled"] = False
    else:
        print("Tidak berubah.")
        return now
    try:
        save_config(cfg)
    except OSError as e:
        print(_ansi("red", f"Gagal simpan config.json: {e}"))
        return now
    if cfg["fingerprint_enabled"]:
        # Buat profil akun aktif sekarang supaya konsisten sejak
        # run pertama, bukan berubah-ubah.
        eff = resolve_account_config(load_config())
        fp = ensure_fingerprint(eff)
        print(_ansi("green", "Fingerprint NYALA: "
                    + fingerprint_summary(eff)))
        if fp:
            print(f"Profil akun aktif: {fp.get('model')}, "
                  f"Android {fp.get('platform_version')}, "
                  f"Chrome {fp.get('chrome_version')}, "
                  f"bahasa {fp.get('language')}, "
                  f"zona waktu {fp.get('timezone')}, "
                  f"TLS {fp.get('impersonate')} (bila curl_cffi ada).")
        print(_ansi("bold", _ansi("yellow", FINGERPRINT_RISK)))
    else:
        print(_ansi("green", "Fingerprint MATI. Perilaku bot "
                    "kembali seperti sebelumnya; profil tersimpan "
                    "tidak dipakai."))
    return cfg["fingerprint_enabled"]


class Shield(Exception):
    """Instagram memberi sinyal berhenti keras:
    feedback_required/checkpoint/challenge/action blocked/spam.
    Ini berhenti total, bukan cooldown. Profil target 404 BUKAN
    shield (lihat TargetNotFound)."""
    def __init__(self, msg, stage=None, status=None, body=""):
        super().__init__(clean_one_line(msg, 160))
        self.stage = stage
        self.status = status
        # body selalu ringkasan satu baris, tidak pernah HTML mentah.
        self.body = clean_one_line(body, 200)

class SessionDead(Exception):
    """Cookie IG mati / belum login, terbukti dari cek akun sendiri
    (current_user), bukan dari satu target. Berhenti total dengan
    alasan jelas; user harus export cookie baru."""
    def __init__(self, msg, stage=None, status=None, body=""):
        super().__init__(clean_one_line(msg, 200))
        self.stage = stage
        self.status = status
        self.body = clean_one_line(body, 200)

class IgTaskFailed(Exception):
    """Kegagalan biasa satu task (target hilang, media dihapus,
    respons tidak dikenal): catat gagal, cancel, lanjut task
    berikutnya. Bukan shield, bukan berhenti total."""
    def __init__(self, msg, stage=None, status=None, body=""):
        super().__init__(clean_one_line(msg, 200))
        self.stage = stage
        self.status = status
        self.body = clean_one_line(body, 200)

class TargetNotFound(IgTaskFailed):
    """Profil/media target tidak ditemukan (404) padahal sesi akun
    sendiri masih hidup. Task gagal biasa, lanjut berikutnya."""

class RateLimited(Shield):
    """HTTP 429: hormati Retry-After, cooldown panjang. Sekali =
    istirahat lalu lanjut hati-hati; berulang = berhenti total."""
    def __init__(self, retry_after=None, stage=None, body=""):
        msg = "HTTP 429 rate-limit"
        if retry_after:
            msg += f" retry-after={retry_after} dtk"
        super().__init__(msg, stage=stage, status=429, body=body)
        self.retry_after = retry_after

def parse_retry_after(r):
    """Retry-After: detik atau tanggal HTTP. None bila tidak ada."""
    raw = (r.headers.get("Retry-After") or "").strip()
    if not raw:
        return None
    if raw.isdigit():
        return int(raw)
    try:
        from email.utils import parsedate_to_datetime
        dt = parsedate_to_datetime(raw)
        return max(0, int(dt.timestamp() - time.time()))
    except Exception:
        return None


class Instagram:
    """Sesi IG satu akun: UA tetap, header konsisten dengan UA,
    x-ig-www-claim dan csrftoken disinkronkan dari tiap respons,
    urutan manusiawi (buka profil -> jeda -> aksi), request
    seperlunya (uid di-cache, tidak polling profil)."""

    def __init__(self, cookies, ua=None, fingerprint=None):
        self.fingerprint = fingerprint
        self.ua = ua or (fingerprint or {}).get("user_agent") or UA
        self.s = session_with(cookies, "https://www.instagram.com/",
                              self.ua, fingerprint=fingerprint)
        self.csrf = cookies.get("csrftoken", "")
        self.user_id = cookies.get("ds_user_id", "")
        self.www_claim = "0"
        self.last_uid = None
        self._uid_cache = {}
        # Diagnostik buat log: status + potongan respons terakhir.
        self.last_status = None
        self.last_body = ""
        self.last_stage = None
        self.consecutive_429 = 0

    def _headers(self, referer=None, post=False):
        if self.fingerprint:
            # Urutan seperti XHR Chrome Android: Client Hints,
            # header IG, lalu fetch metadata. Bahasa dari profil.
            h = {}
            hints = client_hints(self.ua)
            for k in ("sec-ch-ua", "sec-ch-ua-full-version-list",
                      "sec-ch-ua-mobile", "sec-ch-ua-model",
                      "sec-ch-ua-platform",
                      "sec-ch-ua-platform-version",
                      "sec-ch-ua-arch", "sec-ch-ua-bitness"):
                if k in hints:
                    h[k] = hints[k]
            h["X-CSRFToken"] = self.csrf
            h["X-IG-App-ID"] = "936619743392459"
            h["X-IG-WWW-Claim"] = self.www_claim
            h["X-Requested-With"] = "XMLHttpRequest"
            h["User-Agent"] = self.ua
            h["Accept"] = "*/*"
            if referer:
                h["Referer"] = referer
            h["Accept-Encoding"] = _accept_encoding(
                getattr(self.s, "_tls_mode", ""))
            h["Accept-Language"] = self.fingerprint.get(
                "accept_language", "id-ID,id;q=0.9,en;q=0.8")
            h["sec-fetch-dest"] = "empty"
            h["sec-fetch-mode"] = "cors"
            h["sec-fetch-site"] = "same-origin"
            if post:
                h["Origin"] = "https://www.instagram.com"
                h["Content-Type"] = \
                    "application/x-www-form-urlencoded"
            return h
        h = {
            "Accept": "*/*",
            "X-CSRFToken": self.csrf,
            "X-IG-App-ID": "936619743392459",
            "X-IG-WWW-Claim": self.www_claim,
            "X-Requested-With": "XMLHttpRequest",
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
        }
        h.update(client_hints(self.ua))
        if referer:
            h["Referer"] = referer
        if post:
            h["Origin"] = "https://www.instagram.com"
            h["Content-Type"] = "application/x-www-form-urlencoded"
        return h

    def _sync_from_response(self, r):
        """www-claim dan csrftoken terbaru dari respons dipakai
        request berikutnya, seperti browser asli."""
        claim = r.headers.get("x-ig-set-www-claim")
        if claim:
            self.www_claim = claim
        csrf = _cookie_items(self.s).get("csrftoken")
        if csrf:
            self.csrf = csrf
        self.last_status = r.status_code
        self.last_body = summarize_response(r.status_code, r.text,
                                            r.headers)

    def _request(self, method, url, stage, referer=None, **kw):
        self.last_stage = stage
        kw.setdefault("timeout", 30)
        kw["headers"] = self._headers(referer=referer,
                                      post=(method == "POST"))
        r = self.s.request(method, url, **kw)
        self._sync_from_response(r)
        return self._guard(r, stage)

    def _guard(self, r, stage=None):
        """Shield hanya sinyal keras Instagram yang sebenarnya:
        feedback/checkpoint/challenge/action blocked/spam dari badan
        JSON, atau redirect ke halaman challenge/checkpoint.
        Kata-kata itu di dalam HTML biasa tidak dihitung (halaman
        404 not-logged-in client v16 sempat memicu shield palsu),
        dan 404 target ditangani pemanggil sebagai gagal biasa."""
        summary = summarize_response(r.status_code, r.text, r.headers)
        if r.status_code == 429:
            self.consecutive_429 += 1
            raise RateLimited(parse_retry_after(r), stage=stage,
                              body=summary)
        url = str(getattr(r, "url", "") or "")
        if "/challenge/" in url or "/checkpoint/" in url:
            raise Shield("challenge/checkpoint Instagram",
                         stage=stage, status=r.status_code, body=summary)
        body = (r.text or "")[:4000]
        head = body.lstrip()[:64].lower()
        if not head.startswith(("<!doctype", "<html")):
            m = re.search(
                r'"(feedback_required|checkpoint_required|'
                r'challenge_required|spam)"\s*:\s*true', body)
            if m:
                raise Shield(m.group(1), stage=stage,
                             status=r.status_code, body=summary)
            if re.search(r"action[ _]blocked", body, re.I):
                raise Shield("action blocked", stage=stage,
                             status=r.status_code, body=summary)
        if r.status_code == 200:
            self.consecutive_429 = 0
        return r

    def _session_alive(self):
        """Buktikan cookie masih hidup lewat akun sendiri
        (current_user). True = sesi hidup, False = cookie mati.
        Hasil hidup di-cache 5 menit supaya target 404 beruntun
        tidak membakar request cek berulang. 429/shield dari cek
        ini diteruskan apa adanya."""
        now = time.time()
        if now - getattr(self, "_alive_checked_at", 0) < 300:
            return True
        r = self.s.request(
            "GET",
            "https://www.instagram.com/api/v1/accounts/current_user/",
            headers=self._headers(referer="https://www.instagram.com/"),
            timeout=30)
        self._sync_from_response(r)
        self._guard(r, "cek-sesi")
        alive = False
        if r.status_code == 200:
            try:
                user = r.json().get("user") or {}
                alive = bool(user.get("username") or user.get("pk")
                             or user.get("id"))
            except ValueError:
                alive = False
        if alive:
            self._alive_checked_at = now
        return alive

    def _raise_for_dead_session_or(self, exc):
        """404/not-logged-in pada target belum tentu cookie mati:
        Instagram menyajikan halaman not-logged-in juga untuk
        profil yang tidak ada. Cek akun sendiri dulu; sesi hidup
        = kegagalan task biasa (exc), sesi mati = SessionDead."""
        if self._session_alive():
            raise exc
        raise SessionDead(
            "cookie IG mati/belum login (cek akun sendiri gagal), "
            "export cookie baru lalu setup ulang",
            stage=exc.stage, status=exc.status, body=exc.body)

    def sync_cookies(self, path):
        jar = _cookie_items(self.s)
        if "sessionid" in jar:
            with open(path, "w", encoding="utf-8") as f:
                f.write("; ".join(f"{k}={v}" for k, v in jar.items()) + "\n")
            os.chmod(path, 0o600)

    def check(self, username=None):
        # Satu request saja. Dulu GET homepage + current_user +
        # profil = tiga request beruntun tanpa jeda, pola bot.
        r = self._request(
            "GET",
            "https://www.instagram.com/api/v1/accounts/current_user/",
            stage="check",
            referer="https://www.instagram.com/")
        if r.status_code == 200:
            try:
                name = r.json().get("user", {}).get("username")
                if name:
                    return name
            except ValueError:
                pass
        first = ("current_user "
                 + summarize_response(r.status_code, r.text, r.headers))
        if r.status_code in (401, 403) or "not-logged-in" in (r.text or ""):
            # Cek akun sendiri gagal login = cookie mati, bukan
            # target hilang. Alasan jelas, tanpa HTML mentah.
            return ("GAGAL cookie IG mati/belum login "
                    f"({first}), export cookie baru")
        if username:
            r2 = self._request(
                "GET",
                "https://www.instagram.com/api/v1/users/web_profile_info/",
                stage="check-profil", params={"username": username},
                referer=f"https://www.instagram.com/{username}/")
            if r2.status_code == 200:
                try:
                    u = r2.json()["data"]["user"]
                    return f"{u['username']} (via profil, {first})"
                except (ValueError, KeyError, TypeError):
                    pass
            return (f"GAGAL {first} | profil "
                    + summarize_response(r2.status_code, r2.text,
                                         r2.headers))
        return f"GAGAL {first}"

    def user_id_of(self, username):
        if username in self._uid_cache:
            return self._uid_cache[username]
        r = self._request(
            "GET",
            "https://www.instagram.com/api/v1/users/web_profile_info/",
            stage="buka-profil", params={"username": username},
            referer=f"https://www.instagram.com/{username}/")
        try:
            uid = r.json()["data"]["user"]["id"]
        except (ValueError, KeyError, TypeError):
            uid = None
        if not uid:
            # Profil 404/tidak ditemukan BUKAN shield: task gagal
            # biasa, cancel, lanjut berikutnya. Kecuali cek akun
            # sendiri membuktikan cookie mati (SessionDead).
            summary = summarize_response(r.status_code, r.text,
                                         r.headers)
            if r.status_code == 404:
                exc = TargetNotFound(
                    f"profil @{username} tidak ditemukan ({summary})",
                    stage="buka-profil", status=r.status_code,
                    body=summary)
            elif r.status_code in (401, 403) or \
                    "not-logged-in" in (r.text or ""):
                exc = IgTaskFailed(
                    f"profil @{username} ditolak ({summary})",
                    stage="buka-profil", status=r.status_code,
                    body=summary)
            else:
                raise IgTaskFailed(
                    f"profil @{username} gagal dibaca ({summary})",
                    stage="buka-profil", status=r.status_code,
                    body=summary)
            self._raise_for_dead_session_or(exc)
        self._uid_cache[username] = uid
        return uid

    def _action_result(self, r, stage, what):
        """Hasil aksi POST: 200 = True. Target/media 404 = gagal
        biasa lanjut berikutnya; 401/not-logged-in dibuktikan dulu
        lewat cek akun sendiri sebelum dinyatakan cookie mati.
        Kegagalan lain tetap False seperti sebelumnya."""
        if r.status_code == 200:
            return True
        summary = summarize_response(r.status_code, r.text, r.headers)
        if r.status_code == 404:
            self._raise_for_dead_session_or(TargetNotFound(
                f"{what} tidak ditemukan ({summary})",
                stage=stage, status=r.status_code, body=summary))
        if r.status_code in (401, 403) or \
                "not-logged-in" in (r.text or ""):
            self._raise_for_dead_session_or(IgTaskFailed(
                f"{what} ditolak ({summary})",
                stage=stage, status=r.status_code, body=summary))
        return False

    def follow(self, username):
        # Urutan manusiawi: buka profil dulu, jeda acak seperti
        # membaca profil, baru klik follow. Sesudah follow tidak
        # ada request IG lain langsung (check pr.social menunggu
        # jeda aksi di pemanggil).
        uid = self.user_id_of(username)
        self.last_uid = uid
        countdown(profile_pause(), "Lihat profil sebelum follow")
        r = self._request(
            "POST",
            f"https://www.instagram.com/api/v1/friendships/create/{uid}/",
            stage="follow",
            referer=f"https://www.instagram.com/{username}/",
            data={"container_module": "profile",
                  "nav_chain": "PolarisProfileRoot:profilePage:1:via_cold_start",
                  "user_id": str(uid)})
        return self._action_result(r, "follow", f"profil @{username}")

    def like(self, media_id, code=None):
        referer = (f"https://www.instagram.com/p/{code}/" if code
                   else "https://www.instagram.com/")
        countdown(profile_pause(), "Lihat postingan sebelum like")
        r = self._request(
            "POST",
            f"https://www.instagram.com/api/v1/media/{media_id}/like/",
            stage="like", referer=referer, data={})
        return self._action_result(r, "like", "media target")

    def comment(self, media_id, text, code=None):
        referer = (f"https://www.instagram.com/p/{code}/" if code
                   else "https://www.instagram.com/")
        countdown(profile_pause(), "Lihat postingan sebelum komentar")
        r = self._request(
            "POST",
            f"https://www.instagram.com/api/v1/media/{media_id}/comment/",
            stage="comment", referer=referer,
            data={"comment_text": text})
        return self._action_result(r, "comment", "media target")


class PrSocial:
    """Klien cookie pr.social. Endpoint task diisi dari hasil pemetaan
    dashboard (config.json -> prsocial_endpoints)."""

    def __init__(self, cookies, endpoints, ua=None, fingerprint=None):
        self.s = session_with(cookies, "https://pr.social/dashboard",
                              ua, fingerprint=fingerprint)
        self.ep = endpoints

    def check(self):
        r = self.s.get("https://pr.social/dashboard", timeout=30)
        if "hiroki_akihiko" in r.text or "/logout" in r.text:
            m = re.search(r"\$(\d+\.\d{4})", r.text)
            return m.group(1) if m else "login ok"
        return None

    def tasks(self):
        url = self.ep.get("tasks")
        if not url:
            raise RuntimeError("endpoint tasks belum diisi di config.json")
        r = self.s.get(url, timeout=30)
        r.raise_for_status()
        return r.json()

    def report(self, task_id):
        url = self.ep.get("report")
        if not url:
            raise RuntimeError("endpoint report belum diisi di config.json")
        r = self.s.post(url, json={"task_id": task_id}, timeout=30)
        return r.status_code == 200


class PrSocialAPI:
    """API resmi operator-bot: api.pr.social/api/v1 (token prsa_...).
    Token hanya dibaca dari config.json lokal, tidak pernah dicetak."""

    BASE = "https://api.pr.social/api/v1"

    def __init__(self, token, ua=None, fingerprint=None):
        self.token = token
        if fingerprint:
            self.s = session_with(
                {}, "https://pr.social/dashboard",
                ua or fingerprint.get("user_agent"),
                fingerprint=fingerprint)
        else:
            self.s = requests.Session()
            self.s.headers.update({"User-Agent": ua or UA})

    def _call(self, method, path, **kw):
        # params pemanggil digabung, bukan bentrok keyword (bug lama:
        # confirm_state selalu TypeError karena params dobel).
        params = {"api_token": self.token}
        params.update(kw.pop("params", None) or {})
        r = self.s.request(method, self.BASE + path,
                           params=params, timeout=30, **kw)
        try:
            data = r.json()
        except ValueError:
            raise RuntimeError(
                f"{path}: respons bukan JSON: "
                + summarize_response(r.status_code, r.text, r.headers))
        if isinstance(data, dict) and data.get("error"):
            err = data["error"]
            if isinstance(err, dict):
                err = err.get("code") or err.get("message") or err
            raise RuntimeError(
                f"{path}: {err} retry_after={data.get('retry_after')}")
        if r.status_code >= 400:
            raise RuntimeError(
                f"{path}: "
                + summarize_response(r.status_code, r.text, r.headers))
        return data if isinstance(data, dict) else {"data": data}

    def services(self):
        return self._call("GET", "/services").get("services", [])

    def add_account(self, platform, username):
        return self._call("POST", "/accounts/add",
                          json={"platform": platform, "usernames": [username]})

    def confirm_state(self, username):
        return self._call("GET", "/accounts/confirm",
                          params={"usernames": username})

    def get_orders(self, service_id, count=1):
        return self._call("POST", "/getOrders",
                          json={"service_id": service_id, "count": count})

    def report(self, order_id, account):
        return self._call("POST", "/report",
                          json={"reports": [{"order_id": order_id,
                                             "account": account}]})


def shortcode_to_media_id(code):
    alpha = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    if not code or any(c not in alpha for c in str(code)):
        raise ValueError(f"shortcode tidak valid: {code!r}")
    mid = 0
    for c in str(code):
        mid = mid * 64 + alpha.index(c)
    return mid


def target_username(url):
    m = re.search(r"instagram\.com/(?:p/|reel/)?([A-Za-z0-9._]+)", url or "")
    return m.group(1) if m else None



def _find_cookie_files(keywords):
    """File .txt hasil ekspor cookie di folder EXE (BASE), terbaru dulu.
    File tujuan bot sendiri (ig_cookies.txt/pr_cookies.txt) dilewati."""
    found = []
    try:
        names = os.listdir(BASE)
    except OSError:
        return found
    for name in names:
        low = name.lower()
        if not low.endswith(".txt"):
            continue
        if low in ("ig_cookies.txt", "pr_cookies.txt", "license.txt"):
            continue
        if low.startswith("prsocial-log-"):
            continue
        if any(k in low for k in keywords):
            path = os.path.join(BASE, name)
            if os.path.isfile(path):
                found.append(path)
    found.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return found


def _paste_cookie_lines():
    print("   Tempel sekarang. Format header satu baris, atau Netscape")
    print("   banyak baris. Selesai tempel, tekan Enter sekali lagi.")
    print("   Kalau macet, ketik END lalu Enter.")
    lines = []
    while True:
        line = input()
        stripped = line.strip()
        if stripped == "END":
            break
        if not stripped or stripped.startswith("#"):
            if lines:
                break
            continue
        lines.append(stripped)
    return "\n".join(lines)


def _ask_cookie(step, label, keywords, known_names,
                required=None, allow_skip=False):
    """Minta cookie lewat file (paling gampang) atau tempel manual.

    Kembalikan (jar, teks_asli_file_atau_None). Teks asli file disalin
    apa adanya ke file cookie bot; tempelan ditulis ternormalisasi.
    """
    print(f"{step}. Cookie {label}:")
    print("   Cara paling gampang: ekspor cookie pakai Get cookies.txt")
    print("   LOCALLY, taruh file .txt-nya di folder yang sama dengan")
    print("   EXE ini, lalu di sini cukup tekan Enter.")
    print("   Atau tarik (drag) file cookie .txt-nya ke jendela ini,")
    print("   alamat file-nya akan masuk sendiri, lalu tekan Enter.")
    while True:
        detected = _find_cookie_files(keywords)
        raw = None
        from_file = False
        if detected:
            for i, path in enumerate(detected, 1):
                print(f"   File ketemu [{i}]: {os.path.basename(path)}")
            pilih = input("   Enter = pakai file [1], angka = file lain, "
                          "drag file .txt ke sini + Enter, "
                          "ketik tempel = tempel manual"
                          + (", skip = lewati: " if allow_skip else ": ")
                          ).strip()
            low = pilih.lower()
            if allow_skip and low == "skip":
                return {}, None
            if low == "tempel":
                raw = _paste_cookie_lines()
            elif pilih == "" or pilih.isdigit():
                idx = int(pilih) - 1 if pilih.isdigit() else 0
                if not 0 <= idx < len(detected):
                    print("   Nomor file tidak ada, ulangi.")
                    continue
                path = detected[idx]
                try:
                    with open(path, encoding="utf-8", errors="replace") as f:
                        raw = f.read()
                    from_file = True
                except OSError as e:
                    print(f"   Gagal baca {os.path.basename(path)}: {e}")
                    continue
                print(f"   Membaca {os.path.basename(path)} ...")
            elif os.path.isfile(pilih.strip('"')):
                with open(pilih.strip('"'), encoding="utf-8",
                          errors="replace") as f:
                    raw = f.read()
                from_file = True
            else:
                print("   Pilihan tidak dikenal, ulangi.")
                continue
        else:
            print("   File cookie belum ketemu di folder EXE ini:")
            print(f"   {BASE}")
            pilih = input("   Drag file .txt cookie ke jendela ini lalu "
                          "Enter, atau Enter saja = tempel manual"
                          + (", skip = lewati: " if allow_skip else ": ")
                          ).strip()
            low = pilih.lower()
            if allow_skip and (low == "skip" or pilih == ""):
                return {}, None
            if pilih == "" or low == "tempel":
                raw = _paste_cookie_lines()
            elif os.path.isfile(pilih.strip('"')):
                with open(pilih.strip('"'), encoding="utf-8",
                          errors="replace") as f:
                    raw = f.read()
                from_file = True
            else:
                print(f"   File tidak ketemu: {pilih}")
                print("   Taruh file .txt-nya di folder EXE, atau tempel.")
                continue
        drag_path = (raw or "").strip().strip('"').strip("'")
        if (drag_path.lower().endswith(".txt")
                and "\n" not in drag_path
                and os.path.isfile(drag_path)):
            try:
                with open(drag_path, encoding="utf-8",
                          errors="replace") as f:
                    raw = f.read()
                from_file = True
                print(f"   Membaca {os.path.basename(drag_path)} ...")
            except OSError as e:
                print(f"   Gagal baca file itu: {e}")
                continue
        jar = parse_cookie_text(raw, known_names)
        if required and required not in jar:
            terbaca = ", ".join(sorted(jar)) if jar else "tidak ada"
            print(f"   Cookie tidak mengandung {required}. "
                  f"Yang terbaca: {terbaca}.")
            print("   Pastikan ekspor dari tab yang sudah login, "
                  "lalu coba lagi.")
            continue
        if not jar and not allow_skip:
            print("   Tidak ada cookie terbaca, coba lagi.")
            continue
        return jar, (raw if from_file else None)


def run_setup(new_account=False):
    """Setup satu profil akun. Menu 1 = setup/ulang akun aktif atau
    akun pertama; menu 9 > tambah = profil baru. Cookie tiap akun
    terpisah di accounts/<username>/, kuota harian dan User-Agent
    juga per akun. Jalur cookie tetap file/drag/tempel."""
    cfg = load_config()
    profiles = ensure_accounts(cfg)
    active = find_account(cfg)
    print("=== Setup Bot PR.SOCIAL ===")
    if profiles:
        print("Akun tersimpan:")
        _print_accounts(cfg)
        if new_account:
            print("Mode: TAMBAH akun baru. Username yang sama dengan "
                  "akun lama akan memperbarui profil itu.")
        else:
            print("Mode: setup/ulang akun. Isi username akun yang mau "
                  "di-setup; username baru = profil baru.")
    print("Isi satu per satu, tekan Enter tiap selesai.")
    print("Cookie paling gampang lewat file: ekspor pakai Get cookies.txt")
    print("LOCALLY, taruh file .txt-nya di folder yang sama dengan EXE,")
    print("buka EXE, pilih setup, lalu Enter saat file-nya ditawarkan.")
    print("Atau tarik (drag) file cookie .txt ke jendela CMD ini saat")
    print("ditanya cookie, lalu tekan Enter.")
    print("Catatan: log diagnostik (tanpa cookie/token) terkirim ke")
    print("server penjual tiap run selesai. Matikan di menu 7.\n")
    default_user = "" if new_account else str(
        (active or {}).get("ig_username") or cfg.get("ig_username") or "")
    username = input("1. Username Instagram (tanpa @)"
                     + (f" [{default_user}]" if default_user else "")
                     + ": ").strip().lstrip("@") or default_user
    while not username:
        username = input("   Username wajib diisi: ").strip().lstrip("@")
    existing = find_account(cfg, username)
    slug = _account_slug(username)
    # Profil lama hasil migrasi tetap memakai file cookie lamanya.
    if existing and not str(existing.get("ig_cookie_file","")).startswith("accounts/"):
        ig_rel = existing.get("ig_cookie_file") or "ig_cookies.txt"
        pr_rel = existing.get("pr_cookie_file") or "pr_cookies.txt"
    else:
        ig_rel = f"accounts/{slug}/ig_cookies.txt"
        pr_rel = f"accounts/{slug}/pr_cookies.txt"
    old_token = str((existing or {}).get("api_token") or "")
    token = getpass.getpass(
        "2. API key pr.social (Enter = "
        + ("tetap pakai yang tersimpan" if old_token else
           "mode cookie saja") + "): ").strip() or old_token
    old_ua = str((existing or {}).get("user_agent")
                 or (cfg.get("user_agents") or {}).get(username) or "")
    ua = input("3. User-Agent (Enter = "
               + ("tetap pakai UA akun ini" if old_ua else
                  "acak Android, lalu tersimpan per akun")
               + "): ").strip() or old_ua or random_android_ua()
    print(f"User-Agent akun @{username} dipakai konsisten: {ua}")
    jar, ig_raw = _ask_cookie(4, "Instagram", ("instagram",),
                              IG_COOKIE_NAMES, required="sessionid")
    cookie_text = (ig_raw if ig_raw
                   else "; ".join(f"{k}={v}" for k, v in jar.items()))
    if not cookie_text.endswith("\n"):
        cookie_text += "\n"
    print(f"Cookie IG kebaca: {len(jar)} item ({', '.join(sorted(jar))})")
    pr_jar, pr_raw = _ask_cookie(5, "pr.social (mode cookie)",
                                 ("pr.social", "prsocial"),
                                 PR_COOKIE_NAMES, allow_skip=True)
    # Telegram global, bukan per akun. Enter mempertahankan yang ada.
    old_tg_token = str(cfg.get("telegram_bot_token") or "")
    old_tg_chat = str(cfg.get("telegram_chat_id") or "")
    print("6. Token bot Telegram punya kamu (opsional):")
    print("   Buat bot lewat @BotFather, token hanya disimpan lokal, "
          "tidak ditampilkan.")
    tg_token = getpass.getpass(
        "   Token Telegram (Enter = "
        + ("tetap" if old_tg_token else "tanpa notifikasi")
        + "): ").strip() or old_tg_token
    tg_chat = old_tg_chat
    if tg_token:
        tg_chat = input("7. Chat ID Telegram kamu (angka, dari "
                        "@userinfobot)"
                        + (f" [{old_tg_chat}]" if old_tg_chat else "")
                        + ": ").strip() or old_tg_chat
    # Tulis cookie profil ini saja.
    ig_path = _safe_base_path(ig_rel)
    os.makedirs(os.path.dirname(ig_path) or BASE, exist_ok=True)
    with open(ig_path, "w", encoding="utf-8") as f:
        f.write(cookie_text + "\n")
    try: os.chmod(ig_path, 0o600)
    except OSError: pass
    if pr_jar:
        pr_path = _safe_base_path(pr_rel)
        os.makedirs(os.path.dirname(pr_path) or BASE, exist_ok=True)
        pr_text = (pr_raw if pr_raw
                   else "; ".join(f"{k}={v}" for k, v in pr_jar.items()))
        if not pr_text.endswith("\n"):
            pr_text += "\n"
        with open(pr_path, "w", encoding="utf-8") as f:
            f.write(pr_text)
        try: os.chmod(pr_path, 0o600)
        except OSError: pass
        print(f"Cookie pr.social kebaca: {len(pr_jar)} item, "
              f"tersalin ke {pr_rel}")
    profile = _normalize_profile({
        "label": username, "ig_username": username,
        "api_token": token, "ig_cookie_file": ig_rel,
        "pr_cookie_file": pr_rel, "user_agent": ua,
        # Profil fingerprint lama dipertahankan saat setup ulang.
        "fingerprint": (existing or {}).get("fingerprint"),
    }, cfg)
    profiles = [x for x in profiles
                if _profile_key(x).lower() != _profile_key(profile).lower()]
    profiles.append(profile)
    cfg["accounts"] = profiles
    cfg.setdefault("daily_limits", dict(DEFAULT_DAILY_LIMITS))
    cfg.setdefault("task_types", dict(DEFAULT_TASK_TYPES))
    cfg.setdefault("fingerprint_enabled", False)
    cfg.setdefault("daily_target_min", 50)
    cfg.setdefault("daily_target_max", 80)
    cfg["telegram_bot_token"] = tg_token
    cfg["telegram_chat_id"] = tg_chat
    cfg.setdefault("delete_cookie_files_after_stop", False)
    cfg.setdefault("user_agents", {})[username] = ua
    mirror_active_account(cfg, profile)
    save_config(cfg)
    print(f"\nBeres. Profil @{username} tersimpan dan jadi akun aktif.")
    print(f"Cookie IG: {ig_rel} | cookie pr.social: {pr_rel}")
    print(f"Total akun tersimpan: {len(profiles)}. "
          "Ganti/tambah akun di menu 9.")
    print(f"Pilihan task: {task_types_summary(cfg)} (menu 8).")
    print("Batas harian per akun: "
          + ", ".join(f"{k} {v}" for k, v in _daily_limits(cfg).items())
          + " (ubah di config.json).")
    print("Notifikasi Telegram:", "aktif" if tg_token and tg_chat else "mati")
    return profile


def discover_web_endpoints(pr_cookies, ua, fingerprint=None):
    """Ambil HTML /tasks terautentikasi, unduh script halamannya,
    ekstrak endpoint ask() untuk mode cookie."""
    s = pr_session(pr_cookies, ua, fingerprint=fingerprint)
    r = s.get("https://pr.social/tasks", timeout=30)
    scripts = sorted(set(re.findall(r'/cab/[A-Za-z0-9_.-]+\.js', r.text)))
    endpoints = set()
    for src in scripts:
        js = s.get("https://pr.social" + src, timeout=30).text
        endpoints.update(re.findall(r"ask\(['\"](?:GET|POST)['\"],\s*['\"`]([^'\"`]+)", js))
        endpoints.update(re.findall(r"ask\(['\"](?:GET|POST)['\"],\s*`([^`]+)`", js))
    return scripts, sorted(endpoints)

def web_tasks_dump(pr_cookies, ua, fingerprint=None):
    s = pr_session(pr_cookies, ua, fingerprint=fingerprint)
    data, kind, diag = fetch_task_page(s, "https://pr.social/tasks")
    if data is None:
        print(f"daftar task tidak terbaca (kind={kind}):", diag)
        return
    def walk(obj, path="page", depth=0):
        if depth > 4:
            return
        if isinstance(obj, dict):
            print(path, "keys:", list(obj.keys())[:25])
            for k, v in list(obj.items())[:12]:
                walk(v, path + "." + k, depth + 1)
        elif isinstance(obj, list):
            print(path, f"list[{len(obj)}]")
            if obj:
                walk(obj[0], path + "[0]", depth + 1)
    page = data.get("page", {})
    print("accounts:", page.get("accounts"))
    print("active:", str(page.get("active"))[:500])
    lst = page.get("list") or []
    print("list type:", type(lst).__name__, "len:", len(lst) if hasattr(lst, '__len__') else '-')
    if isinstance(lst, dict):
        print("list keys:", list(lst.keys())[:25])
        for k, v in lst.items():
            if isinstance(v, list) and v:
                print(k, "list", len(v), "item0:", str(v[0])[:600])
    elif lst:
        print("item0:", str(lst[0])[:800])
        print("item1:", str(lst[1])[:400] if len(lst) > 1 else '-')


COMMENTS = ["Keren banget ini", "Mantap, suka banget", "Bagus sekali postingannya",
            "Wah keren, lanjutkan", "Suka banget sama ini", "Top banget ini"]

def _cancel_task(pr, task_id):
    try:
        r = pr_post(pr, f"https://pr.social/api/tasks/{task_id}/cancel")
        log(f"Cancel task {task_id}: HTTP {r.status_code}")
    except Exception as e:
        log(f"Cancel task {task_id} gagal: {type(e).__name__}: {e}")

def run_cookie_mode(cfg, max_tasks):
    cfg = resolve_account_config(cfg, cfg.get("_account_key")
                                 if isinstance(cfg, dict) else None)
    fp = ensure_fingerprint(cfg)
    ua = fp["user_agent"] if fp else ensure_user_agent(cfg)
    pr = pr_session(load_cookies(_safe_base_path(
                    cfg.get("pr_cookie_file", "pr_cookies.txt"))),
                    ua, fingerprint=fp)
    ig = Instagram(load_cookies(_safe_base_path(
                   cfg.get("ig_cookie_file", "ig_cookies.txt"))), ua,
                   fingerprint=fp)
    if fp:
        log(f"Fingerprint NYALA: {fingerprint_summary(cfg)}; "
            f"TLS IG {getattr(ig.s, '_tls_mode', 'requests')}, "
            f"TLS pr.social {getattr(pr, '_tls_mode', 'requests')}. "
            "Bukan jaminan anti-banned.")
    username = cfg.get("ig_username")
    apply_delays(cfg)
    show_warning()
    log(f"Jeda dipakai: {delays_summary()}")
    quota = begin_run(cfg, mode="cookie")
    done, seen, attempted = 0, set(), 0
    seen_reset_at_done = -1
    empty_reloads = 0
    rate_limited_once = False
    skip_streak = 0
    acct_logged = False
    while done < max_tasks:
        wait_hourly_limit()
        # --- Ambil daftar task (halaman 1 + pagination bila server
        # menyatakan ada halaman berikutnya, maks 3 halaman) ---
        page, accounts, raw_rows, pagination = {}, [], [], {}
        url = "https://pr.social/tasks"
        fetched = 0
        merged_ids = set()
        while url:
            data, kind, diag = fetch_task_page(pr, url)
            fetched += 1
            if kind == "auth":
                log("Halaman task adalah halaman login / ditolak "
                    f"auth ({diag}): cookie pr.social kedaluwarsa. "
                    "Berhenti, login ulang dan ekspor cookie baru.")
                if _RUN_STATS is not None:
                    _RUN_STATS["stopped"] = "cookie pr.social kedaluwarsa"
                return
            if data is None:
                if kind == "challenge":
                    log("Gagal ambil daftar task: pr.social "
                        "memberi halaman anti-bot ke bot, bukan "
                        f"halaman task ({diag}). Buka pr.social "
                        "di browser sampai halaman Tugas tampil, "
                        "lalu export cookie baru (termasuk "
                        "cf_clearance bila ada) dan setup ulang.")
                    if _RUN_STATS is not None:
                        _RUN_STATS["stopped"] = \
                            "halaman anti-bot pr.social"
                else:
                    log("Gagal ambil daftar task sesudah beberapa "
                        "percobaan, halaman task tanpa data terbaca "
                        f"({diag})")
                    if _RUN_STATS is not None:
                        _RUN_STATS["stopped"] = \
                            "daftar task tidak terbaca"
                return
            pg, accts, rows_pg, pag = extract_task_page(data)
            if fetched == 1:
                page, accounts = pg, accts
            pagination = pag
            new_here = 0
            for row in rows_pg:
                t = normalize_task_row(row)
                if t and t["id"] not in merged_ids:
                    merged_ids.add(t["id"])
                    raw_rows.append(t)
                    new_here += 1
            nxt = pagination_next(pagination, fetched)
            if nxt and new_here == 0:
                log("Pagination: halaman berikutnya tidak memberi "
                    "task baru, berhenti mengambil halaman.")
                break
            if nxt:
                log(f"Pagination task: ambil halaman {fetched + 1} "
                    f"({len(raw_rows)} task terkumpul).")
            url = nxt
        acct, acct_exact = pick_social_account(accounts, username)
        if not acct_logged:
            acct_logged = True
            if acct:
                log(f"Akun sosial pr.social dipakai: id={acct.get('id')} "
                    f"username={acct.get('username') or acct.get('login') or '-'} "
                    f"({'cocok config' if acct_exact else 'akun IG pertama, tidak ada yang cocok persis'})")
            else:
                log("Akun sosial Instagram tidak ketemu di halaman "
                    "task; start dikirim tanpa social_account_id.")
        active = page.get("active") if isinstance(page, dict) else None
        active_ids = set()
        if isinstance(active, dict):
            aid = task_id_of(active) or _find_field(active, ("task_id", "order_id"))
            if aid:
                active_ids.add(str(aid))
        elif isinstance(active, list):
            for a in active:
                aid = task_id_of(a)
                if aid:
                    active_ids.add(aid)
        if active_ids:
            log(f"Task aktif dari sesi sebelumnya terdeteksi: "
                f"{sorted(active_ids)} (dilewati, tidak diambil ulang).")
        all_rows = raw_rows
        ig_rows = [x for x in all_rows if x["platform"] == "instagram"]
        enabled = enabled_task_actions(cfg)
        by_action = {}
        for x in ig_rows:
            by_action[x["action"]] = by_action.get(x["action"], 0) + 1
        all_act_rows = [x for x in ig_rows if x["action"] in TASK_ACTIONS]
        act_rows = [x for x in all_act_rows if x["action"] in enabled
                    and x["id"] not in active_ids]
        fresh = [x for x in act_rows if x["id"] not in seen]
        capped = [x for x in fresh if not quota.can(x["action"])]
        rows = sort_tasks([x for x in fresh if quota.can(x["action"])])
        if not rows:
            log(f"Tidak ada task yang bisa diambil. Total row {len(all_rows)}, "
                f"Instagram {len(ig_rows)}, per aksi {by_action}, "
                f"aktif {','.join(enabled) or '-'} {len(act_rows)}, "
                f"tersaring seen {len(act_rows) - len(fresh)}, "
                f"mentok kuota harian {len(capped)}, "
                f"halaman diambil {fetched}. "
                f"Task dicoba run ini: {attempted}, selesai: {done}. "
                f"Kuota: {quota.summary()}")
            # Semua tersaring seen: reset sekali per kemajuan done,
            # karena halaman task berganti isi sesudah dimuat ulang.
            if act_rows and not fresh and seen_reset_at_done != done:
                seen_reset_at_done = done
                seen.clear()
                log("Semua task tersaring seen, seen direset, ambil ulang...")
                countdown(between_delay(), "Jeda sebelum ambil ulang")
                continue
            # Daftar kosong total bisa sesaat (task baru muncul):
            # muat ulang sekali sebelum menyerah.
            if not all_rows and empty_reloads < 1:
                empty_reloads += 1
                log("Daftar task kosong, muat ulang sekali...")
                countdown(between_delay(), "Jeda sebelum muat ulang")
                continue
            return
        empty_reloads = 0
        task = rows[0]
        seen.add(task["id"])
        attempted += 1
        stat_bump("attempted")
        act = task["action"]
        left = task_left(task)
        log(f"Task {act} reward ${task.get('reward')} "
            f"left={left if left is not None else '-'} "
            f"level={task.get('level', '-')} "
            f"skor={task_score(task):.6f} id {task['id']}")
        countdown(pre_task_delay(), "Jeda sebelum ambil task")
        body = {"social_account_id": acct["id"]} if acct and acct.get("id") else {}
        try:
            start = pr_post(pr, f"https://pr.social/api/tasks/{task['id']}/start",
                            body)
        except Exception as e:
            log(f"Start task {task['id']} GAGAL: {type(e).__name__}: {e}")
            countdown(between_delay(), "Start gagal, jeda sebelum task berikutnya")
            continue
        log("Start " + summarize_response(start.status_code, start.text, start.headers))
        try:
            detail = start.json()
            if not isinstance(detail, dict):
                detail = {"data": detail}
        except ValueError:
            detail = {}
        if start.status_code != 200 or start_looks_failed(detail):
            kind = classify_start_failure(start.status_code, detail,
                                          start.text)
            code = response_code(detail, start.text) or f"HTTP {start.status_code}"
            if kind == "auth":
                log(f"Start ditolak auth ({code}): cookie pr.social "
                    "kedaluwarsa. Berhenti total.")
                if _RUN_STATS is not None:
                    _RUN_STATS["stopped"] = "cookie pr.social kedaluwarsa"
                return
            if kind == "rate":
                log(f"pr.social membatasi start ({code}). Berhenti "
                    "total run ini, coba lagi nanti.")
                if _RUN_STATS is not None:
                    _RUN_STATS["stopped"] = "pr.social rate-limit start"
                return
            if kind in ("slots", "no_comments", "gone"):
                skip_streak += 1
                log(f"Task {task['id']} dilewati ({code}, kelas={kind}, "
                    f"left={left if left is not None else '-'}, "
                    f"beruntun {skip_streak}/{SLOTS_TAKEN_RETRY_LIMIT}), "
                    "lanjut task berikutnya.")
                if skip_streak >= SLOTS_TAKEN_RETRY_LIMIT:
                    skip_streak = 0
                    countdown(random.randint(*SLOTS_TAKEN_PAUSE),
                              "Task rebutan/kosong beruntun, jeda pendek")
                continue
            skip_streak = 0
            log(f"Task {task['id']} tidak jadi diambil ({code}), "
                "lanjut task berikutnya.")
            countdown(between_delay(), "Start gagal, jeda sebelum task berikutnya")
            continue
        skip_streak = 0
        target, target_name = extract_target(detail, task, act)
        if not target:
            # Start berhasil tapi target tidak valid: jangan buang
            # aksi IG ke sasaran kosong/salah, batalkan task-nya.
            log(f"Target task {task['id']} tidak valid/kosong "
                f"(aksi={act}), task dibatalkan tanpa aksi IG.")
            stat_bump("failed")
            _cancel_task(pr, task["id"])
            continue
        log(f"Target: {target}")
        countdown(action_delay(),
                  "Jeda manusiawi sebelum aksi Instagram")
        ok, err = False, None
        log(f"Mengeksekusi IG {act} ke {target} ...")
        try:
            if act == "follow":
                ok = ig.follow(target_name)
            elif act in ("like", "comment"):
                mid = shortcode_to_media_id(target_name)
                if act == "comment":
                    ok = ig.comment(mid, extract_comment_text(detail, task),
                                    code=target_name)
                else:
                    ok = ig.like(mid, code=target_name)
            else:
                err = f"aksi tidak dikenal: {act}"
        except RateLimited as e:
            stat_bump("rate_limited"); stat_bump("failed")
            log(f"RATE-LIMIT IG 429 tahap={e.stage} "
                f"retry-after={e.retry_after} respons={e.body}")
            show_task_panel(
                tugas=f"Instagram {act.capitalize()}",
                reward=task.get("reward"), link=target,
                username=target_name if act == "follow" else target_name,
                status="429 rate-limit, cooldown", eligible=False,
                account=username or "-", wait="-",
                action_label=f"Auto {act.capitalize()} Instagram",
                ok=False,
                detail_label="Following" if act == "follow" else ("Liked" if act == "like" else "Commented"),
                detail_value=False)
            _cancel_task(pr, task["id"])
            if rate_limited_once or ig.consecutive_429 >= 2:
                if _RUN_STATS is not None:
                    _RUN_STATS["stopped"] = "429 berulang"
                log("429 berulang. Berhenti total, jangan paksa hari ini.")
                notify("Bot PR.SOCIAL berhenti: HTTP 429 berulang. "
                       "Istirahatkan akun sampai besok.")
                return
            rate_limited_once = True
            cool = e.retry_after or _human_delay("cooldown", 300, 600,
                                                 long_chance=0)
            if cool > 1800:
                if _RUN_STATS is not None:
                    _RUN_STATS["stopped"] = f"429 retry-after {cool} dtk"
                log(f"Retry-After {cool} detik terlalu panjang, "
                    "berhenti total hari ini.")
                return
            notify(f"Bot PR.SOCIAL kena 429, cooldown {cool} detik "
                   "lalu lanjut hati-hati.")
            countdown(cool, "Cooldown 429, hormati Retry-After")
            continue
        except SessionDead as e:
            stat_bump("failed")
            log(f"COOKIE IG MATI: {e} tahap={e.stage} HTTP {e.status}. "
                "Eksekusi IG: GAGAL (cookie mati). Berhenti total, "
                "task dibatalkan. Export cookie baru lalu setup ulang.")
            if _RUN_STATS is not None:
                _RUN_STATS["stopped"] = "cookie IG mati/belum login"
            notify("Bot PR.SOCIAL berhenti: cookie IG mati/belum "
                   "login. Export cookie baru lalu setup ulang.")
            show_task_panel(
                tugas=f"Instagram {act.capitalize()}",
                reward=task.get("reward"), link=target,
                username=target_name,
                status="cookie IG mati, setup ulang", eligible=False,
                account=username or "-", wait="-",
                action_label=f"Auto {act.capitalize()} Instagram",
                ok=False,
                detail_label="Following" if act == "follow" else ("Liked" if act == "like" else "Commented"),
                detail_value=False)
            _cancel_task(pr, task["id"])
            return
        except IgTaskFailed as e:
            # Target 404 / gagal biasa: bukan shield. Catat gagal,
            # cancel, lanjut task berikutnya tanpa berhenti total.
            stat_bump("failed")
            log(f"Eksekusi IG: GAGAL task={task['id']} aksi={act} "
                f"{e} tahap={e.stage} HTTP {e.status}. "
                "Task dibatalkan, lanjut task berikutnya.")
            show_task_panel(
                tugas=f"Instagram {act.capitalize()}",
                reward=task.get("reward"), link=target,
                username=target_name,
                status=str(e), eligible=False,
                account=username or "-", wait="-",
                action_label=f"Auto {act.capitalize()} Instagram",
                ok=False,
                detail_label="Following" if act == "follow" else ("Liked" if act == "like" else "Commented"),
                detail_value=False)
            _cancel_task(pr, task["id"])
            continue
        except Shield as e:
            stat_bump("shield"); stat_bump("failed")
            log(f"SHIELD IG: {e} tahap={e.stage} HTTP {e.status} "
                f"respons={e.body}. Eksekusi IG: GAGAL (shield). "
                "Berhenti total, task dibatalkan.")
            if _RUN_STATS is not None:
                _RUN_STATS["stopped"] = f"shield Instagram: {e}"
            notify(f"Bot PR.SOCIAL berhenti: shield Instagram ({e}). "
                   "Jangan jalan lagi sebelum cooldown/ganti IP.")
            show_task_panel(
                tugas=f"Instagram {act.capitalize()}",
                reward=task.get("reward"), link=target,
                username=target_name,
                status=f"shield: {e}", eligible=False,
                account=username or "-", wait="-",
                action_label=f"Auto {act.capitalize()} Instagram",
                ok=False,
                detail_label="Following" if act == "follow" else ("Liked" if act == "like" else "Commented"),
                detail_value=False)
            _cancel_task(pr, task["id"])
            return
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
            ok = False
        log(f"Eksekusi IG: {'OK' if ok else 'GAGAL'} task={task['id']} "
            f"aksi={act} HTTP {ig.last_status} tahap={ig.last_stage} "
            f"respons={ig.last_body}"
            + (f" ({err})" if err else ""))
        if not ok:
            stat_bump("failed")
        if ok:
            quota.record(act)
        show_task_panel(
            tugas=f"Instagram {act.capitalize()}",
            reward=task.get("reward"), link=target,
            username=target_name,
            status="queued" if ok else "gagal",
            eligible=bool(ok), account=username or "-",
            wait="60 menit" if ok else "-",
            action_label=f"Auto {act.capitalize()} Instagram",
            ok=ok,
            detail_label="Following" if act == "follow" else ("Liked" if act == "like" else "Commented"),
            detail_value=bool(ok),
            user_id=getattr(ig, "last_uid", None) if act == "follow" else None)
        if not ok:
            _cancel_task(pr, task["id"])
            countdown(between_delay(),
                      "Jeda antar task")
            continue
        countdown(action_delay(), "Tunggu sebelum check")
        # api-check: ulangi sekali bila jaringan/5xx, karena aksi IG
        # sudah dilakukan dan status peninjauan 60 menit bergantung
        # pada check ini. Hasil check dicatat apa adanya.
        for attempt in (1, 2):
            try:
                check = pr_post(
                    pr, f"https://pr.social/api/tasks/{task['id']}/api-check")
                log("Check " + summarize_response(check.status_code, check.text, check.headers))
                if check.status_code >= 500 and attempt == 1:
                    countdown(random.randint(10, 20),
                              "Check 5xx, ulangi sekali")
                    continue
                break
            except Exception as e:
                log(f"Check task {task['id']} GAGAL percobaan {attempt}: "
                    f"{type(e).__name__}: {e}. Aksi IG sudah OK, task "
                    "dihitung selesai lokal.")
                if attempt == 1:
                    countdown(random.randint(10, 20),
                              "Check gagal, ulangi sekali")
        done += 1
        note_done(task.get("reward"))
        mark_task_done(done)
        log(f"Task {task['id']} selesai ({done}/{max_tasks}). "
            f"Kuota: {quota.summary()}")
        if done < max_tasks:
            countdown(between_delay(),
                      "Jeda antar task")
    log(f"Mode cookie selesai. Task dikerjakan: {done}")


LICENSE_SECRET = "ganti-secret-ini-sebelum-jual"
LICENSE_FILE = os.path.join(BASE, "license.txt")

def device_id():
    import hashlib, platform
    raw = platform.node() + platform.machine() + os.path.expanduser("~")
    return hashlib.sha256(raw.encode()).hexdigest()[:12].upper()

def valid_key(key):
    import hashlib, hmac
    parts = key.strip().upper().split("-")
    if len(parts) != 3 or parts[0] != device_id():
        return False
    try:
        days = int(parts[1])
    except ValueError:
        return False
    sig = hmac.new(LICENSE_SECRET.encode(), f"{parts[0]}-{days}".encode(),
                   hashlib.sha256).hexdigest()[:10].upper()
    if not hmac.compare_digest(sig, parts[2]):
        return False
    return days

def check_license():
    try:
        if os.path.exists(LICENSE_FILE):
            with open(LICENSE_FILE, encoding="utf-8") as f:
                key = f.read().strip()
            days = valid_key(key)
            if days:
                meta_path = LICENSE_FILE + ".json"
                now = int(time.time())
                meta = None
                if os.path.exists(meta_path):
                    try:
                        with open(meta_path, encoding="utf-8") as f:
                            meta = json.load(f)
                    except (OSError, ValueError):
                        meta = None  # meta rusak: mulai ulang dari sekarang
                if not isinstance(meta, dict) or "start" not in meta:
                    meta = {"start": now, "days": days}
                    try:
                        with open(meta_path, "w", encoding="utf-8") as f:
                            json.dump(meta, f)
                    except OSError as e:
                        print(f"Gagal simpan data lisensi di {meta_path}: {e}")
                        print("Pindahkan EXE ke folder yang bisa ditulis "
                              "(mis. Documents), lalu buka lagi.")
                        return False
                if now < meta["start"] + meta.get("days", days) * 86400:
                    return True
                log("Lisensi kedaluwarsa.")
            else:
                log("Lisensi tidak valid untuk perangkat ini.")
    except OSError as e:
        print(f"Gagal baca file lisensi {LICENSE_FILE}: {e}")
        print("Pindahkan EXE ke folder yang bisa ditulis "
              "(mis. Documents), lalu buka lagi.")
        return False
    print(f"Device ID: {device_id()}")
    print("Kirim Device ID ke penjual, lalu tempel key di sini:")
    key = input("Key: ").strip()
    if valid_key(key):
        try:
            with open(LICENSE_FILE, "w", encoding="utf-8") as f:
                f.write(key)
            os.chmod(LICENSE_FILE, 0o600)
        except OSError as e:
            print(f"Key benar, tapi gagal simpan ke {LICENSE_FILE}: {e}")
            print("Pindahkan EXE ke folder yang bisa ditulis "
                  "(mis. Documents), lalu buka lagi dan isi key sekali lagi.")
            return False
        print("Lisensi aktif.")
        return True
    print("Key salah.")
    return False


def _main_inner():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cookie-live", action="store_true",
                    help="mode cookie web pr.social")
    ap.add_argument("--web-tasks", action="store_true",
                    help="dump struktur data task web")
    ap.add_argument("--discover", action="store_true",
                    help="petakan endpoint web pr.social dari cookie")
    ap.add_argument("--setup", action="store_true",
                    help="isi token, username, cookie satu per satu")
    ap.add_argument("--live", action="store_true",
                    help="eksekusi beneran (default dry-run)")
    ap.add_argument("--demo-panel", action="store_true",
                    help="demo tampilan panel dengan data contoh (dry)")
    ap.add_argument("--show-log", action="store_true",
                    help="tampilkan 50 baris log terakhir")
    ap.add_argument("--export-log", action="store_true",
                    help="ekspor log diagnostik jadi satu file teks")
    ap.add_argument("--max-tasks", type=int, default=0,
                    help="batasi jumlah task (buat test, mis. 3)")
    ap.add_argument("--account", default="",
                    help="akun yang dipakai: nomor, username IG, atau label "
                         "(default akun aktif)")
    args = ap.parse_args()
    if args.demo_panel:
        show_warning()
        show_main_menu(load_config())
        print(FINGERPRINT_RISK)
        print("Fingerprint sekarang: "
              + fingerprint_summary(
                  resolve_account_config(load_config()))
              + " (menu 10, default MATI)")
        log("Task follow reward $0.0019 id contoh")
        log("Eksekusi IG: OK")
        log("Contoh log gagal: Eksekusi IG: GAGAL (contoh)")
        show_task_panel(tugas="Instagram Follow", reward=0.0019,
                        link="https://www.instagram.com/contoh/",
                        username="contoh", status="queued", eligible=True,
                        account="akun_cadangan", wait="60 menit",
                        action_label="Auto Follow Instagram", ok=True,
                        detail_label="Following", detail_value=True,
                        user_id=1234567890)
        countdown(2, "Demo hitung mundur")
        return
    if args.show_log:
        show_recent_log(50)
        return
    if args.export_log:
        export_log()
        return
    if os.environ.get('PRBOT_LICENSE') == '1' and not check_license():
        input("Enter untuk keluar...")
        return
    if not (args.setup or args.cookie_live or args.web_tasks or args.discover or args.live):
        if log_sending_enabled(load_config()):
            flush_pending_log()
        while True:
            show_main_menu(load_config())
            pilih = input(_ansi("bold", _ansi("cyan",
                          "Pilih 1/2/3/4/5/6/7/8/9/10/0: "))).strip()
            if pilih == "1":
                run_setup()
                print(_ansi("green",
                            "Setup selesai. Lanjut pilih 2 untuk jalan."))
                continue
            if pilih in ("2", "3"):
                run_cookie_mode(choose_account_for_run(load_config()),
                                3 if pilih == "2" else 9999)
                finish_run()
                input("Selesai. Enter untuk keluar...")
                return
            if pilih == "4":
                edit_delays_menu()
                continue
            if pilih == "5":
                show_recent_log(50)
                continue
            if pilih == "6":
                export_log()
                continue
            if pilih == "7":
                toggle_log_sending_menu()
                continue
            if pilih == "8":
                edit_task_types_menu()
                continue
            if pilih == "9":
                accounts_menu()
                continue
            if pilih == "10":
                fingerprint_menu()
                continue
            if pilih in ("0", "q", "keluar"):
                return
            print(_ansi("red", "Pilihan tidak dikenal, pilih 1/2/3/4/5/6/7/8/9/10/0."))
    if args.setup:
        run_setup()
        return
    if args.cookie_live:
        cfg = resolve_account_config(load_config(), args.account or None,
                                     make_active=True)
        run_cookie_mode(cfg, args.max_tasks or 3)
        finish_run()
        return
    if args.web_tasks:
        cfg = resolve_account_config(load_config(), args.account or None,
                                     make_active=True)
        fp = ensure_fingerprint(cfg)
        web_tasks_dump(load_cookies(_safe_base_path(
            cfg.get("pr_cookie_file", "pr_cookies.txt"))),
            fp["user_agent"] if fp else ensure_user_agent(cfg),
            fingerprint=fp)
        return
    if args.discover:
        cfg = resolve_account_config(load_config(), args.account or None,
                                     make_active=True)
        fp = ensure_fingerprint(cfg)
        pr = load_cookies(_safe_base_path(
            cfg.get("pr_cookie_file", "pr_cookies.txt")))
        scripts, endpoints = discover_web_endpoints(
            pr, fp["user_agent"] if fp else ensure_user_agent(cfg),
            fingerprint=fp)
        print("Script halaman:", scripts)
        print("Endpoint:")
        for e in endpoints:
            print(" ", e)
        return

    cfg = resolve_account_config(load_config(), args.account or None,
                                 make_active=True)
    fp = ensure_fingerprint(cfg)
    ua = fp["user_agent"] if fp else ensure_user_agent(cfg)
    ig = Instagram(load_cookies(_safe_base_path(
        cfg.get("ig_cookie_file", "ig_cookies.txt"))),
        ua, fingerprint=fp)
    if fp:
        log(f"Fingerprint NYALA: {fingerprint_summary(cfg)}; "
            f"TLS IG {getattr(ig.s, '_tls_mode', 'requests')}. "
            "Bukan jaminan anti-banned.")
    token = cfg.get("api_token", "")
    api = (PrSocialAPI(token, ua=ua, fingerprint=fp)
           if token and "GANTI" not in token else None)

    log(f"Mode: {'LIVE' if args.live else 'DRY-RUN'}")
    me = ig.check(cfg.get('ig_username'))
    ig.sync_cookies(_safe_base_path(cfg.get('ig_cookie_file', 'ig_cookies.txt')))
    log(f"Instagram: {me}")
    if api:
        try:
            enabled = enabled_task_actions(cfg)
            log(f"Akun aktif: {cfg.get('_account_label')}; "
                f"pilihan task: {task_types_summary(cfg)} "
                "(comment tidak tersedia lewat API resmi)")
            svcs = []
            for s in api.services():
                if not isinstance(s, dict):
                    continue
                act_s = task_action(s)
                avail = _task_number(s.get("available")) or 0
                if (task_platform(s) == "instagram"
                        and act_s in enabled
                        and act_s in ("follow", "like")
                        and avail > 0 and s.get("service_id") is not None):
                    svcs.append({**s, "action": act_s,
                                 "available": avail,
                                 "reward": _task_number(s.get("reward")) or 0})
            svcs.sort(key=lambda s: (s["reward"], s["available"]),
                      reverse=True)
            for s in svcs[:5]:
                log(f"Service {s['service_id']} {s['action']} "
                    f"${s.get('reward')} tersedia {s.get('available')}")
        except Exception as e:
            log(f"API pr.social gagal: {e}")
            svcs = []
    else:
        log("api_token belum diisi di config.json")
        svcs = []
    if not args.live:
        log("Dry-run selesai. Tambahkan --live untuk eksekusi.")
        return
    if not me or me.startswith('GAGAL') or not api or not svcs:
        log("Berhenti: cookie IG / API token / service belum siap.")
        return

    username = cfg.get("ig_username") or me
    log(f"Link akun @{username}: {api.add_account('instagram', username)}")
    state = api.confirm_state(username)
    log(f"Status confirm: {state}")
    accts = state.get("accounts", [])
    if accts and accts[0].get("state") != "confirmed":
        got = api._call("GET", "/accounts/confirm",
                        params={"usernames": username, "post": "1"})
        log(f"Confirm detail: {got}")
        for a in got.get("accounts", []):
            if a.get("post_url"):
                mid = shortcode_to_media_id(a["post_url"].rstrip("/").split("/")[-1])
                log(f"Like postingan penanda {a['post_url']} ...")
                try:
                    log(f"Hasil like penanda: {ig.like(mid, code=a['post_url'].rstrip('/').split('/')[-1])} HTTP {ig.last_status}")
                except (Shield, SessionDead) as e:
                    log(f"Berhenti saat confirm: {e}")
                    notify(f"Bot PR.SOCIAL berhenti saat confirm: {e}.")
                    return
                except IgTaskFailed as e:
                    log(f"Like penanda gagal biasa: {e}. "
                        "Confirm belum selesai, berhenti run ini.")
                    return
                time.sleep(20)
                log(f"Status confirm sesudah like: {api.confirm_state(username)}")

    apply_delays(cfg)
    show_warning()
    log(f"Jeda dipakai: {delays_summary()}")
    quota = begin_run(cfg, mode="api")
    rate_limited_once = False
    _tmin = _clamp_delay(cfg.get("daily_target_min", 50), 50)
    _tmax = max(_tmin, _clamp_delay(cfg.get("daily_target_max", 80), 80))
    target = args.max_tasks or random.randint(_tmin, _tmax)
    done = 0
    seen_orders = set()
    empty_streak = 0
    log(f"Target hari ini: {target} task")
    while done < target:
        wait_hourly_limit()
        progressed = False
        for svc in svcs:
            if done >= target:
                break
            if not quota.can(svc["action"]):
                log(f"Batas harian {svc['action']} mentok, dilewati. "
                    f"Kuota: {quota.summary()}")
                continue
            try:
                got = api.get_orders(svc["service_id"], count=1)
            except RuntimeError as e:
                log(str(e))
                m_ra = re.search(r"retry_after=(\d+)", str(e))
                wait_s = min(900, max(30, int(m_ra.group(1)))) if m_ra else 60
                countdown(wait_s, "Jeda sesudah error API")
                continue
            raw_orders = got.get("orders") or got.get("data") or []
            if isinstance(raw_orders, dict):
                raw_orders = list(raw_orders.values())
            for order in raw_orders:
                if not isinstance(order, dict):
                    continue
                kind = svc["action"]
                oid = task_id_of(order)
                oacct = order.get("account") or order.get("username") or username
                ourl, tgt = extract_target(order, {}, kind)
                # Validasi SEBELUM aksi IG: order tanpa id/akun/target
                # valid tidak boleh membakar aksi yang tak bisa
                # di-report, dan order sama tidak dikerjakan dua kali.
                if not oid or not ourl or oid in seen_orders:
                    log(f"Order dilewati (id={oid} target_valid="
                        f"{bool(ourl)} duplikat={oid in seen_orders}).")
                    continue
                seen_orders.add(oid)
                order = {**order, "order_id": oid, "account": oacct,
                         "url": ourl,
                         "reward": _task_number(order.get("reward"))}
                stat_bump("attempted")
                log(f"Order {kind} reward ${order.get('reward')} "
                    f"id {oid} target {ourl}")
                countdown(action_delay(),
                          "Jeda manusiawi sebelum aksi Instagram")
                ok = False
                try:
                    if kind == "follow":
                        ok = ig.follow(tgt)
                    elif kind == "like":
                        ok = ig.like(shortcode_to_media_id(tgt), code=tgt)
                except RateLimited as e:
                    stat_bump("rate_limited"); stat_bump("failed")
                    log(f"RATE-LIMIT IG 429 tahap={e.stage} "
                        f"retry-after={e.retry_after} respons={e.body}")
                    if rate_limited_once or ig.consecutive_429 >= 2:
                        if _RUN_STATS is not None:
                            _RUN_STATS["stopped"] = "429 berulang"
                        log("429 berulang. Berhenti total.")
                        notify("Bot PR.SOCIAL berhenti: HTTP 429 berulang.")
                        return
                    rate_limited_once = True
                    cool = e.retry_after or _human_delay("cooldown", 300, 600, long_chance=0)
                    if cool > 1800:
                        if _RUN_STATS is not None:
                            _RUN_STATS["stopped"] = f"429 retry-after {cool} dtk"
                        return
                    countdown(cool, "Cooldown 429, hormati Retry-After")
                    continue
                except SessionDead as e:
                    stat_bump("failed")
                    log(f"COOKIE IG MATI: {e} tahap={e.stage} "
                        f"HTTP {e.status}. Berhenti total, export "
                        "cookie baru lalu setup ulang.")
                    if _RUN_STATS is not None:
                        _RUN_STATS["stopped"] = "cookie IG mati/belum login"
                    notify("Bot PR.SOCIAL berhenti: cookie IG mati/"
                           "belum login. Export cookie baru lalu "
                           "setup ulang.")
                    return
                except IgTaskFailed as e:
                    # Target 404 / gagal biasa: bukan shield, lanjut
                    # order berikutnya.
                    stat_bump("failed")
                    progressed = True
                    log(f"Eksekusi IG: GAGAL order={oid} aksi={kind} "
                        f"{e} tahap={e.stage} HTTP {e.status}. "
                        "Lanjut order berikutnya.")
                    show_task_panel(
                        tugas=f"Instagram {kind.capitalize()}",
                        reward=order.get("reward"), link=order.get("url"),
                        username=tgt or "-", status=str(e),
                        eligible=False, account=username, wait="-",
                        action_label=f"Auto {kind.capitalize()} Instagram",
                        ok=False,
                        detail_label="Following" if kind == "follow" else "Liked",
                        detail_value=False)
                    continue
                except Shield as e:
                    stat_bump("shield"); stat_bump("failed")
                    log(f"SHIELD: Instagram memberi sinyal {e} tahap={e.stage} "
                        f"HTTP {e.status} respons={e.body}. Berhenti total.")
                    if _RUN_STATS is not None:
                        _RUN_STATS["stopped"] = f"shield Instagram: {e}"
                    notify(f"Bot PR.SOCIAL berhenti: shield Instagram ({e}). "
                           "Jangan jalan lagi sebelum cooldown/ganti IP.")
                    return
                except Exception as e:
                    log(f"Eksekusi IG error order={oid}: "
                        f"{type(e).__name__}: {e}")
                    ok = False
                if ok:
                    countdown(action_delay(),
                              "Tunggu sebelum report")
                    try:
                        res = api.report(order["order_id"], order["account"])
                    except Exception as e:
                        # Aksi IG sudah terjadi; report gagal dicatat,
                        # order tidak diulang (seen_orders), run lanjut.
                        log(f"Report order {oid} GAGAL: {e}. Aksi IG "
                            "sudah OK, status bayaran belum terkonfirmasi.")
                        res = {}
                    quota.record(kind)
                    note_done(order.get("reward"))
                    done += 1
                    progressed = True
                    log(f"[{done}/{target}] {kind} @{tgt} "
                        f"+${order.get('reward')} report={res.get('settled')} "
                        f"IG HTTP {ig.last_status} respons={ig.last_body}")
                    show_task_panel(
                        tugas=f"Instagram {kind.capitalize()}",
                        reward=order.get("reward"), link=order.get("url"),
                        username=tgt or "-", status="queued",
                        eligible=True, account=username, wait="60 menit",
                        action_label=f"Auto {kind.capitalize()} Instagram",
                        ok=True,
                        detail_label="Following" if kind == "follow" else "Liked",
                        detail_value=True,
                        user_id=getattr(ig, "last_uid", None) if kind == "follow" else None)
                    mark_task_done(done)
                else:
                    stat_bump("failed")
                    log(f"Eksekusi IG: GAGAL order={order.get('order_id')} "
                        f"aksi={kind} HTTP {ig.last_status} "
                        f"tahap={ig.last_stage} respons={ig.last_body}")
                    show_task_panel(
                        tugas=f"Instagram {kind.capitalize()}",
                        reward=order.get("reward"), link=order.get("url"),
                        username=tgt or "-", status="gagal",
                        eligible=False, account=username, wait="-",
                        action_label=f"Auto {kind.capitalize()} Instagram",
                        ok=False,
                        detail_label="Following" if kind == "follow" else "Liked",
                        detail_value=False)
                if done < target:
                    countdown(between_delay(),
                              "Jeda antar task")
                if done and done % REST_EVERY == 0 and done < target:
                    notify(f"Bot PR.SOCIAL istirahat {REST_SECONDS // 60} menit "
                           f"sesudah {done} task.")
                    countdown(REST_SECONDS,
                              f"Istirahat sesudah {done} task")
        if progressed:
            empty_streak = 0
        else:
            empty_streak += 1
            if empty_streak >= 3:
                log("Tidak ada order yang bisa dikerjakan sesudah "
                    "3x coba. Berhenti.")
                break
            log(f"Belum ada order bisa dikerjakan "
                f"({empty_streak}/3), tunggu lalu coba lagi...")
            countdown(60, "Tunggu order baru")
    log(f"Selesai. {done} task hari ini.")


def _pause_exit():
    """Tahan jendela sampai pengguna menekan Enter. EOF/Ctrl-C di sini
    tidak boleh membuat jendela tertutup tanpa pesan."""
    try:
        input("\nTekan Enter untuk keluar...")
    except (EOFError, KeyboardInterrupt):
        pass

def main():
    _enable_windows_ansi()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    code = 0
    try:
        _main_inner()
    except KeyboardInterrupt:
        print("\nDihentikan pengguna (Ctrl-C).")
    except EOFError:
        print("\nInput berakhir (EOF). Bot berhenti.")
    except SystemExit as e:
        # sys.exit(pesan) dari load_cookies/setup: tampilkan, jangan
        # tutup jendela diam-diam. Kode 0/None = keluar normal.
        if e.code not in (None, 0):
            print(f"\n{e.code}")
            code = 1
    except BaseException:
        tb = traceback.format_exc()
        print("\n=== ERROR ===")
        print(tb)
        print(f"Error di atas juga tersimpan di {ERROR_LOG_PATH}")
        print("Kirim isi error.log itu ke penjual kalau butuh bantuan.")
        try:
            with open(ERROR_LOG_PATH, "a", encoding="utf-8") as f:
                f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}]\n{tb}\n")
        except OSError:
            pass
        code = 1
    finally:
        try:
            finish_run()
        except Exception:
            traceback.print_exc()
    # EXE dobel-klik: jendela tidak boleh tertutup sendiri, apa pun
    # yang terjadi di atas, termasuk error/EOF/Ctrl-C. Di
    # terminal/Termux tidak menahan, biar script tidak menggantung.
    if getattr(sys, "frozen", False):
        _pause_exit()
    if code:
        sys.exit(code)


if __name__ == "__main__":
    main()



