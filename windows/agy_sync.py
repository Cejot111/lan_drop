#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Silnik dwukierunkowej synchronizacji Google Antigravity dla LAN Drop Pool.
Synchronizuje wyłącznie bez utraty danych ("nic się nie usuwa"):
  - Skille, reguły (GEMINI.md), pluginy, hooki, MCP (mcp_config.json), ustawienia i projekty
  - Wyłącznie przypięte czaty (pinned) wraz z bazami .db, pełnym brain/, adnotacjami i indeksem SQLite
"""

import os
import re
import io
import json
import time
import base64
import shutil
import hashlib
import sqlite3
import tarfile
import tempfile
import subprocess
import urllib.request
from pathlib import Path
from datetime import datetime


CONFIG_SYNC_DIRS = ("plugins", "skills", "rules", "agents", "hooks", "sidecars")
CONFIG_SYNC_FILES = ("skills.json", "plugins.json", "rules.json", "hooks.json", "AGENTS.md")
BRAIN_SKIP_DIRS = {".tempmediaStorage", "__pycache__"}
BRAIN_SKIP_FILES = {"lockfile"}


def get_agy_paths():
    home = Path.home()
    gemini_dir = home / ".gemini"
    agy_dir = gemini_dir / "antigravity"
    config_dir = gemini_dir / "config"
    appdata = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
    app_roaming = appdata / "Antigravity"

    exe_path = find_antigravity_exe()
    return {
        "home_dir": home,
        "username": home.name,
        "gemini_dir": gemini_dir,
        "agy_dir": agy_dir,
        "config_dir": config_dir,
        "conversations_dir": agy_dir / "conversations",
        "summaries_db": agy_dir / "conversation_summaries.db",
        "brain_dir": agy_dir / "brain",
        "annotations_dir": agy_dir / "annotations",
        "chapter_titles_dir": agy_dir / "chapter_titles",
        "app_roaming_dir": app_roaming,
        "app_storage": app_roaming / "app_storage.json",
        "gemini_md": config_dir / "GEMINI.md",
        "config_json": config_dir / "config.json",
        "mcp_config_json": config_dir / "mcp_config.json",
        "projects_dir": config_dir / "projects",
        "exe_path": exe_path,
    }


def find_antigravity_exe():
    candidates = []
    localappdata = os.environ.get("LOCALAPPDATA")
    if localappdata:
        candidates.append(Path(localappdata) / "Programs" / "antigravity" / "Antigravity.exe")
        candidates.append(Path(localappdata) / "Programs" / "Antigravity" / "Antigravity.exe")
    prog = os.environ.get("ProgramFiles")
    if prog:
        candidates.append(Path(prog) / "Antigravity" / "Antigravity.exe")
    candidates.append(Path.home() / "AppData" / "Local" / "Programs" / "antigravity" / "Antigravity.exe")

    for c in candidates:
        if c.exists():
            return c
    return None


def _get_running_processes_lower() -> str:
    if os.name != "nt":
        return ""
    try:
        return subprocess.check_output(
            "tasklist /NH",
            shell=True,
            stderr=subprocess.DEVNULL
        ).decode("utf-8", errors="ignore").lower()
    except Exception:
        return ""


def is_antigravity_running():
    if os.name != "nt":
        return False
    return "antigravity.exe" in _get_running_processes_lower()


def are_agy_backend_processes_running():
    if os.name != "nt":
        return False
    procs = _get_running_processes_lower()
    return any(p in procs for p in ("antigravity.exe", "language_server.exe", "language_server_windows_x64.exe"))


def stop_antigravity_gracefully(timeout_sec=8.0):
    """Zamyka Antigravity i language_server łagodnie, żeby zrzuciły WAL SQLite i app_storage.json, a w razie potrzeby wymusza."""
    if os.name != "nt" or not are_agy_backend_processes_running():
        return True
    try:
        subprocess.call(
            "taskkill /IM Antigravity.exe /T",
            shell=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )
    except Exception:
        pass

    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if not are_agy_backend_processes_running():
            time.sleep(0.5)
            return True
        time.sleep(0.25)

    for img in ("Antigravity.exe", "language_server.exe", "language_server_windows_x64.exe"):
        try:
            subprocess.call(
                f"taskkill /F /IM {img} /T",
                shell=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL
            )
        except Exception:
            pass

    force_deadline = time.time() + 2.5
    while time.time() < force_deadline:
        if not are_agy_backend_processes_running():
            break
        time.sleep(0.2)
    time.sleep(0.4)
    return not are_agy_backend_processes_running()


def start_antigravity():
    exe = find_antigravity_exe()
    if not exe:
        return False
    try:
        flags = 0
        if os.name == "nt":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        subprocess.Popen([str(exe)], creationflags=flags, close_fds=True)
        return True
    except Exception:
        return False


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(256 * 1024):
            h.update(chunk)
    return h.hexdigest()


def read_json_safe(path: Path, default=None):
    if default is None:
        default = {}
    if not path.exists():
        return default
    try:
        txt = path.read_text(encoding="utf-8").strip()
        if not txt:
            return default
        return json.loads(txt)
    except Exception:
        return default


def parse_iso_timestamp(ts_str: str) -> float:
    if not ts_str:
        return 0.0
    try:
        s = str(ts_str).strip()
        # Skracamy nanosekundy > 6 cyfr dla starszych parserów Pythona
        m = re.match(r"^(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})?$", s)
        if m:
            base, frac, tz = m.group(1), m.group(2) or "", m.group(3) or "+00:00"
            if tz == "Z":
                tz = "+00:00"
            frac = (frac + "000000")[:6]
            iso = f"{base.replace(' ', 'T')}.{frac}{tz}"
            return datetime.fromisoformat(iso).timestamp()
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def snapshot_sqlite(src_path: Path, dst_path: Path) -> bool:
    """Tworzy spójną kopię bazy SQLite (uwzględniając aktywny plik -wal)."""
    if not src_path.exists():
        return False
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    src_conn = None
    dst_conn = None
    try:
        src_conn = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True, timeout=5.0)
        dst_conn = sqlite3.connect(str(dst_path))
        src_conn.backup(dst_conn)
        dst_conn.commit()
        return True
    except Exception:
        try:
            shutil.copy2(src_path, dst_path)
            return True
        except Exception:
            return False
    finally:
        for conn in (dst_conn, src_conn):
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


def remap_path_text(text: str, src_home: str, dst_home: str) -> str:
    """Zamienia ścieżki profilu użytkownika Windows (w tym file:///c%3A/...) na docelowego użytkownika."""
    if not text or not src_home or not dst_home:
        return text
    if os.path.normcase(src_home) == os.path.normcase(dst_home):
        return text

    src_win = src_home.rstrip("\\/")
    dst_win = dst_home.rstrip("\\/")
    src_fwd = src_win.replace("\\", "/")
    dst_fwd = dst_win.replace("\\", "/")

    # URL-encoded postać dysku: file:///c%3A/Users/Name
    def to_file_uri_variants(win_path):
        fwd = win_path.replace("\\", "/")
        out = []
        if len(fwd) >= 2 and fwd[1] == ":":
            drv = fwd[0]
            rest = fwd[2:]
            out.append(f"file:///{drv.lower()}%3A{rest}")
            out.append(f"file:///{drv.upper()}%3A{rest}")
            out.append(f"file:///{drv.lower()}:{rest}")
            out.append(f"file:///{drv.upper()}:{rest}")
        return out

    result = text
    src_uris = to_file_uri_variants(src_win)
    dst_uri = to_file_uri_variants(dst_win)[0] if to_file_uri_variants(dst_win) else ""
    if dst_uri:
        for su in src_uris:
            result = re.sub(re.escape(su), lambda _: dst_uri, result, flags=re.IGNORECASE)

    # Zwykłe ścieżki (z podwójnymi i pojedynczymi ukośnikami)
    src_escaped = src_win.replace("\\", "\\\\")
    dst_escaped = dst_win.replace("\\", "\\\\")
    result = re.sub(re.escape(src_escaped), lambda _: dst_escaped, result, flags=re.IGNORECASE)
    result = re.sub(re.escape(src_win), lambda _: dst_win, result, flags=re.IGNORECASE)
    result = re.sub(re.escape(src_fwd), lambda _: dst_fwd, result, flags=re.IGNORECASE)
    return result


def remap_user_paths(obj, src_home: str, dst_home: str):
    if isinstance(obj, str):
        return remap_path_text(obj, src_home, dst_home)
    if isinstance(obj, list):
        return [remap_user_paths(x, src_home, dst_home) for x in obj]
    if isinstance(obj, dict):
        return {k: remap_user_paths(v, src_home, dst_home) for k, v in obj.items()}
    return obj


def _parse_pbtxt_annotation(txt: str):
    is_pinned = bool(re.search(r"\bpinned\s*:\s*true\b", txt))
    title_m = re.search(r'\btitle\s*:\s*"((?:\\.|[^"\\])*)"', txt)
    title = title_m.group(1) if title_m else ""
    sec_m = re.search(r"\blast_user_view_time\s*:\s*\{[^}]*\bseconds\s*:\s*(\d+)", txt)
    last_view = int(sec_m.group(1)) if sec_m else 0
    return is_pinned, title, last_view


def _encode_json_safe(obj):
    """Konwertuje pola binarne SQLite (bytes/BLOB) na format JSON-bezpieczny."""
    if isinstance(obj, (bytes, bytearray, memoryview)):
        return {"__b64__": base64.b64encode(bytes(obj)).decode("ascii")}
    if isinstance(obj, dict):
        return {k: _encode_json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_encode_json_safe(v) for v in obj]
    return obj


def _decode_json_safe(obj):
    """Przywraca zakodowane pola binarne {'__b64__': ...} do obiektów bytes dla SQLite."""
    if isinstance(obj, dict):
        if len(obj) == 1 and "__b64__" in obj and isinstance(obj["__b64__"], str):
            return base64.b64decode(obj["__b64__"])
        return {k: _decode_json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_decode_json_safe(v) for v in obj]
    return obj


def _ensure_pbtxt_pinned(txt: str, title: str = "") -> str:
    res = txt or ""
    if title and not re.search(r'\btitle\s*:\s*"', res):
        escaped = title.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").strip()
        if escaped:
            sep = "  " if res and not res.endswith((" ", "\n")) else ""
            res = f'title:"{escaped}"{sep}{res}'
    if re.search(r"\bpinned\s*:\s*true\b", res):
        return res
    if re.search(r"\bpinned\s*:\s*false\b", res):
        return re.sub(r"\bpinned\s*:\s*false\b", "pinned:true", res)
    sep = "  " if res and not res.endswith((" ", "\n")) else ""
    return f"{res}{sep}pinned:true\n"


def get_pinned_chats_info(paths=None):
    """Zwraca (pinned_ids_set, ordered_pinned_list, annotations_raw_dict)."""
    if paths is None:
        paths = get_agy_paths()

    pinned_ids = set()
    annotations_raw = {}
    ann_meta = {}

    ann_dir = paths["annotations_dir"]
    if ann_dir.is_dir():
        for p in ann_dir.glob("*.pbtxt"):
            cid = p.stem
            try:
                txt = p.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            is_pinned, title, last_view = _parse_pbtxt_annotation(txt)
            annotations_raw[cid] = txt
            ann_meta[cid] = {"title": title, "last_view": last_view, "pinned": is_pinned}
            if is_pinned:
                pinned_ids.add(cid)

    app_st = read_json_safe(paths["app_storage"], {})
    raw_order = app_st.get("pinned_conversations_order")
    pinned_order = []
    if raw_order:
        try:
            parsed_order = json.loads(raw_order) if isinstance(raw_order, str) else list(raw_order)
            for cid in parsed_order:
                if isinstance(cid, str) and cid:
                    db_exists = (paths["conversations_dir"] / f"{cid}.db").exists()
                    brain_exists = (paths["brain_dir"] / cid).is_dir()
                    if db_exists or brain_exists or cid in pinned_ids:
                        pinned_ids.add(cid)
                        if cid not in pinned_order:
                            pinned_order.append(cid)
        except Exception:
            pass

    for cid in sorted(pinned_ids):
        if cid not in pinned_order:
            pinned_order.append(cid)

    return pinned_ids, pinned_order, annotations_raw, ann_meta


def _get_summaries_snapshot_data(paths, target_cids):
    """Bezpiecznie odczytuje metadane wybranych czatów z conversation_summaries.db przez sqlite3.backup."""
    result = {}
    extra_children = {}
    db_path = paths["summaries_db"]
    if not db_path.exists() or not target_cids:
        return result, extra_children

    tmp_dir = Path(tempfile.mkdtemp(prefix="agy_sum_"))
    snap_path = tmp_dir / "summaries.db"
    conn = None
    try:
        if not snapshot_sqlite(db_path, snap_path):
            return result, extra_children
        conn = sqlite3.connect(str(snap_path))
        conn.row_factory = sqlite3.Row

        placeholders = ",".join("?" * len(target_cids))
        cids_list = list(target_cids)

        # Podagenci powiązani z przypiętym czatem (z obu tabel: conversation_parents i conversation_summaries)
        try:
            child_rows = conn.execute(
                f"SELECT conversation_id, parent_id FROM conversation_parents WHERE parent_id IN ({placeholders})",
                cids_list
            ).fetchall()
            for r in child_rows:
                extra_children[r["conversation_id"]] = r["parent_id"]
        except Exception:
            pass
        try:
            sub_rows = conn.execute(
                f"SELECT conversation_id, parent_conversation_id FROM conversation_summaries WHERE parent_conversation_id IN ({placeholders})",
                cids_list
            ).fetchall()
            for r in sub_rows:
                if r["parent_conversation_id"]:
                    extra_children[r["conversation_id"]] = r["parent_conversation_id"]
        except Exception:
            pass

        all_cids = list(set(cids_list) | set(extra_children.keys()))
        ph_all = ",".join("?" * len(all_cids))

        rows = conn.execute(
            f"SELECT * FROM conversation_summaries WHERE conversation_id IN ({ph_all})",
            all_cids
        ).fetchall()
        for r in rows:
            d = dict(r)
            if isinstance(d.get("raw_summary"), (bytes, bytearray)):
                d["raw_summary_b64"] = base64.b64encode(bytes(d["raw_summary"])).decode("ascii")
            else:
                d["raw_summary_b64"] = None
            d.pop("raw_summary", None)
            result[d["conversation_id"]] = d
    except Exception:
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return result, extra_children


def _export_chat_summary_payload(paths, cid: str):
    """Eksportuje pełne wiersze conversation_summaries, conversation_parents i conversations_fts dla jednego czatu."""
    db_path = paths["summaries_db"]
    payload = {"summary": None, "parents": [], "fts": []}
    if not db_path.exists():
        return payload

    tmp_dir = Path(tempfile.mkdtemp(prefix="agy_exp_"))
    snap_path = tmp_dir / "summaries.db"
    conn = None
    try:
        if not snapshot_sqlite(db_path, snap_path):
            return payload
        conn = sqlite3.connect(str(snap_path))
        conn.row_factory = sqlite3.Row

        row = conn.execute(
            "SELECT * FROM conversation_summaries WHERE conversation_id = ?",
            (cid,)
        ).fetchone()
        if row:
            d = dict(row)
            if isinstance(d.get("raw_summary"), (bytes, bytearray)):
                d["raw_summary_b64"] = base64.b64encode(bytes(d["raw_summary"])).decode("ascii")
            else:
                d["raw_summary_b64"] = None
            d.pop("raw_summary", None)
            payload["summary"] = d

        p_rows = conn.execute(
            "SELECT conversation_id, parent_id FROM conversation_parents WHERE conversation_id = ? OR parent_id = ?",
            (cid, cid)
        ).fetchall()
        payload["parents"] = [dict(r) for r in p_rows]

        fts_rows = conn.execute(
            """SELECT conversation_id, chunk_index, chunk_first_step, chunk_last_step,
                      last_modified_time, step_count, last_step_created_at, archived,
                      user_step_byte_offsets, agent_step_byte_offsets,
                      title, workspace, project, user_body, agent_body
               FROM conversations_fts WHERE conversation_id = ?""",
            (cid,)
        ).fetchall()
        payload["fts"] = [_encode_json_safe(dict(r)) for r in fts_rows]
        payload["summary"] = _encode_json_safe(payload["summary"]) if payload["summary"] else None
    except Exception:
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return payload


def get_brain_stats(brain_chat_dir: Path, include_scratch=True):
    if not brain_chat_dir.is_dir():
        return 0, 0, 0.0
    count = 0
    total = 0
    max_mtime = 0.0
    for root, dirs, files in os.walk(brain_chat_dir):
        rel = os.path.relpath(root, brain_chat_dir)
        parts = rel.split(os.sep) if rel != "." else []
        if any(p in BRAIN_SKIP_DIRS for p in parts):
            dirs[:] = []
            continue
        if not include_scratch and parts and parts[0] == "scratch":
            dirs[:] = []
            continue
        for f in files:
            if f in BRAIN_SKIP_FILES or f.endswith(".tmp"):
                continue
            fp = os.path.join(root, f)
            try:
                st = os.stat(fp)
                count += 1
                total += st.st_size
                if st.st_mtime > max_mtime:
                    max_mtime = st.st_mtime
            except Exception:
                pass
    return count, total, max_mtime


def collect_config_tree_files(paths):
    """Zbiera wszystkie pliki skilli, pluginów, reguł, hooków i sidecarów w ~/.gemini/config/."""
    config_dir = paths["config_dir"]
    files_map = {}
    if not config_dir.is_dir():
        return files_map

    for dname in CONFIG_SYNC_DIRS:
        sub = config_dir / dname
        if not sub.is_dir():
            continue
        for root, dirs, files in os.walk(sub):
            dirs[:] = [d for d in dirs if d not in ("node_modules", "__pycache__", ".git")]
            for fn in files:
                if fn.endswith(".pyc") or fn.endswith(".tmp"):
                    continue
                fp = Path(root) / fn
                rel = fp.relative_to(config_dir).as_posix()
                try:
                    st = fp.stat()
                    files_map[rel] = {
                        "size": st.st_size,
                        "mtime": st.st_mtime,
                        "sha256": sha256_file(fp)
                    }
                except Exception:
                    pass

    for fname in CONFIG_SYNC_FILES:
        fp = config_dir / fname
        if fp.is_file():
            try:
                st = fp.stat()
                files_map[fname] = {
                    "size": st.st_size,
                    "mtime": st.st_mtime,
                    "sha256": sha256_file(fp)
                }
            except Exception:
                pass

    return files_map


def build_local_manifest(device_name="PC", app_version="1.4.1", include_scratch=True):
    paths = get_agy_paths()
    pinned_ids, pinned_order, annotations_raw, ann_meta = get_pinned_chats_info(paths)
    summaries_map, child_to_parent = _get_summaries_snapshot_data(paths, pinned_ids)

    all_sync_cids = sorted(pinned_ids | set(child_to_parent.keys()))
    pinned_chats = {}

    for cid in all_sync_cids:
        db_file = paths["conversations_dir"] / f"{cid}.db"
        db_size = 0
        db_mtime = 0.0
        if db_file.exists():
            try:
                st = db_file.stat()
                db_size = st.st_size
                db_mtime = st.st_mtime
            except Exception:
                pass
            # Uwzględniamy świeżość pliku -wal jeśli otwarty przez Antigravity
            wal_file = paths["conversations_dir"] / f"{cid}.db-wal"
            if wal_file.exists():
                try:
                    wst = wal_file.stat()
                    db_size += wst.st_size
                    if wst.st_mtime > db_mtime:
                        db_mtime = wst.st_mtime
                except Exception:
                    pass

        brain_cnt, brain_bytes, brain_mtime = get_brain_stats(paths["brain_dir"] / cid, include_scratch=include_scratch)
        s_row = summaries_map.get(cid, {})
        step_count = int(s_row.get("step_count", 0) or 0)
        last_mod_str = s_row.get("last_modified_time", "")
        last_mod_epoch = parse_iso_timestamp(last_mod_str)

        a_info = ann_meta.get(cid, {})
        title = s_row.get("title") or a_info.get("title") or cid[:8]
        ann_txt = annotations_raw.get(cid, "")
        effective_epoch = max(last_mod_epoch, float(a_info.get("last_view", 0)), db_mtime, brain_mtime)

        pinned_chats[cid] = {
            "id": cid,
            "title": title,
            "is_pinned": cid in pinned_ids,
            "parent_id": child_to_parent.get(cid, ""),
            "has_summary": bool(s_row),
            "step_count": step_count,
            "last_modified_time": last_mod_str,
            "last_modified_epoch": effective_epoch,
            "db_size": db_size,
            "db_mtime": db_mtime,
            "brain_files": brain_cnt,
            "brain_bytes": brain_bytes,
            "ann_sha": sha256_bytes(ann_txt.encode("utf-8")) if ann_txt else "",
        }

    gemini_md_text = ""
    if paths["gemini_md"].is_file():
        gemini_md_text = paths["gemini_md"].read_text(encoding="utf-8", errors="ignore")

    config_json = read_json_safe(paths["config_json"], {})
    mcp_json = read_json_safe(paths["mcp_config_json"], {})

    projects = {}
    if paths["projects_dir"].is_dir():
        for p in paths["projects_dir"].glob("*.json"):
            projects[p.name] = read_json_safe(p, {})

    app_st = read_json_safe(paths["app_storage"], {})
    projects_order = []
    if app_st.get("projectsOrder"):
        try:
            projects_order = json.loads(app_st["projectsOrder"]) if isinstance(app_st["projectsOrder"], str) else list(app_st["projectsOrder"])
        except Exception:
            pass

    return {
        "schema_version": 1,
        "deviceName": device_name,
        "app_version": app_version,
        "username": paths["username"],
        "homeDir": str(paths["home_dir"]),
        "agyRunning": is_antigravity_running(),
        "pinnedOrder": pinned_order,
        "projectsOrder": projects_order,
        "pinnedChats": pinned_chats,
        "geminiMd": gemini_md_text,
        "geminiMdSha": sha256_bytes(gemini_md_text.strip().encode("utf-8")),
        "configJson": config_json,
        "mcpConfigJson": mcp_json,
        "projects": projects,
        "configFiles": collect_config_tree_files(paths),
    }


def _chat_version_tuple(info: dict):
    return (
        int(info.get("step_count", 0) or 0),
        round(float(info.get("last_modified_epoch", 0.0) or 0.0), 1),
        int(info.get("brain_files", 0) or 0),
        int(info.get("db_size", 0) or 0),
    )


def compute_sync_plan(local_manifest: dict, remote_manifest: dict):
    """Wylicza obustronną różnicę (Delta): co pobrać na ten PC i co wypchnąć na drugi PC."""
    local_chats = local_manifest.get("pinnedChats", {})
    remote_chats = remote_manifest.get("pinnedChats", {})

    pull_chats = []
    push_chats = []
    pull_bytes = 0
    push_bytes = 0

    all_cids = sorted(set(local_chats.keys()) | set(remote_chats.keys()))
    for cid in all_cids:
        lc = local_chats.get(cid)
        rc = remote_chats.get(cid)
        if rc and not lc:
            pull_chats.append(cid)
            pull_bytes += int(rc.get("db_size", 0)) + int(rc.get("brain_bytes", 0))
        elif lc and not rc:
            push_chats.append(cid)
            push_bytes += int(lc.get("db_size", 0)) + int(lc.get("brain_bytes", 0))
        elif lc and rc:
            # Porównanie świeżości: najpierw step_count, potem epoch czasu modyfikacji (>2s tolerancji)
            l_steps = int(lc.get("step_count", 0))
            r_steps = int(rc.get("step_count", 0))
            l_ep = float(lc.get("last_modified_epoch", 0.0))
            r_ep = float(rc.get("last_modified_epoch", 0.0))
            l_br = int(lc.get("brain_files", 0))
            r_br = int(rc.get("brain_files", 0))
            l_sum = lc.get("has_summary", True)
            r_sum = rc.get("has_summary", True)

            if (not l_sum and r_sum) or r_steps > l_steps or (l_br == 0 and r_br > 0 and l_steps == r_steps):
                pull_chats.append(cid)
                pull_bytes += int(rc.get("db_size", 0)) + int(rc.get("brain_bytes", 0))
            elif (not r_sum and l_sum) or l_steps > r_steps or (r_br == 0 and l_br > 0 and l_steps == r_steps):
                push_chats.append(cid)
                push_bytes += int(lc.get("db_size", 0)) + int(lc.get("brain_bytes", 0))
            else:
                if r_ep - l_ep > 3.0 or (abs(r_ep - l_ep) <= 3.0 and r_br > l_br):
                    pull_chats.append(cid)
                    pull_bytes += int(rc.get("db_size", 0)) + int(rc.get("brain_bytes", 0))
                elif l_ep - r_ep > 3.0 or (abs(l_ep - r_ep) <= 3.0 and l_br > r_br):
                    push_chats.append(cid)
                    push_bytes += int(lc.get("db_size", 0)) + int(lc.get("brain_bytes", 0))

    # Reguły i konfiguracje
    l_src_home = local_manifest.get("homeDir", "")
    r_src_home = remote_manifest.get("homeDir", "")

    l_md = local_manifest.get("geminiMd", "").strip()
    r_md = remote_manifest.get("geminiMd", "").strip()
    merged_md_local = merge_markdown_rules(l_md, r_md).strip()
    merged_md_remote = merge_markdown_rules(r_md, l_md).strip()
    need_pull_md = merged_md_local != l_md
    need_push_md = merged_md_remote != r_md

    l_cfg = local_manifest.get("configJson", {})
    r_cfg = remote_manifest.get("configJson", {})
    merged_cfg_for_local = merge_config_json(l_cfg, r_cfg, r_src_home, l_src_home)
    merged_cfg_for_remote = merge_config_json(r_cfg, l_cfg, l_src_home, r_src_home)
    need_pull_cfg = json.dumps(merged_cfg_for_local, sort_keys=True) != json.dumps(l_cfg, sort_keys=True)
    need_push_cfg = json.dumps(merged_cfg_for_remote, sort_keys=True) != json.dumps(r_cfg, sort_keys=True)

    l_mcp = local_manifest.get("mcpConfigJson", {})
    r_mcp = remote_manifest.get("mcpConfigJson", {})
    merged_mcp_for_local = merge_mcp_json(l_mcp, r_mcp, r_src_home, l_src_home)
    merged_mcp_for_remote = merge_mcp_json(r_mcp, l_mcp, l_src_home, r_src_home)
    need_pull_mcp = json.dumps(merged_mcp_for_local, sort_keys=True) != json.dumps(l_mcp, sort_keys=True)
    need_push_mcp = json.dumps(merged_mcp_for_remote, sort_keys=True) != json.dumps(r_mcp, sort_keys=True)

    l_files = local_manifest.get("configFiles", {})
    r_files = remote_manifest.get("configFiles", {})
    pull_cfg_files = [
        rel for rel, info in r_files.items()
        if rel not in l_files or (
            info.get("sha256") != l_files[rel].get("sha256") and
            float(info.get("mtime", 0)) > float(l_files[rel].get("mtime", 0)) + 1.0
        )
    ]
    push_cfg_files = [
        rel for rel, info in l_files.items()
        if rel not in r_files or (
            info.get("sha256") != r_files[rel].get("sha256") and
            float(info.get("mtime", 0)) > float(r_files[rel].get("mtime", 0)) + 1.0
        )
    ]
    pull_bytes += sum(int(r_files[r].get("size", 0)) for r in pull_cfg_files)
    push_bytes += sum(int(l_files[r].get("size", 0)) for r in push_cfg_files)

    l_proj = local_manifest.get("projects", {})
    r_proj = remote_manifest.get("projects", {})
    pull_projects = [k for k in r_proj if k not in l_proj]
    push_projects = [k for k in l_proj if k not in r_proj]

    l_pin_ord = set(local_manifest.get("pinnedOrder", []))
    r_pin_ord = set(remote_manifest.get("pinnedOrder", []))
    need_pull_order = bool(r_pin_ord - l_pin_ord)
    need_push_order = bool(l_pin_ord - r_pin_ord)

    need_pull_configs = any([
        need_pull_md, need_pull_cfg, need_pull_mcp,
        bool(pull_cfg_files), bool(pull_projects), need_pull_order
    ])
    need_push_configs = any([
        need_push_md, need_push_cfg, need_push_mcp,
        bool(push_cfg_files), bool(push_projects), need_push_order
    ])

    return {
        "pull_chats": pull_chats,
        "push_chats": push_chats,
        "pull_bytes": pull_bytes,
        "push_bytes": push_bytes,
        "pull_cfg_files": pull_cfg_files,
        "push_cfg_files": push_cfg_files,
        "pull_projects": pull_projects,
        "push_projects": push_projects,
        "need_pull_configs": need_pull_configs,
        "need_push_configs": need_push_configs,
        "need_pull_anything": bool(pull_chats) or need_pull_configs,
        "need_push_anything": bool(push_chats) or need_push_configs,
    }


def _split_markdown_sections(text: str):
    """Dzieli plik GEMINI.md na listę sekcji [(heading, body), ...]."""
    if not text or not text.strip():
        return []
    lines = text.splitlines()
    sections = []
    cur_heading = ""
    cur_lines = []

    for line in lines:
        if re.match(r"^#{1,3}\s+\S", line):
            if cur_heading or any(x.strip() for x in cur_lines):
                sections.append((cur_heading, "\n".join(cur_lines).strip()))
            cur_heading = line.strip()
            cur_lines = []
        else:
            cur_lines.append(line)

    if cur_heading or any(x.strip() for x in cur_lines):
        sections.append((cur_heading, "\n".join(cur_lines).strip()))
    return sections


def merge_markdown_rules(local_text: str, remote_text: str) -> str:
    """Inteligentnie łączy sekcje reguł GEMINI.md z dwóch komputerów bez duplikatów."""
    l_secs = _split_markdown_sections(local_text)
    r_secs = _split_markdown_sections(remote_text)
    if not l_secs:
        return remote_text.strip() + ("\n" if remote_text.strip() else "")
    if not r_secs:
        return local_text.strip() + ("\n" if local_text.strip() else "")

    merged = list(l_secs)
    heading_index = {h.strip().lower(): i for i, (h, _) in enumerate(merged) if h}

    for r_head, r_body in r_secs:
        norm_h = r_head.strip().lower()
        if norm_h and norm_h in heading_index:
            idx = heading_index[norm_h]
            l_head, l_body = merged[idx]
            if not r_body:
                continue
            if not l_body:
                merged[idx] = (l_head, r_body)
                continue
            if r_body == l_body:
                continue
            # Łączymy niepowtarzające się linie/akapity z drugiego PC
            l_lines = l_body.splitlines()
            existing_norm = {ln.strip() for ln in l_lines if ln.strip()}
            added = [ln for ln in r_body.splitlines() if ln.strip() and ln.strip() not in existing_norm]
            if added:
                combined_body = l_body + "\n" + "\n".join(added)
                merged[idx] = (l_head, combined_body)
        else:
            # Sekcja bez nagłówka albo zupełnie nowy nagłówek
            exists = any(
                (h.strip().lower() == norm_h and b.strip() == r_body.strip())
                for h, b in merged
            )
            if not exists:
                merged.append((r_head, r_body))
                if norm_h:
                    heading_index[norm_h] = len(merged) - 1

    parts = []
    for h, b in merged:
        if h and b:
            parts.append(f"{h}\n{b}")
        elif h:
            parts.append(h)
        elif b:
            parts.append(b)
    out = "\n\n".join(parts).strip()
    return out + "\n" if out else ""


def _deep_merge_non_destructive(local_obj, remote_obj):
    if isinstance(local_obj, dict) and isinstance(remote_obj, dict):
        res = dict(local_obj)
        for k, rv in remote_obj.items():
            if k not in res:
                res[k] = rv
            else:
                res[k] = _deep_merge_non_destructive(res[k], rv)
        return res
    if isinstance(local_obj, list) and isinstance(remote_obj, list):
        res = list(local_obj)
        for item in remote_obj:
            if item not in res:
                res.append(item)
        return res
    return local_obj


def merge_config_json(local_cfg: dict, remote_cfg: dict, src_home: str, dst_home: str) -> dict:
    remapped_remote = remap_user_paths(remote_cfg or {}, src_home, dst_home)
    return _deep_merge_non_destructive(local_cfg or {}, remapped_remote)


def merge_mcp_json(local_mcp: dict, remote_mcp: dict, src_home: str, dst_home: str) -> dict:
    remapped_remote = remap_user_paths(remote_mcp or {}, src_home, dst_home)
    return _deep_merge_non_destructive(local_mcp or {}, remapped_remote)


def stream_sync_pack_tar(wfile, chat_ids, include_configs=True, include_scratch=True, device_name="PC"):
    """Strumieniuje różnicową paczkę TAR Antigravity bezpośrednio do gniazda HTTP bez dużych plików temp."""
    paths = get_agy_paths()
    pinned_ids, pinned_order, annotations_raw, _ = get_pinned_chats_info(paths)

    gemini_md = ""
    if paths["gemini_md"].is_file():
        gemini_md = paths["gemini_md"].read_text(encoding="utf-8", errors="ignore")

    projects = {}
    if paths["projects_dir"].is_dir():
        for p in paths["projects_dir"].glob("*.json"):
            projects[p.name] = read_json_safe(p, {})

    app_st = read_json_safe(paths["app_storage"], {})
    projects_order = []
    if app_st.get("projectsOrder"):
        try:
            projects_order = json.loads(app_st["projectsOrder"]) if isinstance(app_st["projectsOrder"], str) else list(app_st["projectsOrder"])
        except Exception:
            pass

    meta_payload = {
        "deviceName": device_name,
        "homeDir": str(paths["home_dir"]),
        "username": paths["username"],
        "pinnedOrder": pinned_order,
        "projectsOrder": projects_order,
        "geminiMd": gemini_md,
        "configJson": read_json_safe(paths["config_json"], {}),
        "mcpConfigJson": read_json_safe(paths["mcp_config_json"], {}),
        "projects": projects,
    }

    tmp_stage = Path(tempfile.mkdtemp(prefix="agy_stream_"))
    try:
        with tarfile.open(fileobj=wfile, mode="w|") as tw:
            # 1. Metadane i konfiguracje JSON/MD
            meta_bytes = json.dumps(meta_payload, ensure_ascii=False).encode("utf-8")
            ti = tarfile.TarInfo(name="manifest_meta.json")
            ti.size = len(meta_bytes)
            ti.mtime = int(time.time())
            tw.addfile(ti, io.BytesIO(meta_bytes))

            # 2. Pliki skilli, pluginów, reguł, sidecarów
            if include_configs:
                cfg_files = collect_config_tree_files(paths)
                for rel in sorted(cfg_files.keys()):
                    fp = paths["config_dir"] / rel
                    if fp.is_file():
                        try:
                            tw.add(str(fp), arcname=f"config_files/{rel}")
                        except Exception:
                            pass

            # 3. Przypięte czaty + ich pełne bazy, adnotacje, podsumowania i brain/
            packed_cids = []
            for cid in chat_ids:
                cid = cid.strip()
                if not cid:
                    continue

                # 3a. Spójny snapshot bazy <cid>.db (z uwzględnieniem WAL)
                src_db = paths["conversations_dir"] / f"{cid}.db"
                if src_db.is_file():
                    snap_db = tmp_stage / f"{cid}.db"
                    if snapshot_sqlite(src_db, snap_db):
                        tw.add(str(snap_db), arcname=f"conversations/{cid}.db")
                        try:
                            snap_db.unlink()
                        except Exception:
                            pass

                # 3b. Wiersze conversation_summaries.db (odczyt przed adnotacją, żeby znać tytuł zapasowy)
                sum_payload = _export_chat_summary_payload(paths, cid)
                sum_title = ""
                if isinstance(sum_payload.get("summary"), dict):
                    sum_title = str(sum_payload["summary"].get("title") or "")

                # 3c. Adnotacja <cid>.pbtxt
                ann_txt = annotations_raw.get(cid, "")
                if cid in pinned_ids:
                    ann_txt = _ensure_pbtxt_pinned(ann_txt, title=sum_title)
                if ann_txt:
                    ann_bytes = ann_txt.encode("utf-8")
                    ati = tarfile.TarInfo(name=f"annotations/{cid}.pbtxt")
                    ati.size = len(ann_bytes)
                    ati.mtime = int(time.time())
                    tw.addfile(ati, io.BytesIO(ann_bytes))

                # 3d. chapter_titles/<cid>.pb
                chap_file = paths["chapter_titles_dir"] / f"{cid}.pb"
                if chap_file.is_file():
                    try:
                        tw.add(str(chap_file), arcname=f"chapter_titles/{cid}.pb")
                    except Exception:
                        pass

                # 3e. Zapis podsumowań i FTS5 do JSON (z zakodowanymi blobami bytes -> __b64__)
                sum_bytes = json.dumps(_encode_json_safe(sum_payload), ensure_ascii=False).encode("utf-8")
                sti = tarfile.TarInfo(name=f"sync_summaries/{cid}.json")
                sti.size = len(sum_bytes)
                sti.mtime = int(time.time())
                tw.addfile(sti, io.BytesIO(sum_bytes))

                # 3f. Folder brain/<cid>/
                b_dir = paths["brain_dir"] / cid
                if b_dir.is_dir():
                    for root, dirs, files in os.walk(b_dir):
                        rel = os.path.relpath(root, b_dir)
                        parts = rel.split(os.sep) if rel != "." else []
                        if any(p in BRAIN_SKIP_DIRS for p in parts):
                            dirs[:] = []
                            continue
                        if not include_scratch and parts and parts[0] == "scratch":
                            dirs[:] = []
                            continue
                        for f in files:
                            if f in BRAIN_SKIP_FILES or f.endswith(".tmp"):
                                continue
                            fp = Path(root) / f
                            rel_brain = fp.relative_to(b_dir).as_posix()
                            try:
                                tw.add(str(fp), arcname=f"brain/{cid}/{rel_brain}")
                            except Exception:
                                pass

                packed_cids.append(cid)

            # 4. Marker potwierdzający kompletność strumienia TAR (chroni przed cichym urwaniem)
            done_bytes = json.dumps(
                {"status": "ok", "chats": packed_cids, "count": len(packed_cids)},
                ensure_ascii=False
            ).encode("utf-8")
            dti = tarfile.TarInfo(name="sync_complete.json")
            dti.size = len(done_bytes)
            dti.mtime = int(time.time())
            tw.addfile(dti, io.BytesIO(done_bytes))
    finally:
        shutil.rmtree(tmp_stage, ignore_errors=True)


def _create_backup(paths, chat_ids):
    """Tworzy kopię zapasową nadpisywanych plików w ~/.gemini/.sync_backup_<ts> (zachowuje maks. 3 ostatnie)."""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_root = paths["gemini_dir"] / f".sync_backup_{ts}"
    backup_root.mkdir(parents=True, exist_ok=True)

    for key in ("gemini_md", "config_json", "mcp_config_json"):
        p = paths[key]
        if p.is_file():
            dst = backup_root / "config" / p.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)

    if paths["app_storage"].is_file():
        dst = backup_root / "app_storage.json"
        shutil.copy2(paths["app_storage"], dst)

    if paths["summaries_db"].is_file():
        snapshot_sqlite(paths["summaries_db"], backup_root / "conversation_summaries.db")

    for cid in chat_ids:
        dbp = paths["conversations_dir"] / f"{cid}.db"
        if dbp.is_file():
            snapshot_sqlite(dbp, backup_root / "conversations" / f"{cid}.db")
        annp = paths["annotations_dir"] / f"{cid}.pbtxt"
        if annp.is_file():
            dst = backup_root / "annotations" / f"{cid}.pbtxt"
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(annp, dst)

    # Sprzątamy starsze backupy powyżej 3 sztuk
    try:
        all_backups = sorted(
            [p for p in paths["gemini_dir"].iterdir() if p.is_dir() and p.name.startswith(".sync_backup_")],
            key=lambda p: p.name
        )
        for old in all_backups[:-3]:
            shutil.rmtree(old, ignore_errors=True)
    except Exception:
        pass

    return backup_root


