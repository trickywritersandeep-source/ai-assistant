"""Thread-safe, atomic JSON storage for Cherry (stdlib only, strictly no SQL)."""

from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

VALID_ROLES = frozenset({"user", "cherry", "tool"})

DEFAULT_MEMORY: dict[str, Any] = {
    "user_name": "",
    "admin_name": "",
    "preferred_voice": "Aoede",
    "preferred_languages": ["en", "tenglish"],
    "learned_app_paths": {},
    "failed_app_queries": [],
    "macros": {
        "coding mode": [
            {"tool": "open_app", "args": {"name": "Visual Studio Code"}},
            {"tool": "control_volume", "args": {"level_or_delta": 25}},
        ],
        "study mode": [
            {"tool": "minimize_all_apps", "args": {}},
            {"tool": "control_brightness", "args": {"level": 70}},
            {"tool": "control_volume", "args": {"level_or_delta": 20}},
        ],
    },
    "preferences": {},
}


class CherryStorage:
    """Thread-safe JSON persistence manager with atomic writes via os.replace()."""

    def __init__(self, data_dir: Path | str | None = None) -> None:
        base = Path(data_dir) if data_dir is not None else Path(__file__).resolve().parent / "data"
        self.data_dir: Path = base
        self.chat_logs_dir: Path = self.data_dir / "chat_logs"
        self.memory_file: Path = self.data_dir / "memory.json"
        self.app_index_file: Path = self.data_dir / "app_index.json"
        self._lock = threading.RLock()
        self.ensure_dirs()

    def ensure_dirs(self) -> None:
        """Ensure data/ and data/chat_logs/ directories exist."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.chat_logs_dir.mkdir(parents=True, exist_ok=True)

    def _atomic_write_json(self, target_path: Path, payload: Any) -> None:
        """Write JSON atomically using a temporary file and os.replace()."""
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target_path.with_name(f".{target_path.name}.{uuid.uuid4().hex}.tmp")
        serialized = json.dumps(payload, indent=2, ensure_ascii=False)
        try:
            with open(tmp_path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(serialized)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, target_path)
        except Exception:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise

    def _read_json(self, target_path: Path, default: Any) -> Any:
        """Read JSON from disk, returning a fresh copy of default if missing or invalid."""
        if not target_path.exists():
            return json.loads(json.dumps(default))
        try:
            raw = target_path.read_text(encoding="utf-8").strip()
            if not raw:
                return json.loads(json.dumps(default))
            return json.loads(raw)
        except (OSError, json.JSONDecodeError):
            return json.loads(json.dumps(default))

    # ------------------------------------------------------------------
    # Daily Chat Logs: data/chat_logs/YYYY-MM-DD.json
    # ------------------------------------------------------------------
    def _chat_log_path(self, date_str: str | None = None) -> Path:
        day = date_str or datetime.now().strftime("%Y-%m-%d")
        return self.chat_logs_dir / f"{day}.json"

    def append_chat_turn(
        self,
        role: str,
        content: str,
        metadata: dict[str, Any] | None = None,
        date_str: str | None = None,
    ) -> dict[str, Any]:
        """Append a conversation turn to today's chat log JSON file."""
        normalized_role = role.strip().lower()
        if normalized_role not in VALID_ROLES:
            raise ValueError(f"Invalid chat role {role!r}; expected one of {sorted(VALID_ROLES)}")

        turn = {
            "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
            "role": normalized_role,
            "content": content,
            "metadata": dict(metadata) if metadata else {},
        }

        with self._lock:
            log_path = self._chat_log_path(date_str)
            turns = self._read_json(log_path, [])
            if not isinstance(turns, list):
                turns = []
            turns.append(turn)
            self._atomic_write_json(log_path, turns)
        return turn

    def get_recent_turns(self, n: int = 10, date_str: str | None = None) -> list[dict[str, Any]]:
        """Return the last n turns from today's (or specified date's) chat log."""
        if n <= 0:
            return []
        with self._lock:
            log_path = self._chat_log_path(date_str)
            turns = self._read_json(log_path, [])
            if not isinstance(turns, list):
                return []
            return list(turns[-n:])

    # ------------------------------------------------------------------
    # Memory: data/memory.json
    # ------------------------------------------------------------------
    def load_memory(self) -> dict[str, Any]:
        """Load user memory, initializing defaults if not present."""
        with self._lock:
            data = self._read_json(self.memory_file, DEFAULT_MEMORY)
            if not isinstance(data, dict):
                data = json.loads(json.dumps(DEFAULT_MEMORY))
            merged = json.loads(json.dumps(DEFAULT_MEMORY))
            merged.update(data)
            if not isinstance(merged.get("learned_app_paths"), dict):
                merged["learned_app_paths"] = {}
            if not isinstance(merged.get("macros"), dict):
                merged["macros"] = {}
            if not isinstance(merged.get("failed_app_queries"), list):
                merged["failed_app_queries"] = []
            if not self.memory_file.exists():
                self._atomic_write_json(self.memory_file, merged)
            return merged

    def save_memory(self, memory: dict[str, Any]) -> None:
        """Persist the full memory dictionary atomically."""
        with self._lock:
            self._atomic_write_json(self.memory_file, memory)

    def update_memory(self, **fields: Any) -> dict[str, Any]:
        """Merge top-level fields into memory.json and save atomically."""
        with self._lock:
            memory = self.load_memory()
            memory.update(fields)
            self._atomic_write_json(self.memory_file, memory)
            return memory

    def get_learned_path(self, spoken_name: str) -> str | None:
        """Look up a previously learned path for a spoken app name."""
        key = spoken_name.strip().lower()
        if not key:
            return None
        with self._lock:
            memory = self.load_memory()
            value = memory.get("learned_app_paths", {}).get(key)
            return str(value) if value else None

    def save_learned_path(self, spoken_name: str, actual_path: str) -> dict[str, Any]:
        """Save a user-corrected mapping from spoken app name to launch path/URI."""
        key = spoken_name.strip().lower()
        if not key:
            raise ValueError("spoken_name cannot be empty")
        with self._lock:
            memory = self.load_memory()
            memory.setdefault("learned_app_paths", {})[key] = actual_path.strip()
            self._atomic_write_json(self.memory_file, memory)
            return memory

    def record_failed_app_query(self, spoken_name: str) -> None:
        """Record an unrecognized app query for later improvement."""
        query = spoken_name.strip().lower()
        if not query:
            return
        with self._lock:
            memory = self.load_memory()
            failed = memory.setdefault("failed_app_queries", [])
            if query not in failed:
                failed.append(query)
                if len(failed) > 100:
                    memory["failed_app_queries"] = failed[-100:]
                self._atomic_write_json(self.memory_file, memory)

    def get_macro(self, macro_name: str) -> list[dict[str, Any]] | None:
        """Retrieve a custom multi-step macro by case-insensitive name."""
        target = macro_name.strip().lower()
        if not target:
            return None
        with self._lock:
            memory = self.load_memory()
            macros = memory.get("macros", {})
            for key, steps in macros.items():
                if key.strip().lower() == target and isinstance(steps, list):
                    return list(steps)
            return None

    def save_macro(self, macro_name: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
        """Create or update a named macro in memory.json."""
        key = macro_name.strip().lower()
        if not key:
            raise ValueError("macro_name cannot be empty")
        with self._lock:
            memory = self.load_memory()
            memory.setdefault("macros", {})[key] = steps
            self._atomic_write_json(self.memory_file, memory)
            return memory

    # ------------------------------------------------------------------
    # App Index: data/app_index.json
    # ------------------------------------------------------------------
    def load_app_index(self) -> dict[str, Any]:
        """Load cached Windows application index from data/app_index.json."""
        default_index = {"updated_at": None, "apps": {}}
        with self._lock:
            data = self._read_json(self.app_index_file, default_index)
            if not isinstance(data, dict) or not isinstance(data.get("apps"), dict):
                return default_index
            return data

    def save_app_index(self, apps: dict[str, str]) -> dict[str, Any]:
        """Persist discovered app-name-to-path/URI mapping atomically."""
        payload = {
            "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "apps": dict(sorted(apps.items(), key=lambda item: item[0].lower())),
        }
        with self._lock:
            self._atomic_write_json(self.app_index_file, payload)
            return payload


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory(prefix="cherry_storage_test_") as tmp_dir:
        store = CherryStorage(Path(tmp_dir))

        # 1. Chat log append & recent retrieval
        store.append_chat_turn("user", "Hey Cherry, open VS Code", {"lang": "en"})
        store.append_chat_turn("tool", "open_app(Visual Studio Code)", {"status": "ok"})
        store.append_chat_turn("cherry", "Opening Visual Studio Code!", {"voice": "Aoede"})
        recent = store.get_recent_turns(n=2)
        assert len(recent) == 2
        assert recent[0]["role"] == "tool"
        assert recent[1]["role"] == "cherry"

        # 2. Memory read/write/learned path/macro
        mem = store.load_memory()
        assert "coding mode" in mem["macros"]
        store.update_memory(user_name="Tester")
        store.save_learned_path("my editor", r"C:\Apps\Code.exe")
        assert store.get_learned_path("MY EDITOR") == r"C:\Apps\Code.exe"
        assert store.load_memory()["user_name"] == "Tester"

        # 3. App index read/write & no leftover .tmp files
        store.save_app_index({"Notepad": r"C:\Windows\System32\notepad.exe"})
        loaded_idx = store.load_app_index()
        assert loaded_idx["apps"]["Notepad"].endswith("notepad.exe")
        leftover_tmp = list(Path(tmp_dir).rglob("*.tmp"))
        assert not leftover_tmp, f"Unexpected tmp files left behind: {leftover_tmp}"

        print("storage.py self-test passed successfully.")
