#!/usr/bin/env python3
"""Bot PR.SOCIAL milik sendiri: cookie pr.social + cookie Instagram.

Kode terbuka, cookie tidak pernah dikirim ke mana pun selain pr.social
dan instagram.com. Mode default DRY-RUN (tidak eksekusi apa pun).
Jalankan beneran: python bot.py --live
"""
import argparse, getpass, json, os, random, re, sys, time
from datetime import datetime

try:
    import requests
except ImportError:
    sys.exit("Install dulu: pip install requests")

BASE = os.path.dirname(os.path.abspath(__file__))
CFG_PATH = os.path.join(BASE, "config.json")
LOG_PATH = os.path.join(BASE, "history.log")

# Jeda antar task (detik, acak): lebih panjang & manusiawi.
# Jeda MENGURANGI risiko banned/pembatasan, BUKAN jaminan aman.
# Akun pemilik sendiri kena pembatasan 23 Des 2026 walau sudah pakai jeda.
DELAYS = {"follow": (90, 180), "comment": (120, 240), "like": (60, 120)}
PRE_ACTION_DELAY = (8, 25)    # jeda sesudah start task, sebelum aksi IG
CHECK_DELAY = (30, 60)        # jeda sesudah aksi, sebelum api-check/report
LONG_REST_EVERY = 5           # istirahat panjang tiap N task selesai
LONG_REST = (300, 600)        # 5-10 menit
MAX_TASKS_PER_HOUR = 15       # batas keras task selesai per jam
REST_EVERY = 20
REST_SECONDS = 30 * 60
DAILY_TARGET = (50, 80)

UA = ("Mozilla/5.0 (Linux; Android 13; SM-S918B) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.6099.230 Mobile Safari/537.36")


def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")


# ---------- Tampilan panel (rich bila ada, fallback ANSI manual) ----------
try:
    from rich.console import Console as _RichConsole
    from rich.panel import Panel as _RichPanel
    from rich.text import Text as _RichText
    _console = _RichConsole()
except Exception:
    _console = None

_C = {"reset": "\033[0m", "green": "\033[92m", "cyan": "\033[96m",
      "magenta": "\033[95m", "bold": "\033[1m", "red": "\033[91m",
      "yellow": "\033[93m"}

def _ansi(code, text):
    if not sys.stdout.isatty():
        return text
    return _C[code] + text + _C["reset"]

WARNING = ("PERINGATAN: jeda panjang mengurangi risiko banned/pembatasan, "
           "BUKAN jaminan aman. Akun pemilik bot ini sendiri kena "
           "pembatasan 23 Des 2026. Pakai akun cadangan, jangan akun utama.")

def show_warning():
    print(_ansi("yellow", WARNING), flush=True)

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
        sys.stdout.write(f"\r\U0001f916 {label}: {m:02d}:{sec:02d}   ")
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
        countdown(random.randint(*LONG_REST),
                  f"Istirahat panjang sesudah {done_count} task")

def show_task_panel(tugas, reward, link, username, status="-", eligible="-",
                    account="-", wait="-", action_label="Auto Instagram",
                    ok=None, detail_label="Following", detail_value="-",
                    user_id=None):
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
    if _console is not None:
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
    width = max(len(re.sub(r"\033\[[0-9;]*m", "", x)) for x in lines) + 2
    title = " PR.SOCIAL "
    top = "\u250c\u2500" + title + "\u2500" * max(0, width - len(title) - 1) + "\u2510"
    print(_ansi("green", top))
    for x in lines:
        print(_ansi("green", "\u2502 ") + x)
    print(_ansi("green", "\u2514" + "\u2500" * width + "\u2518"), flush=True)


def load_cookies(path):
    """Baca cookie format header (a=b; c=d) atau Netscape cookies.txt."""
    if not os.path.isfile(path):
        sys.exit(f"File cookie tidak ada: {path}")
    text = open(path, encoding="utf-8").read().strip()
    jar = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "\t" in line:  # Netscape
            parts = line.split("\t")
            if len(parts) >= 7:
                jar[parts[5]] = parts[6]
        else:  # header
            for pair in line.split(";"):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    jar[k.strip()] = v.strip()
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

