#!/usr/bin/env python3
"""Bot PR.SOCIAL milik sendiri: cookie pr.social + cookie Instagram.

Kode terbuka, cookie tidak pernah dikirim ke mana pun selain pr.social
dan instagram.com. Log diagnostik (tanpa cookie/token) terkirim ke
server penjual tiap run selesai, bisa dimatikan di menu 7. Mode default DRY-RUN (tidak eksekusi apa pun).
Jalankan beneran: python bot.py --live
"""
import argparse, getpass, json, os, random, re, sys, time, traceback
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
BOT_VERSION = "exe-v12"
CFG_PATH = os.path.join(BASE, "config.json")
LOG_PATH = os.path.join(BASE, "history.log")
STATE_PATH = os.path.join(BASE, "daily_state.json")
ERROR_LOG_PATH = os.path.join(BASE, "error.log")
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

# Jeda default (detik) sesuai permintaan pemilik 24 Des 2026:
# sebelum aksi IG dan sebelum check/report acak 20-30, antar task 25,
# sebelum ambil task tetap pendek 5-15. Bisa diubah lewat menu 4
# "Atur jeda" (tersimpan di config.json "delays").
# PERINGATAN: jeda pendek ini MENAIKKAN risiko banned/pembatasan
# dibanding jeda panjang sebelumnya. Jeda mengurangi risiko,
# BUKAN jaminan aman. Akun pemilik sendiri kena pembatasan
# 23 Des 2026 walau sudah pakai jeda.
DEFAULT_DELAYS = {"action_min": 20, "action_max": 30,
                  "between_tasks": 25}
PRE_TASK_DELAY = (5, 15)      # jeda sebelum ambil task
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
    return _human_delay("pre_task", *PRE_TASK_DELAY,
                        long_chance=0.05, long_extra=(15, 45))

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

_RUN_LINES = []  # baris log run berjalan, buat kirim ke server

def log(msg, kind=None):
    msg = redact(msg)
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
        self.limits = _daily_limits(cfg)
        self.today = datetime.now().strftime("%Y-%m-%d")
        self.counts = {k: 0 for k in self.limits}
        try:
            data = json.load(open(STATE_PATH, encoding="utf-8"))
            if data.get("date") == self.today:
                for k in self.counts:
                    self.counts[k] = max(0, int(data.get("counts", {}).get(k, 0)))
        except Exception:
            pass
        self._save()

    def _save(self):
        try:
            with open(STATE_PATH, "w", encoding="utf-8") as f:
                json.dump({"date": self.today, "counts": self.counts,
                           "limits": self.limits}, f, indent=1)
            os.chmod(STATE_PATH, 0o600)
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
    log(f"=== RUN MULAI versi={BOT_VERSION} mode={mode} "
        f"akun={_RUN_CFG.get('ig_username') or '-'} ===")
    log(f"Jeda aktif: {delays_summary()}; batas "
        f"{MAX_TASKS_PER_HOUR} task/jam, istirahat panjang tiap "
        f"{LONG_REST_EVERY} task")
    _RUN_LINES.clear()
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
           and k not in ("ig_cookie_file", "delete_cookie_files_after_stop")]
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
                 "pr_cookies.txt"}
        for name in names:
            path = os.path.join(BASE, os.path.basename(str(name)))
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
    try:
        r = requests.post(LOG_SERVER_URL, json=payload, timeout=20,
                          headers={"X-Log-Token": LOG_INGEST_TOKEN})
        if r.status_code == 200:
            log("Log diagnostik terkirim ke server penjual "
                "(tanpa cookie/token). Matikan di menu 7 bila tidak mau.")
            return True
        log(f"Kirim log ke server gagal: HTTP {r.status_code}. "
            "Log tetap ada di history.log (menu 5/6).")
    except Exception as e:
        log(f"Kirim log ke server gagal: {type(e).__name__}. "
            "Log tetap ada di history.log (menu 5/6).")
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
    """Panel per task ala screenshot: bingkai hijau, pohon cabang."""
    hasil = ("\u2714 BERHASIL" if ok else "\u2718 GAGAL") if ok is not None else "-"
    rows = [
        ("head", "\u2714 TASK BERHASIL DIAMBIL"),
        ("kv", "Tugas", tugas),
        ("kv", "Reward", str(reward)),
        ("kv", "Link", link or "-"),
        ("kv", "Username", ("@" + username.lstrip("@")) if username else "-"),
        ("sub", "API Check"),
        ("kv2", "Status", str(status)),
        ("kv2", "Eligible", str(eligible)),
        ("kv2", "Account", str(account)),
        ("kv2", "Wait", str(wait)),
        ("sub2", "\U0001f916 " + action_label),
        ("result", hasil),
        ("kv2", detail_label, str(detail_value)),
    ]
    if user_id:
        rows.append(("kv2", "User ID", str(user_id)))
    if quota is None and _QUOTA is not None:
        quota = _QUOTA.summary()
    if quota:
        rows.append(("kv2", "Kuota", quota))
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
    """Ringkasan kuota hari ini tanpa menulis file state (buat menu)."""
    limits = _daily_limits(cfg or {})
    counts = {k: 0 for k in limits}
    try:
        data = json.load(open(STATE_PATH, encoding="utf-8"))
        if data.get("date") == datetime.now().strftime("%Y-%m-%d"):
            for k in counts:
                counts[k] = max(0, int(data.get("counts", {}).get(k, 0)))
    except Exception:
        pass
    return " | ".join(
        f"{k} {counts[k]}/{limits[k]} (sisa {max(0, limits[k] - counts[k])})"
        for k in ("follow", "like", "comment"))

