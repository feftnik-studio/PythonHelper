import os
import sys
import re
import ast
import json
import time
import hashlib
import shutil
import tempfile
import zipfile
import threading
import subprocess
import webbrowser
import urllib.request
import urllib.error
import traceback
import argparse
from datetime import datetime
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse
import socketserver

__version__ = "1.6.1"
GITHUB_REPO = "feftnik-studio/PythonHelper"
GITHUB_URL = f"https://github.com/{GITHUB_REPO}"
NOTIF_URL = f"https://raw.githubusercontent.com/{GITHUB_REPO}/refs/heads/main/NOTIF"
HOST = "127.0.0.1"
PORT = 8765

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.join(BASE_DIR, ".env")
CONFIG_FILE = os.path.join(BASE_DIR, "pythonhelper.toml")
LOG_FILE = os.path.join(BASE_DIR, "pythonhelper.log")
HISTORY_FILE = os.path.join(BASE_DIR, "history.json")
DEFAULT_SAVE_DIR = os.path.join(os.path.expanduser("~"), "PythonHelper_Output")
NOTIF_CACHE_FILE = os.path.join(tempfile.gettempdir(), "pythonhelper_last_notif.txt")

def _load_env_file():
    if not os.path.isfile(ENV_FILE):
        return
    try:
        with open(ENV_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
    except Exception:
        pass

_load_env_file()

OPENROUTER_KEY = os.environ.get("OPENROUTER_API_KEY", "")
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_MODEL = os.environ.get("OPENROUTER_MODEL", "meta-llama/llama-3.1-8b-instruct:free")

DISCORD_CLIENT_ID = os.environ.get("PYTHONHELPER_DISCORD_ID", "1584254086528761958")
DISCORD_CLIENT_ID_FALLBACK = os.environ.get("PYTHONHELPER_DISCORD_ID_FALLBACK", "")

STDLIB = set(sys.builtin_module_names) | {
    "os","sys","re","json","time","datetime","math","random","threading",
    "subprocess","tkinter","shutil","tempfile","zipfile","pathlib","typing",
    "collections","itertools","functools","ast","urllib","http","socket","ssl",
    "email","base64","hashlib","logging","unittest","sqlite3","csv","xml","html",
    "io","traceback","warnings","pickle","struct","platform","uuid","queue",
    "copy","glob","argparse","configparser","ctypes","decimal","enum","fcntl",
    "getpass","gettext","importlib","inspect","ipaddress","keyword","locale",
    "mimetypes","multiprocessing","operator","optparse","pdb","pprint","profile",
    "pty","pwd","runpy","secrets","select","shelve","signal","smtplib","stat",
    "statistics","string","symtable","tabnanny","tarfile","telnetlib","textwrap",
    "this","timeit","token","tokenize","trace","tracemalloc","types","unicodedata",
    "venv","wave","weakref","webbrowser","wsgiref","zlib","dataclasses",
    "contextlib","asyncio","concurrent","difflib","filecmp","fnmatch","formatter",
    "fractions","ftplib","graphlib","grp","gzip","hmac","imaplib","imghdr","imp",
    "netrc","nis","nntplib","numbers","ossaudiodev","pipes","poplib","posix",
    "posixpath","quopri","readline","reprlib","resource","rlcompleter","sched",
    "sndhdr","spwd","sunau","sysconfig","syslog","termios","tty","uu","xdrlib",
    "zipapp","zipimport","zoneinfo","pytest",
}

IMPORT_TO_PACKAGE = {
    "cv2":"opencv-python","PIL":"Pillow","sklearn":"scikit-learn",
    "skimage":"scikit-image","yaml":"PyYAML","bs4":"beautifulsoup4",
    "dotenv":"python-dotenv","Crypto":"pycryptodome","win32api":"pywin32",
    "win32con":"pywin32","win32gui":"pywin32","win32com":"pywin32",
    "MySQLdb":"mysqlclient","psycopg2":"psycopg2-binary","fitz":"PyMuPDF",
    "docx":"python-docx","pptx":"python-pptx","serial":"pyserial",
    "magic":"python-magic",
}

STATE = {
    "script_path": None, "work_dir": None, "temp_dir": None,
    "script_content": "", "script_files": [],
    "log_lines": [], "status": "Готов", "status_color": "green",
    "busy": False, "stage": 0, "pending_install_prompt": None,
    "process": None, "lock": threading.Lock(),
    "update_info": None, "notification": None,
    "theme": "dark", "discord_rpc": True, "use_venv": False,
    "venv_cache": True, "timeout_sec": 0, "memory_mb": 0,
    "model": OPENROUTER_MODEL,
    "rpc": None, "rpc_lock": threading.Lock(),
    "rpc_error": None, "rpc_ready": False, "rpc_status_text": "Не подключено",
    "project_name": "my_project",
    "dep_cache": {}, "history": [], "req_file_deps": [],
    "config": {}, "hooks": {"pre_install": [], "post_install": [], "pre_run": [], "post_run": []},
    "venv_cache_dir": os.path.join(os.path.expanduser("~"), ".pythonhelper", "venvs"),
}

def file_log(msg):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass

def slog(msg):
    print(f"[NOTIF] {msg}", flush=True)

def log(text, tag=None):
    with STATE["lock"]:
        STATE["log_lines"].append({"text": text, "tag": tag})
        if len(STATE["log_lines"]) > 5000:
            STATE["log_lines"] = STATE["log_lines"][-3000:]
    if tag in ("error", "warn"):
        file_log(f"{tag.upper()}: {text}")

def set_status(text, color="green", busy=False, stage=None):
    with STATE["lock"]:
        STATE["status"] = text; STATE["status_color"] = color; STATE["busy"] = busy
        if stage is not None: STATE["stage"] = stage

def load_config():
    data = {}
    path = CONFIG_FILE
    if not os.path.isfile(path):
        alt = os.path.splitext(path)[0] + ".json"
        if os.path.isfile(alt): path = alt
        else: return
    try:
        if path.endswith(".json"):
            with open(path, "r", encoding="utf-8") as f: data = json.load(f)
        else:
            section = None
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    s = line.strip()
                    if not s or s.startswith("#"): continue
                    if s.startswith("[") and s.endswith("]"):
                        section = s[1:-1].strip(); data.setdefault(section, {})
                        continue
                    if "=" not in s: continue
                    k, v = s.split("=", 1)
                    k, v = k.strip(), v.strip().strip('"').strip("'")
                    if v.lower() in ("true", "false"): val = v.lower() == "true"
                    elif re.fullmatch(r"-?\d+", v): val = int(v)
                    else: val = v
                    if section: data.setdefault(section, {})[k] = val
                    else: data[k] = val
    except Exception as e:
        file_log(f"Ошибка конфига: {e}"); return

    STATE["config"] = data
    flat = {}
    for k, v in data.items():
        if isinstance(v, dict): flat.update(v)
        else: flat[k] = v
    if "theme" in flat: STATE["theme"] = "light" if flat["theme"] == "light" else "dark"
    if "discord_rpc" in flat: STATE["discord_rpc"] = bool(flat["discord_rpc"])
    if "use_venv" in flat: STATE["use_venv"] = bool(flat["use_venv"])
    if "venv_cache" in flat: STATE["venv_cache"] = bool(flat["venv_cache"])
    if "timeout" in flat: STATE["timeout_sec"] = int(flat["timeout"])
    if "memory_mb" in flat: STATE["memory_mb"] = int(flat["memory_mb"])
    if "model" in flat: STATE["model"] = str(flat["model"])
    if "discord_client_id" in flat: STATE["discord_client_id"] = str(flat["discord_client_id"])
    user_map = flat.get("import_map") or data.get("import_map") or {}
    if isinstance(user_map, dict):
        for k, v in user_map.items(): IMPORT_TO_PACKAGE[k] = v
    hooks = data.get("hooks") or {}
    if isinstance(hooks, dict):
        for k in ("pre_install", "post_install", "pre_run", "post_run"):
            if k in hooks and isinstance(hooks[k], list):
                STATE["hooks"][k] = hooks[k]

def run_hooks(name, ctx):
    for cmd in STATE["hooks"].get(name, []):
        try:
            c = cmd.replace("{script}", ctx.get("script", "")).replace("{work_dir}", ctx.get("work_dir", ""))
            log(f"⚙ hook {name}: {c}", "muted")
            subprocess.run(c, shell=True, timeout=60)
        except Exception as e:
            log(f"hook {name} ошибка: {e}", "warn")

def save_history():
    try:
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(STATE["history"][-50:], f, ensure_ascii=False, indent=2)
    except Exception: pass

def load_history():
    try:
        if os.path.isfile(HISTORY_FILE):
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                STATE["history"] = json.load(f)[-50:]
    except Exception: pass

def _rpc_connect_with(client_id):
    from pypresence import Presence
    rpc = Presence(client_id); rpc.connect(); return rpc

def _init_rpc():
    cid_main = STATE.get("discord_client_id") or DISCORD_CLIENT_ID
    ids = [cid_main] + ([DISCORD_CLIENT_ID_FALLBACK] if DISCORD_CLIENT_ID_FALLBACK else [])
    with STATE["rpc_lock"]:
        old = STATE.get("rpc"); STATE["rpc"] = None; STATE["rpc_ready"] = False
    if old:
        try: old.close()
        except Exception: pass
    try:
        import pypresence  # noqa
    except Exception:
        with STATE["rpc_lock"]:
            STATE["rpc_error"] = "pypresence не установлен"
            STATE["rpc_status_text"] = "pypresence не установлен — pip install pypresence"
        return False
    last_err = None
    for cid in [i for i in ids if i]:
        try:
            rpc = _rpc_connect_with(cid)
            with STATE["rpc_lock"]:
                STATE["rpc"] = rpc; STATE["rpc_ready"] = True; STATE["rpc_error"] = None
                STATE["rpc_status_text"] = "Подключено к Discord"
            return True
        except Exception as e:
            last_err = e
    with STATE["rpc_lock"]:
        STATE["rpc_ready"] = False
        STATE["rpc_error"] = str(last_err) if last_err else "Не удалось подключиться"
        STATE["rpc_status_text"] = "Discord не запущен или ID неверный"
    return False

def _rpc_safe_update(**kwargs):
    if not STATE.get("discord_rpc"): return
    with STATE["rpc_lock"]: rpc = STATE.get("rpc")
    if not rpc:
        if not _init_rpc(): return
        with STATE["rpc_lock"]: rpc = STATE.get("rpc")
    if not rpc: return
    try: rpc.update(**kwargs)
    except Exception as e:
        file_log(f"RPC update error: {e}")
        with STATE["rpc_lock"]:
            STATE["rpc_ready"] = False; STATE["rpc_status_text"] = "Переподключение..."
            try: rpc.close()
            except Exception: pass
            STATE["rpc"] = None
        if _init_rpc():
            try:
                with STATE["rpc_lock"]:
                    STATE["rpc"].update(**kwargs); STATE["rpc_ready"] = True
            except Exception: pass

def rpc_activity_project(name):
    _rpc_safe_update(details="Создаёт проект", state=(name or "my_project")[:120],
                     large_image="pythonhelper", large_text="PythonHelper", instance=False)

def rpc_activity_run(name):
    _rpc_safe_update(details="Запустил код", state=(name or "my_script")[:120],
                     large_image="pythonhelper", large_text="PythonHelper", instance=False)

def rpc_activity_idle():
    _rpc_safe_update(details="PythonHelper", state="Готов к работе",
                     large_image="pythonhelper", large_text="PythonHelper", instance=False)

def rpc_worker():
    while True:
        try:
            if STATE.get("discord_rpc"):
                with STATE["rpc_lock"]: has = STATE.get("rpc") is not None
                if not has: _init_rpc()
        except Exception: pass
        threading.Event().wait(15)

def parse_requirements(text):
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]

def normalize_pkg_name(s): return re.split(r"[=<>!~ ]", s.strip())[0].strip().lower().replace("-", "_")

def _installed_version(pkg_name):
    try:
        out = subprocess.run([sys.executable, "-c",
            f"import importlib.metadata as m; print(m.version('{pkg_name}'))"],
            capture_output=True, text=True, timeout=8)
        if out.returncode == 0: return out.stdout.strip()
    except Exception: pass
    return None

def _ver_tuple(v): return tuple(int(x) for x in re.findall(r"\d+", v or "0")[:4])

def version_matches(installed, spec):
    s = spec.strip()
    m = re.match(r"^([A-Za-z0-9_.\-]+)\s*(==|>=|<=|>|<)\s*([0-9A-Za-z_.\-]+)$", s)
    if not m: return True
    op, want = m.group(2), m.group(3)
    if not installed: return False
    iv, wv = _ver_tuple(installed), _ver_tuple(want)
    if op == "==": return iv == wv
    if op == ">=": return iv >= wv
    if op == "<=": return iv <= wv
    if op == ">":  return iv > wv
    if op == "<":  return iv < wv
    return True