def session_with(cookies, referer, ua=None):
    s = requests.Session()
    ua = ua or UA
    headers = {"User-Agent": ua, "Referer": referer,
               "Accept-Language": "id-ID,id;q=0.9,en;q=0.8"}
    m = re.search(r"Chrome/(\d+)", ua)
    if m and "Android" in ua:  # Client Hints sinkron dengan UA Android
        v = m.group(1)
        headers.update({
            "sec-ch-ua": f'"Chromium";v="{v}", "Google Chrome";v="{v}", "Not-A.Brand";v="99"',
            "sec-ch-ua-mobile": "?1",
            "sec-ch-ua-platform": '"Android"'})
    s.headers.update(headers)
    for k, v in cookies.items():
        s.cookies.set(k, v)
    return s


class Shield(Exception):
    """Instagram memberi sinyal berhenti: feedback_required/checkpoint/block."""


class Instagram:
    def __init__(self, cookies, ua=None):
        self.s = session_with(cookies, "https://www.instagram.com/", ua)
        self.csrf = cookies.get("csrftoken", "")
        self.user_id = cookies.get("ds_user_id", "")
        self.last_uid = None

    def _headers(self):
        return {"X-CSRFToken": self.csrf, "X-IG-App-ID": "936619743392459",
                "X-Requested-With": "XMLHttpRequest",
                "Origin": "https://www.instagram.com"}

    def sync_cookies(self, path):
        jar = {c.name: c.value for c in self.s.cookies if c.value}
        if "sessionid" in jar:
            with open(path, "w", encoding="utf-8") as f:
                f.write("; ".join(f"{k}={v}" for k, v in jar.items()) + "\n")
            os.chmod(path, 0o600)

    def check(self, username=None):
        try:
            self.s.get("https://www.instagram.com/", timeout=30)
        except requests.RequestException:
            pass
        r = self.s.get("https://www.instagram.com/api/v1/accounts/current_user/",
                       headers=self._headers(), timeout=30)
        if r.status_code == 200:
            try:
                name = r.json().get("user", {}).get("username")
                if name:
                    return name
            except ValueError:
                pass
        first = f"current_user HTTP {r.status_code}: {r.text[:120]}"
        if username:
            r2 = self.s.get("https://www.instagram.com/api/v1/users/web_profile_info/",
                            params={"username": username},
                            headers=self._headers(), timeout=30)
            if r2.status_code == 200:
                try:
                    u = r2.json()["data"]["user"]
                    return f"{u['username']} (via profil, {first})"
                except (ValueError, KeyError, TypeError):
                    pass
            return f"GAGAL {first} | profil HTTP {r2.status_code}: {r2.text[:120]}"
        return f"GAGAL {first}"

    def _guard(self, r):
        if r.status_code == 429:
            raise Shield("HTTP 429 rate-limit")
        body = r.text[:2000]
        for sig in ("feedback_required", "checkpoint_required",
                    "action blocked", "challenge_required", "spam"):
            if sig in body:
                raise Shield(sig)
        return r

    def user_id_of(self, username):
        r = self._guard(self.s.get(
            "https://www.instagram.com/api/v1/users/web_profile_info/",
            params={"username": username}, headers=self._headers(), timeout=30))
        try:
            return r.json()["data"]["user"]["id"]
        except (ValueError, KeyError, TypeError):
            raise Shield(f"profil HTTP {r.status_code}: {r.text[:120]}")

    def follow(self, username):
        uid = self.user_id_of(username)
        self.last_uid = uid
        r = self._guard(self.s.post(
            f"https://www.instagram.com/api/v1/friendships/create/{uid}/",
            headers=self._headers(), timeout=30))
        return r.status_code == 200

    def like(self, media_id):
        r = self._guard(self.s.post(
            f"https://www.instagram.com/api/v1/media/{media_id}/like/",
            headers=self._headers(), timeout=30))
        return r.status_code == 200

    def comment(self, media_id, text):
        r = self._guard(self.s.post(
            f"https://www.instagram.com/api/v1/media/{media_id}/comment/",
            data={"comment_text": text}, headers=self._headers(), timeout=30))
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



