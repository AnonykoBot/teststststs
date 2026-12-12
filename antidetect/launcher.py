"""Manager-side process control: start / stop / freeze / status for profiles."""
from __future__ import annotations
import subprocess, sys, os

import psutil

from .profile import Profile


def running_pid(p: Profile) -> int | None:
    try:
        pid = int(p.pid_file.read_text())
    except (FileNotFoundError, ValueError):
        return None
    if psutil.pid_exists(pid):
        try:
            if "python" in psutil.Process(pid).name().lower():
                return pid
        except psutil.Error:
            pass
    p.pid_file.unlink(missing_ok=True)      # stale pid file
    return None


def is_running(p: Profile) -> bool:
    return running_pid(p) is not None


def start(p: Profile, headless: bool = False, lite: bool = False,
          no_images: bool = False, passwords: bool = False) -> int:
    if (pid := running_pid(p)) is not None:
        return pid
    cmd = [sys.executable, "-m", "antidetect.runner", p.id]
    if headless:
        cmd.append("--headless")
    if lite:
        cmd.append("--lite")
    if no_images:
        cmd.append("--noimages")
    if passwords:
        cmd.append("--passwords")
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    return subprocess.Popen(cmd, **kw).pid


def _tree(p: Profile) -> list[psutil.Process]:
    pid = running_pid(p)
    if pid is None:
        return []
    try:
        root = psutil.Process(pid)
        return root.children(recursive=True) + [root]
    except psutil.NoSuchProcess:
        return []


def stop(p: Profile, timeout: float = 5.0) -> bool:
    """Kill the runner and every browser process under it."""
    procs = _tree(p)
    if not procs:
        return False
    for pr in procs:
        try:
            pr.resume()          # a frozen process can't handle terminate on Linux/mac
        except psutil.Error:
            pass
        try:
            pr.terminate()
        except psutil.Error:
            pass
    _, alive = psutil.wait_procs(procs, timeout=timeout)
    for pr in alive:
        try:
            pr.kill()
        except psutil.Error:
            pass
    p.pid_file.unlink(missing_ok=True)
    return True


def freeze(p: Profile) -> bool:
    """Suspend the whole profile (0% CPU). Sessions stay open in memory."""
    procs = _tree(p)
    for pr in procs:
        try:
            pr.suspend()
        except psutil.Error:
            pass
    return bool(procs)


def resume(p: Profile) -> bool:
    procs = _tree(p)
    for pr in procs:
        try:
            pr.resume()
        except psutil.Error:
            pass
    return bool(procs)


def process_tree_pids(p: Profile) -> list[int]:
    """All PIDs belonging to the profile (used by arrange-windows)."""
    return [pr.pid for pr in _tree(p)]
