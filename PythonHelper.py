import os
import sys
import re
import ast
import json
import shutil
import tempfile
import zipfile
import threading
import subprocess
import webbrowser
import urllib.request
import urllib.error
import traceback
from datetime import datetime
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse
import socketserver

__version__ = "1.2.1"
GITHUB_REPO = "feftnik-studio/PythonHelper"
GITHUB_URL = f"https://github.com/{GITHUB_REPO}"
NOTIF_URL = f"https://raw.githubusercontent.com/{GITHUB_REPO}/refs/heads/main/NOTIF"
HOST = "127.0.0.1"
PORT = 8765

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
    "zipapp","zipimport","zoneinfo",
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
    "script_path": None,
    "work_dir": None,
    "temp_dir": None,
    "script_content": "",
    "script_files": [],
    "log_lines": [],
    "status": "Готов",
    "status_color": "green",
    "busy": False,
    "pending_install_prompt": None,
    "process": None,
    "lock": threading.Lock(),
    "update_info": None,
    "notification": None,
}

DEFAULT_SAVE_DIR = os.path.join(os.path.expanduser("~"), "PythonHelper_Output")
NOTIF_CACHE_FILE = os.path.join(tempfile.gettempdir(), "pythonhelper_last_notif.txt")

def slog(msg):
    print(f"[NOTIF] {msg}", flush=True)

def log(text, tag=None):
    with STATE["lock"]:
        STATE["log_lines"].append({"text": text, "tag": tag})
        if len(STATE["log_lines"]) > 5000:
            STATE["log_lines"] = STATE["log_lines"][-3000:]

def set_status(text, color="green", busy=False):
    with STATE["lock"]:
        STATE["status"] = text
        STATE["status_color"] = color
        STATE["busy"] = busy

