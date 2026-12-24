"""Universal Windows App & File Launcher (Milestone 17).

Zero API keys required. Indexes:
1) PowerShell `Get-StartApps | ConvertTo-Json` (Win32 + UWP/Store AUMIDs)
2) Start Menu & Desktop `.lnk` shortcuts
3) Steam `appmanifest_*.acf` library games

Supports fuzzy matching (`rapidfuzz` if installed, else `difflib`) + common aliases,
and `open_file_or_folder(query)` for paths & standard Windows user folders.
"""
from __future__ import annotations

import difflib
import json
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)

APP_ALIASES: dict[str, str] = {
    "vscode": "Visual Studio Code",
    "vs code": "Visual Studio Code",
    "code": "Visual Studio Code",
    "chrome": "Google Chrome",
    "google chrome": "Google Chrome",
    "edge": "Microsoft Edge",
    "ms edge": "Microsoft Edge",
    "discord": "Discord",
    "spotify": "Spotify",
    "terminal": "Windows Terminal",
    "wt": "Windows Terminal",
    "calc": "Calculator",
    "calculator": "Calculator",
    "notepad": "Notepad",
    "explorer": "File Explorer",
    "file explorer": "File Explorer",
    "settings": "Settings",
    "steam": "Steam",
    "valorant": "VALORANT",
    "obs": "OBS Studio",
    "vlc": "VLC media player",
    "powershell": "Windows PowerShell",
}

STANDARD_USER_FOLDERS: dict[str, list[str]] = {
    "desktop": ["Desktop"],
    "downloads": ["Downloads"],
    "download": ["Downloads"],
    "documents": ["Documents"],
    "docs": ["Documents"],
    "pictures": ["Pictures"],
    "photos": ["Pictures"],
    "videos": ["Videos"],
    "music": ["Music"],
}

_APP_CACHE: list[dict[str, str]] = []
_CACHE_PATH = Path("data/app_index.json")


def _scan_start_apps() -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    if os.name != "nt":
        return items
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "Get-StartApps | ConvertTo-Json -Compress"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if res.returncode != 0 or not (res.stdout or "").strip():
            return items
        data = json.loads(res.stdout)
        if isinstance(data, dict):
            data = [data]
        if isinstance(data, list):
            for entry in data:
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get("Name") or "").strip()
                appid = str(entry.get("AppID") or "").strip()
                if name and appid:
                    items.append({"name": name, "target": appid, "method": "uwp_aumid"})
    except Exception as exc:
        logger.debug("Get-StartApps scan skipped: %s", exc)
    return items


def _scan_shortcuts() -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    roots = [
        os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs"),
        os.path.expandvars(r"%ProgramData%\Microsoft\Windows\Start Menu\Programs"),
        os.path.expandvars(r"%USERPROFILE%\Desktop"),
        os.path.expandvars(r"%PUBLIC%\Desktop"),
    ]
    seen_targets: set[str] = set()
    for root in roots:
        if not root or "%" in root:
            continue
        p = Path(root)
        try:
            if not p.exists():
                continue
            for dirpath, _dirnames, filenames in os.walk(str(p), onerror=lambda _e: None):
                for fn in filenames:
                    if not fn.lower().endswith(".lnk"):
                        continue
                    full = Path(dirpath) / fn
                    key = str(full).lower()
                    if key in seen_targets:
                        continue
                    seen_targets.add(key)
                    items.append({
                        "name": full.stem,
                        "target": str(full),
                        "method": "shortcut_lnk",
                    })
        except Exception as exc:
            logger.debug("Shortcut scan error in %s: %s", root, exc)
    return items


def _steam_library_dirs() -> list[Path]:
    dirs: list[Path] = []
    candidates = [
        Path(os.path.expandvars(r"%ProgramFiles(x86)%\Steam\steamapps")),
        Path(os.path.expandvars(r"%ProgramFiles%\Steam\steamapps")),
    ]
    for base in candidates:
        if base.exists():
            dirs.append(base)
            vdf = base / "libraryfolders.vdf"
            if vdf.exists():
                try:
                    raw = vdf.read_text(encoding="utf-8", errors="ignore")
                    for m in re.finditer(r'"path"\s+"([^"]+)"', raw):
                        lib = Path(m.group(1).replace("\\\\", "\\")) / "steamapps"
                        if lib.exists() and lib not in dirs:
                            dirs.append(lib)
                except Exception:
                    pass
    return dirs