def run_setup():
    print("=== Setup Bot PR.SOCIAL ===")
    print("Isi satu per satu, tekan Enter tiap selesai.\n")
    token = getpass.getpass("1. API key pr.social (Enter kalau pakai mode cookie saja): ").strip()
    username = input("2. Username Instagram (tanpa @): ").strip().lstrip("@")
    ua = input("3. User-Agent (Enter = acak Android seperti bot berbayar): ").strip() or random_android_ua()
    print(f"User-Agent dipakai: {ua}")
    print("4. Cookie Instagram: tempel sekarang.")
    print("   Format header satu baris, atau Netscape banyak baris.")
    print("   Selesai tempel, tekan Enter sekali lagi. Kalau macet, ketik END lalu Enter.")
    lines = []
    while True:
        line = input()
        stripped = line.strip()
        if stripped == "END":
            break
        if not stripped or stripped.startswith("#"):
            # baris kosong di tengah paste Netscape jangan mengakhiri input;
            # selesai hanya kalau sessionid sudah masuk
            if lines:
                break
            continue
        lines.append(stripped)
    # Normalisasi: terima header / Netscape, buang duplikat (paste dobel di Termux)
    jar = {}
    for line in lines:
        parts = line.split()
        if len(parts) >= 7 and parts[0].endswith("instagram.com"):
            jar.setdefault(parts[5], parts[6])
        else:
            for pair in line.split(";"):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    if v.strip():
                        jar.setdefault(k.strip(), v.strip())
    if "sessionid" not in jar:
        sys.exit("Cookie tidak mengandung sessionid. Ulangi setup, salin semua cookie IG.")
    cookie_text = "; ".join(f"{k}={v}" for k, v in jar.items())
    print(f"Cookie IG kebaca: {len(jar)} item ({', '.join(sorted(jar))})")
    print("5. Cookie pr.social (mode cookie, Enter kalau skip): tempel, lalu Enter di baris kosong.")
    pr_lines = []
    while True:
        line = input()
        stripped = line.strip()
        if stripped == "END":
            break
        if not stripped or stripped.startswith("#"):
            if pr_lines:
                break
            continue
        pr_lines.append(stripped)
    pr_jar = {}
    for line in pr_lines:
        parts = line.split()
        if len(parts) >= 7 and "pr.social" in parts[0]:
            pr_jar.setdefault(parts[5], parts[6])
        else:
            for pair in line.split(";"):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    if v.strip():
                        pr_jar.setdefault(k.strip(), v.strip())
    if pr_jar:
        pr_path = os.path.join(BASE, "pr_cookies.txt")
        with open(pr_path, "w", encoding="utf-8") as f:
            f.write("; ".join(f"{k}={v}" for k, v in pr_jar.items()) + "\n")
        os.chmod(pr_path, 0o600)
        print(f"Cookie pr.social kebaca: {len(pr_jar)} item")
    cfg = {"api_token": token, "ig_username": username, "user_agent": ua,
           "ig_cookie_file": "ig_cookies.txt",
           "daily_target_min": 50, "daily_target_max": 80}
    with open(CFG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=1)
    os.chmod(CFG_PATH, 0o600)
    cookie_path = os.path.join(BASE, "ig_cookies.txt")
    with open(cookie_path, "w", encoding="utf-8") as f:
        f.write(cookie_text + "\n")
    os.chmod(cookie_path, 0o600)
    print("\nBeres. config.json dan ig_cookies.txt tersimpan terkunci.")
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