def detect_imports(content):
    imports = set()
    try:
        tree = ast.parse(content)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for n in node.names:
                    imports.add(n.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.module and node.level == 0:
                    imports.add(node.module.split(".")[0])
    except Exception:
        for m in re.finditer(r"^\s*(?:from\s+([\w\.]+)\s+import|import\s+([\w\., ]+))",
                             content, re.MULTILINE):
            if m.group(1): imports.add(m.group(1).split(".")[0])
            if m.group(2):
                for part in m.group(2).split(","):
                    name = part.strip().split(" ")[0].split(".")[0]
                    if name: imports.add(name)
    third_party = {i for i in imports if i and i not in STDLIB}
    return sorted(i for i in third_party if not module_installed(i))

def module_installed(name):
    try:
        subprocess.run([sys.executable, "-c", f"import {name}"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=8, check=True)
        return True
    except Exception:
        return False

def import_to_package(imp):
    return IMPORT_TO_PACKAGE.get(imp, imp)

def load_script_content(path):
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    except Exception:
        return ""

def cleanup_temp():
    td = STATE.get("temp_dir")
    if td and os.path.isdir(td):
        shutil.rmtree(td, ignore_errors=True)
    STATE["temp_dir"] = None

def safe_dirname(s):
    s = re.sub(r"[^\w\-. ]+", "_", s, flags=re.UNICODE).strip()
    return s or "my_script"

def check_github_update():
    api_url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
    try:
        req = urllib.request.Request(api_url, headers={"User-Agent": f"PythonHelper/{__version__}"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
            tag = data.get("tag_name", "")
            if tag.startswith("v"):
                tag = tag[1:]
            if tag and tag != __version__:
                return {"latest": tag, "url": data.get("html_url", GITHUB_URL)}
    except Exception:
        pass
    return None

def normalize_text(text):
    if not text:
        return ""
    t = text.strip().lower()
    t = re.sub(r"[.!?…\s]+$", "", t)
    t = re.sub(r"\s+", " ", t)
    return t

def load_last_notif():
    try:
        with open(NOTIF_CACHE_FILE, "r", encoding="utf-8") as f:
            content = f.read().strip()
            parts = content.split("|||", 1)
            if len(parts) == 2:
                return parts[0], parts[1] == "1"
            return content, False
    except Exception:
        return None, False

def save_last_notif(text, acked):
    try:
        with open(NOTIF_CACHE_FILE, "w", encoding="utf-8") as f:
            f.write(f"{text}|||{'1' if acked else '0'}")
        slog(f"Кэш сохранён: {NOTIF_CACHE_FILE}")
    except Exception as e:
        slog(f"ОШИБКА сохранения кэша: {e}")

def fetch_notification():
    slog(f"Запрашиваю {NOTIF_URL}")
    try:
        req = urllib.request.Request(
            NOTIF_URL,
            headers={"User-Agent": f"PythonHelper/{__version__}", "Cache-Control": "no-cache"}
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            slog(f"HTTP {resp.status}")
            if resp.status != 200:
                return None
            text = resp.read().decode("utf-8", "ignore").strip()
            slog(f"Текст: {text[:120]!r}")
            return text or None
    except urllib.error.HTTPError as e:
        slog(f"HTTPError {e.code}: {e.reason}")
        return None
    except urllib.error.URLError as e:
        slog(f"URLError: {e.reason}")
        return None
    except Exception as e:
        slog(f"Ошибка: {type(e).__name__}: {e}")
        return None

def notif_worker():
    slog("Поток уведомлений запущен")
    while True:
        try:
            text = fetch_notification()
            if not text:
                slog("Пустой ответ — жду 60 сек")
                threading.Event().wait(60)
                continue
            cached_text, acked = load_last_notif()
            norm_new = normalize_text(text)
            norm_cached = normalize_text(cached_text) if cached_text else ""
            slog(f"Нормализованный новый:    {norm_new!r}")
            slog(f"Нормализованный кэш:      {norm_cached!r}")
            slog(f"acked={acked}")

            if norm_cached == norm_new and acked:
                slog("Текст идентичен и уже подтверждён — не показываю")
            else:
                slog("!!! УСТАНАВЛИВАЮ УВЕДОМЛЕНИЕ ДЛЯ ПОКАЗА !!!")
                with STATE["lock"]:
                    STATE["notification"] = {"text": text, "id": id(text)}
                log(f"🔔 Уведомление: {text}", "warn")
        except Exception as e:
            slog(f"Критическая ошибка: {e}")
            traceback.print_exc()
        threading.Event().wait(60)

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<title>PythonHelper</title>
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<style>
:root{
  --bg:#0f0f1a; --bg-alt:#14141f; --surface:#1e1e2e; --surface-hl:#2a2a3e;
  --surface-hi:#313244; --overlay:#6c7086; --text:#e5e5f0; --subtext:#a6adc8;
  --blue:#89b4fa; --green:#a6e3a1; --yellow:#f9e2af; --red:#f38ba8;
  --mauve:#cba6f7; --peach:#fab387; --teal:#94e2d5; --pink:#f5c2e7;
  --glow-blue:rgba(137,180,250,.35);
  --glow-green:rgba(166,227,161,.35);
  --glow-red:rgba(243,139,168,.35);
}
*{box-sizing:border-box;margin:0;padding:0}
html,body{height:100%}
body{
  background:var(--bg);color:var(--text);
  font-family:'Segoe UI',system-ui,-apple-system,sans-serif;
  overflow:hidden;
  -webkit-font-smoothing:antialiased;
}
body::before{
  content:'';position:fixed;inset:0;pointer-events:none;
  background:
    radial-gradient(circle at 15% 0%, rgba(137,180,250,.08), transparent 40%),
    radial-gradient(circle at 85% 100%, rgba(203,166,247,.08), transparent 40%);
  z-index:0;
}
.app{display:flex;height:100vh;position:relative;z-index:1}

.sidebar{
  width:260px;flex-shrink:0;background:var(--bg-alt);
  display:flex;flex-direction:column;
  border-right:1px solid rgba(255,255,255,.05);
  box-shadow:4px 0 24px rgba(0,0,0,.3);
}
.brand{
  padding:24px 20px;display:flex;align-items:center;gap:14px;
  border-bottom:1px solid rgba(255,255,255,.05);
}
.brand-logo{
  width:48px;height:48px;border-radius:14px;flex-shrink:0;
  background:linear-gradient(135deg,var(--green) 0%,var(--teal) 50%,var(--blue) 100%);
  display:flex;align-items:center;justify-content:center;font-size:26px;
  box-shadow:0 8px 24px rgba(166,227,161,.4), inset 0 1px 0 rgba(255,255,255,.2);
  animation:pulse 3s ease-in-out infinite;
}
@keyframes pulse{
  0%,100%{box-shadow:0 8px 24px rgba(166,227,161,.4), inset 0 1px 0 rgba(255,255,255,.2)}
  50%{box-shadow:0 8px 32px rgba(166,227,161,.7), inset 0 1px 0 rgba(255,255,255,.2)}
}
.brand-name{
  font-size:17px;font-weight:800;color:var(--text);
  background:linear-gradient(135deg,#fff,var(--subtext));
  -webkit-background-clip:text;-webkit-text-fill-color:transparent;
  background-clip:text;
}
.brand-ver{font-size:11px;color:var(--overlay);margin-top:3px;font-weight:600}

.nav{padding:16px 12px;flex:1;overflow-y:auto}
.nav-item{
  display:flex;align-items:center;gap:12px;padding:13px 14px;
  border-radius:12px;cursor:pointer;color:var(--subtext);
  font-size:14px;font-weight:600;transition:all .2s cubic-bezier(.4,0,.2,1);
  margin-bottom:6px;user-select:none;position:relative;overflow:hidden;
}
.nav-item::before{
  content:'';position:absolute;inset:0;
  background:linear-gradient(90deg,transparent,rgba(255,255,255,.05),transparent);
  transform:translateX(-100%);transition:transform .6s;
}
.nav-item:hover::before{transform:translateX(100%)}
.nav-item:hover{background:var(--surface);color:var(--text);transform:translateX(2px)}
.nav-item.active{
  background:linear-gradient(90deg,rgba(137,180,250,.18),rgba(203,166,247,.08));
  color:var(--blue);
  box-shadow:inset 3px 0 0 var(--blue), 0 4px 16px rgba(137,180,250,.15);
}
.nav-icon{font-size:20px;width:26px;text-align:center;flex-shrink:0}

.sidebar-footer{
  padding:16px 20px;font-size:11px;color:var(--overlay);
  border-top:1px solid rgba(255,255,255,.05);line-height:1.7;
}
.update-link{
  color:var(--yellow);text-decoration:none;display:block;margin-top:8px;
  padding:8px 12px;border-radius:8px;background:rgba(249,226,175,.1);
  font-weight:600;transition:all .2s;font-size:11px;
}
.update-link:hover{background:rgba(249,226,175,.2);transform:translateY(-1px)}

.main{flex:1;display:flex;flex-direction:column;overflow:hidden}
.topbar{
  display:flex;align-items:center;justify-content:space-between;
  padding:20px 32px;background:rgba(20,20,31,.7);backdrop-filter:blur(20px);
  border-bottom:1px solid rgba(255,255,255,.05);
  position:relative;z-index:10;
}
.page-title{font-size:20px;font-weight:800;letter-spacing:-.3px}
.page-sub{font-size:12px;color:var(--overlay);margin-top:3px}
.top-status{
  display:flex;align-items:center;gap:10px;font-size:13px;
  padding:8px 16px;border-radius:100px;background:var(--surface);
  border:1px solid rgba(255,255,255,.06);
}
.dot{
  width:10px;height:10px;border-radius:50%;background:var(--green);
  box-shadow:0 0 12px currentColor;color:var(--green);
  animation:blink 2s ease-in-out infinite;
}
@keyframes blink{0%,100%{opacity:1}50%{opacity:.5}}
.dot.yellow{background:var(--yellow);color:var(--yellow)}
.dot.red{background:var(--red);color:var(--red)}
.dot.blue{background:var(--blue);color:var(--blue)}

.content{flex:1;overflow-y:auto;padding:28px 32px;position:relative}
.content::-webkit-scrollbar,.term-body::-webkit-scrollbar,
.code-area::-webkit-scrollbar,.nav::-webkit-scrollbar,
.script-list::-webkit-scrollbar{width:12px}
.content::-webkit-scrollbar-thumb,.term-body::-webkit-scrollbar-thumb,
.code-area::-webkit-scrollbar-thumb,.nav::-webkit-scrollbar-thumb,
.script-list::-webkit-scrollbar-thumb{
  background:var(--surface-hl);border-radius:6px;
  border:3px solid transparent;background-clip:padding-box;
}
.content::-webkit-scrollbar-thumb:hover,.term-body::-webkit-scrollbar-thumb:hover{
  background:var(--surface-hi);background-clip:padding-box;border:3px solid transparent;
}
.content::-webkit-scrollbar-track,.term-body::-webkit-scrollbar-track,
.code-area::-webkit-scrollbar-track,.nav::-webkit-scrollbar-track,
.script-list::-webkit-scrollbar-track{background:transparent}

.btn{
  display:inline-flex;align-items:center;gap:8px;
  padding:12px 20px;border-radius:12px;border:none;
  font-family:inherit;font-size:13px;font-weight:700;
  cursor:pointer;transition:all .2s cubic-bezier(.4,0,.2,1);
  color:#0f0f1a;position:relative;overflow:hidden;
  box-shadow:0 2px 8px rgba(0,0,0,.15), inset 0 1px 0 rgba(255,255,255,.15);
}
.btn::before{
  content:'';position:absolute;inset:0;background:rgba(255,255,255,.2);
  transform:translateY(100%);transition:transform .3s;
}
.btn:hover:not(:disabled)::before{transform:translateY(0)}
.btn:hover:not(:disabled){
  transform:translateY(-2px);
  box-shadow:0 6px 20px rgba(0,0,0,.35), inset 0 1px 0 rgba(255,255,255,.2);
}
.btn:active:not(:disabled){transform:translateY(0);transition:transform .05s}
.btn:disabled{
  opacity:.35;cursor:not-allowed;
  box-shadow:none;transform:none;
}
.btn.blue{background:linear-gradient(135deg,#89b4fa,#74a8f0)}
.btn.green{background:linear-gradient(135deg,#a6e3a1,#8bd886)}
.btn.mauve{background:linear-gradient(135deg,#cba6f7,#b88ef3)}
.btn.yellow{background:linear-gradient(135deg,#f9e2af,#f5d490)}
.btn.peach{background:linear-gradient(135deg,#fab387,#f59e6b)}
.btn.red{background:linear-gradient(135deg,#f38ba8,#ef7595)}
.btn.teal{background:linear-gradient(135deg,#94e2d5,#7ddbca)}
.btn.pink{background:linear-gradient(135deg,#f5c2e7,#efade0)}
.btn.ghost{
  background:var(--surface);color:var(--text);
  border:1px solid rgba(255,255,255,.08);
}
.btn.ghost:hover{background:var(--surface-hl);border-color:rgba(255,255,255,.15)}

.card{
  background:linear-gradient(135deg,var(--surface) 0%,var(--surface-hl) 100%);
  border-radius:16px;padding:20px 24px;margin-bottom:18px;
  border:1px solid rgba(255,255,255,.06);
  box-shadow:0 4px 24px rgba(0,0,0,.2);
}
.card-title{
  font-size:11px;font-weight:800;letter-spacing:1.5px;
  color:var(--overlay);margin-bottom:14px;text-transform:uppercase;
}

.toolbar{display:flex;flex-wrap:wrap;gap:10px;margin-bottom:20px}

.file-card{
  display:flex;align-items:center;gap:16px;
  background:linear-gradient(135deg,var(--surface) 0%,var(--surface-hl) 100%);
  border-radius:16px;padding:18px 22px;
  border:1px solid rgba(255,255,255,.06);
  border-left:4px solid var(--overlay);
  transition:all .3s cubic-bezier(.4,0,.2,1);
  margin-bottom:18px;
  box-shadow:0 4px 24px rgba(0,0,0,.2);
}
.file-card.loaded{
  border-left-color:var(--blue);
  box-shadow:0 4px 24px rgba(137,180,250,.15), 0 4px 24px rgba(0,0,0,.2);
}
.file-icon{
  width:52px;height:52px;border-radius:14px;
  background:linear-gradient(135deg,var(--bg-alt),var(--surface-hl));
  display:flex;align-items:center;justify-content:center;font-size:26px;
  flex-shrink:0;border:1px solid rgba(255,255,255,.06);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.05);
}
.file-info{flex:1;min-width:0}
.file-name{font-size:15px;font-weight:700}
.file-path{
  font-family:'Consolas',monospace;font-size:11.5px;color:var(--overlay);
  margin-top:4px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;
}
.badge{
  padding:6px 12px;border-radius:100px;font-size:11px;font-weight:700;
  background:var(--bg-alt);color:var(--overlay);white-space:nowrap;
  border:1px solid rgba(255,255,255,.05);
}
.badge.ok{color:var(--green);background:rgba(166,227,161,.12);border-color:rgba(166,227,161,.25)}
.badge.warn{color:var(--yellow);background:rgba(249,226,175,.12);border-color:rgba(249,226,175,.25)}

.dropzone{
  border:2px dashed var(--surface-hl);border-radius:18px;
  padding:40px;text-align:center;color:var(--overlay);
  transition:all .3s cubic-bezier(.4,0,.2,1);cursor:pointer;margin-bottom:20px;
  background:rgba(255,255,255,.01);
}
.dropzone:hover{border-color:var(--surface-hi);background:rgba(255,255,255,.02)}
.dropzone.dragover{
  border-color:var(--blue);background:rgba(137,180,250,.08);
  color:var(--blue);
  box-shadow:0 0 0 4px rgba(137,180,250,.1), 0 8px 32px rgba(137,180,250,.2);
  transform:scale(1.01);
}
.dropzone .big{font-size:42px;margin-bottom:12px;display:block}

.terminal{
  background:var(--bg-alt);border-radius:16px;overflow:hidden;
  box-shadow:0 12px 40px rgba(0,0,0,.4);
  border:1px solid rgba(255,255,255,.05);
}
.term-header{
  display:flex;align-items:center;justify-content:space-between;
  padding:14px 20px;background:var(--surface);
  border-bottom:1px solid rgba(255,255,255,.05);
}
.term-title{
  font-size:11px;font-weight:800;letter-spacing:1.8px;color:var(--subtext);
}
.term-dots{display:flex;gap:6px}
.term-dots span{width:11px;height:11px;border-radius:50%}
.term-dots span:nth-child(1){background:#ff5f56}
.term-dots span:nth-child(2){background:#ffbd2e}
.term-dots span:nth-child(3){background:#27c93f}
.progress{height:3px;background:var(--bg);overflow:hidden}
.progress-bar{height:100%;width:0;background:var(--blue);transition:width .3s}
.progress-bar.active{
  width:100%;animation:indeterminate 1.2s infinite;
  background:linear-gradient(90deg,var(--blue),var(--mauve),var(--blue));
  background-size:200% 100%;
}
@keyframes indeterminate{
  0%{background-position:200% 0}
  100%{background-position:-200% 0}
}
.term-body{
  padding:16px 20px;height:360px;overflow-y:auto;
  font-family:'JetBrains Mono','Consolas','Monaco',monospace;font-size:12.5px;
  line-height:1.6;white-space:pre-wrap;word-break:break-word;
}
.line{color:var(--text);padding:1px 0}
.line.info{color:var(--blue)}
.line.success{color:var(--green)}
.line.warn{color:var(--yellow)}
.line.error{color:var(--red)}
.line.muted{color:var(--overlay)}

.creator-grid{
  display:grid;grid-template-columns:1fr 360px;gap:20px;
}
@media (max-width:1050px){
  .creator-grid{grid-template-columns:1fr}
}
.field{margin-bottom:18px}
.field label{
  display:block;font-size:11px;font-weight:800;letter-spacing:1.2px;
  color:var(--overlay);margin-bottom:10px;text-transform:uppercase;
}
.input{
  width:100%;padding:12px 16px;border-radius:12px;
  border:1px solid rgba(255,255,255,.06);
  background:var(--bg-alt);color:var(--text);font-family:inherit;
  font-size:14px;outline:none;transition:all .2s;
}
.input:focus{
  border-color:var(--blue);
  box-shadow:0 0 0 3px rgba(137,180,250,.15);
  background:var(--surface);
}
.input::placeholder{color:var(--overlay)}

.code-wrap{
  position:relative;background:var(--bg-alt);border-radius:14px;
  border:1px solid rgba(255,255,255,.06);overflow:hidden;display:flex;
  transition:all .2s;
}
.code-wrap:focus-within{
  border-color:var(--blue);
  box-shadow:0 0 0 3px rgba(137,180,250,.15);
}
.line-numbers{
  padding:16px 12px 16px 16px;background:rgba(0,0,0,.2);
  color:var(--overlay);font-family:'JetBrains Mono','Consolas',monospace;
  font-size:13px;line-height:1.6;text-align:right;user-select:none;
  border-right:1px solid rgba(255,255,255,.05);min-width:50px;
}
.code-area{
  flex:1;padding:16px;background:transparent;border:none;outline:none;
  color:var(--text);font-family:'JetBrains Mono','Consolas','Monaco',monospace;
  font-size:13px;line-height:1.6;resize:none;
  min-height:400px;max-height:540px;overflow-y:auto;
  white-space:pre;tab-size:4;
}
.code-area::selection{background:rgba(137,180,250,.35)}

textarea.deps{
  width:100%;padding:14px 16px;border-radius:12px;
  border:1px solid rgba(255,255,255,.06);
  background:var(--bg-alt);color:var(--text);
  font-family:'JetBrains Mono','Consolas',monospace;font-size:13px;
  outline:none;resize:vertical;min-height:120px;line-height:1.7;
  transition:all .2s;
}
textarea.deps:focus{
  border-color:var(--mauve);
  box-shadow:0 0 0 3px rgba(203,166,247,.15);
  background:var(--surface);
}
textarea.deps::placeholder{color:var(--overlay)}

.dir-row{display:flex;gap:8px}
.dir-row .input{flex:1}

.hint{
  font-size:11.5px;color:var(--overlay);margin-top:8px;line-height:1.6;
}
.hint code{
  background:var(--bg-alt);padding:2px 8px;border-radius:6px;
  font-family:'Consolas',monospace;color:var(--teal);
  border:1px solid rgba(148,226,213,.15);
}
.zip-result{
  background:rgba(166,227,161,.08);border:1px solid rgba(166,227,161,.3);
  border-radius:12px;padding:16px;margin-top:16px;
  font-size:13px;color:var(--green);display:none;
  animation:slideUp .4s cubic-bezier(.4,0,.2,1);
}
@keyframes slideUp{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}
.zip-result.show{display:block}
.zip-result .path{
  font-family:'Consolas',monospace;color:var(--teal);word-break:break-all;
  margin-top:8px;font-size:12px;
  background:rgba(0,0,0,.2);padding:8px 10px;border-radius:8px;
}

.side-card{
  background:linear-gradient(135deg,var(--surface) 0%,var(--surface-hl) 100%);
  border-radius:16px;padding:20px 22px;margin-bottom:16px;
  border:1px solid rgba(255,255,255,.06);
  box-shadow:0 4px 24px rgba(0,0,0,.15);
}
.side-card h3{
  font-size:13px;font-weight:800;margin-bottom:14px;color:var(--text);
  display:flex;align-items:center;gap:8px;
}
.file-preview{
  background:var(--bg-alt);border-radius:10px;padding:14px;
  font-family:'Consolas',monospace;font-size:12px;color:var(--subtext);
  line-height:1.8;border:1px solid rgba(255,255,255,.05);
}
.file-preview .fname{color:var(--blue);font-weight:700}
.file-preview .arrow{color:var(--overlay);margin:0 6px}

.modal-backdrop{
  position:fixed;inset:0;background:rgba(0,0,0,.75);
  display:none;align-items:center;justify-content:center;z-index:1000;
  backdrop-filter:blur(8px);
}
.modal-backdrop.show{display:flex;animation:fadeIn .2s}
@keyframes fadeIn{from{opacity:0}to{opacity:1}}
.modal{
  background:linear-gradient(135deg,var(--surface) 0%,var(--surface-hl) 100%);
  border-radius:20px;padding:32px;
  max-width:520px;width:90%;
  box-shadow:0 24px 80px rgba(0,0,0,.7), 0 0 0 1px rgba(255,255,255,.08);
  border:1px solid rgba(255,255,255,.08);
  animation:slideIn .3s cubic-bezier(.34,1.56,.64,1);
}
@keyframes slideIn{
  from{opacity:0;transform:scale(.92) translateY(20px)}
  to{opacity:1;transform:scale(1) translateY(0)}
}
.modal h2{
  font-size:20px;margin-bottom:14px;font-weight:800;
  display:flex;align-items:center;gap:10px;
}
.modal p{
  color:var(--subtext);margin-bottom:22px;line-height:1.65;font-size:14px;
}
.modal .pkgs{
  background:var(--bg-alt);border-radius:12px;padding:14px;
  font-family:'Consolas',monospace;font-size:13px;color:var(--blue);
  margin-bottom:22px;max-height:200px;overflow-y:auto;
  border:1px solid rgba(255,255,255,.05);
}
.modal .pkgs div{padding:4px 0}
.modal-actions{display:flex;gap:12px;justify-content:flex-end}

.script-list{
  background:var(--bg-alt);border-radius:12px;padding:8px;
  max-height:280px;overflow-y:auto;margin-bottom:22px;
  border:1px solid rgba(255,255,255,.05);
}
.script-item{
  padding:12px 16px;border-radius:10px;cursor:pointer;
  font-family:'Consolas',monospace;font-size:13px;
  transition:all .15s;color:var(--subtext);
}
.script-item:hover{background:var(--surface);color:var(--text)}
.script-item.selected{
  background:linear-gradient(135deg,var(--blue),#74a8f0);
  color:#0f0f1a;font-weight:700;
  box-shadow:0 4px 16px rgba(137,180,250,.3);
}

.toast{
  position:fixed;bottom:28px;right:28px;
  background:linear-gradient(135deg,var(--surface) 0%,var(--surface-hl) 100%);
  padding:16px 24px;border-radius:14px;
  box-shadow:0 12px 40px rgba(0,0,0,.6), 0 0 0 1px rgba(255,255,255,.08);
  font-size:13.5px;font-weight:600;
  transform:translateY(120px);opacity:0;
  transition:all .4s cubic-bezier(.34,1.56,.64,1);
  z-index:2000;max-width:380px;
}
.toast.show{transform:translateY(0);opacity:1}
.toast.success{border-left:4px solid var(--green);box-shadow:0 12px 40px rgba(166,227,161,.2), 0 12px 40px rgba(0,0,0,.6)}
.toast.error{border-left:4px solid var(--red);box-shadow:0 12px 40px rgba(243,139,168,.2), 0 12px 40px rgba(0,0,0,.6)}
.toast.warn{border-left:4px solid var(--yellow);box-shadow:0 12px 40px rgba(249,226,175,.2), 0 12px 40px rgba(0,0,0,.6)}

.tab{display:none}
.tab.active{display:block;animation:tabIn .3s cubic-bezier(.4,0,.2,1)}
@keyframes tabIn{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}

.notif-modal{
  border:1px solid rgba(249,226,175,.3);
  box-shadow:0 24px 80px rgba(0,0,0,.7), 0 0 0 1px rgba(249,226,175,.2), 0 0 80px rgba(249,226,175,.15);
}
.notif-modal h2{color:var(--yellow)}
.update-modal{
  border:1px solid rgba(166,227,161,.3);
  box-shadow:0 24px 80px rgba(0,0,0,.7), 0 0 0 1px rgba(166,227,161,.2), 0 0 80px rgba(166,227,161,.15);
}
.update-modal h2{color:var(--green)}
</style>
</head>
<body>
<div class="app">
  <aside class="sidebar">
    <div class="brand">
      <div class="brand-logo">🐍</div>
      <div>
        <div class="brand-name">PythonHelper</div>
        <div class="brand-ver">v__VERSION__ · web</div>
      </div>
    </div>
    <nav class="nav">
      <div class="nav-item active" data-tab="run">
        <span class="nav-icon">▶️</span> Запуск скриптов
      </div>
      <div class="nav-item" data-tab="creator">
        <span class="nav-icon">🛠️</span> Создатель скриптов
      </div>
    </nav>
    <div class="sidebar-footer">
      Локальный сервер · 127.0.0.1<br>
      Все данные не покидают ваш ПК
      <a class="update-link" id="updateLink" style="display:none" href="#" target="_blank">
        ⬆ Доступно обновление
      </a>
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
                <div class="line-numbers" id="lineNumbers">1</div>
                <textarea class="code-area" id="cr_code" spellcheck="false"
placeholder="# Ваш Python-код
# Например:
import requests

def main():
    r = requests.get('https://api.github.com')
    print('Статус:', r.status_code)

if __name__ == '__main__':
    main()"></textarea>
              </div>
            </div>
          </div>

          <div>
            <div class="side-card">
              <h3>📦 Зависимости</h3>
              <textarea class="deps" id="cr_deps" spellcheck="false"
placeholder="requests==2.31.0
beautifulsoup4
lxml"></textarea>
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
                <div><span class="fname" id="prev_zip">my_script.zip</span></div>
              </div>
            </div>

            <button class="btn teal" style="width:100%;justify-content:center;padding:16px"
                    onclick="buildZip()">📦 Собрать ZIP</button>

            <div class="zip-result" id="zipResult">
              <div>✓ Архив готов!</div>
              <div class="path" id="zipPath"></div>
            </div>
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
    <div class="modal-actions">
      <button class="btn yellow" id="notifOk">ОК</button>
    </div>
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
const state = {
  scriptSelected: false,
  lastLogCount: 0,
  pendingInstall: null,
  pendingScriptFiles: null,
  selectedScript: null,
  _installPromptShown: false,
  _notifShownId: null,
  _updateShown: false,
};

async function api(path, opts={}) {
  const res = await fetch(path, opts);
  return res.json();
}

function toast(msg, type='success'){
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.className = 'toast show ' + type;
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(()=>t.className='toast ' + type, 3500);
}

function setStatus(text, color='green', busy=false){
  document.getElementById('statusText').textContent = text;
  document.getElementById('statusDot').className = 'dot ' + color;
  const pb = document.getElementById('progressBar');
  if(busy) pb.classList.add('active'); else pb.classList.remove('active');
}

document.querySelectorAll('.nav-item').forEach(item => {
  item.onclick = () => {
    document.querySelectorAll('.nav-item').forEach(x => x.classList.remove('active'));
    item.classList.add('active');
    const tab = item.dataset.tab;
    document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
    document.getElementById('tab-' + tab).classList.add('active');
    document.getElementById('pageTitle').textContent =
      tab === 'run' ? 'Запуск скриптов' : 'Создатель скриптов';
    document.getElementById('pageSub').textContent =
      tab === 'run'
        ? 'Загружайте .py или .zip и запускайте с автопроверкой зависимостей'
        : 'Напишите скрипт, добавьте зависимости и соберите ZIP';
  };
});

function addLine(text, tag=null){
  const body = document.getElementById('termBody');
  const div = document.createElement('div');
  div.className = 'line' + (tag ? ' ' + tag : '');
  div.textContent = text;
  body.appendChild(div);
  body.scrollTop = body.scrollHeight;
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
    const file = e.target.files[0];
    if(!file) return;
    await uploadFile(file, kind);
  };
  input.click();
}

async function uploadFile(file, kind){
  const form = new FormData();
  form.append('file', file);
  form.append('kind', kind);
  setStatus('Загрузка...', 'yellow', true);
  addLine('📤 Загрузка ' + file.name + '...', 'info');
  try{
    const res = await api('/api/upload', {method:'POST', body: form});
    if(res.ok){
      updateFileCard(res.name, res.display_path, kind === 'zip' ? '🗜️' : '📄');
      addLine('✓ Файл загружен', 'success');
      setStatus('Проверка зависимостей...', 'yellow', true);
      await autoCheckDeps();
      if(res.multiple && res.files){
        showScriptModal(res.files);
      }
    } else {
      toast(res.error || 'Ошибка загрузки', 'error');
      addLine('✗ ' + (res.error || 'Ошибка загрузки'), 'error');
      setStatus('Ошибка', 'red', false);
    }
  }catch(err){
    toast('Ошибка сети', 'error');
    setStatus('Ошибка', 'red', false);
  }
}

const dz = document.getElementById('dropzone');
['dragenter','dragover'].forEach(ev => dz.addEventListener(ev, e => {
  e.preventDefault(); dz.classList.add('dragover');
}));
['dragleave','drop'].forEach(ev => dz.addEventListener(ev, e => {
  e.preventDefault(); dz.classList.remove('dragover');
}));
dz.addEventListener('drop', async e => {
  const file = e.dataTransfer.files[0];
  if(!file) return;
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

async function autoCheckDeps(){
  const res = await api('/api/check-deps', {method:'POST'});
  handleDepsResult(res);
}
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
  const box = document.getElementById('depsPkgs');
  box.innerHTML = '';
  pkgs.forEach(p => {
    const d = document.createElement('div');
    d.textContent = 'pip install ' + p;
    box.appendChild(d);
  });
  document.getElementById('depsModal').classList.add('show');
}
function closeModal(id){ document.getElementById(id).classList.remove('show'); }

async function confirmInstall(){
  closeModal('depsModal');
  const pkgs = state.pendingInstall;
  if(!pkgs || !pkgs.length) return;
  addLine('📦 Установка: ' + pkgs.join(', '), 'info');
  setStatus('Установка пакетов...', 'yellow', true);
  const res = await api('/api/install', {
    method:'POST',
    headers:{'Content-Type':'application/json'},
    body: JSON.stringify({packages: pkgs})
  });
  if(res.ok){
    addLine('✓ Установлено', 'success');
    setDepsBadge('✓ Зависимости в порядке', 'ok');
    setStatus('Готов', 'green', false);
    toast('Пакеты установлены', 'success');
  } else {
    addLine('✗ Ошибка установки:\n' + (res.error || ''), 'error');
    setStatus('Ошибка установки', 'red', false);
    toast('Ошибка установки', 'error');
  }
}

function showScriptModal(files){
  state.pendingScriptFiles = files;
  state.selectedScript = null;
  const list = document.getElementById('scriptList');
  list.innerHTML = '';
  files.forEach(f => {
    const d = document.createElement('div');
    d.className = 'script-item';
    d.textContent = f;
    d.onclick = () => {
      list.querySelectorAll('.script-item').forEach(x => x.classList.remove('selected'));
      d.classList.add('selected');
      state.selectedScript = f;
    };
    list.appendChild(d);
  });
  document.getElementById('scriptModal').classList.add('show');
}
async function confirmScript(){
  if(!state.selectedScript){ toast('Выберите файл', 'warn'); return; }
  const res = await api('/api/select-script', {
    method:'POST',
    headers:{'Content-Type':'application/json'},
    body: JSON.stringify({path: state.selectedScript})
  });
  closeModal('scriptModal');
  if(res.ok){
    updateFileCard(res.name, res.display_path, '🗜️');
    await autoCheckDeps();
  } else {
    toast(res.error || 'Ошибка', 'error');
  }
}

async function runScript(){
  if(!state.scriptSelected){ toast('Сначала выберите файл', 'warn'); return; }
  clearConsole();
  addLine('▶ Запуск скрипта...', 'info');
  setStatus('Выполняется...', 'yellow', true);
  document.getElementById('runBtn').disabled = true;
  document.getElementById('stopBtn').disabled = false;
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
  if(res.ok){
    addLine('✓ Скрипт остановлен', 'success');
    setStatus('Остановлен', 'yellow', false);
  } else {
    addLine('✗ ' + (res.error || 'Не удалось остановить'), 'error');
    setStatus('Ошибка', 'red', false);
  }
  document.getElementById('runBtn').disabled = false;
}

function confirmDialog(title, text){
  return new Promise(resolve => {
    document.getElementById('confirmTitle').textContent = title;
    document.getElementById('confirmText').textContent = text;
    const yes = document.getElementById('confirmYes');
    const no = document.getElementById('confirmNo');
    const done = v => {
      closeModal('confirmModal');
      yes.onclick = null; no.onclick = null;
      resolve(v);
    };
    yes.onclick = () => done(true);
    no.onclick = () => done(false);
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
  await api('/api/ack-notif', {
    method:'POST',
    headers:{'Content-Type':'application/json'},
    body: JSON.stringify({id: notifId})
  });
  state._notifShownId = null;
};

document.getElementById('updateLater').onclick = () => {
  closeModal('updateModal');
  state._updateShown = true;
};

document.getElementById('updateGo').onclick = () => {
  const url = document.getElementById('updateGo').dataset.url || '';
  if(url) window.open(url, '_blank');
  closeModal('updateModal');
  state._updateShown = true;
};

async function poll(){
  try{
    const res = await api('/api/poll');
    if(res.log_lines && res.log_lines.length > state.lastLogCount){
      const newLines = res.log_lines.slice(state.lastLogCount);
      newLines.forEach(l => addLine(l.text, l.tag));
      state.lastLogCount = res.log_lines.length;
    }
    if(res.status) setStatus(res.status, res.status_color || 'green', res.busy || false);

    const running = res.busy && res.status && res.status.includes('Выполняется');
    document.getElementById('runBtn').disabled = running || !state.scriptSelected;
    document.getElementById('stopBtn').disabled = !running;

    if(res.notification && res.notification.id !== state._notifShownId){
      state._notifShownId = res.notification.id;
      showNotifModal(res.notification.text);
    }

    if(res.update_info && !state._updateShown){
      state._updateShown = true;
      const info = res.update_info;
      document.getElementById('updateText').textContent =
        `Доступна новая версия PythonHelper: v${info.latest}. Текущая: v${res.version}. Скачать с GitHub?`;
      const go = document.getElementById('updateGo');
      go.dataset.url = info.url || 'https://github.com/feftnik-studio/PythonHelper';
      document.getElementById('updateModal').classList.add('show');
    }

    if(res.pending_install_prompt && !state._installPromptShown){
      state._installPromptShown = true;
      const pkg = res.pending_install_prompt.package;
      const answer = await confirmDialog(
        'Не хватает библиотеки',
        `Скрипт не запустился: отсутствует "${pkg}". Установить (pip install ${pkg})?`
      );
      await api('/api/clear-prompt', {method:'POST'});
      state._installPromptShown = false;
      if(answer){
        addLine('📦 Установка: ' + pkg, 'info');
        const r = await api('/api/install', {
          method:'POST',
          headers:{'Content-Type':'application/json'},
          body: JSON.stringify({packages:[pkg]})
        });
        if(r.ok){
          toast('Установлено', 'success');
          if(await confirmDialog('Установка', 'Запустить скрипт снова?'))
            runScript();
        }
      }
    }
  }catch(e){}
}
setInterval(poll, 800);

const codeArea = document.getElementById('cr_code');
const lineNumbers = document.getElementById('lineNumbers');

function updateLineNumbers(){
  const count = codeArea.value.split('\n').length;
  let html = '';
  for(let i=1; i<=Math.max(count,1); i++) html += i + '\n';
  lineNumbers.textContent = html;
}
codeArea.addEventListener('input', updateLineNumbers);
codeArea.addEventListener('scroll', () => {
  lineNumbers.scrollTop = codeArea.scrollTop;
});
codeArea.addEventListener('keydown', e => {
  if(e.key === 'Tab'){
    e.preventDefault();
    const s = codeArea.selectionStart, en = codeArea.selectionEnd;
    codeArea.value = codeArea.value.substring(0,s) + '    ' + codeArea.value.substring(en);
    codeArea.selectionStart = codeArea.selectionEnd = s + 4;
    updateLineNumbers();
  }
});

document.getElementById('cr_deps').addEventListener('keydown', e => {
  if(e.key === 'Tab'){
    e.preventDefault();
    const t = e.target;
    const s = t.selectionStart;
    t.value = t.value.substring(0,s) + '    ' + t.value.substring(t.selectionEnd);
    t.selectionStart = t.selectionEnd = s + 4;
  }
});

function refreshPreview(){
  const name = (document.getElementById('cr_name').value || 'my_script')
                .replace(/\.py$/i, '').trim() || 'my_script';
  document.getElementById('prev_name').textContent = name + '.py';
  document.getElementById('prev_zip').textContent = name + '.zip';
}
['cr_name'].forEach(id => {
  document.getElementById(id).addEventListener('input', refreshPreview);
});

async function pickDir(){
  toast('Открываю диалог выбора папки на сервере...', 'warn');
  const res = await api('/api/pick-dir', {method:'POST'});
  if(res.ok && res.path){
    document.getElementById('cr_dir').value = res.path;
    toast('Папка выбрана', 'success');
  } else if(res.error){
    toast(res.error, 'error');
  }
}

async function buildZip(){
  const name = (document.getElementById('cr_name').value || '').trim();
  const code = codeArea.value;
  const depsRaw = document.getElementById('cr_deps').value;
  const dir = document.getElementById('cr_dir').value.trim();

  if(!name){ toast('Введите имя скрипта', 'warn'); return; }
  if(!code.trim()){ toast('Код пустой', 'warn'); return; }

  const btn = event.target;
  btn.disabled = true;
  btn.textContent = '⏳ Сборка...';

  try{
    const res = await api('/api/build-zip', {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({name, code, deps: depsRaw, dir})
    });
    if(res.ok){
      document.getElementById('zipResult').classList.add('show');
      document.getElementById('zipPath').textContent = res.path;
      toast('ZIP собран!', 'success');
    } else {
      toast(res.error || 'Ошибка', 'error');
    }
  } catch(e){
    toast('Ошибка сети', 'error');
  } finally {
    btn.disabled = false;
    btn.textContent = '📦 Собрать ZIP';
  }
}

function importToEditor(){
  const input = document.getElementById('importFileInput');
  input.value = '';
  input.onchange = async (e) => {
    const file = e.target.files[0];
    if(!file) return;
    const text = await file.text();
    const current = codeArea.value;
    const sep = current && !current.endsWith('\n') ? '\n\n' : '\n';
    codeArea.value = current + sep + '# --- из ' + file.name + ' ---\n' + text;
    updateLineNumbers();
    toast('Файл добавлен в редактор', 'success');
  };
  input.click();
}

(async function init(){
  updateLineNumbers();
  refreshPreview();
  try{
    const info = await api('/api/state');
    document.getElementById('defaultDir').textContent = info.default_dir || '';
    if(info.has_script){
      updateFileCard(info.name, info.display_path, info.kind === 'zip' ? '🗜️' : '📄');
    }
    if(info.update_info){
      const link = document.getElementById('updateLink');
      link.style.display = 'block';
      link.textContent = '⬆ Доступно обновление v' + info.update_info.latest;
      link.href = info.update_info.url || '#';
    }
  }catch(e){}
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
        self.end_headers()
        self.wfile.write(body)

    def _html(self, html, code=200):
        body = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        n = int(self.headers.get("Content-Length", 0))
        if n == 0: return {}
        return json.loads(self.rfile.read(n).decode("utf-8"))

    def _read_multipart(self):
        ctype = self.headers.get("Content-Type", "")
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)
        boundary = ctype.split("boundary=")[1].encode()
        parts = raw.split(b"--" + boundary)
        result = {}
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
            result[name] = {
                "filename": fn.group(1) if fn else None,
                "data": body,
            }
        return result

    def do_GET(self):
        p = urlparse(self.path).path
        if p in ("/", "/index.html"):
            self._html(INDEX_HTML)
        elif p == "/api/state":
            with STATE["lock"]:
                sp = STATE["script_path"]
                self._json({
                    "version": __version__,
                    "has_script": bool(sp),
                    "name": os.path.basename(sp) if sp else "",
                    "display_path": sp or "",
                    "kind": "zip" if STATE.get("temp_dir") else "py",
                    "default_dir": DEFAULT_SAVE_DIR,
                    "update_info": STATE.get("update_info"),
                })
        elif p == "/api/poll":
            with STATE["lock"]:
                self._json({
                    "log_lines": list(STATE["log_lines"]),
                    "status": STATE["status"],
                    "status_color": STATE["status_color"],
                    "busy": STATE["busy"],
                    "pending_install_prompt": STATE["pending_install_prompt"],
                    "notification": STATE["notification"],
                    "update_info": STATE["update_info"],
                    "version": __version__,
                })
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        p = urlparse(self.path).path
        try:
            if p == "/api/upload":          self._upload()
            elif p == "/api/check-deps":    self._check_deps()
            elif p == "/api/install":       self._install()
            elif p == "/api/run":           self._run()
            elif p == "/api/stop":          self._stop()
            elif p == "/api/clear-log":
                with STATE["lock"]: STATE["log_lines"] = []
                self._json({"ok": True})
            elif p == "/api/clear-prompt":
                with STATE["lock"]: STATE["pending_install_prompt"] = None
                self._json({"ok": True})
            elif p == "/api/ack-notif":
                with STATE["lock"]:
                    notif = STATE["notification"]
                    if notif:
                        save_last_notif(notif["text"], acked=True)
                        slog(f"Пользователь подтвердил: {notif['text'][:60]!r}")
                    STATE["notification"] = None
                self._json({"ok": True})
            elif p == "/api/select-script": self._select_script()
            elif p == "/api/pick-dir":      self._pick_dir()
            elif p == "/api/build-zip":     self._build_zip()
            else: self._json({"error": "not found"}, 404)
        except Exception as e:
            self._json({"ok": False, "error": str(e)}, 500)

    def _upload(self):
        parts = self._read_multipart()
        if "file" not in parts:
            self._json({"ok": False, "error": "Нет файла"}, 400); return
        f = parts["file"]
        filename = f["filename"] or "upload"
        data = f["data"]
        kind = parts.get("kind", {}).get("data", b"py").decode("utf-8", "ignore")
        cleanup_temp()

        if kind == "zip":
            zpath = os.path.join(tempfile.mkdtemp(prefix="pyhelper_"), filename)
            with open(zpath, "wb") as fh: fh.write(data)
            extract = tempfile.mkdtemp(prefix="pyhelper_")
            try:
                with zipfile.ZipFile(zpath, "r") as z:
                    z.extractall(extract)
            except Exception as e:
                self._json({"ok": False, "error": f"Ошибка распаковки: {e}"}, 400); return
            py_files = []
            for root, _, files in os.walk(extract):
                for fn in files:
                    if fn.endswith(".py"):
                        py_files.append(os.path.join(root, fn))
            if not py_files:
                self._json({"ok": False, "error": "В архиве нет .py"}, 400); return
            with STATE["lock"]:
                STATE["temp_dir"] = extract
                STATE["script_path"] = None
                STATE["script_files"] = py_files
                STATE["script_content"] = ""
                STATE["work_dir"] = None
                STATE["log_lines"] = []
            if len(py_files) == 1:
                self._activate(py_files[0], extract)
                self._json({
                    "ok": True,
                    "name": os.path.basename(py_files[0]),
                    "display_path": f"{filename} → {os.path.relpath(py_files[0], extract)}",
                })
            else:
                self._json({
                    "ok": True,
                    "name": f"{filename} (несколько .py)",
                    "display_path": f"{filename} — выберите скрипт",
                    "multiple": True,
                    "files": [os.path.relpath(x, extract) for x in py_files],
                })
        else:
            tmp = tempfile.mkdtemp(prefix="pyhelper_")
            path = os.path.join(tmp, filename)
            with open(path, "wb") as fh: fh.write(data)
            with STATE["lock"]:
                STATE["script_path"] = path
                STATE["work_dir"] = tmp
                STATE["temp_dir"] = tmp
                STATE["script_content"] = load_script_content(path)
                STATE["script_files"] = []
                STATE["log_lines"] = []
            self._json({"ok": True, "name": filename, "display_path": path})

    def _activate(self, path, base):
        with STATE["lock"]:
            STATE["script_path"] = path
            STATE["work_dir"] = os.path.dirname(path)
            STATE["script_content"] = load_script_content(path)

    def _check_deps(self):
        content = STATE.get("script_content", "")
        if not content:
            self._json({"ok": False, "error": "Нет скрипта", "missing": []}); return
        missing = detect_imports(content)
        self._json({"ok": True, "missing": [import_to_package(m) for m in missing], "raw": missing})

    def _install(self):
        data = self._read_json()
        pkgs = data.get("packages", [])
        if not pkgs:
            self._json({"ok": False, "error": "Пусто"}, 400); return
        log(f"📦 pip install {' '.join(pkgs)}", "info")
        set_status("Установка пакетов...", "yellow", True)
        try:
            proc = subprocess.run([sys.executable, "-m", "pip", "install", *pkgs],
                                  capture_output=True, text=True, timeout=600)
            if proc.returncode == 0:
                log("✓ Успешно установлено", "success")
                set_status("Готов", "green", False)
                self._json({"ok": True})
            else:
                log("✗ Ошибка установки:\n" + proc.stderr[-2000:], "error")
                set_status("Ошибка", "red", False)
                self._json({"ok": False, "error": proc.stderr[-2000:]})
        except Exception as e:
            log(f"✗ {e}", "error"); set_status("Ошибка", "red", False)
            self._json({"ok": False, "error": str(e)})

    def _run(self):
        if not STATE.get("script_path"):
            self._json({"ok": False, "error": "Скрипт не выбран"}, 400); return
        if STATE.get("process"):
            self._json({"ok": False, "error": "Уже выполняется"}, 400); return
        with STATE["lock"]: STATE["log_lines"] = []
        set_status("Выполняется...", "yellow", True)

        def runner():
            try:
                proc = subprocess.Popen(
                    [sys.executable, "-u", STATE["script_path"]],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    cwd=STATE["work_dir"], text=True, encoding="utf-8",
                    errors="replace", bufsize=1,
                )
                STATE["process"] = proc
                out = []
                for line in proc.stdout:
                    out.append(line); log(line.rstrip())
                proc.wait(); STATE["process"] = None
                full = "".join(out)
                if proc.returncode != 0:
                    m = re.search(r"ModuleNotFoundError: No module named '([^']+)'", full)
                    if m:
                        pkg = import_to_package(m.group(1).split(".")[0])
                        with STATE["lock"]:
                            STATE["pending_install_prompt"] = {"package": pkg}
                        log(f"⚠ Не найдена библиотека: {pkg}", "warn")
                        set_status("Не хватает библиотеки", "red", False)
                        return
                    log(f"✗ Код выхода: {proc.returncode}", "error")
                    set_status(f"Код {proc.returncode}", "red", False)
                else:
                    log("✓ Скрипт завершён успешно", "success")
                    set_status("Успешно", "green", False)
            except Exception as e:
                log(f"✗ {e}", "error"); set_status("Ошибка", "red", False)

        threading.Thread(target=runner, daemon=True).start()
        self._json({"ok": True})

    def _stop(self):
        proc = STATE.get("process")
        if not proc or proc.poll() is not None:
            self._json({"ok": False, "error": "Нет активного процесса"}, 400); return
        try:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            STATE["process"] = None
            log("✓ Процесс остановлен", "success")
            set_status("Остановлен", "yellow", False)
            self._json({"ok": True})
        except Exception as e:
            self._json({"ok": False, "error": str(e)}, 500)

    def _select_script(self):
        data = self._read_json()
        rel = data.get("path", "")
        base = STATE.get("temp_dir")
        if not base:
            self._json({"ok": False, "error": "Нет архива"}, 400); return
        full = os.path.normpath(os.path.join(base, rel))
        if not full.startswith(os.path.normpath(base)):
            self._json({"ok": False, "error": "Недопустимый путь"}, 400); return
        if not full.endswith(".py") or not os.path.isfile(full):
            self._json({"ok": False, "error": "Не найден"}, 400); return
        self._activate(full, base)
        self._json({"ok": True, "name": os.path.basename(full), "display_path": rel})

    def _pick_dir(self):
        if sys.platform == "win32":
            try:
                script = (
                    "import tkinter as tk\n"
                    "from tkinter import filedialog\n"
                    "root = tk.Tk(); root.withdraw()\n"
                    "root.attributes('-topmost', True)\n"
                    "p = filedialog.askdirectory(title='Куда сохранить ZIP?')\n"
                    "print(p or '')\n"
                )
                proc = subprocess.run([sys.executable, "-c", script],
                                      capture_output=True, text=True, timeout=120)
                path = proc.stdout.strip()
                if path:
                    self._json({"ok": True, "path": path})
                else:
                    self._json({"ok": False, "error": "Отменено"})
                return
            except Exception as e:
                self._json({"ok": False, "error": f"Не удалось открыть диалог: {e}"})
                return
        self._json({"ok": False, "error": "Диалог доступен только на Windows — введите путь вручную"})

    def _build_zip(self):
        data = self._read_json()
        name = safe_dirname(data.get("name", "my_script"))
        code = data.get("code", "")
        deps_raw = data.get("deps", "")
        target = (data.get("dir") or "").strip()

        if not code.strip():
            self._json({"ok": False, "error": "Код пустой"}, 400); return

        target_dir = target or DEFAULT_SAVE_DIR
        try:
            os.makedirs(target_dir, exist_ok=True)
        except Exception as e:
            self._json({"ok": False, "error": f"Не удалось создать папку: {e}"}, 400); return

        deps_lines = [ln.strip() for ln in deps_raw.splitlines() if ln.strip()]
        req_txt = "\n".join(deps_lines) + ("\n" if deps_lines else "")

        zip_name = f"{name}.zip"
        zip_path = os.path.join(target_dir, zip_name)
        base, ext = os.path.splitext(zip_path)
        i = 1
        while os.path.exists(zip_path):
            zip_path = f"{base}_{i}{ext}"
            i += 1

        try:
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(f"{name}.py", code)
                if req_txt:
                    zf.writestr("requirements.txt", req_txt)
                readme = (
                    f"# {name}\n\n"
                    f"Сгенерировано PythonHelper v{__version__} {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
                    f"## Установка зависимостей\n"
                    f"```\npip install -r requirements.txt\n```\n\n"
                    f"## Запуск\n"
                    f"```\npython {name}.py\n```\n"
                )
                zf.writestr("README.md", readme)
        except Exception as e:
            self._json({"ok": False, "error": f"Ошибка создания ZIP: {e}"}, 500); return

        self._json({"ok": True, "path": zip_path})

class ThreadedHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

def main():
    def update_checker():
        info = check_github_update()
        if info:
            with STATE["lock"]:
                STATE["update_info"] = info
            print(f"  ⬆ Доступно обновление: v{info['latest']}", flush=True)
        else:
            print("  ✓ Обновлений не найдено", flush=True)
    threading.Thread(target=update_checker, daemon=True).start()

    threading.Thread(target=notif_worker, daemon=True).start()

    server = ThreadedHTTPServer((HOST, PORT), Handler)
    url = f"http://{HOST}:{PORT}/"
    print("=" * 60)
    print(f"  🐍 PythonHelper v{__version__}")
    print(f"  Откройте: {url}")
    print(f"  GitHub: {GITHUB_URL}")
    print(f"  NOTIF: {NOTIF_URL}")
    print(f"  Кэш: {NOTIF_CACHE_FILE}")
    print("=" * 60)
    try: webbrowser.open(url)
    except Exception: pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановка...")
        cleanup_temp()
        server.shutdown()

if __name__ == "__main__":
    main()
