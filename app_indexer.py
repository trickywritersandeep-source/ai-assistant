"""Windows 10/11 application indexer and fuzzy matcher for Cherry."""

from __future__ import annotations

import difflib
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from storage import CherryStorage

logger = logging.getLogger(__name__)

# Common spoken / accent / abbreviation aliases to boost matching accuracy
SPOKEN_ALIASES: dict[str, str] = {
    "vs code": "visual studio code",
    "vscode": "visual studio code",
    "code": "visual studio code",
    "croome": "google chrome",
    "crome": "google chrome",
    "chrome": "google chrome",
    "spotyfi": "spotify",
    "spotifi": "spotify",
    "calc": "calculator",
    "cmd": "command prompt",
    "terminal": "windows terminal",
    "yt": "youtube",
    "notepad plus": "notepad++",
    "word": "microsoft word",
    "excel": "microsoft excel",
    "ppt": "microsoft powerpoint",
    "powerpoint": "microsoft powerpoint",
    "edge": "microsoft edge",
    "explorer": "file explorer",
    "task manager": "taskmgr",
    "settings": "windows settings",
}

SKIP_NAME_KEYWORDS = (
    "uninstall",
    "uninst",
    "setup",
    "installer",
    "updater",
    "readme",
    "help",
    "manual",
    "license",
    "documentation",
    "crashpad",
    "helper",
)


def _should_skip_name(name: str) -> bool:
    lower = name.strip().lower()
    if not lower:
        return True
    return any(tok in lower for tok in SKIP_NAME_KEYWORDS)


