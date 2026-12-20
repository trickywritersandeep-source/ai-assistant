"""Single-instance PID-locked background launcher/stopper for Cherry."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
PID_FILE = DATA_DIR / "cherry.pid"
MAIN_SCRIPT = BASE_DIR / "main.py"


def _resolve_python_executable(windowless: bool = True) -> Path:
    """Prefer project .venv pythonw.exe/python.exe, falling back to current interpreter."""
    candidates = []
    if windowless:
        candidates.extend(
            [
                BASE_DIR / ".venv" / "Scripts" / "pythonw.exe",
                Path(sys.executable).with_name("pythonw.exe"),
            ]
        )
    candidates.extend(
        [
            BASE_DIR / ".venv" / "Scripts" / "python.exe",
            Path(sys.executable),
        ]
    )
    for path in candidates:
        if path.exists():
            return path
    return Path(sys.executable)


def _is_cherry_pid_running(pid: int) -> bool:
    """Verify the specific PID is alive and appears to be Cherry's main.py process."""
    if pid <= 0 or pid == os.getpid():
        return False

    try:
        import psutil  # type: ignore

        if not psutil.pid_exists(pid):
            return False
        proc = psutil.Process(pid)
        if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
            return False
        cmdline = " ".join(proc.cmdline()).lower()
        return "main.py" in cmdline or "cherry" in cmdline
    except ImportError:
        pass
    except Exception:
        return False

    # Fallback without psutil on Windows
    if sys.platform == "win32":
        try:
            proc = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            out = proc.stdout.strip().lower()
            return str(pid) in out and "python" in out
        except Exception:
            return False
    return False


def _stop_pid(pid: int) -> bool:
    """Stop ONLY the given Cherry PID cleanly (never kills unrelated python.exe processes)."""
    try:
        import psutil  # type: ignore

        proc = psutil.Process(pid)
        children = proc.children(recursive=True)
        for child in children:
            try:
                child.terminate()
            except Exception:
                pass
        proc.terminate()
        try:
            proc.wait(timeout=3.5)
        except psutil.TimeoutExpired:
            for child in children:
                try:
                    child.kill()
                except Exception:
                    pass
            proc.kill()
            proc.wait(timeout=2.0)
        return True
    except ImportError:
        pass
    except Exception:
        return False

    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T"],
                capture_output=True,
                timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            time.sleep(0.6)
            if _is_cherry_pid_running(pid):
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/F", "/T"],
                    capture_output=True,
                    timeout=5,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            return True
        except Exception:
            return False
    return False


def _read_pid() -> int | None:
    if not PID_FILE.exists():
        return None
    try:
        return int(PID_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _write_pid(pid: int) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = PID_FILE.with_suffix(".pid.tmp")
    tmp.write_text(str(pid), encoding="utf-8")
    os.replace(tmp, PID_FILE)


def _remove_pid() -> None:
    try:
        PID_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def ensure_wake_listener() -> None:
    """Ensure the lightweight background wake-hotkey listener is running."""
    wake_script = BASE_DIR / "wake_listener.py"
    wake_pid_file = DATA_DIR / "wake_listener.pid"
    if not wake_script.exists():
        return
    if wake_pid_file.exists():
        try:
            pid = int(wake_pid_file.read_text(encoding="utf-8").strip())
            import psutil  # type: ignore

            if psutil.pid_exists(pid):
                proc = psutil.Process(pid)
                if proc.is_running() and "wake_listener" in " ".join(proc.cmdline()).lower():
                    return
        except Exception:
            pass

    python_exe = _resolve_python_executable(windowless=True)
    creation_flags = 0
    if sys.platform == "win32":
        creation_flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
    subprocess.Popen(
        [str(python_exe), str(wake_script)],
        cwd=str(BASE_DIR),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation_flags,
        close_fds=True,
    )


def _start_cherry_process() -> int:
    ensure_wake_listener()
    _remove_pid()
    python_exe = _resolve_python_executable(windowless=True)
    creation_flags = 0
    if sys.platform == "win32":
        creation_flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )

    proc = subprocess.Popen(
        [str(python_exe), str(MAIN_SCRIPT), "--write-pid"],
        cwd=str(BASE_DIR),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation_flags,
        close_fds=True,
    )
    time.sleep(0.4)
    recorded = _read_pid()
    if recorded is None:
        _write_pid(proc.pid)
        recorded = proc.pid
    print(f"Cherry started (PID {recorded}).")
    return 0