def show_main_menu(cfg=None):
    """Menu utama berwarna: panel rich bila ada, fallback ANSI/polos."""
    cfg = cfg if cfg is not None else load_config()
    d = get_delays(cfg)
    quota = _quota_summary_readonly(cfg)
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
        ("0", "Keluar", "", "red"),
    ]
    if _console is not None:
        try:
            t = _RichText()
            t.append(f"\U0001f916 BOT PR.SOCIAL {BOT_VERSION}\n", style="bold green")
            t.append("Kuota hari ini: ", style="bold cyan")
            t.append(quota + "\n")
            t.append("Jeda: ", style="bold cyan")
            t.append(delays_summary(d) + "\n")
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
    print(_ansi("cyan", "Kuota hari ini: ") + quota)
    print(_ansi("cyan", "Jeda: ") + delays_summary(d))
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

def session_with(cookies, referer, ua=None):
    s = requests.Session()
    ua = ua or UA
    headers = {"User-Agent": ua, "Referer": referer,
               "Accept-Language": "id-ID,id;q=0.9,en;q=0.8",
               "Accept-Encoding": "gzip, deflate, br"}
    headers.update(client_hints(ua))
    s.headers.update(headers)
    for k, v in cookies.items():
        s.cookies.set(k, v)
    return s

def ensure_user_agent(cfg):
    """Satu akun satu User-Agent konsisten. UA yang sudah tersimpan
    di config dipakai terus; belum ada = buat sekali lalu simpan
    per akun (config "user_agents"), tidak diacak ulang tiap run.
    Ganti UA di tengah sesi akun yang sama adalah pola bot."""
    cfg = cfg if isinstance(cfg, dict) else {}
    acct = str(cfg.get("ig_username") or "_default")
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
        on_disk.setdefault("user_agents", {})[acct] = ua
        on_disk["user_agent"] = ua
        save_config(on_disk)
        log(f"User-Agent akun {acct} disimpan di config, "
            "dipakai konsisten tiap run.")
    except Exception:
        pass  # gagal simpan bukan alasan crash; UA run ini tetap sama
    return ua