def _merge_summaries_into_local_db(paths, sync_sum_dir: Path, src_home: str, dst_home: str):
    if not sync_sum_dir.is_dir():
        return 0
    json_files = list(sync_sum_dir.glob("*.json"))
    if not json_files:
        return 0

    db_path = paths["summaries_db"]
    if not db_path.exists():
        # Jeśli drugi PC jest zupełnie świeży i nie ma jeszcze bazy podsumowań,
        # zakładamy ją o identycznym schemacie
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path))
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS `conversation_summaries` (
                `conversation_id` text PRIMARY KEY,
                `title` text NOT NULL DEFAULT "",
                `preview` text NOT NULL DEFAULT "",
                `step_count` integer NOT NULL DEFAULT 0,
                `last_modified_time` datetime NOT NULL DEFAULT "",
                `workspace_uris` text NOT NULL DEFAULT "",
                `status` text NOT NULL DEFAULT "CASCADE_RUN_STATUS_IDLE",
                `source` text NOT NULL DEFAULT "",
                `project_id` text NOT NULL DEFAULT "outside-of-project",
                `agent_name` text NOT NULL DEFAULT "",
                `parent_conversation_id` text NOT NULL DEFAULT "",
                `nesting_depth` integer NOT NULL DEFAULT 0,
                `battle_id` text NOT NULL DEFAULT "",
                `winning_conversation_id` text NOT NULL DEFAULT "",
                `not_fully_idle` numeric NOT NULL DEFAULT false,
                `killed` numeric NOT NULL DEFAULT false,
                `last_user_input_time` datetime NOT NULL DEFAULT "",
                `last_user_input_step_index` integer NOT NULL DEFAULT -1,
                `app_data_dir` text NOT NULL DEFAULT "antigravity",
                `raw_summary` blob,
                `group_id` text NOT NULL DEFAULT ""
            );
            CREATE TABLE IF NOT EXISTS `conversation_parents` (
                `conversation_id` TEXT PRIMARY KEY,
                `parent_id` TEXT NOT NULL
            ) WITHOUT ROWID;
            CREATE VIRTUAL TABLE IF NOT EXISTS conversations_fts USING fts5(
                conversation_id UNINDEXED,
                chunk_index UNINDEXED,
                chunk_first_step UNINDEXED,
                chunk_last_step UNINDEXED,
                last_modified_time UNINDEXED,
                step_count UNINDEXED,
                last_step_created_at UNINDEXED,
                archived UNINDEXED,
                user_step_byte_offsets UNINDEXED,
                agent_step_byte_offsets UNINDEXED,
                title,
                workspace,
                project,
                user_body,
                agent_body,
                tokenize = 'unicode61 remove_diacritics 2',
                prefix = '1 2 3'
            );
        """)
        conn.close()

    conn = sqlite3.connect(str(db_path), timeout=10.0)
    merged_count = 0
    try:
        existing_cols = {r[1] for r in conn.execute("PRAGMA table_info(conversation_summaries)").fetchall()}
        has_parents = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='conversation_parents'").fetchone())
        has_fts = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='conversations_fts'").fetchone())

        for jf in json_files:
            cid = jf.stem
            data = _decode_json_safe(read_json_safe(jf, {}))
            summary = data.get("summary")
            if summary and existing_cols:
                row_dict = dict(summary)
                raw_b64 = row_dict.pop("raw_summary_b64", None)
                if raw_b64 is not None and not isinstance(raw_b64, (bytes, bytearray)):
                    row_dict["raw_summary"] = base64.b64decode(raw_b64)
                elif isinstance(raw_b64, (bytes, bytearray)):
                    row_dict["raw_summary"] = bytes(raw_b64)
                elif "raw_summary" not in row_dict:
                    row_dict["raw_summary"] = None
                if "workspace_uris" in row_dict and isinstance(row_dict["workspace_uris"], str):
                    row_dict["workspace_uris"] = remap_path_text(row_dict["workspace_uris"], src_home, dst_home)

                valid_cols = [k for k in row_dict.keys() if k in existing_cols]
                if valid_cols:
                    cols_sql = ", ".join(f"`{c}`" for c in valid_cols)
                    ph_sql = ", ".join("?" for _ in valid_cols)
                    vals = [row_dict[c] for c in valid_cols]
                    conn.execute(f"INSERT OR REPLACE INTO conversation_summaries ({cols_sql}) VALUES ({ph_sql})", vals)
                    merged_count += 1

            if has_parents:
                for pr in data.get("parents", []):
                    conn.execute(
                        "INSERT OR REPLACE INTO conversation_parents (conversation_id, parent_id) VALUES (?, ?)",
                        (pr["conversation_id"], pr["parent_id"])
                    )

            if has_fts and data.get("fts"):
                conn.execute("DELETE FROM conversations_fts WHERE conversation_id = ?", (cid,))
                for fr in data["fts"]:
                    ws_val = remap_path_text(fr.get("workspace", "") or "", src_home, dst_home)
                    conn.execute(
                        """INSERT INTO conversations_fts (
                            conversation_id, chunk_index, chunk_first_step, chunk_last_step,
                            last_modified_time, step_count, last_step_created_at, archived,
                            user_step_byte_offsets, agent_step_byte_offsets,
                            title, workspace, project, user_body, agent_body
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            fr.get("conversation_id", cid),
                            fr.get("chunk_index", 0),
                            fr.get("chunk_first_step", 0),
                            fr.get("chunk_last_step", 0),
                            fr.get("last_modified_time", ""),
                            fr.get("step_count", 0),
                            fr.get("last_step_created_at", ""),
                            fr.get("archived", 0),
                            fr.get("user_step_byte_offsets", b""),
                            fr.get("agent_step_byte_offsets", b""),
                            fr.get("title", ""),
                            ws_val,
                            fr.get("project", ""),
                            fr.get("user_body", ""),
                            fr.get("agent_body", ""),
                        )
                    )

        conn.commit()
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
    finally:
        conn.close()
    return merged_count