def _scan_steam_games() -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for lib in _steam_library_dirs():
        try:
            for acf in lib.glob("appmanifest_*.acf"):
                txt = acf.read_text(encoding="utf-8", errors="ignore")
                id_m = re.search(r'"appid"\s+"(\d+)"', txt)
                name_m = re.search(r'"name"\s+"([^"]+)"', txt)
                if id_m and name_m:
                    appid = id_m.group(1)
                    if appid in seen:
                        continue
                    seen.add(appid)
                    items.append({
                        "name": name_m.group(1).strip(),
                        "target": f"steam://rungameid/{appid}",
                        "method": "steam_uri",
                    })
        except Exception as exc:
            logger.debug("Steam scan error in %s: %s", lib, exc)
    return items


def refresh_app_index(save_disk: bool = True) -> dict[str, Any]:
    """Rebuild the Windows app index (StartApps AUMIDs + .lnk shortcuts + Steam games)."""
    global _APP_CACHE
    combined: list[dict[str, str]] = []
    seen_keys: set[tuple[str, str]] = set()
    for entry in _scan_start_apps() + _scan_shortcuts() + _scan_steam_games():
        k = (entry["name"].lower(), entry["method"])
        if k not in seen_keys:
            seen_keys.add(k)
            combined.append(entry)
    _APP_CACHE = combined
    if save_disk:
        try:
            _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            _CACHE_PATH.write_text(json.dumps(combined, indent=2), encoding="utf-8")
        except Exception:
            pass
    return {"ok": True, "count": len(combined)}


def get_app_index() -> list[dict[str, str]]:
    global _APP_CACHE
    if _APP_CACHE:
        return _APP_CACHE
    if _CACHE_PATH.exists():
        try:
            raw = json.loads(_CACHE_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, list) and raw:
                _APP_CACHE = raw
                return _APP_CACHE
        except Exception:
            pass
    refresh_app_index(save_disk=True)
    return _APP_CACHE


def _fuzzy_candidates(query: str, index: list[dict[str, str]], limit: int = 5) -> list[dict[str, Any]]:
    q = (query or "").strip()
    if not q or not index:
        return []
    alias = APP_ALIASES.get(q.lower(), q)
    q_low = alias.lower()

    # Exact case-insensitive match first
    for item in index:
        if item["name"].lower() == q_low:
            return [{**item, "score": 100.0}]

    # Prefix / substring matches
    subs: list[dict[str, Any]] = []
    for item in index:
        n_low = item["name"].lower()
        if n_low.startswith(q_low):
            subs.append({**item, "score": 95.0})
        elif q_low in n_low:
            subs.append({**item, "score": 88.0})
    if subs:
        subs.sort(key=lambda x: (-x["score"], len(x["name"])))
        return subs[:limit]

    names = [x["name"] for x in index]
    try:
        from rapidfuzz import fuzz, process  # type: ignore
        matches = process.extract(alias, names, scorer=fuzz.WRatio, limit=limit)
        out = []
        for m_name, score, idx in matches:
            if score >= 55:
                out.append({**index[idx], "score": float(score)})
        return out
    except Exception:
        close = difflib.get_close_matches(q_low, [n.lower() for n in names], n=limit, cutoff=0.55)
        out = []
        for c in close:
            for item in index:
                if item["name"].lower() == c:
                    ratio = difflib.SequenceMatcher(None, q_low, c).ratio() * 100.0
                    out.append({**item, "score": round(ratio, 1)})
                    break
        return out