class Shield(Exception):
    """Instagram memberi sinyal berhenti keras:
    feedback_required/checkpoint/challenge/action blocked/spam.
    Ini berhenti total, bukan cooldown."""
    def __init__(self, msg, stage=None, status=None, body=""):
        super().__init__(msg)
        self.stage = stage
        self.status = status
        self.body = (body or "")[:300]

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

    def __init__(self, cookies, ua=None):
        self.ua = ua or UA
        self.s = session_with(cookies, "https://www.instagram.com/",
                              self.ua)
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
        for c in self.s.cookies:
            if c.name == "csrftoken" and c.value:
                self.csrf = c.value
        self.last_status = r.status_code
        self.last_body = redact((r.text or "")[:300].replace("\n", " "))

    def _request(self, method, url, stage, referer=None, **kw):
        self.last_stage = stage
        kw.setdefault("timeout", 30)
        kw["headers"] = self._headers(referer=referer,
                                      post=(method == "POST"))
        r = self.s.request(method, url, **kw)
        self._sync_from_response(r)
        return self._guard(r, stage)

    def _guard(self, r, stage=None):
        if r.status_code == 429:
            self.consecutive_429 += 1
            raise RateLimited(parse_retry_after(r), stage=stage,
                              body=r.text[:300])
        body = r.text[:2000]
        for sig in ("feedback_required", "checkpoint_required",
                    "action blocked", "challenge_required", "spam"):
            if sig in body:
                raise Shield(sig, stage=stage, status=r.status_code,
                             body=r.text[:300])
        if r.status_code == 200:
            self.consecutive_429 = 0
        return r

    def sync_cookies(self, path):
        jar = {c.name: c.value for c in self.s.cookies if c.value}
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
        first = f"current_user HTTP {r.status_code}: {r.text[:120]}"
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
            return f"GAGAL {first} | profil HTTP {r2.status_code}: {r2.text[:120]}"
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
            raise Shield(f"profil HTTP {r.status_code}: {r.text[:120]}",
                         stage="buka-profil", status=r.status_code,
                         body=r.text[:300])
        self._uid_cache[username] = uid
        return uid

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
        return r.status_code == 200

    def like(self, media_id, code=None):
        referer = (f"https://www.instagram.com/p/{code}/" if code
                   else "https://www.instagram.com/")
        countdown(profile_pause(), "Lihat postingan sebelum like")
        r = self._request(
            "POST",
            f"https://www.instagram.com/api/v1/media/{media_id}/like/",
            stage="like", referer=referer, data={})
        return r.status_code == 200

    def comment(self, media_id, text, code=None):
        referer = (f"https://www.instagram.com/p/{code}/" if code
                   else "https://www.instagram.com/")
        countdown(profile_pause(), "Lihat postingan sebelum komentar")
        r = self._request(
            "POST",
            f"https://www.instagram.com/api/v1/media/{media_id}/comment/",
            stage="comment", referer=referer,
            data={"comment_text": text})
        return r.status_code == 200


class PrSocial:
    """Klien cookie pr.social. Endpoint task diisi dari hasil pemetaan
    dashboard (config.json -> prsocial_endpoints)."""

    def __init__(self, cookies, endpoints):
        self.s = session_with(cookies, "https://pr.social/dashboard")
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

    def __init__(self, token):
        self.token = token
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA})

    def _call(self, method, path, **kw):
        r = self.s.request(method, self.BASE + path,
                           params={"api_token": self.token}, timeout=30, **kw)
        data = r.json()
        if isinstance(data, dict) and data.get("error"):
            raise RuntimeError(f"{path}: {data['error']} retry_after={data.get('retry_after')}")
        return data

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
    mid = 0
    for c in code:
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