class AppIndexer:
    """Discovers Windows applications, caches them to JSON, and fuzzy-matches spoken names."""

    def __init__(self, storage: CherryStorage | None = None) -> None:
        self.storage = storage or CherryStorage()
        self._apps: dict[str, str] = {}

    def get_index(self, force_refresh: bool = False) -> dict[str, str]:
        """Return cached app index, scanning only on first run or when force_refresh is True."""
        if not force_refresh:
            if self._apps:
                return self._apps
            cached = self.storage.load_app_index()
            apps = cached.get("apps", {})
            if apps:
                self._apps = apps
                return self._apps
        return self.refresh_index()

    def refresh_index(self) -> dict[str, str]:
        """Scan Start Menu, Registry App Paths, UWP apps, and common install folders."""
        discovered: dict[str, str] = {}

        if sys.platform == "win32":
            for source in (
                self._scan_start_menu_shortcuts(),
                self._scan_registry_app_paths(),
                self._scan_builtin_tools(),
                self._scan_common_install_dirs(),
                self._scan_uwp_start_apps(),
            ):
                for name, target in source.items():
                    discovered.setdefault(name, target)

        self._apps = discovered
        self.storage.save_app_index(discovered)
        logger.info("Indexed %d Windows applications.", len(discovered))
        return discovered

    def _scan_builtin_tools(self) -> dict[str, str]:
        results: dict[str, str] = {}
        system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        sys32 = system_root / "System32"
        builtins = {
            "Notepad": sys32 / "notepad.exe",
            "Calculator": sys32 / "calc.exe",
            "Paint": sys32 / "mspaint.exe",
            "Command Prompt": sys32 / "cmd.exe",
            "File Explorer": system_root / "explorer.exe",
            "Task Manager": sys32 / "Taskmgr.exe",
            "Snipping Tool": sys32 / "SnippingTool.exe",
            "Windows PowerShell": sys32 / "WindowsPowerShell" / "v1.0" / "powershell.exe",
            "Control Panel": sys32 / "control.exe",
        }
        for label, exe_path in builtins.items():
            if exe_path.exists():
                results[label] = str(exe_path)
        return results

    def _scan_start_menu_shortcuts(self) -> dict[str, str]:
        results: dict[str, str] = {}
        start_dirs = [
            Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
            / "Microsoft"
            / "Windows"
            / "Start Menu"
            / "Programs",
        ]

        shell = None
        try:
            import win32com.client  # type: ignore

            shell = win32com.client.Dispatch("WScript.Shell")
        except Exception:
            shell = None

        for base_dir in start_dirs:
            if not base_dir.exists():
                continue
            for lnk_path in base_dir.rglob("*.lnk"):
                app_name = lnk_path.stem.strip()
                if _should_skip_name(app_name):
                    continue
                launch_target = str(lnk_path)
                if shell is not None:
                    try:
                        shortcut = shell.CreateShortcut(str(lnk_path))
                        target = (shortcut.TargetPath or "").strip()
                        args = (shortcut.Arguments or "").strip()
                        if target and Path(target).exists() and not args:
                            if not _should_skip_name(Path(target).stem):
                                launch_target = target
                    except Exception:
                        pass
                results.setdefault(app_name, launch_target)
        return results

    def _scan_registry_app_paths(self) -> dict[str, str]:
        results: dict[str, str] = {}
        try:
            import winreg
        except ImportError:
            return results

        subkey_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, subkey_path) as root_key:
                    index = 0
                    while True:
                        try:
                            sub_name = winreg.EnumKey(root_key, index)
                            index += 1
                        except OSError:
                            break
                        try:
                            with winreg.OpenKey(root_key, sub_name) as app_key:
                                raw_val, _ = winreg.QueryValueEx(app_key, "")
                        except OSError:
                            continue
                        if not isinstance(raw_val, str):
                            continue
                        exe_str = os.path.expandvars(raw_val.strip().strip('"'))
                        exe_path = Path(exe_str)
                        if exe_path.exists() and not _should_skip_name(exe_path.stem):
                            friendly = Path(sub_name).stem.replace(".exe", "").strip()
                            if friendly:
                                results.setdefault(friendly, str(exe_path))
            except OSError:
                continue
        return results

    def _scan_common_install_dirs(self) -> dict[str, str]:
        results: dict[str, str] = {}
        candidate_roots = [
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
        ]
        for root in candidate_roots:
            if not root.exists():
                continue
            try:
                for entry in root.iterdir():
                    if not entry.is_dir():
                        continue
                    # Check shallow depth (top dir and immediate bin/) to keep scan fast
                    for search_dir in (entry, entry / "bin", entry / "app"):
                        if not search_dir.is_dir():
                            continue
                        try:
                            for exe in search_dir.glob("*.exe"):
                                if _should_skip_name(exe.stem):
                                    continue
                                if exe.stem.lower() == entry.name.lower() or search_dir == entry:
                                    results.setdefault(exe.stem, str(exe))
                        except OSError:
                            continue
            except OSError:
                continue
        return results

    def _scan_uwp_start_apps(self) -> dict[str, str]:
        results: dict[str, str] = {}
        ps_cmd = "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=12,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return results
            parsed = json.loads(proc.stdout.strip())
            if isinstance(parsed, dict):
                parsed = [parsed]
            if not isinstance(parsed, list):
                return results
            for item in parsed:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("Name") or "").strip()
                app_id = str(item.get("AppID") or "").strip()
                if not name or not app_id or _should_skip_name(name):
                    continue
                # Store UWP / StartApp launch URI
                uri = f"shell:AppsFolder\\{app_id}" if "!" in app_id or "\\" not in app_id else app_id
                results.setdefault(name, uri)
        except Exception as exc:
            logger.debug("Get-StartApps scan skipped: %s", exc)
        return results

    def learn_path(self, spoken_name: str, actual_path: str) -> None:
        """Persist a user-corrected app launch path into memory.json."""
        self.storage.save_learned_path(spoken_name, actual_path)
        logger.info("Learned app path: %r -> %s", spoken_name, actual_path)

    def match_app(self, query: str, min_score: float = 55.0) -> tuple[str, str, float] | None:
        """Find best matching (app_name, path_or_uri, score_0_to_100) for a spoken query."""
        raw_query = query.strip()
        if not raw_query:
            return None

        # 1. Check user-learned paths in memory.json first
        learned = self.storage.get_learned_path(raw_query)
        if learned:
            return (raw_query, learned, 100.0)

        normalized = SPOKEN_ALIASES.get(raw_query.lower(), raw_query).strip().lower()
        if normalized != raw_query.lower():
            learned_alias = self.storage.get_learned_path(normalized)
            if learned_alias:
                return (normalized, learned_alias, 100.0)

        apps = self.get_index()
        if not apps:
            return None

        # Exact case-insensitive match
        for name, target in apps.items():
            if name.lower() == normalized or name.lower() == raw_query.lower():
                return (name, target, 100.0)

        # Fuzzy match via rapidfuzz (preferred) or difflib fallback
        candidates = list(apps.keys())
        best_name: str | None = None
        best_score: float = 0.0

        try:
            from rapidfuzz import fuzz, process  # type: ignore

            lower_map = {name.lower(): name for name in candidates}
            lower_keys = list(lower_map.keys())
            match_norm = process.extractOne(normalized, lower_keys, scorer=fuzz.WRatio)
            match_raw = process.extractOne(raw_query.lower(), lower_keys, scorer=fuzz.WRatio)
            chosen = match_norm
            if match_raw and (not chosen or match_raw[1] > chosen[1]):
                chosen = match_raw
            if chosen:
                best_name = lower_map[chosen[0]]
                best_score = float(chosen[1])
        except ImportError:
            for name in candidates:
                name_low = name.lower()
                s1 = difflib.SequenceMatcher(None, normalized, name_low).ratio() * 100.0
                s2 = difflib.SequenceMatcher(None, raw_query.lower(), name_low).ratio() * 100.0
                score = max(s1, s2)
                if normalized in name_low:
                    score = max(score, 85.0)
                if score > best_score:
                    best_score = score
                    best_name = name

        if best_name and best_score >= min_score:
            return (best_name, apps[best_name], round(best_score, 2))
        return None


if __name__ == "__main__":
    indexer = AppIndexer()
    idx = indexer.get_index()
    print(f"Indexed apps count: {len(idx)}")
    for probe in ("vs code", "spotyfi", "croome", "notepad"):
        print(probe, "->", indexer.match_app(probe))