def module_installed(name, spec=None):
    cache = STATE["dep_cache"]; key = f"{name}|{spec or ''}"; now = time.time()
    if key in cache:
        ok, ts = cache[key]
        if now - ts < 120: return ok
    try:
        subprocess.run([sys.executable, "-c", f"import {name}"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8, check=True)
        ok = True
        if spec and re.search(r"(==|>=|<=|>|<)", spec):
            pkg = normalize_pkg_name(spec); iv = _installed_version(pkg)
            ok = version_matches(iv, spec)
        cache[key] = (ok, now); return ok
    except Exception:
        cache[key] = (False, now); return False

def detect_imports(content):
    imports = set()
    try:
        tree = ast.parse(content)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for n in node.names: imports.add(n.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.module and node.level == 0: imports.add(node.module.split(".")[0])
    except Exception:
        for m in re.finditer(r"^\s*(?:from\s+([\w\.]+)\s+import|import\s+([\w\., ]+))", content, re.MULTILINE):
            if m.group(1): imports.add(m.group(1).split(".")[0])
            if m.group(2):
                for part in m.group(2).split(","):
                    nm = part.strip().split(" ")[0].split(".")[0]
                    if nm: imports.add(nm)
    third = {i for i in imports if i and i not in STDLIB}
    return sorted(i for i in third if not module_installed(i))

def import_to_package(imp): return IMPORT_TO_PACKAGE.get(imp, imp)

def load_script_content(path):
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f: return f.read()
    except Exception: return ""

def cleanup_temp():
    td = STATE.get("temp_dir")
    if td and os.path.isdir(td): shutil.rmtree(td, ignore_errors=True)
    STATE["temp_dir"] = None; STATE["req_file_deps"] = []

def safe_dirname(s):
    s = re.sub(r"[^\w\-. ]+", "_", s, flags=re.UNICODE).strip()
    return s or "my_script"

def _venv_python(venv_dir):
    for sub in (("Scripts", "python.exe"), ("bin", "python"), ("bin", "python3")):
        p = os.path.join(venv_dir, *sub)
        if os.path.isfile(p): return p
    return None

def _deps_hash(deps):
    h = hashlib.sha256()
    for d in sorted(deps): h.update(d.encode("utf-8"))
    return h.hexdigest()[:16]

def ensure_venv_cached(deps):
    key = _deps_hash(deps)
    root = STATE["venv_cache_dir"]
    os.makedirs(root, exist_ok=True)
    vdir = os.path.join(root, key)
    py = _venv_python(vdir)
    if py: return py, key
    try:
        subprocess.run([sys.executable, "-m", "venv", vdir], capture_output=True, text=True, timeout=180)
    except Exception as e:
        file_log(f"venv create error: {e}"); return None, key
    py = _venv_python(vdir)
    if py and deps:
        try:
            subprocess.run([py, "-m", "pip", "install", "--quiet", *deps],
                           capture_output=True, text=True, timeout=600)
        except Exception as e:
            file_log(f"venv pip error: {e}")
    return py, key

def check_github_update():
    try:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
            headers={"User-Agent": f"PythonHelper/{__version__}"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status != 200: return None
            data = json.loads(resp.read().decode("utf-8"))
            tag = data.get("tag_name", "")
            if tag.startswith("v"): tag = tag[1:]
            if tag and tag != __version__:
                return {"latest": tag, "url": data.get("html_url", GITHUB_URL)}
    except Exception: pass
    return None

def normalize_text(t):
    if not t: return ""
    t = t.strip().lower(); t = re.sub(r"[.!?…\s]+$", "", t); return re.sub(r"\s+", " ", t)

def load_last_notif():
    try:
        with open(NOTIF_CACHE_FILE, "r", encoding="utf-8") as f:
            c = f.read().strip(); p = c.split("|||", 1)
            return (p[0], p[1] == "1") if len(p) == 2 else (c, False)
    except Exception: return None, False

def save_last_notif(text, acked):
    try:
        with open(NOTIF_CACHE_FILE, "w", encoding="utf-8") as f:
            f.write(f"{text}|||{'1' if acked else '0'}")
    except Exception: pass

def fetch_notification():
    try:
        req = urllib.request.Request(NOTIF_URL,
            headers={"User-Agent": f"PythonHelper/{__version__}", "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status != 200: return None
            return resp.read().decode("utf-8", "ignore").strip() or None
    except Exception: return None

def notif_worker():
    while True:
        try:
            text = fetch_notification()
            if text:
                cached, acked = load_last_notif()
                if not (normalize_text(cached or "") == normalize_text(text) and acked):
                    with STATE["lock"]: STATE["notification"] = {"text": text, "id": id(text)}
                    log(f"Уведомление: {text}", "warn")
        except Exception: pass
        threading.Event().wait(60)

def ai_generate(prompt_text, model=None):
    key = OPENROUTER_KEY or STATE.get("openrouter_key_from_config", "")
    if not key:
        return {"ok": False, "error": "Ключ OpenRouter не задан. Добавьте OPENROUTER_API_KEY в .env или переменные окружения."}
    if not prompt_text.strip():
        return {"ok": False, "error": "Пустой промпт"}
    system = (
        "Ты — Python-ассистент в инструменте PythonHelper. "
        "Пользователь опишет, что должен делать скрипт. "
        "Ответ строго в формате без пояснений вне блоков:\n"
        "===REQUIREMENTS===\n<по одной зависимости на строку или пусто>\n"
        "===CODE===\n<полный Python-код>\n"
        "Сначала зависимости, потом код. Без Markdown-обёрток ```."
    )
    payload = {
        "model": model or STATE.get("model") or OPENROUTER_MODEL,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": prompt_text}],
        "temperature": 0.2,
    }
    req = urllib.request.Request(
        OPENROUTER_URL, data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "HTTP-Referer": GITHUB_URL, "X-Title": "PythonHelper"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
        if not content: return {"ok": False, "error": "Пустой ответ модели"}
        reqs, code = "", content.strip()
        if "===REQUIREMENTS===" in content and "===CODE===" in content:
            r_part, c_part = content.split("===CODE===", 1)
            reqs = r_part.split("===REQUIREMENTS===", 1)[1].strip()
            code = c_part.strip()
        code = re.sub(r"^```(?:python)?\s*", "", code)
        code = re.sub(r"\s*```$", "", code)
        return {"ok": True, "requirements": reqs, "code": code}
    except urllib.error.HTTPError as e:
        body = ""
        try: body = e.read().decode("utf-8", "ignore")
        except Exception: pass
        hint = ""
        if e.code == 403: hint = " (ключ заблокирован/просрочен или нет доступа к модели)"
        elif e.code == 401: hint = " (неверный ключ)"
        return {"ok": False, "error": f"HTTP {e.code}: {body[:300]}{hint}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="ru" data-theme="dark">
<head>
<meta charset="UTF-8">
<title>PythonHelper</title>
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<style>
:root{
  --bg:#080812; --bg-alt:#0e0e1b; --surface:rgba(22,22,38,.72); --surface-hl:rgba(34,34,58,.75);
  --surface-hi:#2c2c48; --overlay:#7a819e; --text:#f0f1ff; --subtext:#b0b7d4;
  --blue:#8ab4ff; --green:#9ff0b0; --yellow:#ffe08a; --red:#ff8aa0;
  --mauve:#d2b3ff; --peach:#ffb07a; --teal:#8ff0e0; --pink:#ffc2e8;
  --border:rgba(255,255,255,.08); --glow:rgba(138,180,255,.35);
}
html[data-theme="light"]{
  --bg:#eef1fa; --bg-alt:#e4e8f4; --surface:rgba(255,255,255,.78); --surface-hl:rgba(240,243,252,.85);
  --surface-hi:#d6dbee; --overlay:#6f7694; --text:#151827; --subtext:#454b67;
  --blue:#2f6fdb; --green:#2c9a58; --yellow:#b58900; --red:#cf3f58;
  --mauve:#7a4dff; --peach:#d4731f; --teal:#0e8c8c; --pink:#c0185a;
  --border:rgba(0,0,0,.08); --glow:rgba(47,111,219,.25);
}
*{box-sizing:border-box;margin:0;padding:0}
html,body{height:100%}
body{
  background:var(--bg);color:var(--text);
  font-family:'Inter','Segoe UI',system-ui,-apple-system,sans-serif;
  overflow:hidden;-webkit-font-smoothing:antialiased;
}
body::before{
  content:'';position:fixed;inset:-20%;pointer-events:none;z-index:0;
  background:
    radial-gradient(circle at 20% 15%, rgba(138,180,255,.20), transparent 45%),
    radial-gradient(circle at 80% 85%, rgba(210,179,255,.18), transparent 45%),
    radial-gradient(circle at 50% 50%, rgba(143,240,224,.08), transparent 60%);
  animation:bgShift 24s ease-in-out infinite alternate;
  filter:blur(20px);
}
@keyframes bgShift{0%{transform:scale(1) rotate(0deg)}100%{transform:scale(1.1) rotate(2deg)}}
.app{display:flex;height:100vh;position:relative;z-index:1}

.sidebar{
  width:264px;flex-shrink:0;background:var(--bg-alt);
  display:flex;flex-direction:column;
  border-right:1px solid var(--border);
  backdrop-filter:blur(20px);
}
.brand{padding:22px 18px;display:flex;align-items:center;gap:12px;border-bottom:1px solid var(--border)}
.brand-logo{
  width:46px;height:46px;border-radius:14px;flex-shrink:0;
  background:linear-gradient(135deg,var(--green),var(--teal) 50%,var(--blue));
  display:flex;align-items:center;justify-content:center;font-size:24px;
  box-shadow:0 8px 28px var(--glow), inset 0 1px 0 rgba(255,255,255,.35);
  animation:pulse 3.2s ease-in-out infinite;cursor:pointer;text-decoration:none;
  transition:transform .3s;
}
.brand-logo:hover{transform:rotate(-8deg) scale(1.08)}
@keyframes pulse{
  0%,100%{box-shadow:0 8px 28px var(--glow), inset 0 1px 0 rgba(255,255,255,.35)}
  50%{box-shadow:0 8px 44px var(--glow), inset 0 1px 0 rgba(255,255,255,.35)}
}
.brand-name{
  font-size:17px;font-weight:800;color:var(--text);
  background:linear-gradient(135deg,#fff,var(--subtext));
  -webkit-background-clip:text;-webkit-text-fill-color:transparent;
  background-clip:text;text-decoration:none;display:block;
}
.brand-ver{font-size:11px;color:var(--overlay);margin-top:3px;font-weight:600}

.nav{padding:14px 10px;flex:1;overflow-y:auto}
.nav-item{
  display:flex;align-items:center;gap:12px;padding:12px 14px;
  border-radius:12px;cursor:pointer;color:var(--subtext);
  font-size:14px;font-weight:600;transition:all .25s cubic-bezier(.4,0,.2,1);
  margin-bottom:6px;user-select:none;position:relative;overflow:hidden;
}
.nav-item::before{
  content:'';position:absolute;inset:0;
  background:linear-gradient(90deg,transparent,rgba(255,255,255,.08),transparent);
  transform:translateX(-100%);transition:transform .6s;
}
.nav-item:hover::before{transform:translateX(100%)}
.nav-item:hover{background:var(--surface);color:var(--text);transform:translateX(2px)}
.nav-item.active{
  background:linear-gradient(90deg,rgba(138,180,255,.22),rgba(210,179,255,.08));
  color:var(--blue);
  box-shadow:inset 3px 0 0 var(--blue), 0 4px 18px var(--glow);
}
.nav-icon{font-size:19px;width:26px;text-align:center;flex-shrink:0}

.sidebar-footer{padding:14px 18px;font-size:11px;color:var(--overlay);
  border-top:1px solid var(--border);line-height:1.7}
.update-link{color:var(--yellow);text-decoration:none;display:block;margin-top:8px;
  padding:8px 12px;border-radius:8px;background:rgba(255,224,138,.12);
  font-weight:600;transition:all .2s;font-size:11px}
.update-link:hover{background:rgba(255,224,138,.22);transform:translateY(-1px)}

.main{flex:1;display:flex;flex-direction:column;overflow:hidden}
.topbar{
  display:flex;align-items:center;justify-content:space-between;
  padding:18px 30px;background:rgba(14,14,27,.6);backdrop-filter:blur(22px);
  border-bottom:1px solid var(--border);position:relative;z-index:10;
}
html[data-theme="light"] .topbar{background:rgba(255,255,255,.62)}
.page-title{font-size:20px;font-weight:800;letter-spacing:-.3px}
.page-sub{font-size:12px;color:var(--overlay);margin-top:3px}
.top-status{
  display:flex;align-items:center;gap:10px;font-size:13px;
  padding:8px 16px;border-radius:100px;background:var(--surface);
  border:1px solid var(--border);backdrop-filter:blur(12px);
}
.dot{width:10px;height:10px;border-radius:50%;background:var(--green);
  box-shadow:0 0 14px currentColor;color:var(--green);animation:blink 2s ease-in-out infinite}
@keyframes blink{0%,100%{opacity:1}50%{opacity:.5}}
.dot.yellow{background:var(--yellow);color:var(--yellow)}
.dot.red{background:var(--red);color:var(--red)}
.dot.blue{background:var(--blue);color:var(--blue)}

.content{flex:1;overflow-y:auto;padding:26px 30px;position:relative}
.content::-webkit-scrollbar,.term-body::-webkit-scrollbar,
.code-area::-webkit-scrollbar,.nav::-webkit-scrollbar,
.script-list::-webkit-scrollbar,.line-numbers::-webkit-scrollbar{width:12px}
.content::-webkit-scrollbar-thumb,.term-body::-webkit-scrollbar-thumb,
.code-area::-webkit-scrollbar-thumb,.nav::-webkit-scrollbar-thumb,
.script-list::-webkit-scrollbar-thumb,.line-numbers::-webkit-scrollbar-thumb{
  background:var(--surface-hi);border-radius:6px;
  border:3px solid transparent;background-clip:padding-box;
}
.content::-webkit-scrollbar-track,.term-body::-webkit-scrollbar-track,
.code-area::-webkit-scrollbar-track,.nav::-webkit-scrollbar-track,
.script-list::-webkit-scrollbar-track,.line-numbers::-webkit-scrollbar-track{background:transparent}

.btn{
  display:inline-flex;align-items:center;gap:8px;
  padding:12px 20px;border-radius:12px;border:none;
  font-family:inherit;font-size:13px;font-weight:700;
  cursor:pointer;transition:all .25s cubic-bezier(.4,0,.2,1);
  color:#0a0a14;position:relative;overflow:hidden;
  box-shadow:0 4px 14px rgba(0,0,0,.25), inset 0 1px 0 rgba(255,255,255,.25);
}
.btn::before{
  content:'';position:absolute;inset:0;background:rgba(255,255,255,.25);
  transform:translateY(100%);transition:transform .35s;
}
.btn:hover:not(:disabled)::before{transform:translateY(0)}
.btn:hover:not(:disabled){
  transform:translateY(-2px);
  box-shadow:0 8px 26px rgba(0,0,0,.4), inset 0 1px 0 rgba(255,255,255,.3);
}
.btn:active:not(:disabled){transform:translateY(0);transition:transform .05s}
.btn:disabled{opacity:.35;cursor:not-allowed;box-shadow:none;transform:none}
.btn.blue{background:linear-gradient(135deg,#8ab4ff,#6d9cf0)}
.btn.green{background:linear-gradient(135deg,#9ff0b0,#7fdf93)}
.btn.mauve{background:linear-gradient(135deg,#d2b3ff,#b58cf5)}
.btn.yellow{background:linear-gradient(135deg,#ffe08a,#f7cd63)}
.btn.peach{background:linear-gradient(135deg,#ffb07a,#f29254)}
.btn.red{background:linear-gradient(135deg,#ff8aa0,#ef6c86)}
.btn.teal{background:linear-gradient(135deg,#8ff0e0,#6fe0cc)}
.btn.pink{background:linear-gradient(135deg,#ffc2e8,#f2a8d8)}
.btn.ghost{background:var(--surface);color:var(--text);border:1px solid var(--border)}
.btn.ghost:hover{background:var(--surface-hl);border-color:rgba(255,255,255,.18)}

.card{
  background:linear-gradient(135deg,var(--surface),var(--surface-hl));
  border-radius:18px;padding:20px 24px;margin-bottom:18px;
  border:1px solid var(--border);
  box-shadow:0 10px 40px rgba(0,0,0,.35), inset 0 1px 0 rgba(255,255,255,.06);
  backdrop-filter:blur(16px);animation:cardIn .45s cubic-bezier(.4,0,.2,1);
}
@keyframes cardIn{from{opacity:0;transform:translateY(12px) scale(.99)}to{opacity:1;transform:none}}
.card-title{font-size:11px;font-weight:800;letter-spacing:1.6px;color:var(--overlay);
  margin-bottom:14px;text-transform:uppercase}

.toolbar{display:flex;flex-wrap:wrap;gap:10px;margin-bottom:20px}

.file-card{
  display:flex;align-items:center;gap:16px;
  background:linear-gradient(135deg,var(--surface),var(--surface-hl));
  border-radius:18px;padding:18px 22px;border:1px solid var(--border);
  border-left:4px solid var(--overlay);transition:all .35s cubic-bezier(.4,0,.2,1);
  margin-bottom:18px;box-shadow:0 10px 36px rgba(0,0,0,.3);
  backdrop-filter:blur(16px);
}
.file-card.loaded{border-left-color:var(--blue);
  box-shadow:0 10px 40px var(--glow), 0 10px 36px rgba(0,0,0,.3)}
.file-icon{
  width:52px;height:52px;border-radius:14px;
  background:linear-gradient(135deg,var(--bg-alt),var(--surface-hl));
  display:flex;align-items:center;justify-content:center;font-size:26px;
  flex-shrink:0;border:1px solid var(--border);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.08);
}
.file-info{flex:1;min-width:0}
.file-name{font-size:15px;font-weight:700}
.file-path{font-family:'JetBrains Mono','Consolas',monospace;font-size:11.5px;
  color:var(--overlay);margin-top:4px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.badge{padding:6px 12px;border-radius:100px;font-size:11px;font-weight:700;
  background:var(--bg-alt);color:var(--overlay);white-space:nowrap;border:1px solid var(--border)}
.badge.ok{color:var(--green);background:rgba(159,240,176,.12);border-color:rgba(159,240,176,.3)}
.badge.warn{color:var(--yellow);background:rgba(255,224,138,.12);border-color:rgba(255,224,138,.3)}

.dropzone{
  border:2px dashed var(--surface-hi);border-radius:20px;
  padding:40px;text-align:center;color:var(--overlay);
  transition:all .35s cubic-bezier(.4,0,.2,1);cursor:pointer;margin-bottom:20px;
  background:rgba(255,255,255,.015);backdrop-filter:blur(10px);
}
.dropzone:hover{border-color:var(--surface-hi);background:rgba(255,255,255,.03)}
.dropzone.dragover{
  border-color:var(--blue);background:rgba(138,180,255,.1);color:var(--blue);
  box-shadow:0 0 0 4px rgba(138,180,255,.12), 0 12px 40px var(--glow);
  transform:scale(1.01);
}
.dropzone .big{font-size:42px;margin-bottom:12px;display:block;animation:float 3s ease-in-out infinite}
@keyframes float{0%,100%{transform:translateY(0)}50%{transform:translateY(-6px)}}

.terminal{background:var(--bg-alt);border-radius:18px;overflow:hidden;
  box-shadow:0 16px 50px rgba(0,0,0,.5);border:1px solid var(--border);backdrop-filter:blur(16px)}
.term-header{display:flex;align-items:center;justify-content:space-between;
  padding:14px 20px;background:var(--surface);border-bottom:1px solid var(--border)}
.term-title{font-size:11px;font-weight:800;letter-spacing:1.8px;color:var(--subtext)}
.term-dots{display:flex;gap:6px}
.term-dots span{width:11px;height:11px;border-radius:50%}
.term-dots span:nth-child(1){background:#ff5f56}
.term-dots span:nth-child(2){background:#ffbd2e}
.term-dots span:nth-child(3){background:#27c93f}
.progress{height:3px;background:var(--bg);overflow:hidden}
.progress-bar{height:100%;width:0;background:var(--blue);transition:width .3s}
.progress-bar.active{width:100%;animation:indeterminate 1.2s infinite;
  background:linear-gradient(90deg,var(--blue),var(--mauve),var(--blue));background-size:200% 100%}
@keyframes indeterminate{0%{background-position:200% 0}100%{background-position:-200% 0}}
.term-body{padding:16px 20px;height:360px;overflow-y:auto;
  font-family:'JetBrains Mono','Consolas','Monaco',monospace;font-size:12.5px;
  line-height:1.6;white-space:pre-wrap;word-break:break-word}
.line{color:var(--text);padding:1px 0;animation:lineIn .25s ease}
@keyframes lineIn{from{opacity:0;transform:translateX(-5px)}to{opacity:1;transform:none}}
.line.info{color:var(--blue)}
.line.success{color:var(--green)}
.line.warn{color:var(--yellow)}
.line.error{color:var(--red)}
.line.muted{color:var(--overlay)}

.creator-grid{display:grid;grid-template-columns:1fr 360px;gap:20px}
@media (max-width:1050px){.creator-grid{grid-template-columns:1fr}}
.field{margin-bottom:18px}
.field label{display:block;font-size:11px;font-weight:800;letter-spacing:1.2px;
  color:var(--overlay);margin-bottom:10px;text-transform:uppercase}
.input{width:100%;padding:12px 16px;border-radius:12px;border:1px solid var(--border);
  background:var(--bg-alt);color:var(--text);font-family:inherit;font-size:14px;
  outline:none;transition:all .25s;backdrop-filter:blur(8px)}
.input:focus{border-color:var(--blue);box-shadow:0 0 0 3px var(--glow);background:var(--surface)}
.input::placeholder{color:var(--overlay)}

.code-wrap{position:relative;background:var(--bg-alt);border-radius:16px;
  border:1px solid var(--border);overflow:hidden;display:flex;
  transition:all .25s;width:100%;height:560px;backdrop-filter:blur(12px)}
.code-wrap:focus-within{border-color:var(--blue);box-shadow:0 0 0 3px var(--glow)}
.line-numbers{padding:16px 8px 16px 12px;background:rgba(0,0,0,.22);color:var(--overlay);
  font-family:'JetBrains Mono','Consolas',monospace;font-size:13px;line-height:20px;
  text-align:right;user-select:none;border-right:1px solid var(--border);
  min-width:56px;width:56px;flex-shrink:0;overflow:hidden;height:100%}
.line-numbers div{height:20px;line-height:20px;white-space:nowrap}
.code-area{flex:1;min-width:0;padding:16px;background:transparent;border:none;outline:none;
  color:var(--text);font-family:'JetBrains Mono','Consolas','Monaco',monospace;
  font-size:13px;line-height:20px;resize:none;height:100%;overflow:auto;
  white-space:pre;tab-size:4;display:block;width:100%}
.code-area::selection{background:rgba(138,180,255,.4)}

textarea.deps{width:100%;padding:14px 16px;border-radius:12px;border:1px solid var(--border);
  background:var(--bg-alt);color:var(--text);
  font-family:'JetBrains Mono','Consolas',monospace;font-size:13px;
  outline:none;resize:vertical;min-height:110px;line-height:1.7;transition:all .25s}
textarea.deps:focus{border-color:var(--mauve);box-shadow:0 0 0 3px rgba(210,179,255,.2);background:var(--surface)}
textarea.deps::placeholder{color:var(--overlay)}

.dir-row{display:flex;gap:8px}
.dir-row .input{flex:1}
.hint{font-size:11.5px;color:var(--overlay);margin-top:8px;line-height:1.6}
.hint code{background:var(--bg-alt);padding:2px 8px;border-radius:6px;
  font-family:'Consolas',monospace;color:var(--teal);border:1px solid rgba(143,240,224,.2)}
.zip-result{background:rgba(159,240,176,.1);border:1px solid rgba(159,240,176,.35);
  border-radius:14px;padding:16px;margin-top:16px;font-size:13px;color:var(--green);
  display:none;animation:slideUp .45s cubic-bezier(.4,0,.2,1)}
@keyframes slideUp{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}
.zip-result.show{display:block}
.zip-result .path{font-family:'Consolas',monospace;color:var(--teal);word-break:break-all;
  margin-top:8px;font-size:12px;background:rgba(0,0,0,.25);padding:8px 10px;border-radius:8px}

.side-card{background:linear-gradient(135deg,var(--surface),var(--surface-hl));
  border-radius:16px;padding:20px 22px;margin-bottom:16px;border:1px solid var(--border);
  box-shadow:0 8px 30px rgba(0,0,0,.25);backdrop-filter:blur(14px)}
.side-card h3{font-size:13px;font-weight:800;margin-bottom:14px;color:var(--text);
  display:flex;align-items:center;gap:8px}
.file-preview{background:var(--bg-alt);border-radius:10px;padding:14px;
  font-family:'Consolas',monospace;font-size:12px;color:var(--subtext);
  line-height:1.8;border:1px solid var(--border)}
.file-preview .fname{color:var(--blue);font-weight:700}

.modal-backdrop{position:fixed;inset:0;background:rgba(0,0,0,.8);display:none;
  align-items:center;justify-content:center;z-index:1000;backdrop-filter:blur(10px)}
.modal-backdrop.show{display:flex;animation:fadeIn .2s}
@keyframes fadeIn{from{opacity:0}to{opacity:1}}
.modal{background:linear-gradient(135deg,var(--surface),var(--surface-hl));
  border-radius:22px;padding:32px;max-width:520px;width:90%;
  box-shadow:0 28px 90px rgba(0,0,0,.8), 0 0 0 1px rgba(255,255,255,.1);
  border:1px solid var(--border);animation:slideIn .35s cubic-bezier(.34,1.56,.64,1);
  backdrop-filter:blur(20px)}
@keyframes slideIn{from{opacity:0;transform:scale(.9) translateY(24px)}to{opacity:1;transform:scale(1) translateY(0)}}
.modal h2{font-size:20px;margin-bottom:14px;font-weight:800;display:flex;align-items:center;gap:10px}
.modal p{color:var(--subtext);margin-bottom:22px;line-height:1.65;font-size:14px}
.modal .pkgs{background:var(--bg-alt);border-radius:12px;padding:14px;
  font-family:'Consolas',monospace;font-size:13px;color:var(--blue);
  margin-bottom:22px;max-height:200px;overflow-y:auto;border:1px solid var(--border)}
.modal .pkgs div{padding:4px 0}
.modal-actions{display:flex;gap:12px;justify-content:flex-end}

.script-list{background:var(--bg-alt);border-radius:12px;padding:8px;max-height:280px;
  overflow-y:auto;margin-bottom:22px;border:1px solid var(--border)}
.script-item{padding:12px 16px;border-radius:10px;cursor:pointer;
  font-family:'Consolas',monospace;font-size:13px;transition:all .15s;color:var(--subtext)}
.script-item:hover{background:var(--surface);color:var(--text)}
.script-item.selected{background:linear-gradient(135deg,var(--blue),#6d9cf0);
  color:#0a0a14;font-weight:700;box-shadow:0 4px 18px var(--glow)}

.toast{position:fixed;bottom:28px;right:28px;
  background:linear-gradient(135deg,var(--surface),var(--surface-hl));
  padding:16px 24px;border-radius:14px;
  box-shadow:0 14px 44px rgba(0,0,0,.65), 0 0 0 1px rgba(255,255,255,.1);
  font-size:13.5px;font-weight:600;transform:translateY(120px);opacity:0;
  transition:all .45s cubic-bezier(.34,1.56,.64,1);z-index:2000;max-width:380px;
  backdrop-filter:blur(16px)}
.toast.show{transform:translateY(0);opacity:1}
.toast.success{border-left:4px solid var(--green)}
.toast.error{border-left:4px solid var(--red)}
.toast.warn{border-left:4px solid var(--yellow)}

.tab{display:none}
.tab.active{display:block;animation:tabIn .35s cubic-bezier(.4,0,.2,1)}
@keyframes tabIn{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}

.settings-row{display:flex;align-items:center;justify-content:space-between;gap:16px;
  padding:14px 0;border-bottom:1px solid var(--border)}
.settings-row:last-child{border-bottom:none}
.settings-label{font-size:14px;font-weight:600}
.settings-desc{font-size:12px;color:var(--overlay);margin-top:3px}
.switch{position:relative;width:52px;height:28px;flex-shrink:0;background:var(--surface-hi);
  border-radius:100px;cursor:pointer;transition:background .25s}
.switch.on{background:var(--green)}
.switch::after{content:'';position:absolute;top:3px;left:3px;width:22px;height:22px;
  border-radius:50%;background:#fff;transition:transform .25s;box-shadow:0 2px 6px rgba(0,0,0,.3)}
.switch.on::after{transform:translateX(24px)}
.theme-btns{display:flex;gap:8px}
.theme-btn{padding:8px 14px;border-radius:10px;border:1px solid var(--border);
  background:var(--surface);color:var(--text);cursor:pointer;font-family:inherit;
  font-size:12px;font-weight:700;transition:all .25s}
.theme-btn.active{border-color:var(--blue);color:var(--blue);box-shadow:0 0 0 2px var(--glow)}
.discord-link{color:var(--blue);text-decoration:none;font-weight:700;
  display:inline-flex;align-items:center;gap:6px}
.discord-link:hover{text-decoration:underline}
.rpc-status{font-size:12px;color:var(--overlay);margin-top:6px}
.ai-box{background:linear-gradient(135deg,rgba(210,179,255,.08),rgba(138,180,255,.06));
  border-radius:14px;padding:16px;margin-bottom:16px;border:1px solid rgba(210,179,255,.25)}
.ai-row{display:flex;gap:8px;margin-top:10px}
.ai-row .input{flex:1}

.stage-steps{display:flex;align-items:center;gap:8px;margin-bottom:14px;flex-wrap:wrap}
.stage-step{display:flex;align-items:center;gap:6px;padding:6px 12px;border-radius:100px;
  font-size:11.5px;font-weight:700;background:var(--bg-alt);color:var(--overlay);
  border:1px solid var(--border);transition:all .3s}
.stage-step.active{color:var(--blue);border-color:var(--blue);
  box-shadow:0 0 0 3px var(--glow);animation:stagePulse 1.2s infinite}
.stage-step.done{color:var(--green);border-color:rgba(159,240,176,.45)}
@keyframes stagePulse{0%,100%{box-shadow:0 0 0 3px var(--glow)}50%{box-shadow:0 0 0 7px transparent}}
.history-item{font-size:12px;padding:8px 10px;border-bottom:1px solid var(--border);
  font-family:'Consolas',monospace;color:var(--subtext)}
.history-item:last-child{border-bottom:none}
.history-item.ok{color:var(--green)}
.history-item.fail{color:var(--red)}
</style>
</head>
<body>
<div class="app">
  <aside class="sidebar">
    <div class="brand">
      <a class="brand-logo" id="brandLogo" href="https://github.com/feftnik-studio/PythonHelper" target="_blank" title="PythonHelper на GitHub">🐍</a>
      <div>
        <a class="brand-name" id="brandName" href="https://github.com/feftnik-studio/PythonHelper" target="_blank" title="PythonHelper на GitHub">PythonHelper</a>
        <div class="brand-ver">v__VERSION__ · web</div>
      </div>
    </div>
    <nav class="nav">
      <div class="nav-item active" data-tab="run"><span class="nav-icon">▶️</span> Запуск скриптов</div>
      <div class="nav-item" data-tab="creator"><span class="nav-icon">🛠️</span> Создатель скриптов</div>
      <div class="nav-item" data-tab="history"><span class="nav-icon">🕘</span> История</div>
      <div class="nav-item" data-tab="settings"><span class="nav-icon">⚙️</span> Настройки</div>
    </nav>
    <div class="sidebar-footer">
      Локальный сервер · 127.0.0.1<br>
      Все данные не покидают ваш ПК
      <a class="update-link" id="updateLink" style="display:none" href="#" target="_blank">⬆ Доступно обновление</a>
    </div>
  </aside>

  <main class="main">
    <div class="topbar">
      <div>
        <div class="page-title" id="pageTitle">Запуск скриптов</div>
        <div class="page-sub" id="pageSub">Загружайте .py или .zip и запускайте с автопроверкой зависимостей</div>
      </div>
      <div class="top-status">
        <span id="statusText">Готов</span>
        <span class="dot" id="statusDot"></span>
      </div>
    </div>

    <div class="content">
      <div class="tab active" id="tab-run">
        <div class="toolbar">
          <button class="btn blue" onclick="pickFile('py')">📄 Файл .py</button>
          <button class="btn mauve" onclick="pickFile('zip')">🗜️ Архив .zip</button>
          <button class="btn yellow" id="checkBtn" onclick="checkDeps()">🧩 Проверить зависимости</button>
          <button class="btn green" id="runBtn" onclick="runScript()" disabled>▶ Запустить</button>
          <button class="btn red" id="stopBtn" onclick="stopScript()" disabled>⏹ Остановить</button>
          <button class="btn peach" onclick="clearConsole()">🧹 Очистить</button>
        </div>

        <div class="file-card" id="fileCard">
          <div class="file-icon" id="fileIcon">📂</div>
          <div class="file-info">
            <div class="file-name" id="fileName">Файл не выбран</div>
            <div class="file-path" id="filePath">Выберите .py файл или .zip архив</div>
          </div>
          <span class="badge" id="depsBadge"></span>
        </div>

        <div class="dropzone" id="dropzone">
          <div class="big">📥</div>
          <div>Перетащите <b>.py</b> или <b>.zip</b> сюда</div>
          <div style="font-size:12px;margin-top:8px;opacity:.7">или используйте кнопки выше</div>
        </div>

        <div class="stage-steps">
          <div class="stage-step" id="stCheck">1 · Проверка</div>
          <div class="stage-step" id="stInstall">2 · Установка</div>
          <div class="stage-step" id="stRun">3 · Запуск</div>
        </div>

        <div class="terminal">
          <div class="term-header">
            <div class="term-title">ТЕРМИНАЛ</div>
            <div class="term-dots"><span></span><span></span><span></span></div>
          </div>
          <div class="progress"><div class="progress-bar" id="progressBar"></div></div>
          <div class="term-body" id="termBody"></div>
        </div>
      </div>

      <div class="tab" id="tab-creator">
        <div class="creator-grid">
          <div>
            <div class="ai-box">
              <div style="font-weight:800;margin-bottom:8px">🤖 ИИ-помощник (OpenRouter)</div>
              <div class="hint" style="margin-top:0">Опишите, что должен делать скрипт. ИИ сначала выдаст зависимости (requirements), затем код, и всё вставится автоматически.</div>
              <div class="ai-row">
                <input class="input" id="ai_prompt" placeholder="Например: скрипт, который скачивает курс USD и пишет в csv">
                <button class="btn mauve" id="aiBtn" onclick="aiGenerate()">✨ Сгенерировать</button>
              </div>
            </div>

            <div class="field">
              <label>Имя проекта (название ZIP-архива)</label>
              <input class="input" id="cr_project" placeholder="my_project" value="my_project">
            </div>
            <div class="field">
              <label>Имя скрипта (без .py)</label>
              <input class="input" id="cr_name" placeholder="my_script" value="my_script">
            </div>
            <div class="field">
              <label>Код скрипта</label>
              <div style="margin-bottom:10px;display:flex;gap:8px">
                <button class="btn ghost" onclick="importToEditor()">📂 Добавить файл в редактор</button>
              </div>
              <div class="code-wrap">
                <div class="line-numbers" id="lineNumbers"></div>
                <textarea class="code-area" id="cr_code" spellcheck="false" wrap="off" placeholder="# Ваш Python-код"></textarea>
              </div>
            </div>
          </div>
          <div>
            <div class="side-card">
              <h3>📦 Зависимости</h3>
              <textarea class="deps" id="cr_deps" spellcheck="false" placeholder="requests==2.31.0
beautifulsoup4"></textarea>
              <div class="hint">По одной на строку. Можно с версией через <code>==</code>.</div>
            </div>
            <div class="side-card">
              <h3>💾 Куда сохранить</h3>
              <div class="dir-row">
                <input class="input" id="cr_dir" placeholder="Путь к папке">
                <button class="btn ghost" onclick="pickDir()" title="Выбрать папку">📂</button>
              </div>
              <div class="hint">Если папки нет — будет создана. Пусто → <code id="defaultDir"></code></div>
            </div>
            <div class="side-card">
              <h3>📋 Что будет в архиве</h3>
              <div class="file-preview">
                <div><span class="fname" id="prev_name">my_script.py</span></div>
                <div><span class="fname">requirements.txt</span></div>
                <div style="color:var(--overlay);margin-top:8px">→ упакуется в</div>
                <div><span class="fname" id="prev_zip">my_project.zip</span></div>
              </div>
            </div>
            <button class="btn teal" style="width:100%;justify-content:center;padding:16px" onclick="buildZip()">📦 Собрать ZIP</button>
            <div class="zip-result" id="zipResult">
              <div>✓ Архив готов!</div>
              <div class="path" id="zipPath"></div>
            </div>
          </div>
        </div>
      </div>

      <div class="tab" id="tab-history">
        <div class="card">
          <div class="card-title">История запусков</div>
          <div id="historyList" style="max-height:420px;overflow-y:auto"></div>
        </div>
      </div>

      <div class="tab" id="tab-settings">
        <div class="card">
          <div class="card-title">Оформление</div>
          <div class="settings-row">
            <div><div class="settings-label">Тема</div><div class="settings-desc">Тёмная или светлая</div></div>
            <div class="theme-btns">
              <button class="theme-btn" id="themeDark" onclick="setTheme('dark')">🌙 Тёмная</button>
              <button class="theme-btn" id="themeLight" onclick="setTheme('light')">☀️ Светлая</button>
            </div>
          </div>
        </div>
        <div class="card">
          <div class="card-title">Discord Rich Presence</div>
          <div class="settings-row">
            <div><div class="settings-label">Включить Discord RPC</div><div class="settings-desc">Показывает статус в Discord</div><div class="rpc-status" id="rpcStatus">Статус: проверяется...</div></div>
            <div class="switch" id="rpcSwitch" onclick="toggleRpc()"></div>
          </div>
          <div class="settings-row">
            <div><div class="settings-label">Установить pypresence</div><div class="settings-desc">Нужен для работы Discord RPC</div></div>
            <button class="btn ghost" onclick="installPyPresence()">pip install pypresence</button>
          </div>
          <div class="settings-row">
            <div><div class="settings-label">Переподключить RPC</div><div class="settings-desc">Закрыть и заново открыть соединение</div></div>
            <button class="btn ghost" onclick="reconnectRpc()">↻ Переподключить</button>
          </div>
        </div>
        <div class="card">
          <div class="card-title">Запуск и окружение</div>
          <div class="settings-row">
            <div><div class="settings-label">Использовать venv</div><div class="settings-desc">Создавать .venv рядом со скриптом</div></div>
            <div class="switch" id="venvSwitch" onclick="toggleVenv()"></div>
          </div>
          <div class="settings-row">
            <div><div class="settings-label">Кэш venv по хэшу зависимостей</div><div class="settings-desc">Повторный запуск быстрее</div></div>
            <div class="switch" id="venvCacheSwitch" onclick="toggleVenvCache()"></div>
          </div>
          <div class="settings-row">
            <div><div class="settings-label">Таймаут запуска, сек</div><div class="settings-desc">0 — без таймаута</div></div>
            <input class="input" id="setTimeout" style="max-width:120px" type="number" min="0" onchange="saveTimeout()">
          </div>
          <div class="settings-row">
            <div><div class="settings-label">Лимит памяти, МБ</div><div class="settings-desc">0 — без лимита (Linux/macOS)</div></div>
            <input class="input" id="setMemory" style="max-width:120px" type="number" min="0" onchange="saveMemory()">
          </div>
          <div class="settings-row">
            <div><div class="settings-label">Модель OpenRouter</div><div class="settings-desc">Например: meta-llama/llama-3.1-8b-instruct:free</div></div>
            <input class="input" id="setModel" style="max-width:260px" onchange="saveModel()">
          </div>
        </div>
        <div class="card">
          <div class="card-title">Ссылки</div>
          <div class="settings-row">
            <div><div class="settings-label">PythonHelper на GitHub</div><div class="settings-desc">Репозиторий проекта</div></div>
            <a class="discord-link" href="https://github.com/feftnik-studio/PythonHelper" target="_blank">🔗 feftnik-studio/PythonHelper</a>
          </div>
        </div>
      </div>
    </div>
  </main>
</div>

<div class="modal-backdrop" id="depsModal">
  <div class="modal">
    <h2>⚠ Отсутствуют библиотеки</h2>
    <p>Для работы скрипта нужны следующие пакеты. Установить их через pip?</p>
    <div class="pkgs" id="depsPkgs"></div>
    <div class="modal-actions">
      <button class="btn ghost" onclick="closeModal('depsModal')">Отмена</button>
      <button class="btn green" onclick="confirmInstall()">Установить</button>
    </div>
  </div>
</div>

<div class="modal-backdrop" id="scriptModal">
  <div class="modal">
    <h2>📁 Несколько .py файлов</h2>
    <p>В архиве несколько скриптов. Выберите, какой запускать:</p>
    <div class="script-list" id="scriptList"></div>
    <div class="modal-actions">
      <button class="btn ghost" onclick="closeModal('scriptModal')">Отмена</button>
      <button class="btn green" onclick="confirmScript()">Выбрать</button>
    </div>
  </div>
</div>

<div class="modal-backdrop" id="confirmModal">
  <div class="modal">
    <h2 id="confirmTitle">Подтверждение</h2>
    <p id="confirmText"></p>
    <div class="modal-actions">
      <button class="btn ghost" id="confirmNo">Нет</button>
      <button class="btn green" id="confirmYes">Да</button>
    </div>
  </div>
</div>

<div class="modal-backdrop" id="notifModal">
  <div class="modal notif-modal">
    <h2>🔔 Уведомление</h2>
    <p id="notifText" style="white-space:pre-wrap"></p>
    <div class="modal-actions"><button class="btn yellow" id="notifOk">ОК</button></div>
  </div>
</div>

<div class="modal-backdrop" id="updateModal">
  <div class="modal update-modal">
    <h2>⬆ Доступно обновление</h2>
    <p id="updateText"></p>
    <div class="modal-actions">
      <button class="btn ghost" id="updateLater">Позже</button>
      <button class="btn green" id="updateGo">Скачать</button>
    </div>
  </div>
</div>

<div class="toast" id="toast"></div>
<input type="file" id="fileInput" style="display:none">
<input type="file" id="importFileInput" style="display:none" accept=".py,.txt">

<script>
const GITHUB_URL = "https://github.com/feftnik-studio/PythonHelper";
const LS_KEY = "pythonhelper_draft_v6";

const state = {
  scriptSelected: false, lastLogCount: 0,
  pendingInstall: null, pendingScriptFiles: null, selectedScript: null,
  _installPromptShown: false, _notifShownId: null, _updateShown: false,
  theme: "dark", discordRpc: true, useVenv: false, venvCache: true,
};

async function api(path, opts={}) { const res = await fetch(path, opts); return res.json(); }
function toast(msg, type='success'){
  const t = document.getElementById('toast');
  t.textContent = msg; t.className = 'toast show ' + type;
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(()=>t.className='toast ' + type, 3500);
}
function setStatus(text, color='green', busy=false){
  document.getElementById('statusText').textContent = text;
  document.getElementById('statusDot').className = 'dot ' + color;
  const pb = document.getElementById('progressBar');
  if(busy) pb.classList.add('active'); else pb.classList.remove('active');
}
function applyTheme(theme){
  state.theme = theme;
  document.documentElement.setAttribute('data-theme', theme);
  document.getElementById('themeDark').classList.toggle('active', theme === 'dark');
  document.getElementById('themeLight').classList.toggle('active', theme === 'light');
}
function setTheme(theme){ applyTheme(theme); saveSettings(); }
function saveSettings(){
  api('/api/settings', { method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({ theme: state.theme, discord_rpc: state.discordRpc,
      use_venv: state.useVenv, venv_cache: state.venvCache }) }).catch(()=>{});
}
function updateRpcUi(enabled){ state.discordRpc = enabled; document.getElementById('rpcSwitch').classList.toggle('on', enabled); }
function toggleRpc(){ updateRpcUi(!state.discordRpc); saveSettings(); }
function updateVenvUi(enabled){ state.useVenv = enabled; document.getElementById('venvSwitch').classList.toggle('on', enabled); }
function toggleVenv(){ updateVenvUi(!state.useVenv); saveSettings(); }
function updateVenvCacheUi(enabled){ state.venvCache = enabled; document.getElementById('venvCacheSwitch').classList.toggle('on', enabled); }
function toggleVenvCache(){ updateVenvCacheUi(!state.venvCache); saveSettings(); }
async function installPyPresence(){
  toast('Устанавливаю pypresence...', 'warn');
  const res = await api('/api/install', { method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({packages:['pypresence']}) });
  if(res.ok){ toast('pypresence установлен', 'success'); await reconnectRpc(); }
  else toast('Не удалось установить: ' + (res.error || ''), 'error');
}
async function reconnectRpc(){
  const r = await api('/api/rpc-reconnect', {method:'POST'});
  if(r.ready) toast('RPC подключён', 'success');
  else toast('RPC не подключён — проверьте Discord и pypresence', 'warn');
}
async function saveModel(){
  const model = document.getElementById('setModel').value.trim();
  await api('/api/settings', { method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({model}) });
  toast('Модель сохранена', 'success');
}
async function saveTimeout(){
  const v = parseInt(document.getElementById('setTimeout').value || '0');
  await api('/api/settings', { method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({timeout: v}) });
  toast('Таймаут сохранён', 'success');
}
async function saveMemory(){
  const v = parseInt(document.getElementById('setMemory').value || '0');
  await api('/api/settings', { method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({memory_mb: v}) });
  toast('Лимит памяти сохранён', 'success');
}
function saveDraft(){
  try{
    const draft = { project: document.getElementById('cr_project').value,
      name: document.getElementById('cr_name').value,
      code: document.getElementById('cr_code').value,
      deps: document.getElementById('cr_deps').value,
      dir: document.getElementById('cr_dir').value };
    localStorage.setItem(LS_KEY, JSON.stringify(draft));
  }catch(e){}
}
function loadDraft(){
  try{
    const raw = localStorage.getItem(LS_KEY); if(!raw) return false;
    const d = JSON.parse(raw);
    if(d.project !== undefined) document.getElementById('cr_project').value = d.project;
    if(d.name !== undefined) document.getElementById('cr_name').value = d.name;
    if(d.code !== undefined) document.getElementById('cr_code').value = d.code;
    if(d.deps !== undefined) document.getElementById('cr_deps').value = d.deps;
    if(d.dir !== undefined) document.getElementById('cr_dir').value = d.dir;
    return true;
  }catch(e){ return false; }
}
window.addEventListener('beforeunload', saveDraft);

document.querySelectorAll('.nav-item').forEach(item => {
  item.onclick = () => {
    document.querySelectorAll('.nav-item').forEach(x => x.classList.remove('active'));
    item.classList.add('active');
    const tab = item.dataset.tab;
    document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
    document.getElementById('tab-' + tab).classList.add('active');
    const titles = {
      run: ['Запуск скриптов','Загружайте .py или .zip и запускайте с автопроверкой зависимостей'],
      creator: ['Создатель скриптов','Напишите скрипт, добавьте зависимости и соберите ZIP'],
      history: ['История запусков','Последние 50 запусков'],
      settings: ['Настройки','Тема, Discord RPC, venv и ссылки']
    };
    document.getElementById('pageTitle').textContent = titles[tab][0];
    document.getElementById('pageSub').textContent = titles[tab][1];
    if(tab === 'creator'){ rpcActivity('project'); saveDraft(); updateLineNumbers(); }
    if(tab === 'history'){ loadHistory(); }
  };
});

async function rpcActivity(kind){
  try{
    await api('/api/rpc-activity', { method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({ kind, project: document.getElementById('cr_project').value || 'my_project',
        script: document.getElementById('cr_name').value || 'my_script' }) });
  }catch(e){}
}

async function aiGenerate(){
  const prompt = document.getElementById('ai_prompt').value.trim();
  if(!prompt){ toast('Введите промпт', 'warn'); return; }
  const btn = document.getElementById('aiBtn');
  btn.disabled = true; btn.textContent = '⏳ Генерация...';
  try{
    const res = await api('/api/ai', { method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({prompt}) });
    if(res.ok){
      if(res.requirements !== undefined) document.getElementById('cr_deps').value = res.requirements || '';
      if(res.code !== undefined) document.getElementById('cr_code').value = res.code || '';
      updateLineNumbers(); saveDraft(); refreshPreview();
      toast('Код и зависимости вставлены', 'success');
    } else toast('Ошибка ИИ: ' + (res.error || ''), 'error');
  }catch(e){ toast('Ошибка сети', 'error'); }
  finally { btn.disabled = false; btn.textContent = '✨ Сгенерировать'; }
}

function addLine(text, tag=null){
  const body = document.getElementById('termBody');
  const div = document.createElement('div');
  div.className = 'line' + (tag ? ' ' + tag : '');
  div.textContent = text;
  body.appendChild(div); body.scrollTop = body.scrollHeight;
}
function clearConsole(){
  document.getElementById('termBody').innerHTML = '';
  setStatus('Готов', 'green', false);
  api('/api/clear-log', {method:'POST'});
}
function pickFile(kind){
  const input = document.getElementById('fileInput');
  input.accept = kind === 'py' ? '.py' : '.zip';
  input.value = '';
  input.onchange = async (e) => {
    const file = e.target.files[0]; if(!file) return;
    await uploadFile(file, kind);
  };
  input.click();
}
async function uploadFile(file, kind){
  const form = new FormData();
  form.append('file', file); form.append('kind', kind);
  setStatus('Загрузка...', 'yellow', true);
  addLine('📤 Загрузка ' + file.name + '...', 'info');
  try{
    const res = await api('/api/upload', {method:'POST', body: form});
    if(res.ok){
      updateFileCard(res.name, res.display_path, kind === 'zip' ? '🗜️' : '📄');
      addLine('✓ Файл загружен', 'success');
      setStatus('Проверка зависимостей...', 'yellow', true);
      await autoCheckDeps();
      if(res.multiple && res.files) showScriptModal(res.files);
    } else {
      toast(res.error || 'Ошибка загрузки', 'error');
      addLine('✗ ' + (res.error || 'Ошибка загрузки'), 'error');
      setStatus('Ошибка', 'red', false);
    }
  }catch(err){ toast('Ошибка сети', 'error'); setStatus('Ошибка', 'red', false); }
}
const dz = document.getElementById('dropzone');
['dragenter','dragover'].forEach(ev => dz.addEventListener(ev, e => { e.preventDefault(); dz.classList.add('dragover'); }));
['dragleave','drop'].forEach(ev => dz.addEventListener(ev, e => { e.preventDefault(); dz.classList.remove('dragover'); }));
dz.addEventListener('drop', async e => {
  const file = e.dataTransfer.files[0]; if(!file) return;
  const kind = file.name.endsWith('.zip') ? 'zip' : 'py';
  await uploadFile(file, kind);
});
dz.addEventListener('click', () => pickFile('py'));

function updateFileCard(name, path, icon){
  document.getElementById('fileIcon').textContent = icon;
  document.getElementById('fileName').textContent = name;
  document.getElementById('filePath').textContent = path;
  document.getElementById('fileCard').classList.add('loaded');
  document.getElementById('runBtn').disabled = false;
  state.scriptSelected = true;
}
function setDepsBadge(text, kind){
  const b = document.getElementById('depsBadge');
  b.textContent = text; b.className = 'badge ' + (kind || '');
}
async function autoCheckDeps(){ const res = await api('/api/check-deps', {method:'POST'}); handleDepsResult(res); }
async function checkDeps(){
  if(!state.scriptSelected){ toast('Сначала выберите файл', 'warn'); return; }
  setStatus('Проверка зависимостей...', 'yellow', true);
  const res = await api('/api/check-deps', {method:'POST'});
  handleDepsResult(res);
}
function handleDepsResult(res){
  if(res.missing && res.missing.length > 0){
    setDepsBadge('⚠ ' + res.missing.length + ' нет', 'warn');
    addLine('⚠ Отсутствуют: ' + res.missing.join(', '), 'warn');
    setStatus('Требуется установка', 'yellow', false);
    showDepsModal(res.missing);
  } else {
    setDepsBadge('✓ Зависимости в порядке', 'ok');
    addLine('✓ Все зависимости установлены', 'success');
    setStatus('Готов', 'green', false);
  }
}
function showDepsModal(pkgs){
  state.pendingInstall = pkgs;
  const box = document.getElementById('depsPkgs'); box.innerHTML = '';
  pkgs.forEach(p => { const d = document.createElement('div'); d.textContent = 'pip install ' + p; box.appendChild(d); });
  document.getElementById('depsModal').classList.add('show');
}
function closeModal(id){ document.getElementById(id).classList.remove('show'); }
async function confirmInstall(){
  closeModal('depsModal');
  const pkgs = state.pendingInstall; if(!pkgs || !pkgs.length) return;
  addLine('📦 Установка: ' + pkgs.join(', '), 'info');
  setStatus('Установка пакетов...', 'yellow', true);
  const res = await api('/api/install', { method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({packages: pkgs}) });
  if(res.ok){
    addLine('✓ Установлено', 'success');
    setDepsBadge('✓ Зависимости в порядке', 'ok');
    setStatus('Готов', 'green', false); toast('Пакеты установлены', 'success');
  } else {
    addLine('✗ Ошибка установки:\n' + (res.error || ''), 'error');
    setStatus('Ошибка установки', 'red', false); toast('Ошибка установки', 'error');
  }
}
function showScriptModal(files){
  state.pendingScriptFiles = files; state.selectedScript = null;
  const list = document.getElementById('scriptList'); list.innerHTML = '';
  files.forEach(f => {
    const d = document.createElement('div'); d.className = 'script-item'; d.textContent = f;
    d.onclick = () => { list.querySelectorAll('.script-item').forEach(x => x.classList.remove('selected')); d.classList.add('selected'); state.selectedScript = f; };
    list.appendChild(d);
  });
  document.getElementById('scriptModal').classList.add('show');
}
async function confirmScript(){
  if(!state.selectedScript){ toast('Выберите файл', 'warn'); return; }
  const res = await api('/api/select-script', { method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({path: state.selectedScript}) });
  closeModal('scriptModal');
  if(res.ok){ updateFileCard(res.name, res.display_path, '🗜️'); await autoCheckDeps(); }
  else toast(res.error || 'Ошибка', 'error');
}

async function runScript(){
  if(!state.scriptSelected){ toast('Сначала выберите файл', 'warn'); return; }
  clearConsole(); addLine('▶ Запуск скрипта...', 'info');
  setStatus('Выполняется...', 'yellow', true);
  document.getElementById('runBtn').disabled = true;
  document.getElementById('stopBtn').disabled = false;
  rpcActivity('run');
  const res = await api('/api/run', {method:'POST'});
  if(!res.ok){
    toast(res.error || 'Ошибка запуска', 'error');
    setStatus('Ошибка', 'red', false);
    document.getElementById('runBtn').disabled = false;
    document.getElementById('stopBtn').disabled = true;
  }
}
async function stopScript(){
  document.getElementById('stopBtn').disabled = true;
  addLine('⏹ Остановка скрипта...', 'warn');
  setStatus('Остановка...', 'yellow', true);
  const res = await api('/api/stop', {method:'POST'});
  if(res.ok){ addLine('✓ Скрипт остановлен', 'success'); setStatus('Остановлен', 'yellow', false); }
  else { addLine('✗ ' + (res.error || 'Не удалось остановить'), 'error'); setStatus('Ошибка', 'red', false); }
  document.getElementById('runBtn').disabled = false;
}

function confirmDialog(title, text){
  return new Promise(resolve => {
    document.getElementById('confirmTitle').textContent = title;
    document.getElementById('confirmText').textContent = text;
    const yes = document.getElementById('confirmYes'); const no = document.getElementById('confirmNo');
    const done = v => { closeModal('confirmModal'); yes.onclick = null; no.onclick = null; resolve(v); };
    yes.onclick = () => done(true); no.onclick = () => done(false);
    document.getElementById('confirmModal').classList.add('show');
  });
}
function showNotifModal(text){
  document.getElementById('notifText').textContent = text;
  document.getElementById('notifModal').classList.add('show');
}
document.getElementById('notifOk').onclick = async () => {
  const notifId = state._notifShownId;
  closeModal('notifModal');
  await api('/api/ack-notif', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({id: notifId}) });
  state._notifShownId = null;
};
document.getElementById('updateLater').onclick = () => { closeModal('updateModal'); state._updateShown = true; };
document.getElementById('updateGo').onclick = () => {
  const url = document.getElementById('updateGo').dataset.url || '';
  if(url) window.open(url, '_blank');
  closeModal('updateModal'); state._updateShown = true;
};

async function loadHistory(){
  try{
    const res = await api('/api/history');
    const list = document.getElementById('historyList'); list.innerHTML = '';
    (res.history || []).slice().reverse().forEach(h => {
      const d = document.createElement('div');
      d.className = 'history-item ' + (h.ok ? 'ok' : 'fail');
      d.textContent = `${h.time} · ${h.script || ''} · rc=${h.rc} ${h.ok ? '✓' : '✗'} ${h.error || ''}`;
      list.appendChild(d);
    });
    if(!list.children.length) list.innerHTML = '<div class="history-item">Пока пусто</div>';
  }catch(e){}
}

function setStage(stage){
  const steps = [document.getElementById('stCheck'), document.getElementById('stInstall'), document.getElementById('stRun')];
  steps.forEach((el, i) => {
    el.classList.remove('active', 'done');
    if(stage === 0) return;
    if(i + 1 < stage) el.classList.add('done');
    if(i + 1 === stage) el.classList.add('active');
  });
  if(stage === 0) steps.forEach(el => el.classList.remove('active', 'done'));
  if(stage === 1) document.getElementById('stCheck').classList.add('active');
  if(stage === 2){ document.getElementById('stCheck').classList.add('done'); document.getElementById('stInstall').classList.add('active'); }
  if(stage === 3){ document.getElementById('stCheck').classList.add('done'); document.getElementById('stInstall').classList.add('done'); document.getElementById('stRun').classList.add('active'); }
}

async function poll(){
  try{
    const res = await api('/api/poll');
    if(res.log_lines && res.log_lines.length > state.lastLogCount){
      const newLines = res.log_lines.slice(state.lastLogCount);
      newLines.forEach(l => addLine(l.text, l.tag));
      state.lastLogCount = res.log_lines.length;
    }
    if(res.status) setStatus(res.status, res.status_color || 'green', res.busy || false);
    if(res.stage !== undefined) setStage(res.stage || 0);
    const running = res.busy && res.status && res.status.includes('Выполняется');
    document.getElementById('runBtn').disabled = running || !state.scriptSelected;
    document.getElementById('stopBtn').disabled = !running;
    if(res.notification && res.notification.id !== state._notifShownId){
      state._notifShownId = res.notification.id; showNotifModal(res.notification.text);
    }
    if(res.update_info && !state._updateShown){
      state._updateShown = true;
      const info = res.update_info;
      document.getElementById('updateText').textContent = `Доступна новая версия PythonHelper: v${info.latest}. Текущая: v${res.version}. Скачать с GitHub?`;
      const go = document.getElementById('updateGo'); go.dataset.url = info.url || GITHUB_URL;
      document.getElementById('updateModal').classList.add('show');
    }
    if(res.pending_install_prompt && !state._installPromptShown){
      state._installPromptShown = true;
      const pkg = res.pending_install_prompt.package;
      const answer = await confirmDialog('Не хватает библиотеки', `Скрипт не запустился: отсутствует "${pkg}". Установить (pip install ${pkg})?`);
      await api('/api/clear-prompt', {method:'POST'});
      state._installPromptShown = false;
      if(answer){
        addLine('📦 Установка: ' + pkg, 'info');
        const r = await api('/api/install', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({packages:[pkg]}) });
        if(r.ok){ toast('Установлено', 'success'); if(await confirmDialog('Установка', 'Запустить скрипт снова?')) runScript(); }
      }
    }
    if(res.rpc_status_text) document.getElementById('rpcStatus').textContent = 'Статус: ' + res.rpc_status_text;
  }catch(e){}
}
setInterval(poll, 800);

const codeArea = document.getElementById('cr_code');
const lineNumbers = document.getElementById('lineNumbers');
function updateLineNumbers(){
  const count = codeArea.value.split('\n').length;
  let html = '';
  for(let i=1; i<=Math.max(count,1); i++) html += '<div>' + i + '</div>';
  lineNumbers.innerHTML = html;
  lineNumbers.scrollTop = codeArea.scrollTop;
}
codeArea.addEventListener('input', () => { updateLineNumbers(); saveDraft(); });
codeArea.addEventListener('scroll', () => { lineNumbers.scrollTop = codeArea.scrollTop; });
codeArea.addEventListener('keydown', e => {
  if(e.key === 'Tab'){
    e.preventDefault();
    const s = codeArea.selectionStart, en = codeArea.selectionEnd;
    codeArea.value = codeArea.value.substring(0,s) + '    ' + codeArea.value.substring(en);
    codeArea.selectionStart = codeArea.selectionEnd = s + 4;
    updateLineNumbers(); saveDraft();
  }
});
['cr_project','cr_name','cr_deps','cr_dir'].forEach(id => {
  const el = document.getElementById(id);
  if(el) el.addEventListener('input', () => { saveDraft(); refreshPreview(); });
});
document.getElementById('cr_deps').addEventListener('keydown', e => {
  if(e.key === 'Tab'){
    e.preventDefault();
    const t = e.target; const s = t.selectionStart;
    t.value = t.value.substring(0,s) + '    ' + t.value.substring(t.selectionEnd);
    t.selectionStart = t.selectionEnd = s + 4; saveDraft();
  }
});
function refreshPreview(){
  const proj = (document.getElementById('cr_project').value || 'my_project').replace(/\.zip$/i, '').trim() || 'my_project';
  const name = (document.getElementById('cr_name').value || 'my_script').replace(/\.py$/i, '').trim() || 'my_script';
  document.getElementById('prev_name').textContent = name + '.py';
  document.getElementById('prev_zip').textContent = proj + '.zip';
}
async function pickDir(){
  toast('Открываю диалог выбора папки на сервере...', 'warn');
  const res = await api('/api/pick-dir', {method:'POST'});
  if(res.ok && res.path){ document.getElementById('cr_dir').value = res.path; saveDraft(); toast('Папка выбрана', 'success'); }
  else if(res.error) toast(res.error, 'error');
}
async function buildZip(ev){
  const project = (document.getElementById('cr_project').value || '').trim();
  const name = (document.getElementById('cr_name').value || '').trim();
  const code = codeArea.value;
  const depsRaw = document.getElementById('cr_deps').value;
  const dir = document.getElementById('cr_dir').value.trim();
  if(!project){ toast('Введите имя проекта', 'warn'); return; }
  if(!name){ toast('Введите имя скрипта', 'warn'); return; }
  if(!code.trim()){ toast('Код пустой', 'warn'); return; }
  const btn = (ev && ev.target) || document.querySelector('#tab-creator .btn.teal');
  const oldText = btn ? btn.textContent : '';
  if(btn){ btn.disabled = true; btn.textContent = '⏳ Сборка...'; }
  try{
    const res = await api('/api/build-zip', { method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({project, name, code, deps: depsRaw, dir}) });
    if(res.ok){
      document.getElementById('zipResult').classList.add('show');
      document.getElementById('zipPath').textContent = res.path;
      toast('ZIP собран!', 'success'); rpcActivity('project');
    } else toast(res.error || 'Ошибка', 'error');
  }catch(e){ toast('Ошибка сети', 'error'); }
  finally { if(btn){ btn.disabled = false; btn.textContent = oldText; } }
}
function importToEditor(){
  const input = document.getElementById('importFileInput');
  input.value = '';
  input.onchange = async (e) => {
    const file = e.target.files[0]; if(!file) return;
    const text = await file.text();
    const current = codeArea.value;
    const sep = current && !current.endsWith('\n') ? '\n\n' : '\n';
    codeArea.value = current + sep + '# --- из ' + file.name + ' ---\n' + text;
    updateLineNumbers(); saveDraft(); toast('Файл добавлен в редактор', 'success');
  };
  input.click();
}

(async function init(){
  try{
    const cfg = await api('/api/settings');
    applyTheme(cfg.theme || 'dark');
    updateRpcUi(cfg.discord_rpc !== false);
    updateVenvUi(cfg.use_venv === true);
    updateVenvCacheUi(cfg.venv_cache !== false);
    document.getElementById('setModel').value = cfg.model || 'meta-llama/llama-3.1-8b-instruct:free';
    document.getElementById('setTimeout').value = cfg.timeout || 0;
    document.getElementById('setMemory').value = cfg.memory_mb || 0;
  }catch(e){ applyTheme('dark'); updateRpcUi(true); }

  loadDraft(); updateLineNumbers(); refreshPreview();
  try{
    const info = await api('/api/state');
    document.getElementById('defaultDir').textContent = info.default_dir || '';
    if(info.has_script) updateFileCard(info.name, info.display_path, info.kind === 'zip' ? '🗜️' : '📄');
    if(info.update_info){
      const link = document.getElementById('updateLink');
      link.style.display = 'block';
      link.textContent = '⬆ Доступно обновление v' + info.update_info.latest;
      link.href = info.update_info.url || GITHUB_URL;
    }
  }catch(e){}
  try{ await api('/api/rpc-reconnect', {method:'POST'}); }catch(e){}
})();
</script>
</body>
</html>""".replace("__VERSION__", __version__)

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers(); self.wfile.write(body)
    def _html(self, html, code=200):
        body = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)
    def _read_json(self):
        n = int(self.headers.get("Content-Length", 0))
        if n == 0: return {}
        return json.loads(self.rfile.read(n).decode("utf-8"))
    def _read_multipart(self):
        ctype = self.headers.get("Content-Type", "")
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)
        boundary = ctype.split("boundary=")[1].encode()
        parts = raw.split(b"--" + boundary); result = {}
        for part in parts:
            part = part.strip(b"\r\n")
            if b"\r\n\r\n" not in part: continue
            head, body = part.split(b"\r\n\r\n", 1)
            body = body.rstrip(b"\r\n--")
            head_str = head.decode("utf-8", "ignore")
            m = re.search(r'name="([^"]+)"', head_str)
            if not m: continue
            name = m.group(1)
            fn = re.search(r'filename="([^"]+)"', head_str)
            result[name] = {"filename": fn.group(1) if fn else None, "data": body}
        return result
    def do_GET(self):
        p = urlparse(self.path).path
        if p in ("/", "/index.html"): self._html(INDEX_HTML)
        elif p == "/api/state":
            with STATE["lock"]:
                sp = STATE["script_path"]
                self._json({"version": __version__, "has_script": bool(sp),
                    "name": os.path.basename(sp) if sp else "", "display_path": sp or "",
                    "kind": "zip" if STATE.get("temp_dir") else "py",
                    "default_dir": DEFAULT_SAVE_DIR, "update_info": STATE.get("update_info")})
        elif p == "/api/settings":
            self._json({"theme": STATE.get("theme", "dark"),
                "discord_rpc": bool(STATE.get("discord_rpc", True)),
                "use_venv": bool(STATE.get("use_venv", False)),
                "venv_cache": bool(STATE.get("venv_cache", True)),
                "timeout": STATE.get("timeout_sec", 0),
                "memory_mb": STATE.get("memory_mb", 0),
                "model": STATE.get("model", OPENROUTER_MODEL)})
        elif p == "/api/poll":
            with STATE["lock"]:
                self._json({"log_lines": list(STATE["log_lines"]),
                    "status": STATE["status"], "status_color": STATE["status_color"],
                    "busy": STATE["busy"], "stage": STATE["stage"],
                    "pending_install_prompt": STATE["pending_install_prompt"],
                    "notification": STATE["notification"], "update_info": STATE["update_info"],
                    "version": __version__, "rpc_ready": bool(STATE.get("rpc_ready")),
                    "rpc_status_text": STATE.get("rpc_status_text", "")})
        elif p == "/api/history":
            self._json({"history": STATE["history"][-50:]})
        else: self._json({"error": "not found"}, 404)
    def do_POST(self):
        p = urlparse(self.path).path
        try:
            if p == "/api/upload": self._upload()
            elif p == "/api/check-deps": self._check_deps()
            elif p == "/api/install": self._install()
            elif p == "/api/run": self._run()
            elif p == "/api/stop": self._stop()
            elif p == "/api/clear-log":
                with STATE["lock"]: STATE["log_lines"] = []
                self._json({"ok": True})
            elif p == "/api/clear-prompt":
                with STATE["lock"]: STATE["pending_install_prompt"] = None
                self._json({"ok": True})
            elif p == "/api/ack-notif":
                with STATE["lock"]:
                    notif = STATE["notification"]
                    if notif: save_last_notif(notif["text"], acked=True)
                    STATE["notification"] = None
                self._json({"ok": True})
            elif p == "/api/select-script": self._select_script()
            elif p == "/api/pick-dir": self._pick_dir()
            elif p == "/api/build-zip": self._build_zip()
            elif p == "/api/ai":
                data = self._read_json()
                self._json(ai_generate(data.get("prompt", ""), data.get("model")))
            elif p == "/api/settings":
                data = self._read_json()
                if "theme" in data: STATE["theme"] = "light" if data["theme"] == "light" else "dark"
                if "discord_rpc" in data:
                    STATE["discord_rpc"] = bool(data["discord_rpc"])
                    if STATE["discord_rpc"]:
                        if _init_rpc(): rpc_activity_idle()
                if "use_venv" in data: STATE["use_venv"] = bool(data["use_venv"])
                if "venv_cache" in data: STATE["venv_cache"] = bool(data["venv_cache"])
                if "timeout" in data: STATE["timeout_sec"] = int(data["timeout"])
                if "memory_mb" in data: STATE["memory_mb"] = int(data["memory_mb"])
                if "model" in data and data["model"]: STATE["model"] = str(data["model"])
                self._json({"ok": True})
            elif p == "/api/rpc-reconnect":
                with STATE["rpc_lock"]:
                    if STATE.get("rpc"):
                        try: STATE["rpc"].close()
                        except Exception: pass
                        STATE["rpc"] = None
                if STATE.get("discord_rpc"):
                    _init_rpc()
                    if STATE.get("rpc_ready"): rpc_activity_idle()
                self._json({"ok": True, "ready": bool(STATE.get("rpc_ready"))})
            elif p == "/api/rpc-activity":
                data = self._read_json(); kind = data.get("kind", "")
                project = data.get("project") or STATE.get("project_name") or "my_project"
                script = data.get("script") or "my_script"
                if kind == "project":
                    STATE["project_name"] = project
                    if STATE.get("discord_rpc"): rpc_activity_project(project)
                elif kind == "run":
                    STATE["project_name"] = project
                    if STATE.get("discord_rpc"): rpc_activity_run(script)
                self._json({"ok": True})
            else: self._json({"error": "not found"}, 404)
        except Exception as e:
            file_log(f"Ошибка {p}: {e}\n{traceback.format_exc()}")
            self._json({"ok": False, "error": str(e)}, 500)
    def _upload(self):
        parts = self._read_multipart()
        if "file" not in parts: self._json({"ok": False, "error": "Нет файла"}, 400); return
        f = parts["file"]; filename = f["filename"] or "upload"; data = f["data"]
        kind = parts.get("kind", {}).get("data", b"py").decode("utf-8", "ignore")
        cleanup_temp()
        if kind == "zip":
            zpath = os.path.join(tempfile.mkdtemp(prefix="pyhelper_"), filename)
            with open(zpath, "wb") as fh: fh.write(data)
            extract = tempfile.mkdtemp(prefix="pyhelper_")
            try:
                with zipfile.ZipFile(zpath, "r") as z: z.extractall(extract)
            except Exception as e: self._json({"ok": False, "error": f"Ошибка распаковки: {e}"}, 400); return
            py_files = []; req_deps = []
            for root, _, files in os.walk(extract):
                for fn in files:
                    if fn.endswith(".py"): py_files.append(os.path.join(root, fn))
                    if fn.lower() == "requirements.txt":
                        try:
                            with open(os.path.join(root, fn), "r", encoding="utf-8", errors="ignore") as rf:
                                req_deps = parse_requirements(rf.read())
                        except Exception: pass
            if not py_files: self._json({"ok": False, "error": "В архиве нет .py"}, 400); return
            with STATE["lock"]:
                STATE["temp_dir"] = extract; STATE["script_path"] = None
                STATE["script_files"] = py_files; STATE["script_content"] = ""
                STATE["work_dir"] = None; STATE["log_lines"] = []
                STATE["req_file_deps"] = req_deps
            if len(py_files) == 1:
                self._activate(py_files[0], extract)
                self._json({"ok": True, "name": os.path.basename(py_files[0]),
                    "display_path": f"{filename} → {os.path.relpath(py_files[0], extract)}"})
            else:
                self._json({"ok": True, "name": f"{filename} (несколько .py)",
                    "display_path": f"{filename} — выберите скрипт", "multiple": True,
                    "files": [os.path.relpath(x, extract) for x in py_files]})
        else:
            tmp = tempfile.mkdtemp(prefix="pyhelper_")
            path = os.path.join(tmp, filename)
            with open(path, "wb") as fh: fh.write(data)
            with STATE["lock"]:
                STATE["script_path"] = path; STATE["work_dir"] = tmp; STATE["temp_dir"] = tmp
                STATE["script_content"] = load_script_content(path)
                STATE["script_files"] = []; STATE["log_lines"] = []; STATE["req_file_deps"] = []
            self._json({"ok": True, "name": filename, "display_path": path})
    def _activate(self, path, base):
        with STATE["lock"]:
            STATE["script_path"] = path
            STATE["work_dir"] = os.path.dirname(path)
            STATE["script_content"] = load_script_content(path)
    def _check_deps(self):
        content = STATE.get("script_content", "")
        reqs = list(STATE.get("req_file_deps", []))
        if not content and not reqs:
            self._json({"ok": False, "error": "Нет скрипта", "missing": []}); return
        missing = set()
        if content:
            for m in detect_imports(content): missing.add(import_to_package(m))
        for r in reqs:
            pkg = normalize_pkg_name(r); iv = _installed_version(pkg)
            if not iv or not version_matches(iv, r): missing.add(r)
        for line in content.splitlines():
            m = re.match(r"\s*#\s*requires\s*:\s*(.+)", line)
            if m:
                for part in m.group(1).split(","):
                    part = part.strip()
                    if not part: continue
                    pkg = normalize_pkg_name(part); iv = _installed_version(pkg)
                    if not iv or not version_matches(iv, part): missing.add(part)
        self._json({"ok": True, "missing": sorted(missing)})
    def _install(self):
        data = self._read_json(); pkgs = data.get("packages", [])
        if not pkgs: self._json({"ok": False, "error": "Пусто"}, 400); return
        log(f"📦 pip install {' '.join(pkgs)}", "info")
        set_status("Установка пакетов...", "yellow", True, stage=2)
        run_hooks("pre_install", {"work_dir": STATE.get("work_dir", "")})
        py = sys.executable
        if STATE.get("use_venv") and STATE.get("work_dir"):
            if STATE.get("venv_cache"):
                vpy, _ = ensure_venv_cached(pkgs)
                if vpy: py = vpy
            else:
                vdir = os.path.join(STATE["work_dir"], ".venv")
                vpy = _venv_python(vdir)
                if not vpy:
                    try: subprocess.run([sys.executable, "-m", "venv", vdir], capture_output=True, timeout=180)
                    except Exception: pass
                    vpy = _venv_python(vdir)
                if vpy: py = vpy
        try:
            proc = subprocess.run([py, "-m", "pip", "install", *pkgs],
                                  capture_output=True, text=True, timeout=600)
            if proc.returncode == 0:
                log("✓ Успешно установлено", "success"); set_status("Готов", "green", False)
                file_log(f"pip ok: {pkgs}"); run_hooks("post_install", {"work_dir": STATE.get("work_dir", "")})
                self._json({"ok": True})
            else:
                err = proc.stderr[-2000:]; hint = ""
                if "Could not find a version" in err: hint = " (нет такого пакета/версии или нет сети)"
                elif "Permission" in err or "denied" in err.lower(): hint = " (нет прав — попробуйте venv или --user)"
                elif "conflict" in err.lower(): hint = " (конфликт версий)"
                log("✗ Ошибка установки:\n" + err + hint, "error")
                set_status("Ошибка", "red", False)
                self._json({"ok": False, "error": err + hint})
        except Exception as e:
            log(f"✗ {e}", "error"); set_status("Ошибка", "red", False)
            self._json({"ok": False, "error": str(e)})
    def _run(self):
        if not STATE.get("script_path"): self._json({"ok": False, "error": "Скрипт не выбран"}, 400); return
        if STATE.get("process"): self._json({"ok": False, "error": "Уже выполняется"}, 400); return
        with STATE["lock"]: STATE["log_lines"] = []
        set_status("Выполняется...", "yellow", True, stage=3)
        run_hooks("pre_run", {"script": STATE.get("script_path", ""), "work_dir": STATE.get("work_dir", "")})
        py = sys.executable
        if STATE.get("use_venv") and STATE.get("work_dir"):
            if STATE.get("venv_cache"):
                deps = []
                try:
                    c = STATE.get("script_content", "")
                    deps = [import_to_package(m) for m in detect_imports(c)]
                except Exception: pass
                vpy, _ = ensure_venv_cached(deps or [])
                if vpy: py = vpy
            else:
                vdir = os.path.join(STATE["work_dir"], ".venv")
                vpy = _venv_python(vdir) or (subprocess.run([sys.executable, "-m", "venv", vdir]) or _venv_python(vdir))
                if vpy: py = vpy
        timeout = STATE.get("timeout_sec", 0); mem_mb = STATE.get("memory_mb", 0)
        script_path = STATE["script_path"]; work_dir = STATE["work_dir"]
        def runner():
            start_ts = datetime.now()
            preexec = None
            if mem_mb > 0 and os.name != "nt":
                try:
                    import resource
                    def _lim():
                        lim = mem_mb * 1024 * 1024
                        resource.setrlimit(resource.RLIMIT_AS, (lim, lim))
                    preexec = _lim
                except Exception: pass
            try:
                proc = subprocess.Popen([py, "-u", script_path],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    cwd=work_dir, text=True, encoding="utf-8", errors="replace",
                    bufsize=1, preexec_fn=preexec if os.name != "nt" else None)
                STATE["process"] = proc; out = []; start_time = time.time()
                for line in proc.stdout:
                    out.append(line); log(line.rstrip())
                    if timeout and time.time() - start_time > timeout:
                        proc.kill(); log("⏱ Таймаут — процесс убит", "warn"); break
                proc.wait(); STATE["process"] = None
                full = "".join(out)
                run_hooks("post_run", {"script": script_path, "work_dir": work_dir})
                if proc.returncode != 0:
                    m = re.search(r"ModuleNotFoundError: No module named '([^']+)'", full)
                    if m:
                        mod = m.group(1).split(".")[0]; pkg = import_to_package(mod)
                        with STATE["lock"]: STATE["pending_install_prompt"] = {"package": pkg}
                        hint = f" (возможно, пакет называется {pkg})" if mod != pkg else ""
                        log(f"⚠ Не найдена библиотека: {mod}{hint}", "warn")
                        set_status("Не хватает библиотеки", "red", False)
                        STATE["history"].append({"time": start_ts.strftime("%Y-%m-%d %H:%M:%S"),
                            "script": os.path.basename(script_path or ""), "rc": proc.returncode,
                            "ok": False, "error": f"ModuleNotFoundError: {mod}"})
                        save_history(); return
                    log(f"✗ Код выхода: {proc.returncode}", "error")
                    set_status(f"Код {proc.returncode}", "red", False)
                    STATE["history"].append({"time": start_ts.strftime("%Y-%m-%d %H:%M:%S"),
                        "script": os.path.basename(script_path or ""), "rc": proc.returncode,
                        "ok": False, "error": "exit code"})
                    save_history()
                else:
                    log("✓ Скрипт завершён успешно", "success")
                    set_status("Успешно", "green", False)
                    STATE["history"].append({"time": start_ts.strftime("%Y-%m-%d %H:%M:%S"),
                        "script": os.path.basename(script_path or ""), "rc": 0, "ok": True})
                    save_history()
            except Exception as e:
                log(f"✗ {e}", "error"); set_status("Ошибка", "red", False)
                file_log(f"run err: {e}")
        threading.Thread(target=runner, daemon=True).start()
        self._json({"ok": True})
    def _stop(self):
        proc = STATE.get("process")
        if not proc or proc.poll() is not None:
            self._json({"ok": False, "error": "Нет активного процесса"}, 400); return
        try:
            proc.terminate()
            try: proc.wait(timeout=5)
            except subprocess.TimeoutExpired: proc.kill()
            STATE["process"] = None
            log("✓ Процесс остановлен", "success")
            set_status("Остановлен", "yellow", False)
            self._json({"ok": True})
        except Exception as e: self._json({"ok": False, "error": str(e)}, 500)
    def _select_script(self):
        data = self._read_json(); rel = data.get("path", ""); base = STATE.get("temp_dir")
        if not base: self._json({"ok": False, "error": "Нет архива"}, 400); return
        full = os.path.normpath(os.path.join(base, rel))
        if not full.startswith(os.path.normpath(base)): self._json({"ok": False, "error": "Недопустимый путь"}, 400); return
        if not full.endswith(".py") or not os.path.isfile(full): self._json({"ok": False, "error": "Не найден"}, 400); return
        self._activate(full, base)
        self._json({"ok": True, "name": os.path.basename(full), "display_path": rel})
    def _pick_dir(self):
        if sys.platform == "win32":
            try:
                script = ("import tkinter as tk\nfrom tkinter import filedialog\n"
                          "root = tk.Tk(); root.withdraw()\nroot.attributes('-topmost', True)\n"
                          "p = filedialog.askdirectory(title='Куда сохранить ZIP?')\nprint(p or '')\n")
                proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120)
                path = proc.stdout.strip()
                if path: self._json({"ok": True, "path": path})
                else: self._json({"ok": False, "error": "Отменено"})
                return
            except Exception as e: self._json({"ok": False, "error": f"Не удалось открыть диалог: {e}"}); return
        self._json({"ok": False, "error": "Диалог доступен только на Windows — введите путь вручную"})
    def _build_zip(self):
        data = self._read_json()
        project = safe_dirname(data.get("project", "my_project"))
        script_name = safe_dirname(data.get("name", "my_script"))
        code = data.get("code", ""); deps_raw = data.get("deps", ""); target = (data.get("dir") or "").strip()
        if not code.strip(): self._json({"ok": False, "error": "Код пустой"}, 400); return
        target_dir = target or DEFAULT_SAVE_DIR
        try: os.makedirs(target_dir, exist_ok=True)
        except Exception as e: self._json({"ok": False, "error": f"Не удалось создать папку: {e}"}, 400); return
        deps_lines = parse_requirements(deps_raw)
        req_txt = "\n".join(deps_lines) + ("\n" if deps_lines else "")
        zip_name = f"{project}.zip"; zip_path = os.path.join(target_dir, zip_name)
        base, ext = os.path.splitext(zip_path); i = 1
        while os.path.exists(zip_path): zip_path = f"{base}_{i}{ext}"; i += 1
        try:
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(f"{script_name}.py", code)
                if req_txt: zf.writestr("requirements.txt", req_txt)
                readme = (f"# {project}\n\nСкрипт: {script_name}.py\n\n"
                          f"Сгенерировано PythonHelper v{__version__} {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
                          f"## Установка зависимостей\n```\npip install -r requirements.txt\n```\n\n"
                          f"## Запуск\n```\npython {script_name}.py\n```\n")
                zf.writestr("README.md", readme)
        except Exception as e: self._json({"ok": False, "error": f"Ошибка создания ZIP: {e}"}, 500); return
        self._json({"ok": True, "path": zip_path})

class ThreadedHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True; allow_reuse_address = True

def cli():
    parser = argparse.ArgumentParser(description="PythonHelper")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--venv", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--last", action="store_true")
    parser.add_argument("--requirements", default="")
    parser.add_argument("--timeout", type=int, default=0)
    parser.add_argument("script", nargs="?")
    return parser.parse_args()

def main():
    args = cli(); load_config(); load_history()
    if args.venv: STATE["use_venv"] = True
    if args.timeout: STATE["timeout_sec"] = args.timeout
    if args.last and STATE["history"]:
        last = STATE["history"][-1]
        print("Последний запуск:", last)
        if last.get("script"): args.script = last["script"]
    if args.script:
        path = os.path.abspath(args.script)
        if not os.path.isfile(path): print(f"Файл не найден: {path}"); sys.exit(1)
        STATE["script_path"] = path; STATE["work_dir"] = os.path.dirname(path)
        STATE["script_content"] = load_script_content(path)
        if args.requirements and os.path.isfile(args.requirements):
            try:
                with open(args.requirements, "r", encoding="utf-8") as f:
                    STATE["req_file_deps"] = parse_requirements(f.read())
            except Exception: pass
        missing = detect_imports(STATE["script_content"]); extra = []
        for r in STATE["req_file_deps"]:
            pkg = normalize_pkg_name(r); iv = _installed_version(pkg)
            if not iv or not version_matches(iv, r): extra.append(r)
        all_missing = sorted(set([import_to_package(m) for m in missing] + extra))
        if args.check_only: print("Отсутствуют:", all_missing or "нет"); sys.exit(0)
        if args.dry_run:
            print("Dry-run. Будет установлено:")
            for p in all_missing: print("  pip install", p)
            print("Будет запущен:", path); sys.exit(0)
        if args.install and all_missing:
            py = sys.executable
            if STATE["use_venv"]:
                vpy, _ = ensure_venv_cached(all_missing)
                if vpy: py = vpy
            subprocess.run([py, "-m", "pip", "install", *all_missing]); sys.exit(0)
        if args.run:
            py = sys.executable
            if STATE["use_venv"]:
                vpy, _ = ensure_venv_cached(all_missing)
                if vpy: py = vpy
            sys.exit(subprocess.call([py, path], cwd=STATE["work_dir"]))

    def update_checker():
        info = check_github_update()
        if info:
            with STATE["lock"]: STATE["update_info"] = info
            print(f"  ⬆ Доступно обновление: v{info['latest']}", flush=True)
        else: print("  ✓ Обновлений не найдено", flush=True)
    threading.Thread(target=update_checker, daemon=True).start()
    threading.Thread(target=notif_worker, daemon=True).start()
    threading.Thread(target=rpc_worker, daemon=True).start()
    if STATE.get("discord_rpc", True):
        if _init_rpc(): rpc_activity_idle()

    server = ThreadedHTTPServer((HOST, args.port), Handler)
    url = f"http://{HOST}:{args.port}/"
    print("=" * 60)
    print(f"  🐍 PythonHelper v{__version__}")
    print(f"  Откройте: {url}")
    print(f"  GitHub: {GITHUB_URL}")
    print(f"  Лог: {LOG_FILE}")
    print("=" * 60)
    try: webbrowser.open(url)
    except Exception: pass
    try: server.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановка...")
        cleanup_temp()
        try:
            with STATE["rpc_lock"]:
                if STATE.get("rpc"): STATE["rpc"].close()
        except Exception: pass
        server.shutdown()

if __name__ == "__main__":
    main()