def wake_or_start() -> int:
    """Wake an already-running Cherry instance, or start Cherry if not running."""
    existing_pid = _read_pid()
    if existing_pid is not None and _is_cherry_pid_running(existing_pid):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        wake_flag = DATA_DIR / "wake.flag"
        wake_flag.write_text("wake", encoding="utf-8")
        print(f"Signalled Cherry (PID {existing_pid}) to wake up.")
        return 0
    return _start_cherry_process()


def toggle() -> int:
    """Toggle Cherry on or off using data/cherry.pid."""
    existing_pid = _read_pid()
    if existing_pid is not None and _is_cherry_pid_running(existing_pid):
        stopped = _stop_pid(existing_pid)
        _remove_pid()
        if stopped:
            print(f"Cherry stopped (PID {existing_pid}).")
            return 0
        print(f"Failed to stop Cherry (PID {existing_pid}).", file=sys.stderr)
        return 1

    # Stale or absent PID -> start Cherry in background
    return _start_cherry_process()


def install_start_menu_shortcut(
    hotkey: str = "Ctrl+Alt+S",
    *,
    wake_only: bool = False,
) -> int:
    """Create a Windows Start Menu shortcut for Cherry with a global hotkey."""
    if sys.platform != "win32":
        print("Windows shortcuts are only supported on win32.", file=sys.stderr)
        return 1
    start_menu = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    start_menu.mkdir(parents=True, exist_ok=True)

    if wake_only:
        lnk_path = start_menu / "Cherry Wake.lnk"
        target_path = str(_resolve_python_executable(windowless=True))
        arguments = f'"{Path(__file__).resolve()}" --wake'
        description = "Wake or Start Cherry Voice AI Assistant"
    else:
        lnk_path = start_menu / "Cherry.lnk"
        target_path = str(BASE_DIR / "Start_Stop_Cherry.bat")
        arguments = ""
        description = "Start or Stop Cherry Voice AI Assistant"

    try:
        import win32com.client  # type: ignore

        shell = win32com.client.Dispatch("WScript.Shell")
        shortcut = shell.CreateShortcut(str(lnk_path))
        shortcut.TargetPath = target_path
        if arguments:
            shortcut.Arguments = arguments
        shortcut.WorkingDirectory = str(BASE_DIR)
        shortcut.Hotkey = hotkey
        shortcut.WindowStyle = 7  # Minimized
        shortcut.Description = description
        shortcut.Save()
    except ImportError:
        # PowerShell WScript.Shell fallback when pywin32 is not installed
        args_line = f"$sc.Arguments = '{arguments}'; " if arguments else ""
        ps_script = (
            "$ws = New-Object -ComObject WScript.Shell; "
            f"$sc = $ws.CreateShortcut('{str(lnk_path)}'); "
            f"$sc.TargetPath = '{target_path}'; "
            f"{args_line}"
            f"$sc.WorkingDirectory = '{str(BASE_DIR)}'; "
            f"$sc.Hotkey = '{hotkey}'; "
            "$sc.WindowStyle = 7; "
            f"$sc.Description = '{description}'; "
            "$sc.Save()"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0:
            print(f"Failed to create shortcut: {proc.stderr.strip()}", file=sys.stderr)
            return 1

    print(f"Created Start Menu shortcut: {lnk_path} (Hotkey: {hotkey})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Single-instance Cherry launcher/stopper.")
    parser.add_argument(
        "--wake",
        action="store_true",
        help="Wake Cherry if already running, or start Cherry if not running.",
    )
    parser.add_argument(
        "--install-shortcut",
        nargs="?",
        const="Ctrl+Alt+S",
        metavar="HOTKEY",
        help="Install a Start Menu shortcut for Start_Stop_Cherry.bat (default hotkey: Ctrl+Alt+S).",
    )
    parser.add_argument(
        "--install-wake-shortcut",
        nargs="?",
        const="Ctrl+Alt+Shift+Q",
        metavar="HOTKEY",
        help="Install a Start Menu wakeup shortcut (default hotkey: Ctrl+Alt+Shift+Q).",
    )
    args = parser.parse_args(argv)
    if args.install_shortcut:
        return install_start_menu_shortcut(args.install_shortcut, wake_only=False)
    if args.install_wake_shortcut:
        return install_start_menu_shortcut(args.install_wake_shortcut, wake_only=True)
    if args.wake:
        return wake_or_start()
    return toggle()


if __name__ == "__main__":
    raise SystemExit(main())
