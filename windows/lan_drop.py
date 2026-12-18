#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LAN Drop Pool - Aplikacja do szybkiej wymiany plików i linków w sieci lokalnej (LAN / Wi-Fi).
Stylistyka: Pure Black (OLED / Stealth Dark), zero zbędnych funkcji, maksymalna wydajność.
Obsługa: Wrzutnia Drag & Drop, udostępnianie linków WWW, Hotspot Wi-Fi z kodem QR,
dwukierunkowa synchronizacja UDP Unicast + Broadcast + HTTP TCP sync.
"""

import sys
import os
import re
import time
import uuid
import json
import socket
import mimetypes
import threading
import subprocess
import io
import urllib.request
import urllib.error
import webbrowser
import zipfile
import tarfile
import tempfile
import shutil
from pathlib import Path
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import unquote, urlparse, parse_qs

import qrcode
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QTimer, QSize, QEvent, QFileInfo
from PyQt6.QtGui import QIcon, QFont, QColor, QPalette, QDragEnterEvent, QDropEvent, QImage, QPixmap, QPainter, QPainterPath, QPen, QBrush
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QTableWidget, QTableWidgetItem, QHeaderView,
    QProgressBar, QFileDialog, QMessageBox, QSplitter, QFrame,
    QScrollArea, QSizePolicy, QInputDialog, QDialog, QLineEdit, QCheckBox,
    QFileIconProvider
)

import agy_sync

BROADCAST_PORT = 45454
DEFAULT_HTTP_PORT = 50505
APP_NAME = "LAN DROP"
APP_VERSION = "1.4.1"
MAX_CONCURRENT_DOWNLOADS = 3
FILE_SAVE_LOCK = threading.Lock()

def parse_version(v_str):
    try:
        parts = []
        for x in str(v_str).strip().lstrip("v").split("."):
            parts.append(int(x) if x.isdigit() else 0)
        while len(parts) < 3:
            parts.append(0)
        return tuple(parts)
    except Exception:
        return (0, 0, 0)

def format_size(bytes_num):
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if bytes_num < 1024.0:
            return f"{bytes_num:.1f} {unit}" if unit != 'B' else f"{bytes_num} B"
        bytes_num /= 1024.0
    return f"{bytes_num:.1f} PB"

def is_valid_local_ip(ip):
    if not ip or not isinstance(ip, str):
        return False
    # Odrzucamy loopback, APIPA, oraz wirtualne adaptery VirtualBox (192.168.56.x)
    if ip.startswith('127.') or ip.startswith('169.254.') or ip.startswith('192.168.56.') or ip.startswith('0.'):
        return False
    return True

def get_local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(('1.1.1.1', 80))
        cand = s.getsockname()[0]
        if is_valid_local_ip(cand):
            return cand
    except Exception:
        pass
    finally:
        s.close()

    try:
        host_ips = socket.gethostbyname_ex(socket.gethostname())[2]
        for ip in host_ips:
            if is_valid_local_ip(ip):
                return ip
    except Exception:
        pass
    return '127.0.0.1'

def get_all_local_ips():
    """Zwraca wszystkie aktywne adresy IPv4 z kart sieciowych (Wi-Fi, Hotspot, Ethernet), pomijając wirtualne (VirtualBox)."""
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('1.1.1.1', 80))
        cand = s.getsockname()[0]
        if is_valid_local_ip(cand):
            ips.add(cand)
        s.close()
    except Exception:
        pass

    try:
        host_ips = socket.gethostbyname_ex(socket.gethostname())[2]
        for ip in host_ips:
            if is_valid_local_ip(ip):
                ips.add(ip)
    except Exception:
        pass

    if not ips:
        ips.add('127.0.0.1')
    return list(ips)

def get_download_folder():
    dl_path = Path.home() / "Downloads" / "LanDrop"
    dl_path.mkdir(parents=True, exist_ok=True)
    return dl_path

def reserve_unique_path(base_dir: Path, raw_name: str, is_dir: bool = False) -> Path:
    """Bezpiecznie rezerwuje unikalną nazwę pliku lub folderu bez wyścigów między wątkami."""
    clean_name = os.path.basename(str(raw_name).replace("\\", "/").strip()) or "plik"
    # Usuwamy znaki niedozwolone w systemie Windows
    clean_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", clean_name).strip(". ") or "plik"
    with FILE_SAVE_LOCK:
        candidate = base_dir / clean_name
        if is_dir:
            counter = 1
            while candidate.exists():
                candidate = base_dir / f"{clean_name}_{counter}"
                counter += 1
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate
        else:
            stem = candidate.stem
            suffix = candidate.suffix
            counter = 1
            while candidate.exists():
                candidate = base_dir / f"{stem}_{counter}{suffix}"
                counter += 1
            candidate.touch()
            return candidate


# =====================================================================
# MOBILNA STRONA WWW (DLA DOWOLNEGO TELEFONU BEZ APLIKACJI)
# =====================================================================

MOBILE_WEB_HTML = """<!DOCTYPE html>
<html lang="pl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<title>LAN Drop Pool</title>
<style>
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    background: #000000;
    color: #ffffff;
    margin: 0;
    padding: 20px 16px;
    line-height: 1.4;
  }
  .header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 24px;
    padding-bottom: 12px;
    border-bottom: 1px solid #1c1c1f;
  }
  .logo { font-size: 20px; font-weight: 800; letter-spacing: -0.5px; }
  .badge {
    background: #18181b;
    border: 1px solid #27272a;
    color: #10b981;
    font-size: 11px;
    font-weight: 700;
    padding: 4px 10px;
    border-radius: 999px;
  }
  .card {
    background: #09090b;
    border: 1px solid #27272a;
    border-radius: 16px;
    padding: 20px;
    margin-bottom: 20px;
  }
  .card-title {
    font-size: 11px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 1px;
    color: #a1a1aa;
    margin-bottom: 14px;
  }
  .btn-upload-wrap {
    position: relative;
    overflow: hidden;
    display: block;
    width: 100%;
  }
  .btn-upload {
    background: #ffffff;
    color: #000000;
    font-weight: 700;
    font-size: 15px;
    padding: 16px;
    border-radius: 12px;
    border: none;
    width: 100%;
    text-align: center;
    cursor: pointer;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 8px;
  }
  .btn-upload-wrap input[type=file] {
    position: absolute;
    left: 0;
    top: 0;
    opacity: 0;
    width: 100%;
    height: 100%;
    cursor: pointer;
  }
  .input-text {
    width: 100%;
    background: #18181b;
    border: 1px solid #27272a;
    border-radius: 10px;
    color: #ffffff;
    padding: 12px 14px;
    font-size: 14px;
    outline: none;
    margin-bottom: 10px;
  }
  .input-text:focus { border-color: #ffffff; }
  .btn-link {
    background: #27272a;
    color: #ffffff;
    font-weight: 700;
    font-size: 14px;
    padding: 12px;
    border-radius: 10px;
    border: 1px solid #3f3f46;
    width: 100%;
    cursor: pointer;
  }
  .btn-link:active { background: #3f3f46; }
  .progress-wrap {
    background: #18181b;
    border-radius: 8px;
    height: 8px;
    margin-top: 14px;
    overflow: hidden;
    display: none;
  }
  .progress-fill {
    background: #10b981;
    height: 100%;
    width: 0%;
    transition: width 0.2s ease;
  }
  .status-msg {
    font-size: 12px;
    color: #a1a1aa;
    margin-top: 8px;
    font-weight: 500;
  }
  .file-item {
    display: flex;
    justify-content: space-between;
    align-items: center;
    background: #121214;
    border: 1px solid #27272a;
    padding: 14px 16px;
    border-radius: 12px;
    margin-bottom: 10px;
  }
  .file-name {
    font-size: 14px;
    font-weight: 600;
    color: #ffffff;
    word-break: break-all;
  }
  .file-size {
    font-size: 12px;
    color: #71717a;
    margin-top: 2px;
  }
  .btn-dl {
    background: #27272a;
    color: #ffffff;
    text-decoration: none;
    font-size: 13px;
    font-weight: 600;
    padding: 8px 14px;
    border-radius: 8px;
    border: 1px solid #3f3f46;
    white-space: nowrap;
    margin-left: 12px;
    display: inline-block;
  }
  .btn-open {
    background: #ffffff;
    color: #000000;
    text-decoration: none;
    font-size: 13px;
    font-weight: 700;
    padding: 8px 14px;
    border-radius: 8px;
    border: none;
    white-space: nowrap;
    margin-left: 12px;
    display: inline-block;
  }
  .empty-note {
    text-align: center;
    padding: 30px 10px;
    color: #52525b;
    font-size: 13px;
  }
</style>
</head>
<body>
  <div class="header">
    <div class="logo">⚡ LAN DROP</div>
    <div class="badge">POŁĄCZONO</div>
  </div>

  <div class="card">
    <div class="card-title">Wyślij pliki do komputera</div>
    <div class="btn-upload-wrap">
      <button class="btn-upload">Wybierz z Galerii / Plików</button>
      <input type="file" id="fileIn" multiple onchange="upload(this.files)">
    </div>
    <div class="progress-wrap" id="pWrap">
      <div class="progress-fill" id="pFill"></div>
    </div>
    <div class="status-msg" id="statusMsg"></div>
  </div>

  <div class="card">
    <div class="card-title">Wyślij link WWW do komputera</div>
    <input type="url" id="linkIn" class="input-text" placeholder="Wklej link https://...">
    <button class="btn-link" onclick="sendLink()">Wyślij link do komputera</button>
    <div class="status-msg" id="linkMsg"></div>
  </div>

  <div class="card">
    <div class="card-title">Pula wystawiona na komputerze</div>
    <div id="fileContainer">
      <div class="empty-note">Ładowanie puli...</div>
    </div>
  </div>

  <script>
    function fmt(b) {
      if (b === 0) return '0 B';
      const k = 1024, s = ['B', 'KB', 'MB', 'GB'];
      const i = Math.floor(Math.log(b) / Math.log(k));
      return (b / Math.pow(k, i)).toFixed(1) + ' ' + s[i];
    }

    async function fetchPool() {
      try {
        const res = await fetch('/api/pool?t=' + Date.now(), { cache: 'no-store' });
        const data = await res.json();
        const box = document.getElementById('fileContainer');
        if (!data.files || data.files.length === 0) {
          box.innerHTML = '<div class="empty-note">Pula komputera jest pusta.<br>Przeciągnij pliki lub dodaj link w programie na komputerze.</div>';
          return;
        }
        let html = '';
        for (let f of data.files) {
          if (f.type === 'link') {
            const url = f.content || f.name;
            html += '<div class="file-item"><div><div class="file-name">🔗 ' + escapeHtml(f.name) + '</div><div class="file-size">Link WWW</div></div><a class="btn-open" href="' + escapeHtml(url) + '" target="_blank" rel="noopener noreferrer">Otwórz ↗</a></div>';
          } else if (f.type === 'folder') {
            html += '<div class="file-item"><div><div class="file-name">📁 ' + escapeHtml(f.name) + '</div><div class="file-size">Folder (' + (f.file_count || 0) + ' plików, ' + fmt(f.size) + ')</div></div><a class="btn-dl" href="/api/download/' + f.id + '" download="' + escapeHtml(f.name) + '.zip">Pobierz ZIP</a></div>';
          } else if (f.type === 'update') {
            html += '<div class="file-item"><div><div class="file-name">🚀 ' + escapeHtml(f.name) + '</div><div class="file-size">Aktualizacja LAN Drop (' + fmt(f.size) + ')</div></div><a class="btn-dl" href="/api/download/' + f.id + '" download="landrop_update.zip">Pobierz paczkę</a></div>';
          } else {
            html += '<div class="file-item"><div><div class="file-name">📄 ' + escapeHtml(f.name) + '</div><div class="file-size">' + fmt(f.size) + '</div></div><a class="btn-dl" href="/api/download/' + f.id + '" download="' + escapeHtml(f.name) + '">Pobierz</a></div>';
          }
        }
        box.innerHTML = html;
      } catch (e) {
        document.getElementById('fileContainer').innerHTML = '<div class="empty-note">Brak połączenia z komputerem.</div>';
      }
    }

    function escapeHtml(str) {
      return String(str).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    }

    async function sendLink() {
      const input = document.getElementById('linkIn');
      const val = input.value.trim();
      const msg = document.getElementById('linkMsg');
      if (!val) return;
      try {
        msg.innerText = 'Wysyłanie linku...';
        const res = await fetch('/api/upload_link?url=' + encodeURIComponent(val), { method: 'POST' });
        if (res.ok) {
          msg.innerText = '✅ Link przesłany na komputer!';
          input.value = '';
          setTimeout(() => { msg.innerText = ''; }, 3000);
          fetchPool();
        } else {
          msg.innerText = '❌ Błąd wysyłania linku.';
        }
      } catch (e) {
        msg.innerText = '❌ Błąd połączenia.';
      }
    }

    async function upload(files) {
      if (!files || files.length === 0) return;
      const pWrap = document.getElementById('pWrap');
      const pFill = document.getElementById('pFill');
      const msg = document.getElementById('statusMsg');
      pWrap.style.display = 'block';

      for (let i = 0; i < files.length; i++) {
        const f = files[i];
        msg.innerText = 'Wysyłanie (' + (i+1) + '/' + files.length + '): ' + f.name + '...';
        await new Promise((resolve, reject) => {
          const xhr = new XMLHttpRequest();
          xhr.open('POST', '/api/upload?filename=' + encodeURIComponent(f.name));
          xhr.upload.onprogress = (e) => {
            if (e.lengthComputable) {
              const pct = (e.loaded / e.total) * 100;
              pFill.style.width = pct + '%';
            }
          };
          xhr.onload = () => xhr.status === 200 ? resolve() : reject();
          xhr.onerror = () => reject();
          xhr.send(f);
        });
      }
      pFill.style.width = '100%';
      msg.innerText = 'Przesłano ' + files.length + ' plik(ów) do folderu Pobrane na komputerze!';
      setTimeout(() => { pWrap.style.display = 'none'; }, 3500);
      document.getElementById('fileIn').value = '';
    }

    fetchPool();
    setInterval(fetchPool, 2000);
  </script>
</body>
</html>
"""


# =====================================================================
# PULA ELEMENTÓW (PLIKI + LINKI) I SERWER HTTP
# =====================================================================

class SharedItem:
    def __init__(self, file_path: str = None, link_url: str = None, folder_path: str = None, is_update: bool = False, version: str = APP_VERSION):
        self.id = str(uuid.uuid4())
        self.version = version
        if is_update:
            self.type = "update"
            self.path = os.path.abspath(file_path) if file_path else None
            self.name = f"Aktualizacja LAN Drop (v{version})"
            self.content = None
            self.size = os.path.getsize(self.path) if self.path and os.path.exists(self.path) else 0
            self.mime = "application/zip"
            self.file_count = 1
        elif folder_path:
            self.type = "folder"
            self.path = os.path.abspath(folder_path)
            self.name = os.path.basename(self.path)
            self.content = None
            total_size = 0
            file_count = 0
            try:
                for root, _, files in os.walk(self.path):
                    for f in files:
                        fp = os.path.join(root, f)
                        if os.path.isfile(fp):
                            total_size += os.path.getsize(fp)
                            file_count += 1
            except Exception:
                pass
            self.size = total_size
            self.file_count = file_count
            self.mime = "application/x-directory"
        elif link_url:
            self.type = "link"
            self.path = None
            self.name = link_url.strip()
            self.content = link_url.strip()
            self.size = len(self.name.encode('utf-8'))
            self.mime = "text/x-uri"
            self.file_count = 0
        else:
            self.type = "file"
            self.path = os.path.abspath(file_path)
            self.name = os.path.basename(self.path)
            self.content = None
            self.size = os.path.getsize(self.path) if os.path.exists(self.path) else 0
            mime, _ = mimetypes.guess_type(self.path)
            self.mime = mime or "application/octet-stream"
            self.file_count = 1

    def to_dict(self):
        d = {
            "id": self.id,
            "name": self.name,
            "size": self.size,
            "mime": self.mime,
            "type": self.type,
            "file_count": getattr(self, "file_count", 1)
        }
        if self.content:
            d["content"] = self.content
        if getattr(self, "version", None):
            d["version"] = self.version
        return d

class PoolManager:
    def __init__(self):
        self.lock = threading.Lock()
        self.files = {}
        self.version = 1

    def add_files(self, paths):
        added = []
        with self.lock:
            for p in paths:
                if os.path.isfile(p):
                    if not any(item.path == os.path.abspath(p) for item in self.files.values() if item.type == "file"):
                        item = SharedItem(file_path=p)
                        self.files[item.id] = item
                        added.append(item)
            if added:
                self.version += 1
        return added

    def add_folder(self, folder_path):
        folder_path = os.path.abspath(folder_path)
        if not os.path.isdir(folder_path):
            return None
        with self.lock:
            for item in self.files.values():
                if item.type == "folder" and item.path == folder_path:
                    return item
            item = SharedItem(folder_path=folder_path)
            self.files[item.id] = item
            self.version += 1
            return item

    def add_update(self, zip_path, version=APP_VERSION):
        with self.lock:
            to_del = [fid for fid, it in self.files.items() if it.type == "update"]
            for fid in to_del:
                del self.files[fid]
            item = SharedItem(file_path=zip_path, is_update=True, version=version)
            self.files[item.id] = item
            self.version += 1
            return item

    def add_link(self, url: str):
        url = url.strip()
        if not url:
            return None
        with self.lock:
            for item in self.files.values():
                if item.type == "link" and item.content == url:
                    return item
            item = SharedItem(link_url=url)
            self.files[item.id] = item
            self.version += 1
            return item

    def remove_file(self, file_id):
        with self.lock:
            if file_id in self.files:
                del self.files[file_id]
                self.version += 1
                return True
        return False

    def clear(self):
        with self.lock:
            if self.files:
                self.files.clear()
                self.version += 1

    def get_list(self):
        with self.lock:
            return [item.to_dict() for item in self.files.values()]

    def get_item(self, file_id):
        with self.lock:
            if not file_id:
                return None
            if file_id in self.files:
                return self.files[file_id]
            uq_id = unquote(str(file_id)).strip()
            if uq_id in self.files:
                return self.files[uq_id]
            for it in self.files.values():
                if it.name == file_id or it.name == uq_id:
                    return it
            return None

    def count(self):
        with self.lock:
            return len(self.files)

    def total_size(self):
        with self.lock:
            return sum(item.size for item in self.files.values())


class SocketWriter:
    """Umożliwia bezpośrednie strumieniowanie archiwum zip do gniazda HTTP bez tworzenia plików tymczasowych na dysku."""
    def __init__(self, wfile):
        self.wfile = wfile
        self.pos = 0

    def write(self, b):
        self.wfile.write(b)
        self.pos += len(b)
        return len(b)

    def tell(self):
        return self.pos

    def flush(self):
        try:
            self.wfile.flush()
        except Exception:
            pass


class ProgressStream(io.RawIOBase):
    """Opakowuje strumień sieciowy odpowiedzi HTTP, raportując postęp i prędkość w czasie rzeczywistym bez blokowania."""
    def __init__(self, raw_resp, on_progress_callback=None):
        self.raw = raw_resp
        self.read_bytes = 0
        self.on_progress = on_progress_callback
        self.last_time = time.time()
        self.last_bytes = 0

    def read(self, n=-1):
        chunk = self.raw.read(n)
        if chunk:
            self.read_bytes += len(chunk)
            self._notify()
        return chunk

    def readinto(self, b):
        n = self.raw.readinto(b)
        if n:
            self.read_bytes += n
            self._notify()
        return n

    def _notify(self):
        if self.on_progress:
            now = time.time()
            elapsed = now - self.last_time
            if elapsed >= 0.25:
                speed_mbps = ((self.read_bytes - self.last_bytes) / (1024 * 1024)) / elapsed
                self.last_time = now
                self.last_bytes = self.read_bytes
                self.on_progress(self.read_bytes, speed_mbps)

    def readable(self):
        return True


class HttpFileHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    def end_headers(self):
        self.send_header("Connection", "close")
        super().end_headers()

    def do_GET(self):
        pool = self.server.pool_manager
        parsed = urlparse(self.path)
        req_path = unquote(parsed.path)

        if req_path in ("/", "/index.html"):
            body = MOBILE_WEB_HTML.encode('utf-8')
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
            return

        if req_path in ("/api/pool", "/api/pool/"):
            data = {
                "deviceId": self.server.device_id,
                "deviceName": self.server.device_name,
                "platform": "windows",
                "app_version": APP_VERSION,
                "version": pool.version,
                "files": pool.get_list()
            }
            body = json.dumps(data).encode('utf-8')
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
            return

        if req_path == "/api/agy/manifest":
            qs = parse_qs(parsed.query)
            inc_scr = qs.get("include_scratch", ["1"])[0] != "0"
            try:
                manifest = agy_sync.build_local_manifest(
                    device_name=self.server.device_name,
                    app_version=APP_VERSION,
                    include_scratch=inc_scr
                )
                body = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(body)
            except Exception as e:
                err_b = json.dumps({"error": str(e)}).encode("utf-8")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err_b)))
                self.end_headers()
                self.wfile.write(err_b)
            return

        if req_path == "/api/agy/stream_pack":
            qs = parse_qs(parsed.query)
            chats_raw = qs.get("chats", [""])[0]
            chat_ids = [c.strip() for c in chats_raw.split(",") if c.strip()]
            inc_cfg = qs.get("configs", ["1"])[0] != "0"
            inc_scr = qs.get("include_scratch", ["1"])[0] != "0"
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/x-tar")
                self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                agy_sync.stream_sync_pack_tar(
                    self.wfile,
                    chat_ids=chat_ids,
                    include_configs=inc_cfg,
                    include_scratch=inc_scr,
                    device_name=self.server.device_name,
                )
            except (ConnectionResetError, BrokenPipeError):
                pass
            except Exception as e:
                import traceback
                print(f"[AGY SYNC] Blad strumieniowania paczki: {e}")
                traceback.print_exc()
            return

        if req_path.startswith("/api/stream_folder/"):
            file_id = req_path[len("/api/stream_folder/"):].strip("/")
            item = pool.get_item(file_id)
            if not item:
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"Element nie istnieje.")
                return

            if item.type != "folder" or not os.path.isdir(item.path):
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b"Element nie jest folderem.")
                return

            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/x-tar")
                self.send_header("X-Item-Type", "folder")
                self.send_header("X-Total-Bytes", str(item.size))
                safe_name = f"{item.name}.tar".replace('"', '\\"')
                self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
                self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()

                base_dir = os.path.abspath(item.path)
                with tarfile.open(fileobj=self.wfile, mode="w|") as tw:
                    for root, dirs, files in os.walk(base_dir):
                        for file in files:
                            full_p = os.path.join(root, file)
                            rel_p = os.path.relpath(full_p, base_dir)
                            try:
                                tw.add(full_p, arcname=rel_p)
                            except Exception as add_err:
                                print(f"[HTTP] Blad dodawania pliku {rel_p}: {add_err}")
            except (ConnectionResetError, BrokenPipeError):
                pass
            except Exception as e:
                print(f"[HTTP] Blad strumieniowania folderu tar: {e}")
            return

        if req_path.startswith("/api/download/"):
            file_id = req_path[len("/api/download/"):].strip("/")
            item = pool.get_item(file_id)
            if not item:
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"Element nie istnieje lub zostal usuniety z puli.")
                return

            if item.type == "link":
                body = (item.content or item.name).encode('utf-8')
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(body)
                return

            if item.type == "folder":
                if not os.path.isdir(item.path):
                    self.send_response(404)
                    self.end_headers()
                    self.wfile.write(b"Folder nie istnieje na dysku.")
                    return

                # Sprawdzamy czy klient preferuje strumieniowanie TAR (np. aplikacja desktopowa) czy ZIP (przeglądarka WWW)
                accept_hdr = self.headers.get("Accept", "")
                is_tar_req = "format=tar" in parsed.query or "tar" in accept_hdr

                if is_tar_req:
                    try:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/x-tar")
                        self.send_header("X-Item-Type", "folder")
                        self.send_header("X-Total-Bytes", str(item.size))
                        safe_name = f"{item.name}.tar".replace('"', '\\"')
                        self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
                        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                        self.send_header("Access-Control-Allow-Origin", "*")
                        self.end_headers()

                        base_dir = os.path.abspath(item.path)
                        with tarfile.open(fileobj=self.wfile, mode="w|") as tw:
                            for root, dirs, files in os.walk(base_dir):
                                for file in files:
                                    full_p = os.path.join(root, file)
                                    rel_p = os.path.relpath(full_p, base_dir)
                                    try:
                                        tw.add(full_p, arcname=rel_p)
                                    except Exception as add_err:
                                        print(f"[HTTP] Blad dodawania pliku {rel_p}: {add_err}")
                    except (ConnectionResetError, BrokenPipeError):
                        pass
                    except Exception as e:
                        print(f"[HTTP] Blad strumieniowania folderu tar: {e}")
                    return

                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("X-Item-Type", "folder")
                    safe_name = f"{item.name}.zip".replace('"', '\\"')
                    self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
                    self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()

                    base_dir = os.path.abspath(item.path)
                    sw = SocketWriter(self.wfile)
                    with zipfile.ZipFile(sw, 'w', compression=zipfile.ZIP_STORED) as zf:
                        for root, dirs, files in os.walk(base_dir):
                            for file in files:
                                full_p = os.path.join(root, file)
                                rel_p = os.path.relpath(full_p, base_dir)
                                try:
                                    zf.write(full_p, arcname=rel_p)
                                except Exception as ze:
                                    print(f"[HTTP] Blad pakowania {rel_p}: {ze}")
                except (ConnectionResetError, BrokenPipeError):
                    pass
                except Exception as e:
                    print(f"[HTTP] Blad strumieniowania folderu zip: {e}")
                return

            if not os.path.exists(item.path):
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"Plik nie istnieje na dysku.")
                return

            try:
                file_size = os.path.getsize(item.path)
                self.send_response(200)
                self.send_header("Content-Type", item.mime)
                self.send_header("Content-Length", str(file_size))
                safe_name = item.name.replace('"', '\\"')
                self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
                self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()

                with open(item.path, "rb") as f:
                    while chunk := f.read(512 * 1024):
                        self.wfile.write(chunk)
            except (ConnectionResetError, BrokenPipeError):
                pass
            except Exception as e:
                print(f"[HTTP] Blad strumieniowania: {e}")
            return

        if req_path == "/api/ping":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')
            return

        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/upload":
            qs = parse_qs(parsed.query)
            filename = qs.get("filename", ["plik_" + str(int(time.time()))])[0]
            filename = os.path.basename(filename)
            dest_dir = get_download_folder()
            save_path = dest_dir / filename
            counter = 1
            stem = save_path.stem
            suf = save_path.suffix
            while save_path.exists():
                save_path = dest_dir / f"{stem}_{counter}{suf}"
                counter += 1

            try:
                content_length = int(self.headers.get("Content-Length", 0))
                remaining = content_length
                with open(save_path, "wb") as f:
                    while remaining > 0:
                        chunk = self.rfile.read(min(remaining, 512 * 1024))
                        if not chunk:
                            break
                        f.write(chunk)
                        remaining -= len(chunk)

                if hasattr(self.server, "on_file_received") and self.server.on_file_received:
                    self.server.on_file_received(str(save_path))

                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(b'{"status":"ok"}')
            except Exception as e:
                self.send_response(500)
                self.end_headers()
                self.wfile.write(str(e).encode('utf-8'))
            return

        if parsed.path == "/api/upload_link":
            qs = parse_qs(parsed.query)
            link_url = qs.get("url", [""])[0]
            if not link_url:
                try:
                    content_length = int(self.headers.get("Content-Length", 0))
                    raw_body = self.rfile.read(content_length).decode('utf-8')
                    body_json = json.loads(raw_body)
                    link_url = body_json.get("url", "")
                except Exception:
                    pass

            if link_url:
                if hasattr(self.server, "on_link_received") and self.server.on_link_received:
                    self.server.on_link_received(link_url)

                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(b'{"status":"ok"}')
                return
            else:
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b'{"error":"Brak parametru url"}')
                return

        if parsed.path == "/api/agy/trigger_pull":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                raw_body = self.rfile.read(content_length).decode("utf-8")
                offer = json.loads(raw_body) if raw_body else {}
                # Adres źródłowy gniazda TCP gwarantuje poprawny adres zwrotny nawet przy wielu kartach sieciowych
                client_ip = self.client_address[0]
                if client_ip and not client_ip.startswith("127."):
                    offer["peerIp"] = client_ip
                if hasattr(self.server, "on_agy_sync_offer") and self.server.on_agy_sync_offer:
                    self.server.on_agy_sync_offer(offer)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(b'{"status":"ok"}')
            except Exception as e:
                self.send_response(500)
                self.end_headers()
                self.wfile.write(str(e).encode("utf-8"))
            return

        self.send_response(404)
        self.end_headers()


class LocalServer:
    def __init__(self, pool_manager, device_id, device_name, port=DEFAULT_HTTP_PORT):
        self.pool = pool_manager
        self.device_id = device_id
        self.device_name = device_name
        self.port = port
        self.server = None
        self.thread = None
        self.on_file_received = None
        self.on_link_received = None
        self.on_agy_sync_offer = None

    def start(self):
        ThreadingHTTPServer.allow_reuse_address = False

        # Zwalnianie ewentualnego zawieszonego procesu python na porcie 50505
        try:
            cur_pid = os.getpid()
            out = subprocess.check_output(f'netstat -ano | findstr :{self.port}', shell=True).decode('utf-8', errors='ignore')
            for line in out.splitlines():
                if "LISTENING" in line.upper():
                    parts = line.strip().split()
                    if parts:
                        owner_pid = int(parts[-1])
                        if owner_pid != cur_pid and owner_pid > 0:
                            subprocess.call(f'taskkill /f /pid {owner_pid}', shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                            time.sleep(0.5)
        except Exception:
            pass

        for p in [self.port] + list(range(self.port + 1, self.port + 10)):
            try:
                self.server = ThreadingHTTPServer(('0.0.0.0', p), HttpFileHandler)
                self.server.pool_manager = self.pool
                self.server.device_id = self.device_id
                self.server.device_name = self.device_name
                self.server.on_file_received = self.on_file_received
                self.server.on_link_received = self.on_link_received
                self.server.on_agy_sync_offer = self.on_agy_sync_offer
                self.port = p
                break
            except OSError:
                continue

        if not self.server:
            raise RuntimeError("Nie udalo sie powiazac serwera HTTP!")

        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()


# =====================================================================
# SYSTEM ODKRYWANIA URZĄDZEŃ W SIECI (UDP BROADCAST + UNICAST + TCP SYNC)
# =====================================================================

class LanDiscovery(QThread):
    peers_updated = pyqtSignal(dict)

    def __init__(self, device_id, device_name, http_port, pool_manager):
        super().__init__()
        self.device_id = device_id
        self.device_name = device_name
        self.http_port = http_port
        self.pool = pool_manager
        self.running = True
        self.peers = {}
        self.known_peer_ips = set()
        self.lock = threading.Lock()
        self._item_seq = {}
        self._seq_counter = 0
        self._last_emitted_snapshot = None

    def _normalize_peer_files(self, peer_id, parsed_files):
        """Utrzymuje stałą kolejność elementów per urządzenie, nawet jeśli Android/TCP zwraca losową kolejność HashMap."""
        for f in parsed_files:
            key = (peer_id, f.get("id") or f.get("name"))
            if key not in self._item_seq:
                self._seq_counter += 1
                self._item_seq[key] = self._seq_counter
        return sorted(
            parsed_files,
            key=lambda f: self._item_seq.get((peer_id, f.get("id") or f.get("name")), 0)
        )

    def _build_snapshot(self):
        snap = []
        for pid in sorted(self.peers.keys()):
            p = self.peers[pid]
            files_tup = tuple(
                (
                    f.get("id"),
                    f.get("name"),
                    f.get("size", 0),
                    f.get("type", "file"),
                    f.get("content"),
                    f.get("file_count", 1),
                    f.get("version"),
                )
                for f in p.get("files", [])
            )
            snap.append((
                pid,
                p.get("ip"),
                p.get("port"),
                p.get("deviceName"),
                p.get("app_version"),
                files_tup,
            ))
        return tuple(snap)

    def _emit_if_changed(self):
        snap = self._build_snapshot()
        if snap != self._last_emitted_snapshot:
            self._last_emitted_snapshot = snap
            self.peers_updated.emit(dict(self.peers))

    def run(self):
        rx_thread = threading.Thread(target=self._listen_loop, daemon=True)
        rx_thread.start()

        tcp_thread = threading.Thread(target=self._tcp_poll_loop, daemon=True)
        tcp_thread.start()

        while self.running:
            self._send_beacon("beacon")
            self._prune_peers()
            time.sleep(2)

    def _send_beacon(self, msg_type="beacon", target_ip=None):
        payload = {
            "type": msg_type,
            "deviceId": self.device_id,
            "deviceName": self.device_name,
            "platform": "windows",
            "port": self.http_port,
            "version": self.pool.version,
            "app_version": APP_VERSION,
            "files": self.pool.get_list()
        }
        data = json.dumps(payload).encode('utf-8')

        local_ips = get_all_local_ips()
        for lip in local_ips:
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.settimeout(0.3)
                sock.bind((lip, 0))

                if target_ip:
                    # Wysyłka unicast do konkretnego adresu
                    sock.sendto(data, (target_ip, BROADCAST_PORT))
                else:
                    # 1. Ogólny broadcast
                    try:
                        sock.sendto(data, ('255.255.255.255', BROADCAST_PORT))
                    except Exception:
                        pass

                    # 2. Subnet broadcast (np. 192.168.1.255)
                    parts = lip.split('.')
                    if len(parts) == 4 and parts[0] != '127':
                        try:
                            sock.sendto(data, (f"{parts[0]}.{parts[1]}.{parts[2]}.255", BROADCAST_PORT))
                        except Exception:
                            pass

                    # 3. Unicast do wszystkich znanych urządzeń (omija filtry routera FunBox)
                    with self.lock:
                        ips_to_unicast = list(self.known_peer_ips)
                    for pip in ips_to_unicast:
                        try:
                            sock.sendto(data, (pip, BROADCAST_PORT))
                        except Exception:
                            pass

                sock.close()
            except Exception:
                pass

    def send_farewell(self):
        payload = {"type": "farewell", "deviceId": self.device_id}
        data = json.dumps(payload).encode('utf-8')
        local_ips = get_all_local_ips()
        for lip in local_ips:
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.bind((lip, 0))
                sock.sendto(data, ('255.255.255.255', BROADCAST_PORT))
                with self.lock:
                    ips = list(self.known_peer_ips)
                for pip in ips:
                    try:
                        sock.sendto(data, (pip, BROADCAST_PORT))
                    except Exception:
                        pass
                sock.close()
            except Exception:
                pass

    def _listen_loop(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(('0.0.0.0', BROADCAST_PORT))
        except Exception:
            return

        sock.settimeout(1.0)
        while self.running:
            try:
                data, addr = sock.recvfrom(65535)
                sender_ip = addr[0]
                msg = json.loads(data.decode('utf-8'))
                peer_id = msg.get("deviceId")
                if not peer_id or peer_id == self.device_id:
                    continue

                with self.lock:
                    is_new = sender_ip not in self.known_peer_ips
                    self.known_peer_ips.add(sender_ip)

                # Jeśli to nowe urządzenie, natychmiast odpowiedz pakietem unicast i dociągnij pełną pulę po HTTP
                if is_new:
                    self._send_beacon("beacon", target_ip=sender_ip)
                    threading.Thread(
                        target=self._fetch_peer_http,
                        args=(sender_ip, msg.get("port", DEFAULT_HTTP_PORT), peer_id),
                        daemon=True
                    ).start()

                msg_type = msg.get("type", "beacon")
                with self.lock:
                    if msg_type == "farewell":
                        if peer_id in self.peers:
                            del self.peers[peer_id]
                            self._emit_if_changed()
                    else:
                        parsed_files = []
                        for f in msg.get("files", []):
                            f_item = {
                                "id": f.get("id"),
                                "name": f.get("name"),
                                "size": f.get("size", 0),
                                "type": f.get("type", "file"),
                                "content": f.get("content"),
                                "file_count": f.get("file_count", 1)
                            }
                            if "version" in f:
                                f_item["version"] = f["version"]
                            parsed_files.append(f_item)

                        normalized = self._normalize_peer_files(peer_id, parsed_files)
                        self.peers[peer_id] = {
                            "last_seen": time.time(),
                            "ip": sender_ip,
                            "deviceName": msg.get("deviceName", f"Telefon ({sender_ip})"),
                            "platform": msg.get("platform", "unknown"),
                            "port": msg.get("port", DEFAULT_HTTP_PORT),
                            "version": msg.get("version", 1),
                            "app_version": msg.get("app_version"),
                            "files": normalized
                        }
                        self._emit_if_changed()
            except socket.timeout:
                continue
            except Exception:
                continue
        sock.close()

    def _tcp_poll_loop(self):
        """Aktywne odpytywanie TCP/HTTP co 2.5s gwarantuje 100% synchronizacji listy plików."""
        while self.running:
            time.sleep(2.5)
            with self.lock:
                peers_to_check = [(p["ip"], p.get("port", DEFAULT_HTTP_PORT), pid) for pid, p in self.peers.items()]
                known_ips = list(self.known_peer_ips)

            for ip, port, pid in peers_to_check:
                self._fetch_peer_http(ip, port, pid)

            for ip in known_ips:
                if not any(ip == p[0] for p in peers_to_check):
                    self._fetch_peer_http(ip, DEFAULT_HTTP_PORT, None)

    def _fetch_peer_http(self, ip, port, expected_pid):
        try:
            req = urllib.request.Request(f"http://{ip}:{port}/api/pool?t={int(time.time()*1000)}")
            req.add_header("Cache-Control", "no-cache")
            req.add_header("Connection", "close")
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                data = json.loads(resp.read().decode('utf-8'))
                pid = data.get("deviceId", ip)
                if pid == self.device_id:
                    return

                parsed_files = []
                for f in data.get("files", []):
                    f_item = {
                        "id": f.get("id"),
                        "name": f.get("name"),
                        "size": f.get("size", 0),
                        "type": f.get("type", "file"),
                        "content": f.get("content"),
                        "file_count": f.get("file_count", 1)
                    }
                    if "version" in f:
                        f_item["version"] = f["version"]
                    parsed_files.append(f_item)

                with self.lock:
                    normalized = self._normalize_peer_files(pid, parsed_files)
                    dev_name = data.get("deviceName", f"Telefon ({ip})")
                    plat = data.get("platform") or (self.peers.get(pid, {}).get("platform")) or ("windows" if "(PC)" in dev_name else "http_sync")
                    self.peers[pid] = {
                        "last_seen": time.time(),
                        "ip": ip,
                        "deviceName": dev_name,
                        "platform": plat,
                        "port": port,
                        "version": data.get("version", 1),
                        "app_version": data.get("app_version"),
                        "files": normalized
                    }
                    self._emit_if_changed()
        except Exception:
            pass

    def _prune_peers(self):
        now = time.time()
        with self.lock:
            to_delete = []
            for pid, peer in self.peers.items():
                if now - peer["last_seen"] > 20.0:
                    to_delete.append(pid)
            for pid in to_delete:
                del self.peers[pid]
            if to_delete:
                self._emit_if_changed()

    def stop(self):
        self.running = False
        self.send_farewell()
        self.wait(1000)


# =====================================================================
# WĄTEK POBIERANIA PLIKÓW
# =====================================================================

class DownloadWorker(QThread):
    progress = pyqtSignal(str, int, int, float)
    finished = pyqtSignal(str, str)
    failed = pyqtSignal(str, str)

    def __init__(self, file_id, file_name, file_size, host_ip, host_port, item_type="file"):
        super().__init__()
        self.file_id = file_id
        self.file_name = file_name
        self.file_size = file_size
        self.host_ip = host_ip
        self.host_port = host_port
        self.item_type = item_type
        self.dest_dir = get_download_folder()

    def run(self):
        if self.item_type == "folder":
            target_folder = reserve_unique_path(self.dest_dir, self.file_name, is_dir=True)

            urls_to_try = [
                f"http://{self.host_ip}:{self.host_port}/api/download/{self.file_id}?format=tar",
                f"http://{self.host_ip}:{self.host_port}/api/stream_folder/{self.file_id}",
                f"http://{self.host_ip}:{self.host_port}/api/download/{self.file_id}"
            ]

            resp = None
            last_err = None
            for url in urls_to_try:
                try:
                    req = urllib.request.Request(url)
                    req.add_header("Cache-Control", "no-cache")
                    req.add_header("Connection", "close")
                    req.add_header("Accept", "application/x-tar, application/zip, */*")
                    r = urllib.request.urlopen(req, timeout=30)
                    if r.status == 200:
                        resp = r
                        break
                except urllib.error.HTTPError as he:
                    last_err = he
                    if he.code != 404:
                        break
                except Exception as ex:
                    last_err = ex
                    break

            if not resp:
                err_msg = f"Błąd pobierania folderu ({last_err}). Upewnij się, że na drugim komputerze folder jest wciąż w puli i zrestartowano program."
                self.failed.emit(self.file_id, err_msg)
                return

            try:
                if hasattr(resp, "fp") and hasattr(resp.fp, "raw") and hasattr(resp.fp.raw, "_sock"):
                    resp.fp.raw._sock.settimeout(180.0)
            except Exception:
                pass

            content_type = resp.headers.get("Content-Type", "")
            total_bytes = int(resp.headers.get("X-Total-Bytes", resp.headers.get("Content-Length", self.file_size)))
            if total_bytes <= 0:
                total_bytes = self.file_size

            start_time = time.time()

            def on_stream_prog(done, speed):
                self.progress.emit(self.file_id, min(done, total_bytes), total_bytes, speed)

            ps = ProgressStream(resp, on_progress_callback=on_stream_prog)

            try:
                if "tar" in content_type:
                    with tarfile.open(fileobj=ps, mode="r|*") as tr:
                        for member in tr:
                            clean_name = os.path.normpath(member.name).lstrip("/\\")
                            if ".." in clean_name.split(os.sep):
                                continue
                            member.name = clean_name
                            try:
                                tr.extract(member, path=str(target_folder))
                            except Exception as ex_err:
                                print(f"[TAR] Blad wypakowywania {member.name}: {ex_err}")
                else:
                    temp_zip = target_folder / f".download_{uuid.uuid4().hex[:6]}.zip"
                    with open(temp_zip, "wb") as zf_out:
                        while chunk := ps.read(1024 * 1024):
                            zf_out.write(chunk)
                    with zipfile.ZipFile(temp_zip, 'r') as zf:
                        zf.extractall(target_folder)
                    try:
                        temp_zip.unlink(missing_ok=True)
                    except Exception:
                        pass

                total_elapsed = max(0.001, time.time() - start_time)
                avg_speed = (ps.read_bytes / (1024 * 1024)) / total_elapsed
                self.progress.emit(self.file_id, total_bytes, total_bytes, avg_speed)
                self.finished.emit(self.file_id, str(target_folder))

            except Exception as e:
                self.failed.emit(self.file_id, str(e))
            return

        # Pobieranie pojedynczego pliku
        url = f"http://{self.host_ip}:{self.host_port}/api/download/{self.file_id}"
        save_path = None

        try:
            req = urllib.request.Request(url)
            req.add_header("Cache-Control", "no-cache")
            req.add_header("Connection", "close")
            resp = urllib.request.urlopen(req, timeout=30)
            try:
                if hasattr(resp, "fp") and hasattr(resp.fp, "raw") and hasattr(resp.fp.raw, "_sock"):
                    resp.fp.raw._sock.settimeout(180.0)
            except Exception:
                pass

            save_path = reserve_unique_path(self.dest_dir, self.file_name, is_dir=False)

            with resp, open(save_path, "wb") as out_file:
                cl = resp.headers.get("Content-Length")
                total_bytes = int(cl) if (cl and str(cl).isdigit() and int(cl) > 0) else self.file_size
                downloaded = 0
                chunk_size = 512 * 1024  # 512 KB bufor dla płynnych i responsywnych pasków postępu
                start_time = time.time()
                last_time = start_time
                last_bytes = 0
                emitted_first = False

                while True:
                    chunk = resp.read(chunk_size)
                    if not chunk:
                        break
                    out_file.write(chunk)
                    downloaded += len(chunk)

                    now = time.time()
                    elapsed = now - last_time
                    if not emitted_first or elapsed >= 0.2:
                        speed_mbps = ((downloaded - last_bytes) / (1024 * 1024)) / max(0.05, elapsed)
                        last_time = now
                        last_bytes = downloaded
                        emitted_first = True
                        cur_total = total_bytes if total_bytes > 0 else downloaded
                        self.progress.emit(self.file_id, downloaded, cur_total, speed_mbps)

                total_elapsed = max(0.001, time.time() - start_time)
                avg_speed = (downloaded / (1024 * 1024)) / total_elapsed
                final_total = total_bytes if total_bytes > 0 else downloaded
                self.progress.emit(self.file_id, downloaded, final_total, avg_speed)
                self.finished.emit(self.file_id, str(save_path))
        except Exception as e:
            if save_path and save_path.exists():
                try:
                    if save_path.stat().st_size == 0 or self.file_size > 0:
                        save_path.unlink()
                except Exception:
                    pass
            self.failed.emit(self.file_id, str(e))


class UpdateWorker(QThread):
    progress = pyqtSignal(int, int, float)
    finished = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, file_id, file_size, host_ip, host_port, target_dir=None, python_exe=None):
        super().__init__()
        self.file_id = file_id
        self.file_size = file_size
        self.host_ip = host_ip
        self.host_port = host_port

        if target_dir:
            self.target_dir = os.path.abspath(target_dir).rstrip("\\/")
        else:
            cur_script = os.path.abspath(__file__)
            win_dir = os.path.dirname(cur_script)
            if os.path.basename(win_dir).lower() == "windows":
                self.target_dir = os.path.abspath(os.path.dirname(win_dir)).rstrip("\\/")
            else:
                self.target_dir = os.path.abspath(win_dir).rstrip("\\/")

        if python_exe:
            self.python_exe = os.path.abspath(python_exe)
        else:
            py_dir = os.path.dirname(sys.executable)
            pw = os.path.join(py_dir, "pythonw.exe")
            self.python_exe = os.path.abspath(pw if os.path.exists(pw) else sys.executable)

    def run(self):
        url = f"http://{self.host_ip}:{self.host_port}/api/download/{self.file_id}"
        temp_dir = tempfile.mkdtemp(prefix="landrop_upd_")
        zip_path = os.path.join(temp_dir, "update.zip")
        extract_dir = os.path.join(temp_dir, "extracted")

        try:
            req = urllib.request.Request(url)
            req.add_header("Cache-Control", "no-cache")
            req.add_header("Connection", "close")
            with urllib.request.urlopen(req, timeout=30) as resp, open(zip_path, "wb") as out_file:
                total_bytes = int(resp.headers.get("Content-Length", self.file_size))
                downloaded = 0
                chunk_size = 512 * 1024
                start_time = time.time()
                last_time = start_time
                last_bytes = 0

                while True:
                    chunk = resp.read(chunk_size)
                    if not chunk:
                        break
                    out_file.write(chunk)
                    downloaded += len(chunk)

                    now = time.time()
                    elapsed = now - last_time
                    if elapsed >= 0.2:
                        speed_mbps = ((downloaded - last_bytes) / (1024 * 1024)) / elapsed
                        last_time = now
                        last_bytes = downloaded
                        self.progress.emit(downloaded, total_bytes, speed_mbps)

                total_elapsed = max(0.001, time.time() - start_time)
                avg_speed = (downloaded / (1024 * 1024)) / total_elapsed
                self.progress.emit(downloaded, total_bytes, avg_speed)

            os.makedirs(extract_dir, exist_ok=True)
            with zipfile.ZipFile(zip_path, 'r') as zf:
                zf.extractall(extract_dir)

            try:
                os.remove(zip_path)
            except Exception:
                pass

            clean_extract = os.path.abspath(extract_dir).rstrip("\\/")
            clean_target = os.path.abspath(self.target_dir).rstrip("\\/")
            clean_py = os.path.abspath(self.python_exe)
            clean_win_dir = os.path.join(clean_target, "windows")
            bat_path = os.path.join(temp_dir, "apply_update.bat")

            bat_content = f"""@echo off
chcp 65001 >nul
title Wgrywanie aktualizacji LAN DROP
echo ========================================================
echo        WGRYWANIE AKTUALIZACJI LAN DROP POOL
echo ========================================================
echo Zamykanie dzialajacej instancji LAN Drop (PID: %1)...
taskkill /f /pid %1 >nul 2>&1
timeout /t 2 /nobreak >nul

echo Kopiowanie nowych plikow do: {clean_target} ...
robocopy "{clean_extract}" "{clean_target}" /E /R:5 /W:1 /NP /NFL /NDO /NJH /NJS >nul 2>&1
if %errorlevel% geq 8 (
    xcopy /s /y /q /i /r /h "{clean_extract}\\*" "{clean_target}\\" >nul 2>&1
)

echo.
echo ========================================================
echo   SUKCES: Aktualizacja zainstalowana pomyslnie!
echo ========================================================
echo Uruchamianie zaktualizowanego programu...
cd /d "{clean_win_dir}"
start "" "{clean_py}" lan_drop.py

echo Czyszczenie plikow instalacyjnych...
timeout /t 2 /nobreak >nul
rd /s /q "{temp_dir}" >nul 2>&1
exit
"""
            with open(bat_path, "w", encoding="utf-8") as bf:
                bf.write(bat_content)

            self.finished.emit(bat_path)
        except Exception as e:
            self.failed.emit(str(e))


# =====================================================================
# OBSŁUGA HOTSPOTU WINDOWS
# =====================================================================

class HotspotWorker(QThread):
    finished = pyqtSignal(dict)

    def __init__(self, action="info"):
        super().__init__()
        self.action = action

    def run(self):
        script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hotspot_helper.ps1")
        if not os.path.exists(script_path):
            self.finished.emit({"status": "error", "error": "Brak skryptu hotspot_helper.ps1"})
            return

        try:
            cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script_path, "-Action", self.action]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
            lines = res.stdout.strip().splitlines()
            data = {"status": "ok", "action": self.action}
            for line in lines:
                if ":" in line:
                    k, v = line.split(":", 1)
                    data[k.strip().upper()] = v.strip()
            self.finished.emit(data)
        except Exception as e:
            self.finished.emit({"status": "error", "error": str(e), "action": self.action})


class HotspotDialog(QDialog):
    def __init__(self, ssid, password, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Hotspot Wi-Fi")
        self.setFixedSize(400, 520)
        self.setStyleSheet("background-color: #000000; color: #ffffff;")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(14)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        title = QLabel("HOTSPOT WI-FI")
        title.setStyleSheet("font-size: 16px; font-weight: 800; letter-spacing: 0.5px; color: #ffffff;")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        info = QLabel("Skieruj aparat telefonu na kod QR, aby połączyć:")
        info.setStyleSheet("font-size: 12px; color: #a1a1aa;")
        info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(info)

        qr_label = QLabel()
        qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        try:
            qr = qrcode.QRCode(box_size=6, border=2)
            qr.add_data(f"WIFI:S:{ssid};T:WPA;P:{password};;")
            qr.make(fit=True)
            img = qr.make_image(fill_color="black", back_color="white")
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            qimg = QImage.fromData(buf.getvalue())
            qr_label.setPixmap(QPixmap.fromImage(qimg))
        except Exception as e:
            qr_label.setText(f"[Błąd QR: {e}]")
        layout.addWidget(qr_label)

        box = QFrame()
        box.setStyleSheet("background-color: #09090b; border: 1px solid #27272a; border-radius: 10px; padding: 12px;")
        b_lay = QVBoxLayout(box)
        b_lay.setSpacing(4)

        s_lbl = QLabel(f"Sieć: <b>{ssid}</b>")
        s_lbl.setStyleSheet("font-size: 13px; color: #ffffff;")
        p_lbl = QLabel(f"Hasło: <b style='color:#10b981; font-family: monospace;'>{password}</b>")
        p_lbl.setStyleSheet("font-size: 13px;")

        b_lay.addWidget(s_lbl)
        b_lay.addWidget(p_lbl)
        layout.addWidget(box)

        btn_box = QHBoxLayout()
        copy_btn = QPushButton("Kopiuj hasło")
        copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        copy_btn.setStyleSheet("""
            QPushButton {
                background-color: #18181b;
                color: #ffffff;
                border: 1px solid #27272a;
                padding: 10px 16px;
                border-radius: 8px;
                font-weight: 600;
            }
            QPushButton:hover { background-color: #27272a; }
        """)
        copy_btn.clicked.connect(lambda: self.copy_password(password))

        close_btn = QPushButton("Zamknij")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet("""
            QPushButton {
                background-color: #ffffff;
                color: #000000;
                padding: 10px 20px;
                border-radius: 8px;
                font-weight: 700;
                border: none;
            }
            QPushButton:hover { background-color: #e4e4e7; }
        """)
        close_btn.clicked.connect(self.accept)

        btn_box.addWidget(copy_btn)
        btn_box.addWidget(close_btn)
        layout.addLayout(btn_box)

    def copy_password(self, password):
        QApplication.clipboard().setText(password)
        QMessageBox.information(self, "Hasło", "Hasło zostało skopiowane do schowka.")


# =====================================================================
# WIDŻET WRZUTNI DRAG & DROP
# =====================================================================

class DropZoneWidget(QFrame):
    files_dropped = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setObjectName("DropZone")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(4)

        self.icon_label = QLabel("📥")
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.icon_label.setStyleSheet("font-size: 26px; background: transparent; border: none;")

        self.text_label = QLabel("PRZECIĄGNIJ I UPUŚĆ PLIKI LUB FOLDERY")
        self.text_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.text_label.setStyleSheet("font-size: 13px; font-weight: 800; letter-spacing: 0.4px; color: #ffffff; background: transparent; border: none;")

        self.sub_label = QLabel("Możesz upuścić pliki lub foldery w dowolnym miejscu okna")
        self.sub_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sub_label.setWordWrap(True)
        self.sub_label.setStyleSheet("font-size: 11px; color: #71717a; background: transparent; border: none;")

        layout.addWidget(self.icon_label)
        layout.addWidget(self.text_label)
        layout.addWidget(self.sub_label)

        self.set_idle_style()

    def set_idle_style(self):
        self.setStyleSheet("""
            #DropZone {
                background-color: #09090b;
                border: 2px dashed #27272a;
                border-radius: 12px;
            }
        """)

    def set_hover_style(self):
        self.setStyleSheet("""
            #DropZone {
                background-color: #121214;
                border: 2px dashed #10b981;
                border-radius: 12px;
            }
        """)

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self.set_hover_style()

    def dragLeaveEvent(self, event):
        self.set_idle_style()

    def dropEvent(self, event: QDropEvent):
        self.set_idle_style()
        urls = event.mimeData().urls()
        paths = [u.toLocalFile() for u in urls if os.path.exists(u.toLocalFile())]
        if paths:
            self.files_dropped.emit(paths)


class ElidedLabel(QLabel):
    """Etykieta automatycznie skracająca zbyt długie nazwy wielokropkiem, nie rozpychająca kontenera w poziomie."""
    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self._full_text = text
        self.setMinimumWidth(40)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def setText(self, text):
        self._full_text = text or ""
        self._apply_elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_elide()

    def _apply_elide(self):
        fm = self.fontMetrics()
        w = max(40, self.width() - 2)
        elided = fm.elidedText(self._full_text, Qt.TextElideMode.ElideMiddle, w)
        super().setText(elided)


class CheckboxCell(QWidget):
    """Kontener pola wyboru w tabeli umożliwiający wygodne kliknięcie w całą komórkę."""
    def __init__(self, cb: QCheckBox, parent=None):
        super().__init__(parent)
        self.cb = cb
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(cb)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event):
        if self.cb.isEnabled() and self.childAt(event.pos()) is not self.cb:
            self.cb.toggle()
            event.accept()
        else:
            super().mousePressEvent(event)


def create_agy_sync_icon() -> QIcon:
    """Tworzy wektorową ikonę przycisku synchronizacji Antigravity (logo AGY + zielone strzałki ⇄)."""
    dpr = 2.0
    lw, lh = 38, 20
    pm = QPixmap(int(lw * dpr), int(lh * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    # 1. Logo Antigravity (z Windows agy_logo.png lub bezpośrednio z Antigravity.exe)
    logo_pm = QPixmap()
    logo_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agy_logo.png")
    if os.path.exists(logo_file):
        logo_pm.load(logo_file)
    if logo_pm.isNull():
        exe_p = agy_sync.find_antigravity_exe()
        if exe_p:
            try:
                ico = QFileIconProvider().icon(QFileInfo(str(exe_p)))
                logo_pm = ico.pixmap(QSize(64, 64))
            except Exception:
                pass

    if not logo_pm.isNull():
        scaled_logo = logo_pm.scaled(
            int(18 * dpr), int(18 * dpr),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation
        )
        painter.drawPixmap(1, 1, 18, 18, scaled_logo)
    else:
        # Zapasowy wektorowy glif "A" w kolorze Antigravity
        pen_a = QPen(QColor("#60a5fa"), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen_a)
        path_a = QPainterPath()
        path_a.moveTo(3, 17)
        path_a.quadTo(10, 1, 17, 17)
        path_a.moveTo(6, 12)
        path_a.quadTo(10, 9, 14, 12)
        painter.drawPath(path_a)

    # 2. Dwukierunkowe szmaragdowe strzałki synchronizacji (→ i ←)
    arrow_pen = QPen(QColor("#10b981"), 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(arrow_pen)

    # Górna strzałka w prawo: →
    painter.drawLine(22, 6, 35, 6)
    painter.drawLine(32, 3, 35, 6)
    painter.drawLine(32, 9, 35, 6)

    # Dolna strzałka w lewo: ←
    painter.drawLine(35, 14, 22, 14)
    painter.drawLine(25, 11, 22, 14)
    painter.drawLine(25, 17, 22, 14)

    painter.end()
    return QIcon(pm)


def get_outbound_ip_for(target_ip: str, target_port: int = DEFAULT_HTTP_PORT) -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target_ip, target_port))
        ip = s.getsockname()[0]
        if is_valid_local_ip(ip):
            return ip
    except Exception:
        pass
    finally:
        s.close()
    return get_local_ip()


class AgyManifestWorker(QThread):
    loaded = pyqtSignal(dict, dict)
    failed = pyqtSignal(str)

    def __init__(self, peer_ip: str, peer_port: int, local_device_name: str, include_scratch: bool = True):
        super().__init__()
        self.peer_ip = peer_ip
        self.peer_port = peer_port
        self.local_device_name = local_device_name
        self.include_scratch = include_scratch

    def run(self):
        try:
            scr = "1" if self.include_scratch else "0"
            url = f"http://{self.peer_ip}:{self.peer_port}/api/agy/manifest?include_scratch={scr}&t={int(time.time()*1000)}"
            req = urllib.request.Request(url)
            req.add_header("Cache-Control", "no-cache")
            req.add_header("Connection", "close")
            with urllib.request.urlopen(req, timeout=12.0) as resp:
                remote_manifest = json.loads(resp.read().decode("utf-8"))

            local_manifest = agy_sync.build_local_manifest(
                device_name=self.local_device_name,
                app_version=APP_VERSION,
                include_scratch=self.include_scratch,
            )
            self.loaded.emit(local_manifest, remote_manifest)
        except urllib.error.HTTPError as he:
            if he.code == 404:
                self.failed.emit("Drugi komputer ma starszą wersję LAN Drop bez obsługi Synchro Antigravity. Kliknij '🚀 Aktualizuj' w LAN Dropie i zaktualizuj drugi komputer.")
            else:
                self.failed.emit(f"Błąd HTTP {he.code}: {he.reason}")
        except Exception as e:
            self.failed.emit(str(e))


class AgySyncWorker(QThread):
    progress = pyqtSignal(int, float, str)  # bytes_done, speed_mbps, status_text
    finished = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(
        self,
        mode: str,
        peer_ip: str,
        peer_port: int,
        local_device_name: str,
        local_port: int,
        pull_chats: list,
        need_pull_configs: bool,
        include_scratch: bool,
        two_way: bool,
        remote_manifest: dict = None,
    ):
        super().__init__()
        self.mode = mode  # "initiator" | "pull_offer"
        self.peer_ip = peer_ip
        self.peer_port = peer_port
        self.local_device_name = local_device_name
        self.local_port = local_port
        self.pull_chats = list(pull_chats or [])
        self.need_pull_configs = need_pull_configs
        self.include_scratch = include_scratch
        self.two_way = two_way
        self.remote_manifest = remote_manifest or {}

    def run(self):
        try:
            apply_res = None
            need_pull = bool(self.pull_chats) or bool(self.need_pull_configs)

            def on_bytes(b_done, speed):
                self.progress.emit(int(b_done), float(speed), f"Pobieranie danych Antigravity: {format_size(b_done)} ({speed:.1f} MB/s)...")

            def on_stat(msg):
                self.progress.emit(-1, 0.0, msg)

            if need_pull:
                apply_res = agy_sync.download_and_apply_sync_pack(
                    peer_ip=self.peer_ip,
                    peer_port=self.peer_port,
                    chat_ids=self.pull_chats,
                    include_configs=self.need_pull_configs,
                    include_scratch=self.include_scratch,
                    auto_restart_agy=True,
                    progress_cb=on_bytes,
                    status_cb=on_stat,
                )

            pushed_info = None
            if self.mode == "initiator" and self.two_way:
                on_stat("Sprawdzanie zmian do wysłania na drugi komputer...")
                fresh_local = agy_sync.build_local_manifest(
                    device_name=self.local_device_name,
                    app_version=APP_VERSION,
                    include_scratch=self.include_scratch,
                )
                # Odwrócony plan: co zdalny PC potrzebuje od nas po naszym scaleniu
                push_plan = agy_sync.compute_sync_plan(self.remote_manifest, fresh_local)
                if push_plan["need_pull_anything"]:
                    chats_to_send = push_plan["pull_chats"]
                    l_chats = fresh_local.get("pinnedChats", {})
                    titles = [l_chats.get(cid, {}).get("title", cid[:8]) for cid in chats_to_send]
                    offer = {
                        "peerIp": get_outbound_ip_for(self.peer_ip, self.peer_port),
                        "peerPort": self.local_port,
                        "peerName": self.local_device_name,
                        "chats": chats_to_send,
                        "chat_titles": titles,
                        "include_configs": push_plan["need_pull_configs"],
                        "include_scratch": self.include_scratch,
                        "bytes": push_plan["pull_bytes"],
                    }
                    payload = json.dumps(offer, ensure_ascii=False).encode("utf-8")
                    req = urllib.request.Request(
                        f"http://{self.peer_ip}:{self.peer_port}/api/agy/trigger_pull",
                        data=payload,
                        method="POST",
                    )
                    req.add_header("Content-Type", "application/json; charset=utf-8")
                    req.add_header("Connection", "close")
                    with urllib.request.urlopen(req, timeout=8.0) as resp:
                        resp.read()
                    pushed_info = {
                        "chats_count": len(chats_to_send),
                        "include_configs": push_plan["need_pull_configs"],
                        "bytes": push_plan["pull_bytes"],
                    }

            self.finished.emit({
                "apply_res": apply_res,
                "pushed_info": pushed_info,
            })
        except Exception as e:
            self.failed.emit(str(e))


class AgySyncDialog(QDialog):
    """Okno podsumowania i uruchomienia dwukierunkowej synchronizacji Antigravity."""
    def __init__(self, peer_info: dict, local_manifest: dict, remote_manifest: dict, local_port: int, local_device_name: str, parent=None):
        super().__init__(parent)
        self.peer_info = peer_info
        self.local_manifest = local_manifest
        self.remote_manifest = remote_manifest
        self.local_port = local_port
        self.local_device_name = local_device_name
        self.plan = agy_sync.compute_sync_plan(local_manifest, remote_manifest)
        self.worker = None
        self.manifest_worker = None

        self.setWindowTitle("Synchronizacja Antigravity (Skille + Przypięte czaty)")
        self.setMinimumSize(560, 500)
        self.resize(580, 530)
        self.setStyleSheet("QDialog { background-color: #000000; color: #ffffff; }")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        # Nagłówek z ikoną AGY
        head = QHBoxLayout()
        head.setSpacing(10)
        icon_lbl = QLabel()
        icon_lbl.setPixmap(create_agy_sync_icon().pixmap(QSize(38, 20)))
        icon_lbl.setStyleSheet("background: transparent; border: none;")
        head.addWidget(icon_lbl)

        title_lbl = QLabel("SYNCHRONIZACJA ANTIGRAVITY")
        title_lbl.setStyleSheet("font-size: 15px; font-weight: 900; color: #ffffff; letter-spacing: 0.4px; background: transparent; border: none;")
        head.addWidget(title_lbl)
        head.addStretch()

        peer_pill = QLabel(f"💻 {peer_info.get('deviceName', 'Drugi PC')} ({peer_info.get('ip')})")
        peer_pill.setStyleSheet("background-color: #18181b; color: #10b981; border: 1px solid #27272a; padding: 4px 10px; border-radius: 6px; font-size: 11px; font-weight: 700;")
        head.addWidget(peer_pill)
        lay.addLayout(head)

        # Karta 1: Do pobrania na ten PC
        self.pull_card = QFrame()
        self.pull_card.setObjectName("SyncSubCard")
        self.pull_card.setStyleSheet("#SyncSubCard { background-color: #09090b; border: 1px solid #27272a; border-radius: 10px; }")
        pc_lay = QVBoxLayout(self.pull_card)
        pc_lay.setContentsMargins(14, 10, 14, 10)
        pc_lay.setSpacing(4)
        self.pull_head_lbl = QLabel("📥 NA TEN KOMPUTER")
        self.pull_head_lbl.setStyleSheet("font-size: 11px; font-weight: 800; color: #10b981; background: transparent; border: none;")
        self.pull_desc_lbl = QLabel("")
        self.pull_desc_lbl.setWordWrap(True)
        self.pull_desc_lbl.setStyleSheet("font-size: 12px; color: #e4e4e7; background: transparent; border: none;")
        pc_lay.addWidget(self.pull_head_lbl)
        pc_lay.addWidget(self.pull_desc_lbl)
        lay.addWidget(self.pull_card)

        # Karta 2: Do wysłania na drugi PC
        self.push_card = QFrame()
        self.push_card.setObjectName("SyncSubCard")
        self.push_card.setStyleSheet("#SyncSubCard { background-color: #09090b; border: 1px solid #27272a; border-radius: 10px; }")
        ps_lay = QVBoxLayout(self.push_card)
        ps_lay.setContentsMargins(14, 10, 14, 10)
        ps_lay.setSpacing(4)
        self.push_head_lbl = QLabel("📤 NA DRUGI KOMPUTER")
        self.push_head_lbl.setStyleSheet("font-size: 11px; font-weight: 800; color: #60a5fa; background: transparent; border: none;")
        self.push_desc_lbl = QLabel("")
        self.push_desc_lbl.setWordWrap(True)
        self.push_desc_lbl.setStyleSheet("font-size: 12px; color: #e4e4e7; background: transparent; border: none;")
        ps_lay.addWidget(self.push_head_lbl)
        ps_lay.addWidget(self.push_desc_lbl)
        lay.addWidget(self.push_card)

        # Opcje synchronizacji
        opts_card = QFrame()
        opts_card.setObjectName("SyncSubCard")
        opts_card.setStyleSheet("#SyncSubCard { background-color: #09090b; border: 1px solid #27272a; border-radius: 10px; }")
        oc_lay = QVBoxLayout(opts_card)
        oc_lay.setContentsMargins(14, 10, 14, 10)
        oc_lay.setSpacing(6)

        cb_style = """
            QCheckBox { color: #e4e4e7; font-size: 12px; font-weight: 600; background: transparent; border: none; spacing: 8px; }
            QCheckBox::indicator { width: 16px; height: 16px; border: 1px solid #3f3f46; border-radius: 4px; background: #18181b; }
            QCheckBox::indicator:checked { background-color: #10b981; border-color: #10b981; }
        """
        self.scratch_cb = QCheckBox("Dołącz pełne pliki robocze przypiętych czatów (scratch i logi)")
        self.scratch_cb.setChecked(True)
        self.scratch_cb.setStyleSheet(cb_style)
        self.scratch_cb.toggled.connect(self._on_scratch_toggled)

        self.two_way_cb = QCheckBox("Synchronizuj w dwie strony (wyślij też zmiany z tego PC na drugi)")
        self.two_way_cb.setChecked(True)
        self.two_way_cb.setStyleSheet(cb_style)
        self.two_way_cb.toggled.connect(self._refresh_summary)

        oc_lay.addWidget(self.scratch_cb)
        oc_lay.addWidget(self.two_way_cb)
        lay.addWidget(opts_card)

        # Info o zamknięciu/restartcie Antigravity i kopii zapasowej
        self.warn_lbl = QLabel("")
        self.warn_lbl.setWordWrap(True)
        self.warn_lbl.setStyleSheet("font-size: 11px; color: #a1a1aa; background: transparent; border: none;")
        lay.addWidget(self.warn_lbl)

        # Pasek postępu
        self.pbar = QProgressBar()
        self.pbar.setRange(0, 100)
        self.pbar.setValue(0)
        self.pbar.setTextVisible(False)
        self.pbar.setFixedHeight(8)
        self.pbar.setVisible(False)
        self.pbar.setStyleSheet("""
            QProgressBar { border: none; border-radius: 4px; background-color: #18181b; }
            QProgressBar::chunk { background-color: #10b981; border-radius: 4px; }
        """)
        lay.addWidget(self.pbar)

        self.status_lbl = QLabel("")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet("font-size: 12px; color: #10b981; font-weight: 600; background: transparent; border: none;")
        lay.addWidget(self.status_lbl)

        lay.addStretch()

        # Przyciski
        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.cancel_btn = QPushButton("Zamknij")
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.setStyleSheet("""
            QPushButton { background-color: #18181b; color: #ffffff; border: 1px solid #27272a; padding: 8px 16px; border-radius: 8px; font-weight: 600; font-size: 12px; }
            QPushButton:hover { background-color: #27272a; }
        """)
        self.cancel_btn.clicked.connect(self.reject)

        self.sync_btn = QPushButton("⚡ Synchronizuj teraz")
        self.sync_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sync_btn.setStyleSheet("""
            QPushButton { background-color: #10b981; color: #000000; border: none; padding: 8px 20px; border-radius: 8px; font-weight: 800; font-size: 12px; }
            QPushButton:hover { background-color: #34d399; }
            QPushButton:disabled { background-color: #18181b; color: #52525b; }
        """)
        self.sync_btn.clicked.connect(self._start_sync)

        btns.addStretch()
        btns.addWidget(self.cancel_btn)
        btns.addWidget(self.sync_btn)
        lay.addLayout(btns)

        self._refresh_summary()

    def _format_chat_list(self, chats_dict, cids):
        if not cids:
            return "Brak nowych przypiętych czatów do przesłania."
        names = []
        for cid in cids[:6]:
            t = chats_dict.get(cid, {}).get("title", cid[:8])
            names.append(f"• {t}")
        if len(cids) > 6:
            names.append(f"• ...i jeszcze {len(cids) - 6}")
        return "\n".join(names)

    def _refresh_summary(self):
        self.plan = agy_sync.compute_sync_plan(self.local_manifest, self.remote_manifest)
        p = self.plan

        pull_cids = p["pull_chats"]
        pull_txt = self._format_chat_list(self.remote_manifest.get("pinnedChats", {}), pull_cids)
        if p["need_pull_configs"]:
            pull_txt += ("\n+ " if pull_cids else "") + "Reguły (GEMINI.md), skille/pluginy, MCP i kolejność przypięć"
        self.pull_head_lbl.setText(f"📥 NA TEN KOMPUTER ({len(pull_cids)} czatów • ~{format_size(p['pull_bytes'])})")
        self.pull_desc_lbl.setText(pull_txt if p["need_pull_anything"] else "Wszystko już aktualne.")

        push_cids = p["push_chats"]
        if not self.two_way_cb.isChecked():
            self.push_head_lbl.setText("📤 NA DRUGI KOMPUTER (wyłączono tryb dwustronny)")
            self.push_desc_lbl.setText("Zmiany z tego komputera nie zostaną wysłane.")
        else:
            push_txt = self._format_chat_list(self.local_manifest.get("pinnedChats", {}), push_cids)
            if p["need_push_configs"]:
                push_txt += ("\n+ " if push_cids else "") + "Reguły (GEMINI.md), skille/pluginy, MCP i kolejność przypięć"
            self.push_head_lbl.setText(f"📤 NA DRUGI KOMPUTER ({len(push_cids)} czatów • ~{format_size(p['push_bytes'])})")
            self.push_desc_lbl.setText(push_txt if p["need_push_anything"] else "Wszystko już aktualne.")

        has_work = p["need_pull_anything"] or (self.two_way_cb.isChecked() and p["need_push_anything"])
        self.sync_btn.setEnabled(has_work)
        if not has_work:
            self.status_lbl.setText("✓ Oba komputery są już w 100% zsynchronizowane!")
        else:
            self.status_lbl.setText("")

        if p["need_pull_anything"] and agy_sync.is_antigravity_running():
            self.warn_lbl.setText("⚠ Antigravity jest teraz uruchomione — na czas bezpiecznego scalenia bazy zostanie na chwilę zamknięte i automatycznie uruchomione ponownie (z backupem w ~/.gemini/).")
        else:
            self.warn_lbl.setText("ℹ Nic nie jest usuwane: przypięte czaty, skille i reguły zostaną połączone bezpiecznie z automatycznym backupem.")

    def _on_scratch_toggled(self, checked):
        self.sync_btn.setEnabled(False)
        self.status_lbl.setText("Przeliczanie rozmiaru...")
        mw = AgyManifestWorker(
            self.peer_info["ip"],
            self.peer_info.get("port", DEFAULT_HTTP_PORT),
            self.local_device_name,
            include_scratch=checked,
        )

        def on_loaded(l_man, r_man):
            self.local_manifest = l_man
            self.remote_manifest = r_man
            self._refresh_summary()

        def on_err(err):
            self.status_lbl.setText(f"Błąd odświeżania manifestu: {err}")
            self._refresh_summary()

        mw.loaded.connect(on_loaded)
        mw.failed.connect(on_err)
        self.manifest_worker = mw
        mw.start()

    def _start_sync(self):
        self.sync_btn.setEnabled(False)
        self.cancel_btn.setEnabled(False)
        self.scratch_cb.setEnabled(False)
        self.two_way_cb.setEnabled(False)
        self.pbar.setVisible(True)
        self.pbar.setValue(0)

        p = self.plan
        expected_bytes = max(1, p["pull_bytes"])

        worker = AgySyncWorker(
            mode="initiator",
            peer_ip=self.peer_info["ip"],
            peer_port=self.peer_info.get("port", DEFAULT_HTTP_PORT),
            local_device_name=self.local_device_name,
            local_port=self.local_port,
            pull_chats=p["pull_chats"],
            need_pull_configs=p["need_pull_configs"],
            include_scratch=self.scratch_cb.isChecked(),
            two_way=self.two_way_cb.isChecked(),
            remote_manifest=self.remote_manifest,
        )

        def on_prog(b_done, spd, msg):
            if b_done >= 0:
                pct = min(95, int((b_done / expected_bytes) * 90))
                self.pbar.setValue(pct)
            self.status_lbl.setText(msg)

        def on_done(res):
            self.pbar.setValue(100)
            self.cancel_btn.setEnabled(True)
            self.cancel_btn.setText("Gotowe")

            parts = []
            ar = res.get("apply_res")
            if ar:
                parts.append(f"Pobrano i scalono {ar['chats_imported']} czat(ów)")
                if ar.get("config_changes"):
                    parts.append("Konfiguracja: " + ", ".join(ar["config_changes"]))
                if ar.get("restarted_agy"):
                    parts.append("Antigravity uruchomione ponownie")
            pi = res.get("pushed_info")
            if pi:
                parts.append(f"Wysłano powiadomienie na {self.peer_info.get('deviceName', 'drugi PC')} ({pi['chats_count']} czatów do odbioru)")

            summary = " ✓\n".join(parts) if parts else "Synchronizacja zakończona pomyślnie!"
            self.status_lbl.setText(f"✓ {summary}")

        def on_fail(err):
            self.cancel_btn.setEnabled(True)
            self.sync_btn.setEnabled(True)
            self.scratch_cb.setEnabled(True)
            self.two_way_cb.setEnabled(True)
            self.status_lbl.setStyleSheet("font-size: 12px; color: #ef4444; font-weight: 600; background: transparent; border: none;")
            self.status_lbl.setText(f"✕ Błąd synchronizacji: {err}")

        worker.progress.connect(on_prog)
        worker.finished.connect(on_done)
        worker.failed.connect(on_fail)
        self.worker = worker
        worker.start()


class AgyReceiveDialog(QDialog):
    """Okno odbioru przychodzącej synchronizacji Antigravity na drugim komputerze."""
    def __init__(self, offer: dict, local_port: int, local_device_name: str, parent=None):
        super().__init__(parent)
        self.offer = offer
        self.local_port = local_port
        self.local_device_name = local_device_name
        self.worker = None

        self.setWindowTitle("Przychodząca synchronizacja Antigravity")
        self.setMinimumSize(480, 360)
        self.setStyleSheet("QDialog { background-color: #000000; color: #ffffff; }")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(10)
        icon_lbl = QLabel()
        icon_lbl.setPixmap(create_agy_sync_icon().pixmap(QSize(38, 20)))
        icon_lbl.setStyleSheet("background: transparent; border: none;")
        head.addWidget(icon_lbl)
        title_lbl = QLabel("ODEBRAĆ SYNCHRONIZACJĘ ANTIGRAVITY?")
        title_lbl.setStyleSheet("font-size: 14px; font-weight: 900; color: #ffffff; background: transparent; border: none;")
        head.addWidget(title_lbl)
        head.addStretch()
        lay.addLayout(head)

        peer_name = offer.get("peerName", offer.get("peerIp", "Drugi komputer"))
        peer_ip = offer.get("peerIp")
        chats = offer.get("chats", [])
        titles = offer.get("chat_titles", [])
        inc_cfg = offer.get("include_configs", True)
        bytes_est = int(offer.get("bytes", 0))

        box = QFrame()
        box.setObjectName("SyncSubCard")
        box.setStyleSheet("#SyncSubCard { background-color: #09090b; border: 1px solid #27272a; border-radius: 10px; }")
        b_lay = QVBoxLayout(box)
        b_lay.setContentsMargins(14, 12, 14, 12)
        b_lay.setSpacing(6)

        from_lbl = QLabel(f"Od: <b style='color:#10b981;'>{peer_name}</b> ({peer_ip})")
        from_lbl.setStyleSheet("font-size: 12px; color: #e4e4e7; background: transparent; border: none;")
        b_lay.addWidget(from_lbl)

        lines = []
        if chats:
            lines.append(f"Przypięte czaty do pobrania ({len(chats)} • ~{format_size(bytes_est)}):")
            for t in titles[:6]:
                lines.append(f"  • {t}")
            if len(titles) > 6:
                lines.append(f"  • ...i jeszcze {len(titles) - 6}")
        if inc_cfg:
            lines.append("+ Reguły (GEMINI.md), skille/pluginy, MCP i kolejność przypięć")

        desc_lbl = QLabel("\n".join(lines) if lines else "Aktualizacja konfiguracji Antigravity.")
        desc_lbl.setWordWrap(True)
        desc_lbl.setStyleSheet("font-size: 12px; color: #a1a1aa; background: transparent; border: none;")
        b_lay.addWidget(desc_lbl)
        lay.addWidget(box)

        warn_lbl = QLabel("ℹ Wszystkie istniejące czaty i reguły zostaną zachowane i połączone. Przed zmianą powstanie automatyczny backup w ~/.gemini/.")
        warn_lbl.setWordWrap(True)
        warn_lbl.setStyleSheet("font-size: 11px; color: #71717a; background: transparent; border: none;")
        lay.addWidget(warn_lbl)

        self.pbar = QProgressBar()
        self.pbar.setRange(0, 100)
        self.pbar.setValue(0)
        self.pbar.setTextVisible(False)
        self.pbar.setFixedHeight(8)
        self.pbar.setVisible(False)
        self.pbar.setStyleSheet("""
            QProgressBar { border: none; border-radius: 4px; background-color: #18181b; }
            QProgressBar::chunk { background-color: #10b981; border-radius: 4px; }
        """)
        lay.addWidget(self.pbar)

        self.status_lbl = QLabel("")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet("font-size: 12px; color: #10b981; font-weight: 600; background: transparent; border: none;")
        lay.addWidget(self.status_lbl)
        lay.addStretch()

        btns = QHBoxLayout()
        self.later_btn = QPushButton("Później")
        self.later_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.later_btn.setStyleSheet("""
            QPushButton { background-color: #18181b; color: #ffffff; border: 1px solid #27272a; padding: 8px 14px; border-radius: 8px; font-weight: 600; font-size: 12px; }
            QPushButton:hover { background-color: #27272a; }
        """)
        self.later_btn.clicked.connect(self.reject)

        self.accept_btn = QPushButton("⚡ Odbierz i scal teraz")
        self.accept_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.accept_btn.setStyleSheet("""
            QPushButton { background-color: #10b981; color: #000000; border: none; padding: 8px 18px; border-radius: 8px; font-weight: 800; font-size: 12px; }
            QPushButton:hover { background-color: #34d399; }
        """)
        self.accept_btn.clicked.connect(self._apply_offer)

        btns.addStretch()
        btns.addWidget(self.later_btn)
        btns.addWidget(self.accept_btn)
        lay.addLayout(btns)

    def _apply_offer(self):
        self.accept_btn.setEnabled(False)
        self.later_btn.setEnabled(False)
        self.pbar.setVisible(True)
        self.pbar.setValue(0)

        expected = max(1, int(self.offer.get("bytes", 0)))
        worker = AgySyncWorker(
            mode="pull_offer",
            peer_ip=self.offer["peerIp"],
            peer_port=int(self.offer.get("peerPort", DEFAULT_HTTP_PORT)),
            local_device_name=self.local_device_name,
            local_port=self.local_port,
            pull_chats=self.offer.get("chats", []),
            need_pull_configs=bool(self.offer.get("include_configs", True)),
            include_scratch=bool(self.offer.get("include_scratch", True)),
            two_way=False,
        )

        def on_prog(b_done, spd, msg):
            if b_done >= 0:
                self.pbar.setValue(min(95, int((b_done / expected) * 90)))
            self.status_lbl.setText(msg)

        def on_done(res):
            self.pbar.setValue(100)
            self.later_btn.setEnabled(True)
            self.later_btn.setText("Gotowe")
            ar = res.get("apply_res") or {}
            msg = f"✓ Gotowe! Pobrano i scalono {ar.get('chats_imported', 0)} czat(ów)."
            if ar.get("config_changes"):
                msg += "\nZaktualizowano: " + ", ".join(ar["config_changes"])
            if ar.get("restarted_agy"):
                msg += "\nAntigravity zostało uruchomione ponownie."
            self.status_lbl.setText(msg)

        def on_fail(err):
            self.accept_btn.setEnabled(True)
            self.later_btn.setEnabled(True)
            self.status_lbl.setStyleSheet("font-size: 12px; color: #ef4444; font-weight: 600; background: transparent; border: none;")
            self.status_lbl.setText(f"✕ Błąd: {err}")

        worker.progress.connect(on_prog)
        worker.finished.connect(on_done)
        worker.failed.connect(on_fail)
        self.worker = worker
        worker.start()


# =====================================================================
# GŁÓWNE OKNO APLIKACJI (PURE BLACK STEALTH DESIGN)
# =====================================================================

class MainWindow(QMainWindow):
    agy_sync_offer_received = pyqtSignal(dict)

    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.resize(1140, 740)
        self.setMinimumSize(940, 600)

        self.device_id = str(uuid.uuid4())[:8]
        self.hostname = socket.gethostname()
        self.device_name = f"{self.hostname} (PC)"
        self.local_ip = get_local_ip()

        self.hotspot_active = False
        self.hotspot_started_by_us = False
        self.hotspot_worker = None
        self.active_downloads = {}
        self.download_queue = []
        self.transfers = {}
        self.row_checkboxes = []
        self.checked_file_ids = set()
        self._peer_first_seen = {}
        self._item_first_seen = {}
        self._seen_seq_counter = 0
        self._last_net_struct = None
        self._remote_row_items = []
        self._splitter_initialized = False

        self.pool = PoolManager()
        self.server = LocalServer(self.pool, self.device_id, self.device_name)
        self.server.on_file_received = self.on_web_file_received
        self.server.on_link_received = self.on_web_link_received
        self.server.on_agy_sync_offer = lambda offer: self.agy_sync_offer_received.emit(offer)
        self.agy_sync_offer_received.connect(self._handle_agy_sync_offer)
        self.server.start()

        self.discovery = LanDiscovery(self.device_id, self.device_name, self.server.port, self.pool)
        self.discovery.peers_updated.connect(self.on_peers_updated)
        self.discovery.start()

        self.setAcceptDrops(True)
        self.setup_ui()
        self.apply_theme()
        QApplication.instance().installEventFilter(self)

    def setup_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(14, 14, 14, 12)
        main_layout.setSpacing(10)

        # 1. Pasek górny (Dashboard Header) - używamy #HeaderBar aby obramowania nie przenikały na dzieci
        header = QFrame()
        header.setObjectName("HeaderBar")
        header.setStyleSheet("""
            #HeaderBar {
                background-color: #09090b;
                border: 1px solid #27272a;
                border-radius: 12px;
            }
        """)
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(10, 9, 10, 9)
        h_layout.setSpacing(6)

        # Logo i status
        title_box = QHBoxLayout()
        title_box.setSpacing(5)
        dot = QLabel("●")
        dot.setStyleSheet("color: #10b981; font-size: 13px; background: transparent; border: none;")
        app_title = QLabel("LAN DROP")
        app_title.setStyleSheet("font-size: 15px; font-weight: 900; letter-spacing: -0.5px; color: #ffffff; background: transparent; border: none;")
        app_title.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

        self.ver_badge = QLabel(f"v{APP_VERSION}")
        self.ver_badge.setStyleSheet("background-color: #18181b; color: #10b981; border: 1px solid #27272a; padding: 4px 6px; border-radius: 6px; font-size: 11px; font-weight: 800; font-family: monospace;")
        self.ver_badge.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

        title_box.addWidget(dot)
        title_box.addWidget(app_title)
        title_box.addWidget(self.ver_badge)

        self.ip_badge = QPushButton(f"🌐 {self.local_ip}:{self.server.port}")
        self.ip_badge.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ip_badge.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.ip_badge.setToolTip(f"Kliknij, aby skopiować link do przeglądarki (http://{self.local_ip}:{self.server.port})")
        self.ip_badge.setStyleSheet("""
            QPushButton {
                background-color: #18181b;
                color: #10b981;
                border: 1px solid #27272a;
                padding: 4px 6px;
                border-radius: 6px;
                font-family: monospace;
                font-size: 11px;
                font-weight: 700;
            }
            QPushButton:hover { background-color: #27272a; border-color: #10b981; }
        """)
        self.ip_badge.clicked.connect(self.copy_web_url)
        title_box.addWidget(self.ip_badge)

        self.peers_badge = QLabel("Urządzenia: 0")
        self.peers_badge.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.peers_badge.setStyleSheet("background-color: #18181b; color: #a1a1aa; border: 1px solid #27272a; padding: 4px 6px; border-radius: 6px; font-size: 11px; font-weight: 600;")
        title_box.addWidget(self.peers_badge)

        # Przycisk ręcznego łączenia z IP (gdy router blokuje UDP broadcast)
        self.connect_ip_btn = QPushButton("➕ Połącz IP")
        self.connect_ip_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.connect_ip_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.connect_ip_btn.setToolTip("Wpisz adres IP drugiego komputera lub telefonu (np. 192.168.1.11)")
        self.connect_ip_btn.setStyleSheet("""
            QPushButton {
                background-color: #18181b;
                color: #ffffff;
                border: 1px solid #3f3f46;
                padding: 4px 7px;
                border-radius: 6px;
                font-size: 11px;
                font-weight: 700;
            }
            QPushButton:hover { background-color: #27272a; border-color: #10b981; color: #10b981; }
        """)
        self.connect_ip_btn.clicked.connect(self.prompt_connect_ip)
        title_box.addWidget(self.connect_ip_btn)

        h_layout.addLayout(title_box)
        h_layout.addStretch()

        # Przyciski akcji (kompaktowe i czytelne bez ucinania tekstu)
        actions = QHBoxLayout()
        actions.setSpacing(5)

        # Przycisk synchronizacji Antigravity (oficjalne logo AGY + strzałki ⇄)
        self.agy_sync_btn = QPushButton()
        self.agy_sync_btn.setIcon(create_agy_sync_icon())
        self.agy_sync_btn.setIconSize(QSize(38, 20))
        self.agy_sync_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.agy_sync_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.agy_sync_btn.setToolTip("Synchronizuj Antigravity między komputerami (skille, reguły i przypięte czaty)")
        self.agy_sync_btn.setStyleSheet("""
            QPushButton {
                background-color: #18181b;
                color: #ffffff;
                border: 1px solid #3f3f46;
                padding: 4px 6px;
                border-radius: 8px;
            }
            QPushButton:hover { background-color: #064e3b; border-color: #10b981; }
        """)
        self.agy_sync_btn.clicked.connect(self.open_agy_sync_dialog)
        actions.addWidget(self.agy_sync_btn)

        self.web_btn = QPushButton("📱 Kod QR")
        self.web_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.web_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.web_btn.setToolTip("Szybki zrzut (QR) – otwórz wrzutnię w przeglądarce telefonu")
        self.web_btn.setStyleSheet("""
            QPushButton {
                background-color: #18181b;
                color: #ffffff;
                border: 1px solid #3f3f46;
                padding: 5px 8px;
                border-radius: 8px;
                font-weight: 700;
                font-size: 12px;
            }
            QPushButton:hover { background-color: #27272a; border-color: #52525b; }
        """)
        self.web_btn.clicked.connect(self.show_web_dialog)
        actions.addWidget(self.web_btn)

        self.hotspot_btn = QPushButton("📶 Hotspot")
        self.hotspot_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hotspot_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.hotspot_btn.setToolTip("Włącz lub wyłącz Hotspot Wi-Fi na laptopie")
        self.set_hotspot_btn_idle()
        self.hotspot_btn.clicked.connect(self.toggle_hotspot)
        actions.addWidget(self.hotspot_btn)

        self.share_update_btn = QPushButton("🚀 Aktualizuj")
        self.share_update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.share_update_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.share_update_btn.setToolTip("Spakuj i wystaw program jako aktualizację dla drugiego komputera")
        self.share_update_btn.setStyleSheet("""
            QPushButton {
                background-color: #18181b;
                color: #ffffff;
                border: 1px solid #3f3f46;
                padding: 5px 8px;
                border-radius: 8px;
                font-weight: 700;
                font-size: 12px;
            }
            QPushButton:hover { background-color: #27272a; border-color: #10b981; color: #10b981; }
        """)
        self.share_update_btn.clicked.connect(self.share_update_to_pool)
        actions.addWidget(self.share_update_btn)

        dl_btn = QPushButton("📂 Pobrane")
        dl_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        dl_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        dl_btn.setToolTip("Otwórz folder Pobrane/LanDrop")
        dl_btn.setStyleSheet("""
            QPushButton {
                background-color: #18181b;
                color: #ffffff;
                border: 1px solid #27272a;
                padding: 5px 8px;
                border-radius: 8px;
                font-weight: 600;
                font-size: 12px;
            }
            QPushButton:hover { background-color: #27272a; }
        """)
        dl_btn.clicked.connect(self.open_downloads_folder)
        actions.addWidget(dl_btn)

        close_app_btn = QPushButton("✕")
        close_app_btn.setToolTip("Zamknij program (wyłącza hotspot Wi-Fi i zamyka)")
        close_app_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_app_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        close_app_btn.setStyleSheet("""
            QPushButton {
                background-color: #18181b;
                color: #71717a;
                border: 1px solid #27272a;
                padding: 5px 9px;
                border-radius: 8px;
                font-weight: 700;
                font-size: 12px;
            }
            QPushButton:hover { background-color: #27272a; color: #ef4444; border-color: #ef4444; }
        """)
        close_app_btn.clicked.connect(self.close)
        actions.addWidget(close_app_btn)

        h_layout.addLayout(actions)
        main_layout.addWidget(header)

        # Baner dostępnej aktualizacji programu w sieci
        self.update_banner = QFrame()
        self.update_banner.setObjectName("UpdateBanner")
        self.update_banner.setStyleSheet("""
            #UpdateBanner {
                background-color: #064e3b;
                border: 2px solid #10b981;
                border-radius: 12px;
            }
        """)
        u_layout = QHBoxLayout(self.update_banner)
        u_layout.setContentsMargins(16, 10, 16, 10)
        u_layout.setSpacing(12)

        self.update_banner_lbl = QLabel("⚡ WYKRYTO NOWĄ AKTUALIZACJĘ PROGRAMU W SIECI!")
        self.update_banner_lbl.setStyleSheet("color: #ffffff; font-weight: 800; font-size: 13px; background: transparent; border: none;")
        u_layout.addWidget(self.update_banner_lbl)
        u_layout.addStretch()

        self.apply_update_btn = QPushButton("⚡ WGRAJ AKTUALIZACJĘ I ZRESTARTUJ")
        self.apply_update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.apply_update_btn.setStyleSheet("""
            QPushButton {
                background-color: #10b981;
                color: #000000;
                font-weight: 900;
                font-size: 12px;
                padding: 7px 16px;
                border-radius: 8px;
                border: none;
            }
            QPushButton:hover { background-color: #34d399; }
        """)
        u_layout.addWidget(self.apply_update_btn)

        self.update_banner.setVisible(False)
        main_layout.addWidget(self.update_banner)

        # 2. Główny podział (Splitter)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(10)

        # PANEL LEWY: TWOJA PULA
        left_panel = QFrame()
        left_panel.setObjectName("PanelBox")
        left_panel.setStyleSheet("#PanelBox { background-color: #000000; border: 1px solid #1f1f23; border-radius: 14px; }")
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(14, 14, 14, 14)
        left_layout.setSpacing(10)

        left_title_row = QHBoxLayout()
        l_title = QLabel("TWOJA PULA (WYSTAWIONE DLA SIECI)")
        l_title.setStyleSheet("font-size: 11px; font-weight: 800; letter-spacing: 0.8px; color: #a1a1aa; background: transparent; border: none;")
        left_title_row.addWidget(l_title)
        left_title_row.addStretch()
        left_layout.addLayout(left_title_row)

        # Osobny wiersz przycisków w lewym panelu, żeby nic nigdy nie nachodziło ani się nie ucinało
        left_head = QHBoxLayout()
        left_head.setSpacing(6)

        add_files_btn = QPushButton("➕ Dodaj pliki")
        add_files_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_files_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        add_files_btn.setStyleSheet("""
            QPushButton {
                background-color: #ffffff;
                color: #000000;
                font-weight: 700;
                font-size: 12px;
                padding: 6px 12px;
                border-radius: 6px;
                border: none;
            }
            QPushButton:hover { background-color: #e4e4e7; }
        """)
        add_files_btn.clicked.connect(self.choose_files)
        left_head.addWidget(add_files_btn)

        add_folder_btn = QPushButton("📁 Dodaj folder")
        add_folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_folder_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        add_folder_btn.setStyleSheet("""
            QPushButton {
                background-color: #18181b;
                color: #ffffff;
                font-weight: 700;
                font-size: 12px;
                padding: 6px 12px;
                border-radius: 6px;
                border: 1px solid #27272a;
            }
            QPushButton:hover { background-color: #27272a; border-color: #3f3f46; }
        """)
        add_folder_btn.clicked.connect(self.choose_folder)
        left_head.addWidget(add_folder_btn)

        add_link_btn = QPushButton("🔗 Dodaj link")
        add_link_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_link_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        add_link_btn.setStyleSheet("""
            QPushButton {
                background-color: #18181b;
                color: #ffffff;
                font-weight: 700;
                font-size: 12px;
                padding: 6px 12px;
                border-radius: 6px;
                border: 1px solid #27272a;
            }
            QPushButton:hover { background-color: #27272a; }
        """)
        add_link_btn.clicked.connect(self.prompt_add_link)
        left_head.addWidget(add_link_btn)
        left_head.addStretch()

        left_layout.addLayout(left_head)

        # Strefa DropZone
        self.drop_zone = DropZoneWidget()
        self.drop_zone.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.drop_zone.files_dropped.connect(self.add_paths_to_pool)
        left_layout.addWidget(self.drop_zone)

        # Tabela plików Twojej puli
        self.my_table = QTableWidget(0, 3)
        self.my_table.setHorizontalHeaderLabels(["Plik / Link WWW", "Rozmiar", ""])
        self.my_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.my_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.my_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.my_table.verticalHeader().setVisible(False)
        self.my_table.verticalHeader().setDefaultSectionSize(38)
        self.my_table.setShowGrid(False)
        self.my_table.setWordWrap(False)
        self.my_table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.my_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.my_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        left_layout.addWidget(self.my_table, 1)

        # Pasek podsumowania lewego panelu
        left_foot = QHBoxLayout()
        self.my_summary_lbl = QLabel("W puli: 0 elementów")
        self.my_summary_lbl.setStyleSheet("color: #71717a; font-size: 12px; font-weight: 500; background: transparent; border: none;")

        self.clear_my_pool_btn = QPushButton("Wyczyść pulę")
        self.clear_my_pool_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_my_pool_btn.setStyleSheet("""
            QPushButton {
                background-color: #18181b;
                color: #ef4444;
                border: 1px solid #27272a;
                padding: 5px 12px;
                border-radius: 6px;
                font-weight: 700;
                font-size: 12px;
            }
            QPushButton:hover { background-color: #27272a; border-color: #ef4444; }
        """)
        self.clear_my_pool_btn.clicked.connect(self.clear_my_pool)

        left_foot.addWidget(self.my_summary_lbl)
        left_foot.addStretch()
        left_foot.addWidget(self.clear_my_pool_btn)
        left_layout.addLayout(left_foot)

        # PANEL PRAWY: ELEMENTY W SIECI + PRZEWIJANY PANEL TRANSFERÓW
        right_panel = QFrame()
        right_panel.setObjectName("PanelBox")
        right_panel.setStyleSheet("#PanelBox { background-color: #000000; border: 1px solid #1f1f23; border-radius: 14px; }")
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(14, 14, 14, 14)
        right_layout.setSpacing(10)

        right_title_row = QHBoxLayout()
        r_title = QLabel("PLIKI I LINKI W SIECI")
        r_title.setStyleSheet("font-size: 11px; font-weight: 800; letter-spacing: 0.8px; color: #a1a1aa; background: transparent; border: none;")
        right_title_row.addWidget(r_title)
        right_title_row.addStretch()
        self.net_count_lbl = QLabel("0 elementów")
        self.net_count_lbl.setStyleSheet("font-size: 11px; font-weight: 600; color: #71717a; background: transparent; border: none;")
        right_title_row.addWidget(self.net_count_lbl)
        right_layout.addLayout(right_title_row)

        right_head = QHBoxLayout()
        right_head.setSpacing(6)

        self.select_all_btn = QPushButton("☑ Zaznacz wszystko")
        self.select_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.select_all_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.select_all_btn.setStyleSheet("""
            QPushButton {
                background-color: #18181b;
                color: #ffffff;
                font-weight: 700;
                font-size: 11px;
                padding: 6px 10px;
                border-radius: 6px;
                border: 1px solid #27272a;
            }
            QPushButton:hover { background-color: #27272a; border-color: #3f3f46; }
        """)
        self.select_all_btn.clicked.connect(self.toggle_select_all)
        right_head.addWidget(self.select_all_btn)

        self.dl_selected_btn = QPushButton("⬇ Zaznaczone (0)")
        self.dl_selected_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.dl_selected_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.dl_selected_btn.setStyleSheet("""
            QPushButton {
                background-color: #18181b;
                color: #71717a;
                font-weight: 700;
                font-size: 11px;
                padding: 6px 10px;
                border-radius: 6px;
                border: 1px solid #27272a;
            }
            QPushButton:hover { background-color: #27272a; border-color: #10b981; color: #10b981; }
        """)
        self.dl_selected_btn.clicked.connect(self.download_selected)
        right_head.addWidget(self.dl_selected_btn)

        right_head.addStretch()

        self.dl_all_btn = QPushButton("⬇ Pobierz wszystkie")
        self.dl_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.dl_all_btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.dl_all_btn.setStyleSheet("""
            QPushButton {
                background-color: #ffffff;
                color: #000000;
                font-weight: 700;
                font-size: 11px;
                padding: 6px 12px;
                border-radius: 6px;
                border: none;
            }
            QPushButton:hover { background-color: #e4e4e7; }
        """)
        self.dl_all_btn.clicked.connect(self.download_all)
        right_head.addWidget(self.dl_all_btn)

        right_layout.addLayout(right_head)

        # Pionowy splitter w prawym panelu: tabela zawsze czytelna u góry, scrollowane transfery na dole
        self.right_splitter = QSplitter(Qt.Orientation.Vertical)
        self.right_splitter.setHandleWidth(8)

        # Tabela sieciowa (5 kolumn: Checkbox, Urządzenie, Nazwa/Link, Rozmiar, Akcja)
        self.net_table = QTableWidget(0, 5)
        self.net_table.setMinimumHeight(160)
        self.net_table.setHorizontalHeaderLabels(["", "Urządzenie", "Nazwa / Link WWW", "Rozmiar", "Akcja"])
        self.net_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.net_table.setColumnWidth(0, 38)
        self.net_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.net_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.net_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.net_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.net_table.setColumnWidth(4, 112)
        self.net_table.verticalHeader().setVisible(False)
        self.net_table.verticalHeader().setDefaultSectionSize(42)
        self.net_table.setShowGrid(False)
        self.net_table.setWordWrap(False)
        self.net_table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.net_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.net_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.right_splitter.addWidget(self.net_table)

        # Panel postępu pobierania (zbiorczy pasek + przewijana lista plików)
        self.transfers_panel = QFrame()
        self.transfers_panel.setObjectName("TransfersPanel")
        self.transfers_panel.setMinimumHeight(160)
        self.transfers_panel.setStyleSheet("""
            #TransfersPanel {
                background-color: #070709;
                border: 1px solid #27272a;
                border-radius: 10px;
            }
        """)
        tp_layout = QVBoxLayout(self.transfers_panel)
        tp_layout.setContentsMargins(12, 10, 12, 10)
        tp_layout.setSpacing(8)

        tp_head = QHBoxLayout()
        tp_head.setSpacing(8)
        self.transfers_title_lbl = QLabel("⬇ POBIERANIE")
        self.transfers_title_lbl.setStyleSheet("font-size: 11px; font-weight: 800; letter-spacing: 0.5px; color: #ffffff; background: transparent; border: none;")
        tp_head.addWidget(self.transfers_title_lbl)

        tp_head.addStretch()

        self.transfers_stats_lbl = QLabel("0 / 0")
        self.transfers_stats_lbl.setStyleSheet("font-size: 11px; font-weight: 700; color: #10b981; font-family: monospace; background: transparent; border: none;")
        tp_head.addWidget(self.transfers_stats_lbl)

        self.clear_transfers_btn = QPushButton("Wyczyść ukończone")
        self.clear_transfers_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_transfers_btn.setStyleSheet("""
            QPushButton {
                background-color: #18181b;
                color: #a1a1aa;
                border: 1px solid #27272a;
                padding: 3px 8px;
                border-radius: 5px;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover { background-color: #27272a; color: #ffffff; }
        """)
        self.clear_transfers_btn.clicked.connect(self.clear_completed_transfers)
        tp_head.addWidget(self.clear_transfers_btn)
        tp_layout.addLayout(tp_head)

        # Zbiorczy główny pasek postępu dla całej paczki plików
        self.batch_pbar = QProgressBar()
        self.batch_pbar.setRange(0, 100)
        self.batch_pbar.setValue(0)
        self.batch_pbar.setTextVisible(False)
        self.batch_pbar.setFixedHeight(8)
        self.batch_pbar.setStyleSheet("""
            QProgressBar {
                border: none;
                border-radius: 4px;
                background-color: #18181b;
            }
            QProgressBar::chunk {
                background-color: #10b981;
                border-radius: 4px;
            }
        """)
        tp_layout.addWidget(self.batch_pbar)

        # Przewijana lista pojedynczych transferów
        self.transfers_scroll = QScrollArea()
        self.transfers_scroll.setWidgetResizable(True)
        self.transfers_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.transfers_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.transfers_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; } QWidget#TransfersListWrap { background: transparent; border: none; }")

        transfers_wrap = QWidget()
        transfers_wrap.setObjectName("TransfersListWrap")
        self.transfers_box = QVBoxLayout(transfers_wrap)
        self.transfers_box.setContentsMargins(0, 0, 4, 0)
        self.transfers_box.setSpacing(6)
        self.transfers_box.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.transfers_scroll.setWidget(transfers_wrap)
        tp_layout.addWidget(self.transfers_scroll, 1)

        self.transfers_panel.setVisible(False)
        self.right_splitter.addWidget(self.transfers_panel)
        self.right_splitter.setStretchFactor(0, 3)
        self.right_splitter.setStretchFactor(1, 2)
        self.right_splitter.setSizes([340, 210])

        right_layout.addWidget(self.right_splitter, 1)

        splitter.addWidget(left_panel)
        splitter.addWidget(right_panel)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 6)
        splitter.setSizes([440, 680])
        main_layout.addWidget(splitter, 1)

        # 3. Pasek statusu
        status_bar = QHBoxLayout()
        self.status_lbl = QLabel("Gotowy. Przeciągnij pliki do lewego panelu lub kliknij 'Dodaj link'.")
        self.status_lbl.setMinimumWidth(100)
        self.status_lbl.setStyleSheet("color: #71717a; font-size: 12px; background: transparent; border: none;")
        status_bar.addWidget(self.status_lbl, 1)

        tip_lbl = QLabel("Elementy znikną z sieci po zamknięciu programu")
        tip_lbl.setStyleSheet("color: #52525b; font-size: 11px; background: transparent; border: none;")
        status_bar.addWidget(tip_lbl)

        main_layout.addLayout(status_bar)

    def apply_theme(self):
        self.setStyleSheet("""
            QMainWindow {
                background-color: #000000;
            }
            QTableWidget {
                background-color: #09090b;
                border: 1px solid #27272a;
                border-radius: 8px;
                color: #ffffff;
                gridline-color: #18181b;
                selection-background-color: #18181b;
                outline: none;
            }
            QTableWidget::item {
                padding: 4px 8px;
                border-bottom: 1px solid #141417;
            }
            QHeaderView::section {
                background-color: #121214;
                color: #71717a;
                font-weight: 700;
                font-size: 11px;
                text-transform: uppercase;
                letter-spacing: 0.5px;
                padding: 8px 10px;
                border: none;
                border-bottom: 1px solid #27272a;
            }
            QScrollBar:vertical {
                border: none;
                background: #09090b;
                width: 8px;
            }
            QScrollBar::handle:vertical {
                background: #27272a;
                border-radius: 4px;
                min-height: 20px;
            }
            QScrollBar::handle:vertical:hover {
                background: #3f3f46;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
                height: 0px;
            }
            QSplitter::handle {
                background-color: #000000;
            }
        """)

    # =================================================================
    # HOTSPOT WI-FI
    # =================================================================

    def set_hotspot_btn_idle(self):
        self.hotspot_btn.setText("📶 Hotspot")
        self.hotspot_btn.setStyleSheet("""
            QPushButton {
                background-color: #18181b;
                color: #ffffff;
                border: 1px solid #27272a;
                padding: 5px 8px;
                border-radius: 8px;
                font-weight: 600;
                font-size: 12px;
            }
            QPushButton:hover { background-color: #27272a; }
        """)

    def set_hotspot_btn_active(self):
        self.hotspot_btn.setText("⏹ Wyłącz Hotspot")
        self.hotspot_btn.setStyleSheet("""
            QPushButton {
                background-color: #ef4444;
                color: #ffffff;
                border: none;
                padding: 5px 8px;
                border-radius: 8px;
                font-weight: 700;
                font-size: 12px;
            }
            QPushButton:hover { background-color: #dc2626; }
        """)

    def toggle_hotspot(self):
        if not self.hotspot_active:
            self.hotspot_btn.setEnabled(False)
            self.hotspot_btn.setText("Włączanie...")
            self.status_lbl.setText("Uruchamianie punktu dostępu Wi-Fi w laptopie...")
            self.hotspot_worker = HotspotWorker("start")
            self.hotspot_worker.finished.connect(self.on_hotspot_started)
            self.hotspot_worker.start()
        else:
            self.hotspot_btn.setEnabled(False)
            self.hotspot_btn.setText("Wyłączanie...")
            self.status_lbl.setText("Wyłączanie punktu dostępu...")
            self.hotspot_worker = HotspotWorker("stop")
            self.hotspot_worker.finished.connect(self.on_hotspot_stopped)
            self.hotspot_worker.start()

    def on_hotspot_started(self, data):
        self.hotspot_btn.setEnabled(True)
        if data.get("status") == "ok" and (data.get("RESULT") == "SUCCESS" or "SSID" in data):
            self.hotspot_active = True
            self.hotspot_started_by_us = True
            self.set_hotspot_btn_active()
            ssid = data.get("SSID", "LAN-Drop-Laptop")
            password = data.get("PASSWORD", "")
            self.status_lbl.setText(f"Hotspot aktywny: {ssid}. Wi-Fi uczelni nadal działa na laptopie.")
            dlg = HotspotDialog(ssid, password, self)
            dlg.exec()
        else:
            self.set_hotspot_btn_idle()
            err = data.get("error") or data.get("RESULT", "Nieznany błąd")
            QMessageBox.warning(self, "Hotspot", f"Nie udało się uruchomić hotspotu.\nSzczegóły: {err}")
            self.status_lbl.setText("Błąd uruchamiania hotspotu.")

    def on_hotspot_stopped(self, data):
        self.hotspot_btn.setEnabled(True)
        self.hotspot_active = False
        self.hotspot_started_by_us = False
        self.set_hotspot_btn_idle()
        self.status_lbl.setText("Hotspot laptopa został wyłączony.")

    # =================================================================
    # SZYBKI ZRZUT (QR KOD DLA PRZEGLĄDARKI TELEFONU)
    # =================================================================

    def show_web_dialog(self):
        url = f"http://{self.local_ip}:{self.server.port}"
        dlg = QDialog(self)
        dlg.setWindowTitle("Szybki zrzut - Telefon")
        dlg.setFixedSize(380, 480)
        dlg.setStyleSheet("background-color: #000000; color: #ffffff;")

        layout = QVBoxLayout(dlg)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(14)

        title = QLabel("SZYBKI ZRZUT")
        title.setStyleSheet("font-size: 16px; font-weight: 800; letter-spacing: 0.5px; color: #ffffff;")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        desc = QLabel("Skieruj aparat telefonu na kod QR, aby otworzyć wrzutnię w przeglądarce:")
        desc.setStyleSheet("font-size: 12px; color: #a1a1aa; text-align: center;")
        desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(desc)

        qr_lbl = QLabel()
        qr_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        try:
            qr = qrcode.QRCode(box_size=6, border=2)
            qr.add_data(url)
            qr.make(fit=True)
            img = qr.make_image(fill_color="black", back_color="white")
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            qimg = QImage.fromData(buf.getvalue())
            qr_lbl.setPixmap(QPixmap.fromImage(qimg))
        except Exception as e:
            qr_lbl.setText(f"[Błąd QR: {e}]")
        layout.addWidget(qr_lbl)

        url_card = QFrame()
        url_card.setStyleSheet("background-color: #09090b; border: 1px solid #27272a; border-radius: 8px; padding: 10px;")
        uc_layout = QVBoxLayout(url_card)
        url_lbl = QLabel(f"Adres: <b style='color:#10b981; font-family:monospace;'>{url}</b>")
        url_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        uc_layout.addWidget(url_lbl)
        layout.addWidget(url_card)

        btn = QPushButton("Gotowe")
        btn.setStyleSheet("background-color: #ffffff; color: #000000; padding: 10px 24px; border-radius: 8px; font-weight: 700; border: none;")
        btn.clicked.connect(dlg.accept)
        layout.addWidget(btn, alignment=Qt.AlignmentFlag.AlignCenter)

        dlg.exec()

    def on_web_file_received(self, save_path):
        fname = os.path.basename(save_path)
        QTimer.singleShot(0, lambda: self.status_lbl.setText(f"Otrzymano plik z telefonu: {fname} (zapisano w Downloads/LanDrop)"))

    def on_web_link_received(self, link_url):
        item = self.pool.add_link(link_url)
        if item:
            QTimer.singleShot(0, lambda: self.refresh_my_pool_ui())
            QTimer.singleShot(0, lambda: self.status_lbl.setText(f"Otrzymano link z telefonu: {link_url}"))
            self.discovery._send_beacon("beacon")

    def copy_web_url(self):
        url = f"http://{self.local_ip}:{self.server.port}"
        QApplication.clipboard().setText(url)
        self.status_lbl.setText(f"✓ Skopiowano link WWW do schowka: {url}")

    def prompt_connect_ip(self):
        ip, ok = QInputDialog.getText(
            self,
            "Ręczne łączenie z IP",
            "Wpisz adres IP drugiego komputera w Twojej sieci Wi-Fi:\n(np. 192.168.1.11 lub 192.168.1.11:50505)",
            QLineEdit.EchoMode.Normal,
            ""
        )
        if ok and ip.strip():
            self.connect_to_peer_ip(ip.strip())

    def connect_to_peer_ip(self, target_raw):
        target = target_raw.replace("http://", "").replace("https://", "").strip()
        if ":" in target:
            parts = target.split(":")
            target_ip = parts[0].strip()
            try:
                target_port = int(parts[1].strip().split("/")[0])
            except Exception:
                target_port = DEFAULT_HTTP_PORT
        else:
            target_ip = target.split("/")[0].strip()
            target_port = DEFAULT_HTTP_PORT

        self.status_lbl.setText(f"Łączenie z {target_ip}:{target_port}...")
        QApplication.processEvents()

        self.discovery.known_peer_ips.add(target_ip)
        self.discovery._send_beacon("beacon", target_ip=target_ip)

        threading.Thread(target=self._fetch_manual_ip_worker, args=(target_ip, target_port), daemon=True).start()

    def _fetch_manual_ip_worker(self, ip, port):
        last_err = None
        for attempt in range(2):
            try:
                req = urllib.request.Request(f"http://{ip}:{port}/api/pool?t={int(time.time()*1000)}")
                req.add_header("Cache-Control", "no-cache")
                req.add_header("Connection", "close")
                with urllib.request.urlopen(req, timeout=4.0) as resp:
                    data = json.loads(resp.read().decode('utf-8'))
                    pid = data.get("deviceId", ip)
                    if pid == self.device_id:
                        QTimer.singleShot(0, lambda: self.status_lbl.setText("Podano adres IP tego samego komputera."))
                        return

                    parsed_files = []
                    for f in data.get("files", []):
                        f_item = {
                            "id": f.get("id"),
                            "name": f.get("name"),
                            "size": f.get("size", 0),
                            "type": f.get("type", "file"),
                            "content": f.get("content"),
                            "file_count": f.get("file_count", 1)
                        }
                        if "version" in f:
                            f_item["version"] = f["version"]
                        parsed_files.append(f_item)

                    with self.discovery.lock:
                        normalized = self.discovery._normalize_peer_files(pid, parsed_files)
                        dev_name = data.get("deviceName", f"Komputer ({ip})")
                        plat = data.get("platform") or ("windows" if "(PC)" in dev_name else "manual_ip")
                        self.discovery.peers[pid] = {
                            "last_seen": time.time(),
                            "ip": ip,
                            "deviceName": dev_name,
                            "platform": plat,
                            "port": port,
                            "version": data.get("version", 1),
                            "app_version": data.get("app_version"),
                            "files": normalized
                        }
                        self.discovery._emit_if_changed()

                    dev_name = data.get("deviceName", ip)
                    file_cnt = len(parsed_files)
                    QTimer.singleShot(0, lambda: self.status_lbl.setText(f"✓ Połączono z {dev_name} ({ip}:{port})! Pula: {file_cnt} elementów."))
                    self.discovery._send_beacon("beacon", target_ip=ip)
                    return
            except Exception as e:
                last_err = e
                time.sleep(0.5)

        err_str = str(last_err)
        if "10054" in err_str:
            diag = "Połączenie zostało gwałtownie przerwane (WinError 10054).\n\nPrawdopodobna przyczyna:\n1. Program na drugim komputerze zrestartował się lub został zamknięty.\n2. Zapora sieciowa / program antywirusowy zablokował połączenie.\n3. Upewnij się, że na drugim komputerze program jest otwarty i spróbuj ponownie."
        else:
            diag = f"Szczegóły: {err_str}\n\nUpewnij się, że:\n1. Oba komputery są w tej samej sieci Wi-Fi.\n2. Program LAN Drop jest uruchomiony na drugim komputerze.\n3. Zapora Windows nie blokuje portu 50505."

        QTimer.singleShot(0, lambda: self.status_lbl.setText(f"Nie udało się połączyć z {ip}:{port}."))
        QTimer.singleShot(0, lambda: QMessageBox.warning(
            self,
            "Błąd połączenia",
            f"Nie udało się połączyć z adresem {ip}:{port}.\n\n{diag}"
        ))

    # =================================================================
    # OBSŁUGA TWOJEJ PULI (PLIKI I LINKI)
    # =================================================================

    def choose_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Wybierz pliki do udostępnienia")
        if files:
            self.add_files_to_pool(files)

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Wybierz folder do udostępnienia")
        if folder:
            self.add_folder_to_pool(folder)

    def prompt_add_link(self):
        url, ok = QInputDialog.getText(self, "Udostępnij link WWW", "Wklej adres URL do zawieszenia w puli:")
        if ok and url.strip():
            item = self.pool.add_link(url.strip())
            if item:
                self.refresh_my_pool_ui()
                self.status_lbl.setText(f"Dodano link do puli: {url.strip()}")
                self.discovery._send_beacon("beacon")

    def add_files_to_pool(self, paths):
        added = self.pool.add_files(paths)
        if added:
            self.refresh_my_pool_ui()
            self.status_lbl.setText(f"Dodano {len(added)} plik(ów) do Twojej puli.")
            self.discovery._send_beacon("beacon")

    def add_folder_to_pool(self, folder_path):
        item = self.pool.add_folder(folder_path)
        if item:
            self.refresh_my_pool_ui()
            self.status_lbl.setText(f"Dodano folder '{item.name}' ({item.file_count} plików, {format_size(item.size)}) do Twojej puli.")
            self.discovery._send_beacon("beacon")

    def add_paths_to_pool(self, paths):
        added_files = []
        added_folders = 0
        for p in paths:
            if os.path.isdir(p):
                it = self.pool.add_folder(p)
                if it:
                    added_folders += 1
            elif os.path.isfile(p):
                added_files.append(p)
        if added_files:
            self.pool.add_files(added_files)
        if added_files or added_folders:
            self.refresh_my_pool_ui()
            self.status_lbl.setText(f"Dodano do puli: {len(added_files)} plików, {added_folders} folderów.")
            self.discovery._send_beacon("beacon")

    def share_update_to_pool(self):
        # 1. Sprawdź czy aktualizacja tej wersji jest już wystawiona w naszej puli
        if any(it.type == "update" and parse_version(it.version) >= parse_version(APP_VERSION) for it in self.pool.files.values()):
            self.status_lbl.setText(f"✓ Posiadasz najnowszą wersję (v{APP_VERSION}), która jest już wystawiona w puli.")
            QMessageBox.information(
                self,
                "Aktualna wersja",
                f"Program jest już w najnowszej wersji (v{APP_VERSION}), a paczka aktualizacyjna znajduje się w sieci.\n\nŻadna nowsza aktualizacja nie jest wymagana."
            )
            return

        # 2. Sprawdź połączone urządzenia w sieci
        peers = self.discovery.peers
        if peers:
            known_peer_versions = []
            for p in peers.values():
                p_name = p.get("deviceName", "Drugi komputer")
                p_ver = None
                for f in p.get("files", []):
                    if f.get("version"):
                        p_ver = f.get("version")
                        break
                if p_ver:
                    known_peer_versions.append((p_name, p_ver))

            if known_peer_versions and all(parse_version(pv) >= parse_version(APP_VERSION) for _, pv in known_peer_versions):
                peer_desc = ", ".join(f"{pn} (v{pv})" for pn, pv in known_peer_versions)
                reply = QMessageBox.question(
                    self,
                    "Program jest aktualny",
                    f"Wszystkie komputery w sieci ({peer_desc}) posiadają już najnowszą wersję v{APP_VERSION}.\n\nCzy chcesz mimo to wystawić paczkę aktualizacyjną?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No
                )
                if reply != QMessageBox.StandardButton.Yes:
                    self.status_lbl.setText(f"✓ Program jest w najnowszej wersji (v{APP_VERSION}). Wszystkie komputery są zaktualizowane.")
                    return

        cur_script = os.path.abspath(__file__)
        win_dir = os.path.dirname(cur_script)
        project_root = os.path.dirname(win_dir) if os.path.basename(win_dir).lower() == "windows" else win_dir
        if not os.path.exists(project_root):
            project_root = r"C:\Lan drop pool"

        update_zip_path = os.path.join(project_root, "landrop_update.zip")

        try:
            self.status_lbl.setText("Pakowanie aktualizacji LAN Drop...")
            QApplication.processEvents()

            with zipfile.ZipFile(update_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for root, dirs, files in os.walk(project_root):
                    if ".git" in root or "__pycache__" in root or ".venv" in root:
                        continue
                    for f in files:
                        if f == "landrop_update.zip" or f.endswith(".tmp") or f.endswith(".pyc"):
                            continue
                        full_p = os.path.join(root, f)
                        rel_p = os.path.relpath(full_p, project_root)
                        zf.write(full_p, arcname=rel_p)

            item = self.pool.add_update(update_zip_path, version=APP_VERSION)
            self.refresh_my_pool_ui()
            self.status_lbl.setText(f"🚀 Wystawiono aktualizację v{APP_VERSION} ({format_size(item.size)})! Drugi komputer wykryje ją natychmiast.")
            self.discovery._send_beacon("beacon")
            QMessageBox.information(
                self,
                "Aktualizacja wystawiona",
                f"Paczka aktualizacyjna LAN Drop (v{APP_VERSION}) została wystawiona w sieci!\n\nNa drugim komputerze natychmiast pojawi się przycisk '⚡ WGRAJ AKTUALIZACJĘ I ZRESTARTUJ'."
            )
        except Exception as e:
            self.status_lbl.setText(f"Błąd tworzenia aktualizacji: {e}")
            QMessageBox.critical(self, "Błąd", f"Nie udało się wystawić aktualizacji:\n{e}")

    def install_update(self, item, force=False):
        f = item["file"]
        dev_name = item.get("deviceName", "drugiego komputera")
        ver = f.get("version")
        if not ver:
            m = re.search(r"v?([0-9]+\.[0-9]+(?:\.[0-9]+)?)", f.get("name", ""))
            ver = m.group(1) if m else APP_VERSION

        cur_script = os.path.abspath(__file__)
        win_dir = os.path.dirname(cur_script)
        project_root = os.path.dirname(win_dir) if os.path.basename(win_dir).lower() == "windows" else win_dir

        if force:
            prompt_msg = f"Posiadasz już wersję v{APP_VERSION}.\n\nCzy chcesz mimo to wgrać paczkę z {dev_name} ponownie, aby naprawić lub odświeżyć pliki programu?"
        else:
            prompt_msg = f"Czy chcesz pobrać i zainstalować aktualizację ({ver}) z {dev_name}?\n\nProgram automatycznie podmieni pliki w folderze:\n{project_root}\ni zrestartuje aplikację."

        reply = QMessageBox.question(
            self,
            "Wgrać aktualizację?",
            prompt_msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self.status_lbl.setText("Pobieranie aktualizacji z sieci...")
        self.apply_update_btn.setEnabled(False)
        self.apply_update_btn.setText("Pobieranie aktualizacji...")

        worker = UpdateWorker(f["id"], f["size"], item["ip"], item["port"], target_dir=project_root)

        def on_update_prog(done, total, speed):
            pct = int((done / total) * 100) if total > 0 else 0
            self.status_lbl.setText(f"Pobieranie aktualizacji: {pct}% ({speed:.1f} MB/s)...")
            self.apply_update_btn.setText(f"Pobieranie {pct}%...")

        def on_update_finish(bat_path):
            self.status_lbl.setText("Aktualizacja pobrana. Restartowanie programu...")
            self.apply_update_btn.setText("Restartowanie...")
            try:
                self.stop_hotspot_sync()
            except Exception:
                pass

            pid = str(os.getpid())
            try:
                subprocess.Popen(
                    f'cmd.exe /c start "Aktualizacja LAN Drop" "{bat_path}" {pid}',
                    shell=True,
                    creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                )
            except Exception:
                subprocess.Popen(["cmd.exe", "/c", bat_path, pid])

            QApplication.quit()
            sys.exit(0)

        def on_update_fail(err):
            self.status_lbl.setText(f"Błąd aktualizacji: {err}")
            self.apply_update_btn.setEnabled(True)
            self.apply_update_btn.setText("⚡ WGRAJ AKTUALIZACJĘ I ZRESTARTUJ")
            QMessageBox.critical(self, "Błąd aktualizacji", f"Nie udało się wgrać aktualizacji:\n{err}")

        worker.progress.connect(on_update_prog)
        worker.finished.connect(on_update_finish)
        worker.failed.connect(on_update_fail)
        self.active_update_worker = worker
        worker.start()

    def remove_from_my_pool(self, file_id):
        if self.pool.remove_file(file_id):
            self.refresh_my_pool_ui()
            self.status_lbl.setText("Usunięto element z Twojej puli.")
            self.discovery._send_beacon("beacon")

    def clear_my_pool(self):
        if self.pool.count() == 0:
            return
        self.pool.clear()
        self.refresh_my_pool_ui()
        self.status_lbl.setText("Twoja pula została wyczyszczona.")
        self.discovery._send_beacon("beacon")

    def refresh_my_pool_ui(self):
        files = self.pool.get_list()
        self.my_table.setRowCount(len(files))

        for row, f in enumerate(files):
            ftype = f.get("type", "file")
            is_link = ftype == "link"
            is_folder = ftype == "folder"
            is_update = ftype == "update"

            if is_link:
                prefix = "🔗 "
                size_text = "Link WWW"
            elif is_folder:
                prefix = "📁 "
                size_text = f"{format_size(f['size'])} ({f.get('file_count', 0)} pl.)"
            elif is_update:
                prefix = "🚀 [AKTUALIZACJA] "
                size_text = f"{format_size(f['size'])} (v{f.get('version', '')})"
            else:
                prefix = "📄 "
                size_text = format_size(f["size"])

            name_item = QTableWidgetItem(prefix + f["name"])
            name_item.setToolTip(f["name"])
            self.my_table.setItem(row, 0, name_item)

            size_item = QTableWidgetItem(size_text)
            size_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.my_table.setItem(row, 1, size_item)

            del_btn = QPushButton("✕")
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setToolTip("Usuń z puli")
            del_btn.setStyleSheet("""
                QPushButton {
                    background-color: transparent;
                    color: #71717a;
                    padding: 4px 8px;
                    border: none;
                    font-weight: bold;
                    font-size: 13px;
                }
                QPushButton:hover { color: #ef4444; }
            """)
            del_btn.clicked.connect(lambda _, fid=f["id"]: self.remove_from_my_pool(fid))
            self._clear_and_set_cell_widget(self.my_table, row, 2, del_btn)

        folders_count = sum(1 for f in files if f.get("type") == "folder")
        updates_count = sum(1 for f in files if f.get("type") == "update")
        links_count = sum(1 for f in files if f.get("type") == "link")
        files_count = len(files) - folders_count - updates_count - links_count

        parts = []
        if files_count > 0:
            parts.append(f"{files_count} plik(ów)")
        if folders_count > 0:
            parts.append(f"{folders_count} folder(ów)")
        if links_count > 0:
            parts.append(f"{links_count} link(ów)")
        if updates_count > 0:
            parts.append(f"{updates_count} aktualizacja")

        summary_str = "W puli: " + (", ".join(parts) if parts else "0 elementów")
        summary_str += f" ({format_size(self.pool.total_size())})"
        self.my_summary_lbl.setText(summary_str)

    # =================================================================
    # ELEMENTY W SIECI (Z TELEFONU / INNYCH KOMPUTERÓW)
    # =================================================================

    def on_peers_updated(self, peers):
        self.peers_badge.setText(f"Urządzenia: {len(peers)}")

        # Stale kolejności urządzeń i plików: dzięki temu elementy nigdy nie przeskakują między sobą
        for pid in peers:
            if pid not in self._peer_first_seen:
                self._seen_seq_counter += 1
                self._peer_first_seen[pid] = self._seen_seq_counter

        ordered_pids = sorted(peers.keys(), key=lambda pid: self._peer_first_seen.get(pid, 0))

        all_remote_files = []
        update_item_found = None

        for pid in ordered_pids:
            peer = peers[pid]
            device_name = peer.get("deviceName", "Nieznane")
            ip = peer.get("ip")
            port = peer.get("port")
            raw_files = peer.get("files", [])
            for f in raw_files:
                fkey = (pid, f.get("id") or f.get("name"))
                if fkey not in self._item_first_seen:
                    self._seen_seq_counter += 1
                    self._item_first_seen[fkey] = self._seen_seq_counter

            sorted_files = sorted(
                raw_files,
                key=lambda f: self._item_first_seen.get((pid, f.get("id") or f.get("name")), 0)
            )

            for f in sorted_files:
                item_data = {
                    "deviceId": pid,
                    "deviceName": device_name,
                    "ip": ip,
                    "port": port,
                    "file": f
                }
                all_remote_files.append(item_data)
                if (f.get("type") == "update" or "landrop_update" in f.get("name", "").lower()) and not update_item_found:
                    update_item_found = item_data

        if update_item_found:
            upd_ver = update_item_found["file"].get("version")
            if not upd_ver:
                m = re.search(r"v?([0-9]+\.[0-9]+(?:\.[0-9]+)?)", update_item_found["file"].get("name", ""))
                upd_ver = m.group(1) if m else APP_VERSION
            upd_dev = update_item_found["deviceName"]

            if parse_version(upd_ver) > parse_version(APP_VERSION):
                self.update_banner_lbl.setText(f"⚡ WYKRYTO NOWSZĄ AKTUALIZACJĘ: LAN Drop v{upd_ver} (Twoja wersja: v{APP_VERSION}, z {upd_dev})")
                try:
                    self.apply_update_btn.clicked.disconnect()
                except Exception:
                    pass
                self.apply_update_btn.clicked.connect(lambda _, item=update_item_found: self.install_update(item))
                self.apply_update_btn.setEnabled(True)
                self.apply_update_btn.setText(f"⚡ WGRAJ AKTUALIZACJĘ (v{upd_ver}) I ZRESTARTUJ")
                self.update_banner.setVisible(True)
            else:
                self.update_banner.setVisible(False)
        else:
            self.update_banner.setVisible(False)

        self.net_count_lbl.setText(f"{len(all_remote_files)} elementów")
        self._remote_row_items = all_remote_files

        new_struct = tuple(
            (
                it["deviceId"],
                it["deviceName"],
                it["ip"],
                it["port"],
                it["file"].get("id"),
                it["file"].get("name"),
                it["file"].get("size", 0),
                it["file"].get("type", "file"),
                it["file"].get("content"),
                it["file"].get("file_count", 1),
                it["file"].get("version"),
            )
            for it in all_remote_files
        )

        # Jeśli lista plików nie uległa zmianie, nie przebudowujemy wierszy ani checkboxów!
        if new_struct == self._last_net_struct:
            self._update_selection_buttons()
            return

        self._last_net_struct = new_struct
        v_scroll = self.net_table.verticalScrollBar().value()

        self.net_table.setUpdatesEnabled(False)
        try:
            self.net_table.setRowCount(len(all_remote_files))
            self.row_checkboxes.clear()

            for row, item in enumerate(all_remote_files):
                f = item["file"]
                fid = f["id"]
                ftype = f.get("type", "file")
                is_link = ftype == "link"
                is_folder = ftype == "folder"
                is_update = ftype == "update" or "landrop_update" in f.get("name", "").lower()

                # Kolumna 0: Checkbox (wygodna komórka bez gubienia kliknięć)
                cb = QCheckBox()
                cb.setStyleSheet("""
                    QCheckBox { background: transparent; border: none; }
                    QCheckBox::indicator {
                        width: 18px;
                        height: 18px;
                        border: 1px solid #3f3f46;
                        border-radius: 5px;
                        background: #18181b;
                    }
                    QCheckBox::indicator:hover {
                        border-color: #10b981;
                    }
                    QCheckBox::indicator:checked {
                        background-color: #10b981;
                        border-color: #10b981;
                    }
                """)
                if is_link or is_update:
                    cb.setEnabled(False)
                    cb.setVisible(False)
                else:
                    cb.blockSignals(True)
                    cb.setChecked(fid in self.checked_file_ids)
                    cb.blockSignals(False)
                    cb.toggled.connect(lambda checked, file_id=fid: self._on_checkbox_toggled(file_id, checked))
                    self.row_checkboxes.append((cb, item))

                chk_cell = CheckboxCell(cb)
                self._clear_and_set_cell_widget(self.net_table, row, 0, chk_cell)

                # Kolumna 1: Urządzenie
                dev_item = QTableWidgetItem(item["deviceName"])
                dev_item.setToolTip(f"{item['deviceName']} ({item['ip']}:{item['port']})")
                self.net_table.setItem(row, 1, dev_item)

                # Kolumna 2: Nazwa
                if is_link:
                    prefix = "🔗 "
                elif is_folder:
                    prefix = "📁 "
                elif is_update:
                    prefix = "🚀 [AKTUALIZACJA] "
                else:
                    prefix = "📄 "
                name_item = QTableWidgetItem(prefix + f["name"])
                name_item.setToolTip(f["name"])
                self.net_table.setItem(row, 2, name_item)

                # Kolumna 3: Rozmiar
                if is_link:
                    size_text = "Link WWW"
                elif is_folder:
                    size_text = f"{format_size(f['size'])} ({f.get('file_count', 0)} pl.)"
                elif is_update:
                    size_text = f"{format_size(f['size'])} (v{f.get('version', '')})"
                else:
                    size_text = format_size(f["size"])
                size_item = QTableWidgetItem(size_text)
                size_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.net_table.setItem(row, 3, size_item)

                # Kolumna 4: Akcja
                self._set_net_action_widget(row, item)
        finally:
            self.net_table.setUpdatesEnabled(True)
            self.net_table.verticalScrollBar().setValue(v_scroll)

        self._update_selection_buttons()

    def _clear_and_set_cell_widget(self, table, row, col, widget):
        old = table.cellWidget(row, col)
        if old is not None:
            table.removeCellWidget(row, col)
            old.hide()
            old.setParent(None)
            old.deleteLater()
        table.setCellWidget(row, col, widget)

    def _set_net_action_widget(self, row, item):
        f = item["file"]
        fid = f["id"]
        ftype = f.get("type", "file")
        is_link = ftype == "link"
        is_folder = ftype == "folder"
        is_update = ftype == "update" or "landrop_update" in f.get("name", "").lower()
        link_url = f.get("content") or f.get("name")

        act_box = QWidget()
        act_box.setStyleSheet("background: transparent; border: none;")
        act_lay = QHBoxLayout(act_box)
        act_lay.setContentsMargins(4, 3, 4, 3)
        act_lay.setSpacing(4)
        act_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        if is_link:
            open_btn = QPushButton("Otwórz")
            open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            open_btn.setStyleSheet("""
                QPushButton {
                    background-color: #ffffff;
                    color: #000000;
                    font-weight: 700;
                    padding: 4px 8px;
                    border-radius: 6px;
                    border: none;
                    font-size: 11px;
                }
                QPushButton:hover { background-color: #e4e4e7; }
            """)
            open_btn.clicked.connect(lambda _, u=link_url: self.open_link(u))

            copy_btn = QPushButton("📋")
            copy_btn.setToolTip("Kopiuj link do schowka")
            copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            copy_btn.setStyleSheet("""
                QPushButton {
                    background-color: #18181b;
                    color: #ffffff;
                    padding: 4px 6px;
                    border-radius: 6px;
                    border: 1px solid #27272a;
                    font-size: 11px;
                }
                QPushButton:hover { background-color: #27272a; }
            """)
            copy_btn.clicked.connect(lambda _, u=link_url: self.copy_link(u))

            act_lay.addWidget(open_btn)
            act_lay.addWidget(copy_btn)
            self._clear_and_set_cell_widget(self.net_table, row, 4, act_box)
            return

        if is_update:
            upd_ver = f.get("version")
            if not upd_ver:
                m = re.search(r"v?([0-9]+\.[0-9]+(?:\.[0-9]+)?)", f.get("name", ""))
                upd_ver = m.group(1) if m else APP_VERSION

            if parse_version(upd_ver) > parse_version(APP_VERSION):
                upd_btn = QPushButton(f"⚡ Wgraj v{upd_ver}")
                upd_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                upd_btn.setStyleSheet("""
                    QPushButton {
                        background-color: #10b981;
                        color: #000000;
                        font-weight: 800;
                        padding: 4px 8px;
                        border-radius: 6px;
                        border: none;
                        font-size: 11px;
                    }
                    QPushButton:hover { background-color: #34d399; }
                """)
                upd_btn.clicked.connect(lambda _, it=item: self.install_update(it))
            else:
                upd_btn = QPushButton(f"✓ v{APP_VERSION}")
                upd_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                upd_btn.setToolTip("Posiadasz tę wersję. Kliknij, aby wgrać ponownie.")
                upd_btn.setStyleSheet("""
                    QPushButton {
                        background-color: #18181b;
                        color: #a1a1aa;
                        font-weight: 600;
                        padding: 4px 8px;
                        border-radius: 6px;
                        border: 1px solid #27272a;
                        font-size: 11px;
                    }
                    QPushButton:hover { background-color: #27272a; color: #10b981; border-color: #10b981; }
                """)
                upd_btn.clicked.connect(lambda _, it=item: self.install_update(it, force=True))
            act_lay.addWidget(upd_btn)
            self._clear_and_set_cell_widget(self.net_table, row, 4, act_box)
            return

        tr = self.transfers.get(fid)
        if tr and tr["status"] == "queued":
            q_lbl = QLabel("⏳ W kolejce")
            q_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            q_lbl.setStyleSheet("color: #a1a1aa; font-weight: 700; font-size: 11px; background: transparent; border: none;")
            act_lay.addWidget(q_lbl)
            self._clear_and_set_cell_widget(self.net_table, row, 4, act_box)
        elif tr and tr["status"] == "downloading":
            pct = int((tr["done"] / tr["total"]) * 100) if tr["total"] > 0 else 0
            dl_lbl = QLabel(f"⬇ {pct}%")
            dl_lbl.setObjectName("PctLabel")
            dl_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            dl_lbl.setStyleSheet("color: #10b981; font-weight: 800; font-size: 12px; font-family: monospace; background: transparent; border: none;")
            act_lay.addWidget(dl_lbl)
            self._clear_and_set_cell_widget(self.net_table, row, 4, act_box)
        elif tr and tr["status"] == "done":
            done_btn = QPushButton("✓ Pobrano")
            done_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            done_btn.setToolTip("Plik został pobrany. Kliknij, aby pobrać ponownie.")
            done_btn.setStyleSheet("""
                QPushButton {
                    background-color: #064e3b;
                    color: #34d399;
                    font-weight: 700;
                    padding: 4px 10px;
                    border-radius: 6px;
                    border: 1px solid #10b981;
                    font-size: 11px;
                }
                QPushButton:hover { background-color: #10b981; color: #000000; }
            """)
            done_btn.clicked.connect(lambda _, it=item: self.start_download(it, force_requeue=True))
            act_lay.addWidget(done_btn)
            self._clear_and_set_cell_widget(self.net_table, row, 4, act_box)
        elif tr and tr["status"] == "error":
            retry_btn = QPushButton("⚠ Ponów")
            retry_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            retry_btn.setToolTip(f"Błąd: {tr.get('err', '')}\nKliknij, aby spróbować ponownie.")
            retry_btn.setStyleSheet("""
                QPushButton {
                    background-color: #450a0a;
                    color: #f87171;
                    font-weight: 700;
                    padding: 4px 10px;
                    border-radius: 6px;
                    border: 1px solid #ef4444;
                    font-size: 11px;
                }
                QPushButton:hover { background-color: #ef4444; color: #ffffff; }
            """)
            retry_btn.clicked.connect(lambda _, it=item: self.start_download(it, force_requeue=True))
            act_lay.addWidget(retry_btn)
            self._clear_and_set_cell_widget(self.net_table, row, 4, act_box)
        else:
            btn_label = "⬇ Folder" if is_folder else "⬇ Pobierz"
            dl_btn = QPushButton(btn_label)
            dl_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            dl_btn.setStyleSheet("""
                QPushButton {
                    background-color: #ffffff;
                    color: #000000;
                    font-weight: 700;
                    padding: 4px 10px;
                    border-radius: 6px;
                    border: none;
                    font-size: 11px;
                }
                QPushButton:hover { background-color: #e4e4e7; }
            """)
            dl_btn.clicked.connect(lambda _, it=item: self.start_download(it, force_requeue=True))
            act_lay.addWidget(dl_btn)
            self._clear_and_set_cell_widget(self.net_table, row, 4, act_box)

    def _update_net_action_cell_for_id(self, file_id):
        for row, item in enumerate(self._remote_row_items):
            if item["file"].get("id") == file_id:
                self._set_net_action_widget(row, item)

    def _on_checkbox_toggled(self, file_id, checked):
        if checked:
            self.checked_file_ids.add(file_id)
        else:
            self.checked_file_ids.discard(file_id)
        self._update_selection_buttons()

    def _update_selection_buttons(self):
        downloadable = [
            (cb, item) for cb, item in self.row_checkboxes
            if item["file"].get("type") not in ("link", "update")
        ]
        total_dl = len(downloadable)
        checked_cnt = sum(1 for cb, _ in downloadable if cb.isChecked())

        if total_dl > 0 and checked_cnt == total_dl:
            self.select_all_btn.setText("☐ Odznacz wszystko")
        else:
            self.select_all_btn.setText("☑ Zaznacz wszystko")

        self.dl_selected_btn.setText(f"⬇ Zaznaczone ({checked_cnt})")
        if checked_cnt > 0:
            self.dl_selected_btn.setStyleSheet("""
                QPushButton {
                    background-color: #064e3b;
                    color: #34d399;
                    font-weight: 700;
                    font-size: 11px;
                    padding: 6px 10px;
                    border-radius: 6px;
                    border: 1px solid #10b981;
                }
                QPushButton:hover { background-color: #10b981; color: #000000; }
            """)
        else:
            self.dl_selected_btn.setStyleSheet("""
                QPushButton {
                    background-color: #18181b;
                    color: #71717a;
                    font-weight: 700;
                    font-size: 11px;
                    padding: 6px 10px;
                    border-radius: 6px;
                    border: 1px solid #27272a;
                }
                QPushButton:hover { background-color: #27272a; border-color: #10b981; color: #10b981; }
            """)

        self.dl_all_btn.setText(f"⬇ Pobierz wszystkie ({total_dl})" if total_dl > 0 else "⬇ Pobierz wszystkie")

    def toggle_select_all(self):
        downloadable_cbs = [
            (cb, item) for cb, item in self.row_checkboxes
            if item["file"].get("type") not in ("link", "update")
        ]
        if not downloadable_cbs:
            self.status_lbl.setText("Brak plików ani folderów do zaznaczenia w sieci.")
            return

        all_checked = all(cb.isChecked() for cb, _ in downloadable_cbs)
        new_state = not all_checked
        for cb, item in downloadable_cbs:
            fid = item["file"]["id"]
            cb.blockSignals(True)
            cb.setChecked(new_state)
            cb.blockSignals(False)
            if new_state:
                self.checked_file_ids.add(fid)
            else:
                self.checked_file_ids.discard(fid)

        self._update_selection_buttons()
        if new_state:
            self.status_lbl.setText(f"Zaznaczono wszystkie elementy ({len(downloadable_cbs)}). Kliknij 'Zaznaczone'.")
        else:
            self.status_lbl.setText("Odznaczono wszystkie elementy.")

    def download_selected(self):
        selected_items = [
            item for cb, item in self.row_checkboxes
            if cb.isChecked() and item["file"].get("type") not in ("link", "update")
        ]
        if not selected_items:
            QMessageBox.information(self, "Pobieranie", "Zaznacz pliki lub foldery, które chcesz pobrać, lub kliknij 'Pobierz wszystkie'.")
            return
        self.download_batch(selected_items)

    def download_all(self):
        all_items = [
            item for _, item in self.row_checkboxes
            if item["file"].get("type") not in ("link", "update")
        ]
        if not all_items:
            QMessageBox.information(self, "Pobieranie", "Brak plików lub folderów w sieci do pobrania.")
            return
        self.download_batch(all_items)

    def download_batch(self, items):
        to_queue = []
        already_done = []
        for it in items:
            fid = it["file"]["id"]
            tr = self.transfers.get(fid)
            if tr and tr["status"] in ("queued", "downloading"):
                continue
            if tr and tr["status"] == "done":
                already_done.append(it)
            else:
                to_queue.append(it)

        force_done = False
        if not to_queue and already_done:
            reply = QMessageBox.question(
                self,
                "Pliki już pobrane",
                f"Wszystkie wybrane elementy ({len(already_done)}) zostały już pobrane w tej sesji.\n\nCzy chcesz pobrać je ponownie?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )
            if reply == QMessageBox.StandardButton.Yes:
                to_queue = already_done
                force_done = True
            else:
                return

        if not to_queue:
            self.status_lbl.setText("Wszystkie wybrane elementy są już aktualnie pobierane.")
            return

        for it in to_queue:
            self._enqueue_download(it, force_requeue=force_done or True)

        self._process_download_queue()
        self.status_lbl.setText(f"Zakolejkowano {len(to_queue)} plik(ów) do pobrania do folderu Pobrane/LanDrop.")

    def open_link(self, url):
        target = url
        if not target.startswith("http://") and not target.startswith("https://"):
            target = "https://" + target
        try:
            webbrowser.open(target)
            self.status_lbl.setText(f"Otwarto w przeglądarce: {target}")
        except Exception as e:
            QMessageBox.warning(self, "Błąd", f"Nie można otworzyć linku: {e}")

    def copy_link(self, url):
        QApplication.clipboard().setText(url)
        self.status_lbl.setText(f"Skopiowano link do schowka: {url}")

    def start_download(self, item, force_requeue=False):
        self._enqueue_download(item, force_requeue=force_requeue)
        self._process_download_queue()

    def _enqueue_download(self, item, force_requeue=False):
        f = item["file"]
        fid = f["id"]
        fname = f["name"]
        fsize = max(0, int(f.get("size", 0) or 0))
        ftype = f.get("type", "file")

        existing = self.transfers.get(fid)
        if existing:
            if existing["status"] in ("queued", "downloading"):
                return
            if not force_requeue and existing["status"] == "done":
                return
            # Resetujemy istniejącą kartę transferu przy ponownym pobraniu
            old_card = existing.get("card")
            if old_card:
                self.transfers_box.removeWidget(old_card)
                old_card.deleteLater()
            del self.transfers[fid]

        if not self.transfers_panel.isVisible():
            self.transfers_panel.setVisible(True)
            if not self._splitter_initialized:
                total_h = max(360, self.right_splitter.height())
                top_h = max(170, int(total_h * 0.58))
                bot_h = max(165, total_h - top_h)
                self.right_splitter.setSizes([top_h, bot_h])
                self._splitter_initialized = True

        card = QFrame()
        card.setObjectName("TransferCard")
        card.setFixedHeight(56)
        card.setStyleSheet("""
            #TransferCard {
                background-color: #0e0e11;
                border: 1px solid #27272a;
                border-radius: 8px;
            }
        """)
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(10, 7, 10, 7)
        c_lay.setSpacing(5)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        prefix = "📁 " if ftype == "folder" else "📄 "
        info_lbl = ElidedLabel(f"{prefix}{fname}")
        info_lbl.setToolTip(f"{fname} (z {item['deviceName']})")
        info_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #ffffff; background: transparent; border: none;")

        state_lbl = QLabel("⏳ W kolejce...")
        state_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        state_lbl.setStyleSheet("font-size: 11px; font-weight: 600; color: #a1a1aa; font-family: monospace; background: transparent; border: none;")
        state_lbl.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

        top_row.addWidget(info_lbl, 1)
        top_row.addWidget(state_lbl)

        pbar = QProgressBar()
        pbar.setRange(0, 100)
        pbar.setValue(0)
        pbar.setTextVisible(False)
        pbar.setFixedHeight(9)
        pbar.setStyleSheet("""
            QProgressBar {
                border: none;
                border-radius: 4px;
                background-color: #18181b;
            }
            QProgressBar::chunk {
                background-color: #10b981;
                border-radius: 4px;
            }
        """)

        c_lay.addLayout(top_row)
        c_lay.addWidget(pbar)
        self.transfers_box.addWidget(card)

        self.transfers[fid] = {
            "item": item,
            "worker": None,
            "status": "queued",
            "done": 0,
            "total": fsize,
            "speed": 0.0,
            "save_path": None,
            "err": None,
            "card": card,
            "info_lbl": info_lbl,
            "state_lbl": state_lbl,
            "pbar": pbar,
        }
        if not any(q_it["file"]["id"] == fid for q_it in self.download_queue):
            self.download_queue.append(item)

        self._update_net_action_cell_for_id(fid)
        self._update_batch_summary()

    def _process_download_queue(self):
        while len(self.active_downloads) < MAX_CONCURRENT_DOWNLOADS and self.download_queue:
            item = self.download_queue.pop(0)
            fid = item["file"]["id"]
            if fid not in self.transfers or fid in self.active_downloads:
                continue
            self._launch_download_worker(item)

    def _launch_download_worker(self, item):
        f = item["file"]
        fid = f["id"]
        fname = f["name"]
        fsize = max(0, int(f.get("size", 0) or 0))
        ftype = f.get("type", "file")
        ip = item["ip"]
        port = item["port"]

        tr = self.transfers.get(fid)
        if not tr:
            return

        worker = DownloadWorker(fid, fname, fsize, ip, port, item_type=ftype)
        tr["worker"] = worker
        tr["status"] = "downloading"
        tr["state_lbl"].setText("Łączenie...")
        tr["state_lbl"].setStyleSheet("font-size: 11px; font-weight: 700; color: #10b981; font-family: monospace; background: transparent; border: none;")
        self.active_downloads[fid] = worker
        self._update_net_action_cell_for_id(fid)
        self._update_batch_summary()

        def on_prog(file_id, done, total, speed_mbps):
            t = self.transfers.get(file_id)
            if not t:
                return
            t["done"] = done
            if total > 0:
                t["total"] = total
            t["speed"] = speed_mbps
            eff_total = t["total"] if t["total"] > 0 else done
            pct = int((done / eff_total) * 100) if eff_total > 0 else 0
            t["pbar"].setValue(min(100, pct))
            t["state_lbl"].setText(f"{format_size(done)} / {format_size(eff_total)} • {speed_mbps:.1f} MB/s ({pct}%)")

            # Aktualizacja procentu bezpośrednio w tabeli co krok
            for row, r_item in enumerate(self._remote_row_items):
                if r_item["file"].get("id") == file_id:
                    w = self.net_table.cellWidget(row, 4)
                    if w:
                        pct_lbl = w.findChild(QLabel, "PctLabel")
                        if pct_lbl:
                            pct_lbl.setText(f"⬇ {pct}%")
                    break

            self._update_batch_summary()

        def on_finish(file_id, save_path):
            t = self.transfers.get(file_id)
            if t:
                t["status"] = "done"
                if t["total"] <= 0 and os.path.isfile(save_path):
                    try:
                        t["total"] = os.path.getsize(save_path)
                    except Exception:
                        pass
                t["done"] = max(t["done"], t["total"])
                t["speed"] = 0.0
                t["save_path"] = save_path
                t["pbar"].setValue(100)
                t["state_lbl"].setText(f"✓ Pobrano ({format_size(t['done'])})")
                t["state_lbl"].setStyleSheet("font-size: 11px; font-weight: 700; color: #10b981; font-family: monospace; background: transparent; border: none;")

            if file_id in self.active_downloads:
                del self.active_downloads[file_id]

            self._update_net_action_cell_for_id(file_id)
            self._process_download_queue()
            self._update_batch_summary()

            if not self.active_downloads and not self.download_queue:
                done_cnt = sum(1 for x in self.transfers.values() if x["status"] == "done")
                self.status_lbl.setText(f"✓ Zakończono pobieranie ({done_cnt} elementów) do Pobrane/LanDrop!")
            else:
                self.status_lbl.setText(f"✓ Pobrano: {fname}")

        def on_fail(file_id, err):
            t = self.transfers.get(file_id)
            if t:
                t["status"] = "error"
                t["speed"] = 0.0
                t["err"] = err
                t["state_lbl"].setText(f"✕ Błąd: {err[:40]}")
                t["state_lbl"].setToolTip(str(err))
                t["state_lbl"].setStyleSheet("font-size: 11px; font-weight: 700; color: #ef4444; font-family: monospace; background: transparent; border: none;")
                t["pbar"].setStyleSheet("""
                    QProgressBar { border: none; border-radius: 4px; background-color: #18181b; }
                    QProgressBar::chunk { background-color: #ef4444; border-radius: 4px; }
                """)

            if file_id in self.active_downloads:
                del self.active_downloads[file_id]

            self._update_net_action_cell_for_id(file_id)
            self._process_download_queue()
            self._update_batch_summary()
            self.status_lbl.setText(f"✕ Błąd pobierania {fname}: {err}")

        worker.progress.connect(on_prog)
        worker.finished.connect(on_finish)
        worker.failed.connect(on_fail)
        worker.start()

    def _update_batch_summary(self):
        if not self.transfers:
            self.batch_pbar.setValue(0)
            self.transfers_title_lbl.setText("⬇ POBIERANIE")
            self.transfers_stats_lbl.setText("0 / 0")
            return

        total_cnt = len(self.transfers)
        done_cnt = sum(1 for t in self.transfers.values() if t["status"] == "done")
        err_cnt = sum(1 for t in self.transfers.values() if t["status"] == "error")
        active_cnt = sum(1 for t in self.transfers.values() if t["status"] == "downloading")
        queued_cnt = sum(1 for t in self.transfers.values() if t["status"] == "queued")

        total_bytes = sum(max(t["total"], t["done"]) for t in self.transfers.values())
        done_bytes = sum(t["done"] for t in self.transfers.values())
        cur_speed = sum(t["speed"] for t in self.transfers.values() if t["status"] == "downloading")

        if total_bytes > 0:
            overall_pct = min(100, int((done_bytes / total_bytes) * 100))
        else:
            overall_pct = min(100, int((done_cnt / max(1, total_cnt)) * 100))

        self.batch_pbar.setValue(overall_pct)

        if active_cnt > 0 or queued_cnt > 0:
            self.transfers_title_lbl.setText(f"⬇ POBIERANIE ({done_cnt}/{total_cnt} ukończono)")
            self.transfers_title_lbl.setStyleSheet("font-size: 11px; font-weight: 800; letter-spacing: 0.5px; color: #ffffff; background: transparent; border: none;")
            speed_str = f" • {cur_speed:.1f} MB/s" if cur_speed > 0 else ""
            self.transfers_stats_lbl.setText(f"{format_size(done_bytes)} / {format_size(total_bytes)} ({overall_pct}%){speed_str}")
            self.transfers_stats_lbl.setStyleSheet("font-size: 11px; font-weight: 700; color: #10b981; font-family: monospace; background: transparent; border: none;")
        elif err_cnt > 0:
            self.transfers_title_lbl.setText(f"⚠ UKOŃCZONO ({done_cnt} OK, {err_cnt} błędów)")
            self.transfers_title_lbl.setStyleSheet("font-size: 11px; font-weight: 800; letter-spacing: 0.5px; color: #f87171; background: transparent; border: none;")
            self.transfers_stats_lbl.setText(f"{format_size(done_bytes)}")
        else:
            self.transfers_title_lbl.setText(f"✓ POBRANO WSZYSTKIE ({done_cnt} / {total_cnt})")
            self.transfers_title_lbl.setStyleSheet("font-size: 11px; font-weight: 800; letter-spacing: 0.5px; color: #10b981; background: transparent; border: none;")
            self.transfers_stats_lbl.setText(f"{format_size(done_bytes)} (100%)")
            self.transfers_stats_lbl.setStyleSheet("font-size: 11px; font-weight: 700; color: #10b981; font-family: monospace; background: transparent; border: none;")

    def clear_completed_transfers(self):
        to_remove = [
            fid for fid, t in self.transfers.items()
            if t["status"] in ("done", "error")
        ]
        if not to_remove:
            return

        for fid in to_remove:
            t = self.transfers.pop(fid)
            card = t.get("card")
            if card:
                self.transfers_box.removeWidget(card)
                card.deleteLater()
            self._update_net_action_cell_for_id(fid)

        self._update_batch_summary()
        if not self.transfers:
            self.transfers_panel.setVisible(False)
            self._splitter_initialized = False

    def open_downloads_folder(self):
        dl_dir = get_download_folder()
        try:
            if sys.platform == "win32":
                os.startfile(str(dl_dir))
            else:
                subprocess.Popen(["xdg-open", str(dl_dir)])
        except Exception:
            QMessageBox.information(self, "Pobrane", f"Folder pobranych:\n{dl_dir}")

    # =================================================================
    # DWUKIERUNKOWA SYNCHRONIZACJA ANTIGRAVITY
    # =================================================================

    def open_agy_sync_dialog(self):
        peers = dict(self.discovery.peers)
        pc_peers = [
            {
                "deviceId": pid,
                "deviceName": p.get("deviceName", f"Komputer ({p.get('ip')})"),
                "ip": p.get("ip"),
                "port": p.get("port", DEFAULT_HTTP_PORT),
                "platform": p.get("platform", ""),
            }
            for pid, p in peers.items()
            if p.get("platform") == "windows" or "(PC)" in p.get("deviceName", "")
        ]

        if not pc_peers:
            # Jeśli nie wykryto automatycznie żadnego PC, pozwól połączyć po IP
            reply = QMessageBox.question(
                self,
                "Brak wykrytego drugiego komputera",
                "Nie wykryto w sieci drugiego komputera z uruchomionym programem LAN Drop.\n\n"
                "Upewnij się, że na drugim PC otwarty jest LAN Drop, albo połącz się ręcznie wpisując jego adres IP.\n\n"
                "Czy chcesz teraz wpisać adres IP drugiego komputera?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes
            )
            if reply == QMessageBox.StandardButton.Yes:
                self.prompt_connect_ip()
            return

        if len(pc_peers) == 1:
            target_peer = pc_peers[0]
        else:
            choices = [f"{p['deviceName']} ({p['ip']}:{p['port']})" for p in pc_peers]
            sel, ok = QInputDialog.getItem(
                self,
                "Wybierz komputer",
                "Z którym komputerem zsynchronizować Antigravity?",
                choices,
                0,
                False
            )
            if not ok:
                return
            target_peer = pc_peers[choices.index(sel)]

        self.agy_sync_btn.setEnabled(False)
        self.status_lbl.setText(f"Pobieranie spisu Antigravity z {target_peer['deviceName']}...")

        mw = AgyManifestWorker(
            peer_ip=target_peer["ip"],
            peer_port=target_peer["port"],
            local_device_name=self.device_name,
            include_scratch=True,
        )

        def on_loaded(local_man, remote_man):
            self.agy_sync_btn.setEnabled(True)
            self.status_lbl.setText("Gotowy.")
            dlg = AgySyncDialog(
                peer_info=target_peer,
                local_manifest=local_man,
                remote_manifest=remote_man,
                local_port=self.server.port,
                local_device_name=self.device_name,
                parent=self,
            )
            dlg.exec()

        def on_err(err):
            self.agy_sync_btn.setEnabled(True)
            self.status_lbl.setText(f"Błąd połączenia z {target_peer['deviceName']}: {err}")
            QMessageBox.warning(
                self,
                "Błąd synchronizacji Antigravity",
                f"Nie udało się pobrać spisu Antigravity z {target_peer['deviceName']}:\n\n{err}"
            )

        mw.loaded.connect(on_loaded)
        mw.failed.connect(on_err)
        self._agy_manifest_worker = mw
        mw.start()

    def _handle_agy_sync_offer(self, offer):
        dlg = AgyReceiveDialog(
            offer=offer,
            local_port=self.server.port,
            local_device_name=self.device_name,
            parent=self,
        )
        dlg.exec()

    # =================================================================
    # OBSŁUGA PRZECIĄGNIJ I UPUŚĆ W CAŁYM OKNIE (DRAG & DROP)
    # =================================================================

    def eventFilter(self, watched, event):
        etype = event.type()
        if etype in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
            if hasattr(event, "mimeData") and event.mimeData().hasUrls():
                event.acceptProposedAction()
                if hasattr(self, "drop_zone"):
                    self.drop_zone.set_hover_style()
                self.status_lbl.setText("Upuść pliki lub foldery w oknie, aby dodać je do puli...")
                return True
        elif etype == QEvent.Type.DragLeave:
            if hasattr(self, "drop_zone"):
                self.drop_zone.set_idle_style()
            self.status_lbl.setText("Gotowy. Przeciągnij pliki lub foldery w dowolne miejsce okna.")
        elif etype == QEvent.Type.Drop:
            if hasattr(event, "mimeData") and event.mimeData().hasUrls():
                if hasattr(self, "drop_zone"):
                    self.drop_zone.set_idle_style()
                event.acceptProposedAction()
                self._handle_dropped_urls(event.mimeData().urls())
                return True
        return super().eventFilter(watched, event)

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            if hasattr(self, "drop_zone"):
                self.drop_zone.set_hover_style()
            self.status_lbl.setText("Upuść pliki lub foldery w oknie, aby dodać je do puli...")

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        if hasattr(self, "drop_zone"):
            self.drop_zone.set_idle_style()
        self.status_lbl.setText("Gotowy. Przeciągnij pliki lub foldery w dowolne miejsce okna.")

    def dropEvent(self, event: QDropEvent):
        if hasattr(self, "drop_zone"):
            self.drop_zone.set_idle_style()
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self._handle_dropped_urls(event.mimeData().urls())

    def _handle_dropped_urls(self, urls):
        paths = [u.toLocalFile() for u in urls if os.path.exists(u.toLocalFile())]
        if paths:
            self.add_paths_to_pool(paths)

    def stop_hotspot_sync(self):
        """Synchroniczne wyłączenie punktu dostępu Wi-Fi przed zamknięciem programu."""
        script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hotspot_helper.ps1")
        if not os.path.exists(script_path):
            return
        try:
            cmd = [
                "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", script_path, "-Action", "stop"
            ]
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            subprocess.run(cmd, capture_output=True, text=True, timeout=12, creationflags=flags)
        except Exception:
            pass

    def closeEvent(self, event):
        self.status_lbl.setText("Zamykanie...")

        # 1. Sprawdź, czy hotspot był włączony - jeśli tak, wyłącz go NAJPIERW
        if self.hotspot_active or self.hotspot_started_by_us:
            self.status_lbl.setText("Wyłączanie punktu dostępu Wi-Fi...")
            QApplication.processEvents()

            # Pokaż czytelne okno informujące o wyłączaniu hotspotu
            dlg = QDialog(self)
            dlg.setWindowTitle("LAN Drop")
            dlg.setFixedSize(360, 150)
            dlg.setStyleSheet("background-color: #09090b; color: #ffffff; border: 1px solid #27272a; border-radius: 12px;")
            dlg.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.CustomizeWindowHint | Qt.WindowType.WindowTitleHint)

            d_lay = QVBoxLayout(dlg)
            d_lay.setContentsMargins(20, 20, 20, 20)
            d_lay.setSpacing(10)
            d_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

            msg = QLabel("Wyłączanie punktu dostępu Wi-Fi...")
            msg.setStyleSheet("font-size: 14px; font-weight: 700; color: #ffffff;")
            msg.setAlignment(Qt.AlignmentFlag.AlignCenter)

            sub = QLabel("Proszę czekać, router jest bezpiecznie zatrzymywany.")
            sub.setStyleSheet("font-size: 12px; color: #a1a1aa;")
            sub.setAlignment(Qt.AlignmentFlag.AlignCenter)

            pbar = QProgressBar()
            pbar.setRange(0, 0)
            pbar.setStyleSheet("""
                QProgressBar {
                    border: 1px solid #27272a;
                    border-radius: 4px;
                    background-color: #121214;
                    height: 10px;
                }
                QProgressBar::chunk {
                    background-color: #10b981;
                    border-radius: 3px;
                }
            """)

            d_lay.addWidget(msg)
            d_lay.addWidget(sub)
            d_lay.addWidget(pbar)

            dlg.show()
            QApplication.processEvents()

            # Bezpieczne wyłączenie hotspotu w systemie Windows
            self.stop_hotspot_sync()
            self.hotspot_active = False
            self.hotspot_started_by_us = False

            dlg.accept()

        # 2. Zatrzymaj rozgłaszanie UDP i wyślij sygnał odejścia (farewell)
        self.discovery.stop()

        # 3. Zatrzymaj lokalny serwer HTTP
        self.server.stop()

        event.accept()


# =====================================================================
# START
# =====================================================================

def set_dark_titlebar(window):
    """Włącza systemowy Pure Black pasek tytułowy w Windows 10/11."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        hwnd = int(window.winId())
        val = ctypes.c_int(1)
        res = ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
        if res != 0:
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        pass

def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    win = MainWindow()
    win.show()
    set_dark_titlebar(win)
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