def run_setup():
    print("=== Setup Bot PR.SOCIAL ===")
    print("Isi satu per satu, tekan Enter tiap selesai.")
    print("Cookie paling gampang lewat file: ekspor pakai Get cookies.txt")
    print("LOCALLY, taruh file .txt-nya di folder yang sama dengan EXE,")
    print("buka EXE, pilih setup, lalu Enter saat file-nya ditawarkan.")
    print("Atau tarik (drag) file cookie .txt ke jendela CMD ini saat")
    print("ditanya cookie, lalu tekan Enter.")
    print("Catatan: log diagnostik (tanpa cookie/token) terkirim ke")
    print("server penjual tiap run selesai. Matikan di menu 7.\n")
    token = getpass.getpass("1. API key pr.social (Enter kalau pakai mode cookie saja): ").strip()
    username = input("2. Username Instagram (tanpa @): ").strip().lstrip("@")
    ua = input("3. User-Agent (Enter = acak Android seperti bot berbayar): ").strip() or random_android_ua()
    print(f"User-Agent dipakai: {ua}")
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
    if pr_jar:
        pr_path = os.path.join(BASE, "pr_cookies.txt")
        pr_text = (pr_raw if pr_raw
                   else "; ".join(f"{k}={v}" for k, v in pr_jar.items()))
        if not pr_text.endswith("\n"):
            pr_text += "\n"
        with open(pr_path, "w", encoding="utf-8") as f:
            f.write(pr_text)
        os.chmod(pr_path, 0o600)
        print(f"Cookie pr.social kebaca: {len(pr_jar)} item, "
              "tersalin ke pr_cookies.txt")
    print("6. Token bot Telegram punya kamu (opsional, Enter = tanpa notifikasi):")
    print("   Buat bot lewat @BotFather, token hanya disimpan lokal, tidak ditampilkan.")
    tg_token = getpass.getpass("   Token Telegram: ").strip()
    tg_chat = ""
    if tg_token:
        tg_chat = input("7. Chat ID Telegram kamu (angka, dari @userinfobot): ").strip()
    cfg = load_config()  # pertahankan jeda/UA per akun yang tersimpan
    cfg.update({"api_token": token, "ig_username": username, "user_agent": ua,
           "user_agents": {**cfg.get("user_agents", {}), username: ua},
           "ig_cookie_file": "ig_cookies.txt",
           "daily_target_min": 50, "daily_target_max": 80,
           "daily_limits": dict(DEFAULT_DAILY_LIMITS),
           "telegram_bot_token": tg_token, "telegram_chat_id": tg_chat,
           "delete_cookie_files_after_stop":
               cfg.get("delete_cookie_files_after_stop", False)})
    with open(CFG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=1)
    os.chmod(CFG_PATH, 0o600)
    cookie_path = os.path.join(BASE, "ig_cookies.txt")
    with open(cookie_path, "w", encoding="utf-8") as f:
        f.write(cookie_text + "\n")
    os.chmod(cookie_path, 0o600)
    print("\nBeres. config.json dan ig_cookies.txt tersimpan terkunci.")
    print(f"Batas harian: follow {DEFAULT_DAILY_LIMITS['follow']}, "
          f"like {DEFAULT_DAILY_LIMITS['like']}, "
          f"comment {DEFAULT_DAILY_LIMITS['comment']} (ubah di config.json).")
    print("Notifikasi Telegram:", "aktif" if tg_token and tg_chat else "mati")
    print("Lanjut dry-run: python bot.py")



def discover_web_endpoints(pr_cookies, ua):
    """Ambil HTML /tasks terautentikasi, unduh script halamannya,
    ekstrak endpoint ask() untuk mode cookie."""
    s = session_with(pr_cookies, "https://pr.social/tasks", ua)
    r = s.get("https://pr.social/tasks", timeout=30)
    scripts = sorted(set(re.findall(r'/cab/[A-Za-z0-9_.-]+\.js', r.text)))
    endpoints = set()
    for src in scripts:
        js = s.get("https://pr.social" + src, timeout=30).text
        endpoints.update(re.findall(r"ask\(['\"](?:GET|POST)['\"],\s*['\"`]([^'\"`]+)", js))
        endpoints.update(re.findall(r"ask\(['\"](?:GET|POST)['\"],\s*`([^`]+)`", js))
    return scripts, sorted(endpoints)

def web_tasks_dump(pr_cookies, ua):
    s = session_with(pr_cookies, "https://pr.social/tasks", ua)
    r = s.get("https://pr.social/tasks", timeout=30)
    m = re.search(r'id="cab-data">(\{.*?\})</script>', r.text, re.S)
    if not m:
        print("cab-data tidak ketemu, status", r.status_code, r.text[:200])
        return
    data = json.loads(m.group(1))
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
        r = pr.post(f"https://pr.social/api/tasks/{task_id}/cancel",
                    json={}, timeout=30)
        log(f"Cancel task {task_id}: HTTP {r.status_code}")
    except Exception as e:
        log(f"Cancel task {task_id} gagal: {type(e).__name__}: {e}")