def _launch_entry(entry: dict[str, str]) -> dict[str, Any]:
    method = entry["method"]
    target = entry["target"]
    name = entry["name"]
    if method == "uwp_aumid":
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{target}"], shell=False)
        return {"opened": True, "ok": True, "method": "uwp_aumid", "matched_name": name, "target": target}
    if method == "shortcut_lnk":
        os.startfile(target)  # type: ignore[attr-defined]
        return {"opened": True, "ok": True, "method": "shortcut_lnk", "matched_name": name, "target": target}
    if method == "steam_uri":
        os.startfile(target)  # type: ignore[attr-defined]
        return {"opened": True, "ok": True, "method": "steam_uri", "matched_name": name, "target": target}
    os.startfile(target)  # type: ignore[attr-defined]
    return {"opened": True, "ok": True, "method": method, "matched_name": name, "target": target}


def open_app(query: str) -> dict[str, Any]:
    """Launch any Windows Win32/UWP app, Start Menu shortcut, or Steam game by fuzzy name."""
    raw = (query or "").strip()
    if not raw:
        return {"opened": False, "ok": False, "error": "Application name is required."}

    index = get_app_index()
    cands = _fuzzy_candidates(raw, index, limit=5)
    if cands and cands[0]["score"] >= 65.0:
        try:
            return _launch_entry(cands[0])
        except Exception as exc:
            return {
                "opened": False,
                "ok": False,
                "error": f"Failed to launch '{cands[0]['name']}': {exc}",
                "candidates": [c["name"] for c in cands],
            }

    # Try well-known PATH commands only if explicitly executable (e.g. notepad, calc)
    low = raw.lower()
    if low in {"notepad", "calc", "mspaint", "wt", "powershell", "cmd"}:
        try:
            subprocess.Popen([low], shell=False)
            return {"opened": True, "ok": True, "method": "path_exe", "matched_name": low, "target": low}
        except Exception as exc:
            return {"opened": False, "ok": False, "error": str(exc)}

    return {
        "opened": False,
        "ok": False,
        "error": f"Could not find application '{raw}'.",
        "candidates": [c["name"] for c in cands],
    }


def open_file_or_folder(query: str) -> dict[str, Any]:
    """Open an explicit path, standard user folder (Downloads/Desktop/etc.), or file safely."""
    raw = (query or "").strip().strip('"').strip("'")
    if not raw:
        return {"opened": False, "ok": False, "error": "Path or folder name is required."}

    # Clean natural language phrases like "my downloads folder" -> "downloads"
    cleaned = re.sub(r"^(?:my|the)\s+", "", raw, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+(?:folder|directory)$", "", cleaned, flags=re.IGNORECASE).strip()

    if cleaned.lower() in STANDARD_USER_FOLDERS:
        home = Path.home()
        for sub in STANDARD_USER_FOLDERS[cleaned.lower()]:
            cand = home / sub
            if cand.exists():
                try:
                    os.startfile(str(cand))  # type: ignore[attr-defined]
                    return {"opened": True, "ok": True, "method": "user_folder", "matched_name": str(cand)}
                except Exception as exc:
                    return {"opened": False, "ok": False, "error": str(exc)}

    p = Path(os.path.expandvars(cleaned)).expanduser()
    if p.exists():
        try:
            os.startfile(str(p))  # type: ignore[attr-defined]
            return {"opened": True, "ok": True, "method": "os_startfile", "matched_name": str(p)}
        except Exception as exc:
            return {"opened": False, "ok": False, "error": str(exc)}

    return {"opened": False, "ok": False, "error": f"File or folder not found: {raw}"}


def register_windows_launcher_tools(registry: ToolRegistry) -> None:
    registry.register(Tool(
        name="open_app",
        description="Launch any installed Windows application, Store/UWP app, Start Menu shortcut, or Steam game by fuzzy name.",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "App or game name (e.g. Valorant, Discord, Chrome, Settings)."}},
            "required": ["query"],
            "additionalProperties": False,
        },
        handler=open_app,
        tier=1,
    ))
    registry.register(Tool(
        name="open_file_or_folder",
        description="Open a file path or standard user folder (Desktop, Downloads, Documents, Pictures, Videos, Music).",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Folder name or explicit file/folder path."}},
            "required": ["query"],
            "additionalProperties": False,
        },
        handler=open_file_or_folder,
        tier=1,
    ))
    registry.register(Tool(
        name="refresh_app_index",
        description="Rebuild the cached Windows app, shortcut, and Steam game index.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=lambda: refresh_app_index(save_disk=True),
        tier=1,
    ))