def run_cookie_mode(cfg, max_tasks):
    ua = cfg.get("user_agent") or random_android_ua()
    pr = session_with(load_cookies(os.path.join(BASE, "pr_cookies.txt")),
                      "https://pr.social/tasks", ua)
    ig = Instagram(load_cookies(os.path.join(BASE, cfg.get("ig_cookie_file", "ig_cookies.txt"))), ua)
    username = cfg.get("ig_username")
    show_warning()
    done, seen = 0, set()
    while done < max_tasks:
        wait_hourly_limit()
        r = pr.get("https://pr.social/tasks", timeout=30)
        m = re.search(r'id="cab-data">(\{.*?\})</script>', r.text, re.S)
        if not m:
            log(f"Gagal ambil daftar task, status {r.status_code}")
            return
        page = json.loads(m.group(1)).get("page", {})
        acct = next((a for a in page.get("accounts", [])
                     if a.get("platform") == "instagram"), None)
        rows = [x for x in page.get("list", {}).get("rows", [])
                if x.get("platform") == "instagram" and x.get("id") not in seen
                and x.get("action") in ("follow", "like", "comment")]
        rows.sort(key=lambda x: -x.get("reward", 0))
        if not rows:
            log("Tidak ada task Instagram di halaman ini.")
            return
        task = rows[0]
        seen.add(task["id"])
        log(f"Task {task['action']} reward ${task.get('reward')} id {task['id']}")
        countdown(random.randint(5, 15), "Jeda sebelum ambil task")
        body = {"social_account_id": acct["id"]} if acct else {}
        start = pr.post(f"https://pr.social/api/tasks/{task['id']}/start", json=body, timeout=30)
        log(f"Start HTTP {start.status_code}: {start.text[:400]}")
        if start.status_code != 200:
            countdown(random.randint(30, 90), "Start gagal, jeda sebelum task berikutnya")
            continue
        try:
            detail = start.json()
        except ValueError:
            detail = {}
        blob = json.dumps(detail) + json.dumps(task)
        urls = re.findall(r'https?://(?:www\.)?instagram\.com/[^"\s]+', blob)
        target = task.get("target") or (urls[0] if urls else "")
        log(f"Target: {target}")
        countdown(random.randint(*PRE_ACTION_DELAY),
                  "Jeda manusiawi sebelum aksi Instagram")
        ok = False
        try:
            if "follow" in task["action"]:
                name = target.rstrip("/").split("/")[-1].lstrip("@")
                ok = ig.follow(name)
            elif "like" in task["action"] or "comment" in task["action"]:
                code = target.rstrip("/").split("/")[-1]
                mid = shortcode_to_media_id(code)
                if "comment" in task["action"]:
                    text = detail.get("comment") or task.get("comment") or random.choice(COMMENTS)
                    ok = ig.comment(mid, text)
                else:
                    ok = ig.like(mid)
        except Shield as e:
            log(f"SHIELD IG: {e}. Berhenti total, task dibatalkan.")
            pr.post(f"https://pr.social/api/tasks/{task['id']}/cancel", json={}, timeout=30)
            return
        log(f"Eksekusi IG: {'OK' if ok else 'GAGAL'}")
        act = task["action"]
        show_task_panel(
            tugas=f"Instagram {act.capitalize()}",
            reward=task.get("reward"), link=target,
            username=(target.rstrip("/").split("/")[-1] if target else "-"),
            status="queued" if ok else "gagal",
            eligible=bool(ok), account=username or "-",
            wait="60 menit",
            action_label=f"Auto {act.capitalize()} Instagram",
            ok=ok,
            detail_label="Following" if act == "follow" else ("Liked" if act == "like" else "Commented"),
            detail_value=bool(ok),
            user_id=getattr(ig, "last_uid", None) if act == "follow" else None)
        if not ok:
            pr.post(f"https://pr.social/api/tasks/{task['id']}/cancel", json={}, timeout=30)
            countdown(random.randint(*DELAYS.get(act, (60, 120))),
                      "Jeda antar task")
            continue
        countdown(random.randint(*CHECK_DELAY), "Tunggu sebelum check")
        check = pr.post(f"https://pr.social/api/tasks/{task['id']}/api-check", json={}, timeout=30)
        log(f"Check HTTP {check.status_code}: {check.text[:400]}")
        done += 1
        mark_task_done(done)
        if done < max_tasks:
            countdown(random.randint(*DELAYS.get(act, (60, 120))),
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
    if os.path.exists(LICENSE_FILE):
        key = open(LICENSE_FILE).read().strip()
        days = valid_key(key)
        if days:
            meta_path = LICENSE_FILE + ".json"
            now = int(time.time())
            if os.path.exists(meta_path):
                meta = json.load(open(meta_path))
            else:
                meta = {"start": now, "days": days}
                json.dump(meta, open(meta_path, "w"))
            if now < meta["start"] + meta["days"] * 86400:
                return True
            log("Lisensi kedaluwarsa.")
        else:
            log("Lisensi tidak valid untuk perangkat ini.")
    print(f"Device ID: {device_id()}")
    print("Kirim Device ID ke penjual, lalu tempel key di sini:")
    key = input("Key: ").strip()
    if valid_key(key):
        open(LICENSE_FILE, "w").write(key)
        try:
            os.chmod(LICENSE_FILE, 0o600)
        except OSError:
            pass
        print("Lisensi aktif.")
        return True
    print("Key salah.")
    return False


def main():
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
    ap.add_argument("--max-tasks", type=int, default=0,
                    help="batasi jumlah task (buat test, mis. 3)")
    args = ap.parse_args()
    if args.demo_panel:
        show_warning()
        show_task_panel(tugas="Instagram Follow", reward=0.0019,
                        link="https://www.instagram.com/contoh/",
                        username="contoh", status="queued", eligible=True,
                        account="akun_cadangan", wait="60 menit",
                        action_label="Auto Follow Instagram", ok=True,
                        detail_label="Following", detail_value=True,
                        user_id=1234567890)
        countdown(2, "Demo hitung mundur")
        return
    if os.environ.get('PRBOT_LICENSE') == '1' and not check_license():
        input("Enter untuk keluar...")
        return
    if not (args.setup or args.cookie_live or args.web_tasks or args.discover or args.live):
        print()
        print("=== Bot PR.SOCIAL ===")
        print("1. Setup (isi username + cookie)")
        print("2. Jalan mode cookie (3 task)")
        print("3. Jalan mode cookie (tanpa batas)")
        pilih = input("Pilih 1/2/3: ").strip()
        if pilih == "1":
            run_setup()
            input("Setup selesai. Enter untuk keluar, lalu buka lagi dan pilih 2...")
            return
        if pilih in ("2", "3"):
            cfg = json.load(open(CFG_PATH, encoding='utf-8')) if os.path.exists(CFG_PATH) else {}
            run_cookie_mode(cfg, 3 if pilih == "2" else 9999)
            input("Selesai. Enter untuk keluar...")
            return
        print("Pilihan tidak dikenal.")
        input("Enter untuk keluar...")
        return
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
    ig = Instagram(load_cookies(os.path.join(BASE, cfg.get("ig_cookie_file", "ig_cookies.txt"))), cfg.get("user_agent") or None)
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
                    log(f"Hasil like penanda: {ig.like(mid)}")
                except Shield as e:
                    log(f"SHIELD saat confirm: {e}")
                    return
                time.sleep(20)
                log(f"Status confirm sesudah like: {api.confirm_state(username)}")

    show_warning()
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
            try:
                got = api.get_orders(svc["service_id"], count=1)
            except RuntimeError as e:
                log(str(e))
                countdown(60, "Jeda sesudah error API")
                continue
            for order in got.get("orders", []):
                kind = svc["action"]
                tgt = target_username(order.get("url", ""))
                countdown(random.randint(*PRE_ACTION_DELAY),
                          "Jeda manusiawi sebelum aksi Instagram")
                try:
                    if kind == "follow" and tgt:
                        ok = ig.follow(tgt)
                    elif kind == "like":
                        code = order.get("url", "").rstrip("/").split("/")[-1]
                        ok = ig.like(shortcode_to_media_id(code))
                    else:
                        ok = False
                except Shield as e:
                    log(f"SHIELD: Instagram memberi sinyal {e}. Berhenti total.")
                    return
                if ok:
                    countdown(random.randint(*CHECK_DELAY),
                              "Tunggu sebelum report")
                    res = api.report(order["order_id"], order["account"])
                    done += 1
                    progressed = True
                    log(f"[{done}/{target}] {kind} @{tgt} "
                        f"+${order.get('reward')} report={res.get('settled')}")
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
                    countdown(random.randint(*DELAYS.get(kind, (60, 120))),
                              "Jeda antar task")
                if done and done % REST_EVERY == 0 and done < target:
                    countdown(REST_SECONDS,
                              f"Istirahat sesudah {done} task")
        if not progressed:
            log("Tidak ada order yang bisa dikerjakan. Berhenti.")
            break
    log(f"Selesai. {done} task hari ini.")


if __name__ == "__main__":
    main()