def apply_staged_sync_pack(stage_dir: Path, include_configs=True, auto_restart_agy=True, status_cb=None):
    """
    Scala pobraną i rozpakowaną paczkę TAR ze stanem lokalnym Antigravity.
    Nic nie usuwa: dodaje lub aktualizuje przypięte czaty, scala reguły GEMINI.md,
    konfiguracje JSON, pluginy, adnotacje oraz kolejność przypiętych czatów.
    """
    def log_status(msg):
        if status_cb:
            status_cb(msg)

    complete_marker = read_json_safe(stage_dir / "sync_complete.json", None)
    if not isinstance(complete_marker, dict) or complete_marker.get("status") != "ok":
        raise RuntimeError("Paczka synchronizacji z sieci została przerwana przed ukończeniem (brak znacznika kompletności) — przerwano bezpiecznie bez wprowadzania zmian.")

    paths = get_agy_paths()
    meta = read_json_safe(stage_dir / "manifest_meta.json", {})
    src_home = meta.get("homeDir", "")
    dst_home = str(paths["home_dir"])

    imported_db_files = list((stage_dir / "conversations").glob("*.db")) if (stage_dir / "conversations").is_dir() else []
    imported_cids = [p.stem for p in imported_db_files]

    # Zbieramy też cids z annotations jeśli baza już istnieje
    if (stage_dir / "annotations").is_dir():
        for ap in (stage_dir / "annotations").glob("*.pbtxt"):
            if ap.stem not in imported_cids:
                imported_cids.append(ap.stem)

    log_status("Tworzenie kopii zapasowej przed scaleniem...")
    backup_dir = _create_backup(paths, imported_cids)

    was_running = is_antigravity_running()
    if was_running:
        log_status("Zamykanie Antigravity na czas bezpiecznego scalenia bazy...")
        stop_antigravity_gracefully()

    try:
        # 1. Pliki czatów (.db, annotations, chapter_titles, brain)
        paths["conversations_dir"].mkdir(parents=True, exist_ok=True)
        local_steps_map = {}
        if paths["summaries_db"].exists():
            tmp_s_dir = Path(tempfile.mkdtemp(prefix="agy_lchk_"))
            tmp_s = tmp_s_dir / "s.db"
            s_conn = None
            try:
                if snapshot_sqlite(paths["summaries_db"], tmp_s) and imported_cids:
                    s_conn = sqlite3.connect(str(tmp_s))
                    ph = ",".join("?" * len(imported_cids))
                    for row in s_conn.execute(
                        f"SELECT conversation_id, step_count FROM conversation_summaries WHERE conversation_id IN ({ph})",
                        imported_cids
                    ).fetchall():
                        local_steps_map[row[0]] = int(row[1] or 0)
            except Exception:
                pass
            finally:
                if s_conn is not None:
                    try:
                        s_conn.close()
                    except Exception:
                        pass
                shutil.rmtree(tmp_s_dir, ignore_errors=True)

        skipped_older_db_cids = set()
        for dbp in imported_db_files:
            cid = dbp.stem
            dst_db = paths["conversations_dir"] / f"{cid}.db"
            inc_sum = read_json_safe(stage_dir / "sync_summaries" / f"{cid}.json", {}).get("summary") or {}
            inc_steps = int(inc_sum.get("step_count", 0) or 0)
            loc_steps = local_steps_map.get(cid, -1)
            if dst_db.exists() and loc_steps > inc_steps and inc_steps > 0:
                skipped_older_db_cids.add(cid)
                continue
            shutil.copy2(dbp, dst_db)
            for suf in ("-wal", "-shm"):
                stale = paths["conversations_dir"] / f"{cid}.db{suf}"
                if stale.exists():
                    try:
                        stale.unlink()
                    except Exception:
                        pass

        if (stage_dir / "annotations").is_dir():
            paths["annotations_dir"].mkdir(parents=True, exist_ok=True)
            for ap in (stage_dir / "annotations").glob("*.pbtxt"):
                txt = ap.read_text(encoding="utf-8", errors="ignore")
                txt = _ensure_pbtxt_pinned(txt)
                (paths["annotations_dir"] / ap.name).write_text(txt, encoding="utf-8")

        if (stage_dir / "chapter_titles").is_dir():
            paths["chapter_titles_dir"].mkdir(parents=True, exist_ok=True)
            for cp in (stage_dir / "chapter_titles").glob("*"):
                if cp.is_file():
                    shutil.copy2(cp, paths["chapter_titles_dir"] / cp.name)

        if (stage_dir / "brain").is_dir():
            for chat_brain in (stage_dir / "brain").iterdir():
                if not chat_brain.is_dir():
                    continue
                dst_b = paths["brain_dir"] / chat_brain.name
                for root, dirs, files in os.walk(chat_brain):
                    rel_r = os.path.relpath(root, chat_brain)
                    target_r = dst_b if rel_r == "." else (dst_b / rel_r)
                    target_r.mkdir(parents=True, exist_ok=True)
                    for fn in files:
                        shutil.copy2(os.path.join(root, fn), target_r / fn)

        # 2. Scalenie conversation_summaries.db
        log_status("Scalanie indeksu przypiętych czatów SQLite...")
        sync_sum_stage = stage_dir / "sync_summaries"
        for cid in skipped_older_db_cids:
            jp = sync_sum_stage / f"{cid}.json"
            if jp.exists():
                try:
                    jp.unlink()
                except Exception:
                    pass
        summaries_merged = _merge_summaries_into_local_db(paths, sync_sum_stage, src_home, dst_home)

        # 3. Konfiguracje globalne (GEMINI.md, config.json, mcp_config.json, projects, pluginy/skille)
        cfg_changes = []
        if include_configs:
            log_status("Scalanie reguł, skilli, pluginów i konfiguracji...")
            paths["config_dir"].mkdir(parents=True, exist_ok=True)

            # GEMINI.md
            r_md = meta.get("geminiMd", "")
            l_md = paths["gemini_md"].read_text(encoding="utf-8", errors="ignore") if paths["gemini_md"].is_file() else ""
            if r_md.strip():
                merged_md = merge_markdown_rules(l_md, r_md)
                if merged_md.strip() != l_md.strip():
                    paths["gemini_md"].write_text(merged_md, encoding="utf-8")
                    cfg_changes.append("GEMINI.md")

            # config.json
            r_cfg = meta.get("configJson", {})
            l_cfg = read_json_safe(paths["config_json"], {})
            if r_cfg:
                merged_cfg = merge_config_json(l_cfg, r_cfg, src_home, dst_home)
                if json.dumps(merged_cfg, sort_keys=True) != json.dumps(l_cfg, sort_keys=True):
                    paths["config_json"].write_text(json.dumps(merged_cfg, indent=2, ensure_ascii=False), encoding="utf-8")
                    cfg_changes.append("config.json")

            # mcp_config.json
            r_mcp = meta.get("mcpConfigJson", {})
            l_mcp = read_json_safe(paths["mcp_config_json"], {})
            if r_mcp:
                merged_mcp = merge_mcp_json(l_mcp, r_mcp, src_home, dst_home)
                if json.dumps(merged_mcp, sort_keys=True) != json.dumps(l_mcp, sort_keys=True):
                    paths["mcp_config_json"].write_text(json.dumps(merged_mcp, indent=2, ensure_ascii=False), encoding="utf-8")
                    cfg_changes.append("mcp_config.json")

            # projects/*.json
            r_projects = meta.get("projects", {})
            if r_projects:
                paths["projects_dir"].mkdir(parents=True, exist_ok=True)
                for fname, pdata in r_projects.items():
                    dst_p = paths["projects_dir"] / fname
                    if not dst_p.exists():
                        remapped_proj = remap_user_paths(pdata, src_home, dst_home)
                        dst_p.write_text(json.dumps(remapped_proj, indent=2, ensure_ascii=False), encoding="utf-8")
                        cfg_changes.append(f"project:{fname}")

            # config_files/ (skille, pluginy, reguły, sidecary)
            cfg_files_stage = stage_dir / "config_files"
            if cfg_files_stage.is_dir():
                copied_plugins = 0
                for root, dirs, files in os.walk(cfg_files_stage):
                    rel_r = os.path.relpath(root, cfg_files_stage)
                    target_r = paths["config_dir"] if rel_r == "." else (paths["config_dir"] / rel_r)
                    target_r.mkdir(parents=True, exist_ok=True)
                    for fn in files:
                        src_f = Path(root) / fn
                        dst_f = target_r / fn
                        if not dst_f.exists() or src_f.stat().st_mtime > dst_f.stat().st_mtime + 1.0:
                            shutil.copy2(src_f, dst_f)
                            copied_plugins += 1
                if copied_plugins:
                    cfg_changes.append(f"{copied_plugins} plików skilli/pluginów")

        # 4. Scalenie kolejności przypiętych czatów i projektów w app_storage.json
        r_pinned_order = meta.get("pinnedOrder", [])
        r_proj_order = meta.get("projectsOrder", [])
        imported_pinned = [
            cid for cid in imported_cids
            if (stage_dir / "annotations" / f"{cid}.pbtxt").is_file()
            and _parse_pbtxt_annotation((stage_dir / "annotations" / f"{cid}.pbtxt").read_text(encoding="utf-8", errors="ignore"))[0]
        ]
        raw_new_pinned = list(dict.fromkeys(r_pinned_order + imported_pinned))
        all_new_pinned = [
            cid for cid in raw_new_pinned
            if (paths["conversations_dir"] / f"{cid}.db").is_file()
            or (paths["annotations_dir"] / f"{cid}.pbtxt").is_file()
            or (paths["brain_dir"] / cid).is_dir()
        ]

        if all_new_pinned or r_proj_order:
            paths["app_roaming_dir"].mkdir(parents=True, exist_ok=True)
            app_st = read_json_safe(paths["app_storage"], {})
            changed_app_st = False

            if all_new_pinned:
                cur_order = []
                raw_o = app_st.get("pinned_conversations_order")
                if raw_o:
                    try:
                        cur_order = json.loads(raw_o) if isinstance(raw_o, str) else list(raw_o)
                    except Exception:
                        cur_order = []
                merged_order = list(cur_order)
                for cid in all_new_pinned:
                    if cid not in merged_order:
                        merged_order.append(cid)
                if merged_order != cur_order:
                    app_st["pinned_conversations_order"] = json.dumps(merged_order, separators=(",", ":"))
                    changed_app_st = True

            if r_proj_order:
                cur_po = []
                raw_po = app_st.get("projectsOrder")
                if raw_po:
                    try:
                        cur_po = json.loads(raw_po) if isinstance(raw_po, str) else list(raw_po)
                    except Exception:
                        cur_po = []
                merged_po = list(cur_po)
                for pid in r_proj_order:
                    if pid not in merged_po:
                        merged_po.append(pid)
                if merged_po != cur_po:
                    app_st["projectsOrder"] = json.dumps(merged_po, separators=(",", ":"))
                    changed_app_st = True

            if changed_app_st:
                tmp_st = paths["app_storage"].with_suffix(".json.tmp")
                tmp_st.write_text(json.dumps(app_st, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp_st, paths["app_storage"])

        return {
            "chats_imported": len(imported_cids),
            "summaries_merged": summaries_merged,
            "config_changes": cfg_changes,
            "backup_dir": str(backup_dir),
            "restarted_agy": was_running and auto_restart_agy,
        }
    finally:
        if was_running and auto_restart_agy:
            log_status("Ponowne uruchamianie Antigravity...")
            start_antigravity()


def download_and_apply_sync_pack(
    peer_ip: str,
    peer_port: int,
    chat_ids: list,
    include_configs: bool = True,
    include_scratch: bool = True,
    auto_restart_agy: bool = True,
    progress_cb=None,
    status_cb=None,
):
    """Pobiera strumieniowo paczkę TAR z drugiego PC do katalogu tymczasowego, bezpiecznie rozpakowuje i scala."""
    chats_param = ",".join(chat_ids)
    cfg_flag = "1" if include_configs else "0"
    scr_flag = "1" if include_scratch else "0"
    url = f"http://{peer_ip}:{peer_port}/api/agy/stream_pack?chats={chats_param}&configs={cfg_flag}&include_scratch={scr_flag}"

    stage_dir = Path(tempfile.mkdtemp(prefix="agy_sync_stage_"))
    try:
        if status_cb:
            status_cb("Pobieranie zmian Antigravity z sieci...")

        req = urllib.request.Request(url)
        req.add_header("Cache-Control", "no-cache")
        req.add_header("Connection", "close")
        resp = urllib.request.urlopen(req, timeout=30)
        try:
            if hasattr(resp, "fp") and hasattr(resp.fp, "raw") and hasattr(resp.fp.raw, "_sock"):
                resp.fp.raw._sock.settimeout(180.0)
        except Exception:
            pass

        class _ProgressReader(io.RawIOBase):
            def __init__(self, raw):
                self.raw = raw
                self.read_bytes = 0
                self.last_t = time.time()
                self.last_b = 0

            def read(self, n=-1):
                chunk = self.raw.read(n)
                if chunk:
                    self.read_bytes += len(chunk)
                    self._tick()
                return chunk

            def readinto(self, b):
                n = self.raw.readinto(b)
                if n:
                    self.read_bytes += n
                    self._tick()
                return n

            def readable(self):
                return True

            def _tick(self):
                if progress_cb:
                    now = time.time()
                    el = now - self.last_t
                    if el >= 0.2:
                        spd = ((self.read_bytes - self.last_b) / (1024 * 1024)) / max(0.05, el)
                        self.last_t = now
                        self.last_b = self.read_bytes
                        progress_cb(self.read_bytes, spd)

        pr = _ProgressReader(resp)
        with resp, tarfile.open(fileobj=pr, mode="r|*") as tr:
            for member in tr:
                clean_name = os.path.normpath(member.name).lstrip("/\\")
                if ".." in clean_name.split(os.sep):
                    continue
                member.name = clean_name
                tr.extract(member, path=str(stage_dir))

        if progress_cb:
            progress_cb(pr.read_bytes, 0.0)

        return apply_staged_sync_pack(
            stage_dir,
            include_configs=include_configs,
            auto_restart_agy=auto_restart_agy,
            status_cb=status_cb,
        )
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)