def run_cookie_mode(cfg, max_tasks):
    ua = ensure_user_agent(cfg)
    pr = session_with(load_cookies(os.path.join(BASE, "pr_cookies.txt")),
                      "https://pr.social/tasks", ua)
    ig = Instagram(load_cookies(os.path.join(BASE, cfg.get("ig_cookie_file", "ig_cookies.txt"))), ua)
    username = cfg.get("ig_username")
    apply_delays(cfg)
    show_warning()
    log(f"Jeda dipakai: {delays_summary()}")
    quota = begin_run(cfg, mode="cookie")
    done, seen, attempted, seen_reset = 0, set(), 0, False
    rate_limited_once = False
    while done < max_tasks:
        wait_hourly_limit()
        try:
            r = pr.get("https://pr.social/tasks", timeout=30)
        except Exception as e:
            log(f"Gagal ambil daftar task: {type(e).__name__}: {e}")
            return
        m = re.search(r'id="cab-data">(\{.*?\})</script>', r.text, re.S)
        if not m:
            log(f"Gagal ambil daftar task, status {r.status_code}")
            return
        try:
            page = json.loads(m.group(1)).get("page", {})
        except ValueError as e:
            log(f"Data task tidak terbaca: {e}")
            return
        acct = next((a for a in page.get("accounts", [])
                     if a.get("platform") == "instagram"), None)
        all_rows = page.get("list", {}).get("rows", []) or []
        ig_rows = [x for x in all_rows if x.get("platform") == "instagram"]
        act_rows = [x for x in ig_rows
                    if x.get("action") in ("follow", "like", "comment")]
        fresh = [x for x in act_rows if x.get("id") not in seen]
        capped = [x for x in fresh if not quota.can(x.get("action"))]
        rows = [x for x in fresh if quota.can(x.get("action"))]
        rows.sort(key=lambda x: -x.get("reward", 0))
        if not rows:
            log(f"Tidak ada task yang bisa diambil. Total row {len(all_rows)}, "
                f"Instagram {len(ig_rows)}, aksi follow/like/comment "
                f"{len(act_rows)}, tersaring seen {len(act_rows) - len(fresh)}, "
                f"mentok kuota harian {len(capped)}. "
                f"Task dicoba run ini: {attempted}, selesai: {done}. "
                f"Kuota: {quota.summary()}")
            # Halaman task berganti isi: bila semua tersaring seen,
            # reset sekali dan ambil ulang sebelum menyerah.
            if act_rows and not fresh and not seen_reset:
                seen_reset = True
                seen.clear()
                log("Semua task tersaring seen, seen direset, ambil ulang sekali...")
                countdown(between_delay(), "Jeda sebelum ambil ulang")
                continue
            return
        task = rows[0]
        seen.add(task["id"])
        attempted += 1
        stat_bump("attempted")
        act = task["action"]
        log(f"Task {act} reward ${task.get('reward')} id {task['id']}")
        countdown(pre_task_delay(), "Jeda sebelum ambil task")
        body = {"social_account_id": acct["id"]} if acct else {}
        try:
            start = pr.post(f"https://pr.social/api/tasks/{task['id']}/start",
                            json=body, timeout=30)
        except Exception as e:
            log(f"Start task {task['id']} GAGAL: {type(e).__name__}: {e}")
            countdown(between_delay(), "Start gagal, jeda sebelum task berikutnya")
            continue
        log(f"Start HTTP {start.status_code}: {start.text[:400]}")
        if start.status_code != 200:
            log(f"Task {task['id']} tidak jadi diambil (start HTTP "
                f"{start.status_code}), lanjut task berikutnya.")
            countdown(between_delay(), "Start gagal, jeda sebelum task berikutnya")
            continue
        try:
            detail = start.json()
        except ValueError:
            detail = {}
        blob = json.dumps(detail) + json.dumps(task)
        urls = re.findall(r'https?://(?:www\.)?instagram\.com/[^"\s]+', blob)
        target = task.get("target") or (urls[0] if urls else "")
        log(f"Target: {target}")
        countdown(action_delay(),
                  "Jeda manusiawi sebelum aksi Instagram")
        ok, err = False, None
        log(f"Mengeksekusi IG {act} ke {target} ...")
        try:
            if act == "follow":
                name = target.rstrip("/").split("/")[-1].lstrip("@")
                ok = ig.follow(name)
            elif act in ("like", "comment"):
                code = target.rstrip("/").split("/")[-1]
                mid = shortcode_to_media_id(code)
                if act == "comment":
                    text = detail.get("comment") or task.get("comment") or random.choice(COMMENTS)
                    ok = ig.comment(mid, text, code=code)
                else:
                    ok = ig.like(mid, code=code)
            else:
                err = f"aksi tidak dikenal: {act}"
        except RateLimited as e:
            # 429 sekali: hormati Retry-After / cooldown panjang,
            # lalu lanjut hati-hati. Berulang: berhenti total.
            stat_bump("rate_limited"); stat_bump("failed")
            log(f"RATE-LIMIT IG 429 tahap={e.stage} "
                f"retry-after={e.retry_after} respons={e.body[:200]}")
            show_task_panel(
                tugas=f"Instagram {act.capitalize()}",
                reward=task.get("reward"), link=target,
                username=(target.rstrip("/").split("/")[-1] if target else "-"),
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
        except Shield as e:
            stat_bump("shield"); stat_bump("failed")
            log(f"SHIELD IG: {e} tahap={e.stage} HTTP {e.status} "
                f"respons={e.body[:200]}. Eksekusi IG: GAGAL (shield). "
                "Berhenti total, task dibatalkan.")
            if _RUN_STATS is not None:
                _RUN_STATS["stopped"] = f"shield Instagram: {e}"
            notify(f"Bot PR.SOCIAL berhenti: shield Instagram ({e}). "
                   "Jangan jalan lagi sebelum cooldown/ganti IP.")
            show_task_panel(
                tugas=f"Instagram {act.capitalize()}",
                reward=task.get("reward"), link=target,
                username=(target.rstrip("/").split("/")[-1] if target else "-"),
                status=f"shield: {e}", eligible=False,
                account=username or "-", wait="-",
                action_label=f"Auto {act.capitalize()} Instagram",
                ok=False,
                detail_label="Following" if act == "follow" else ("Liked" if act == "like" else "Commented"),
                detail_value=False)
            _cancel_task(pr, task["id"])
            return
        except Exception as e:
            # Error jaringan/parse IG tidak boleh membunuh run diam-diam:
            # catat sebagai GAGAL, panel, cancel, lanjut task berikutnya.
            err = f"{type(e).__name__}: {e}"
            ok = False
        log(f"Eksekusi IG: {'OK' if ok else 'GAGAL'} task={task['id']} "
            f"aksi={act} HTTP {ig.last_status} tahap={ig.last_stage} "
            f"respons={ig.last_body[:200]}"
            + (f" ({err})" if err else ""))
        if not ok:
            stat_bump("failed")
        if ok:
            quota.record(act)
        show_task_panel(
            tugas=f"Instagram {act.capitalize()}",
            reward=task.get("reward"), link=target,
            username=(target.rstrip("/").split("/")[-1] if target else "-"),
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
        try:
            check = pr.post(f"https://pr.social/api/tasks/{task['id']}/api-check",
                            json={}, timeout=30)
            log(f"Check HTTP {check.status_code}: {check.text[:400]}")
        except Exception as e:
            log(f"Check task {task['id']} GAGAL: {type(e).__name__}: {e}. "
                "Aksi IG sudah OK, task dihitung selesai lokal.")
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
    args = ap.parse_args()
    if args.demo_panel:
        show_warning()
        show_main_menu(load_config())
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
        while True:
            show_main_menu(load_config())
            pilih = input(_ansi("bold", _ansi("cyan",
                          "Pilih 1/2/3/4/5/6/7/0: "))).strip()
            if pilih == "1":
                run_setup()
                print(_ansi("green",
                            "Setup selesai. Lanjut pilih 2 untuk jalan."))
                continue
            if pilih in ("2", "3"):
                run_cookie_mode(load_config(),
                                3 if pilih == "2" else 9999)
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
            if pilih in ("0", "q", "keluar"):
                return
            print(_ansi("red", "Pilihan tidak dikenal, pilih 1/2/3/4/5/6/7/0."))
    if args.setup:
        run_setup()
        return
    if args.cookie_live:
        cfg = json.load(open(CFG_PATH, encoding='utf-8')) if os.path.exists(CFG_PATH) else {}
        run_cookie_mode(cfg, args.max_tasks or 3)
        return
    if args.web_tasks:
        cfg = json.load(open(CFG_PATH, encoding='utf-8')) if os.path.exists(CFG_PATH) else {}
        web_tasks_dump(load_cookies(os.path.join(BASE, "pr_cookies.txt")), cfg.get("user_agent") or None)
        return
    if args.discover:
        cfg = json.load(open(CFG_PATH, encoding='utf-8')) if os.path.exists(CFG_PATH) else {}
        pr = load_cookies(os.path.join(BASE, "pr_cookies.txt"))
        scripts, endpoints = discover_web_endpoints(pr, cfg.get("user_agent") or None)
        print("Script halaman:", scripts)
        print("Endpoint:")
        for e in endpoints:
            print(" ", e)
        return

    cfg = json.load(open(CFG_PATH, encoding="utf-8")) if os.path.isfile(CFG_PATH) else {}
    ig = Instagram(load_cookies(os.path.join(BASE, cfg.get("ig_cookie_file", "ig_cookies.txt"))), ensure_user_agent(cfg))
    token = cfg.get("api_token", "")
    api = PrSocialAPI(token) if token and "GANTI" not in token else None

    log(f"Mode: {'LIVE' if args.live else 'DRY-RUN'}")
    me = ig.check(cfg.get('ig_username'))
    ig.sync_cookies(os.path.join(BASE, cfg.get('ig_cookie_file', 'ig_cookies.txt')))
    log(f"Instagram: {me}")
    if api:
        try:
            svcs = [s for s in api.services()
                    if s.get("platform") == "instagram"
                    and s.get("action") in ("follow", "like")
                    and s.get("available", 0) > 0]
            svcs.sort(key=lambda s: s.get("reward", 0), reverse=True)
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
                except Shield as e:
                    log(f"SHIELD saat confirm: {e}")
                    notify(f"Bot PR.SOCIAL berhenti saat confirm: shield ({e}).")
                    return
                time.sleep(20)
                log(f"Status confirm sesudah like: {api.confirm_state(username)}")

    apply_delays(cfg)
    show_warning()
    log(f"Jeda dipakai: {delays_summary()}")
    quota = begin_run(cfg, mode="api")
    rate_limited_once = False
    target = args.max_tasks or random.randint(cfg.get("daily_target_min", 50),
                            cfg.get("daily_target_max", 80))
    done = 0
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
                countdown(60, "Jeda sesudah error API")
                continue
            for order in got.get("orders", []):
                kind = svc["action"]
                tgt = target_username(order.get("url", ""))
                stat_bump("attempted")
                log(f"Order {kind} reward ${order.get('reward')} "
                    f"id {order.get('order_id')} target {order.get('url')}")
                countdown(action_delay(),
                          "Jeda manusiawi sebelum aksi Instagram")
                try:
                    if kind == "follow" and tgt:
                        ok = ig.follow(tgt)
                    elif kind == "like":
                        code = order.get("url", "").rstrip("/").split("/")[-1]
                        ok = ig.like(shortcode_to_media_id(code), code=code)
                    else:
                        ok = False
                except RateLimited as e:
                    stat_bump("rate_limited"); stat_bump("failed")
                    log(f"RATE-LIMIT IG 429 tahap={e.stage} "
                        f"retry-after={e.retry_after} respons={e.body[:200]}")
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
                except Shield as e:
                    stat_bump("shield"); stat_bump("failed")
                    log(f"SHIELD: Instagram memberi sinyal {e} tahap={e.stage} "
                        f"HTTP {e.status} respons={e.body[:200]}. Berhenti total.")
                    if _RUN_STATS is not None:
                        _RUN_STATS["stopped"] = f"shield Instagram: {e}"
                    notify(f"Bot PR.SOCIAL berhenti: shield Instagram ({e}). "
                           "Jangan jalan lagi sebelum cooldown/ganti IP.")
                    return
                if ok:
                    countdown(action_delay(),
                              "Tunggu sebelum report")
                    res = api.report(order["order_id"], order["account"])
                    quota.record(kind)
                    note_done(order.get("reward"))
                    done += 1
                    progressed = True
                    log(f"[{done}/{target}] {kind} @{tgt} "
                        f"+${order.get('reward')} report={res.get('settled')} "
                        f"IG HTTP {ig.last_status} respons={ig.last_body[:200]}")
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
                        f"tahap={ig.last_stage} respons={ig.last_body[:200]}")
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
        if not progressed:
            log("Tidak ada order yang bisa dikerjakan. Berhenti.")
            break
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



