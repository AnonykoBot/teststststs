"""CPU / RAM per profile, computed from ONE process snapshot per sample (cheap)."""
from __future__ import annotations
import psutil

NCPU = psutil.cpu_count(logical=True) or 1


class ResourceMonitor:
    def __init__(self) -> None:
        self._procs: dict[int, psutil.Process] = {}   # cached so cpu_percent has history

    def _proc(self, pid: int) -> psutil.Process | None:
        pr = self._procs.get(pid)
        if pr is None:
            try:
                pr = self._procs[pid] = psutil.Process(pid)
            except psutil.Error:
                return None
        return pr

    def sample(self, roots: dict[str, int]) -> dict[str, dict]:
        """roots: profile_id -> runner pid.
        returns profile_id -> {cpu (% of whole machine), ram_mb, frozen, procs}"""
        children: dict[int, list[int]] = {}
        alive: set[int] = set()
        for pr in psutil.process_iter(["pid", "ppid"]):
            alive.add(pr.info["pid"])
            children.setdefault(pr.info["ppid"], []).append(pr.info["pid"])

        for pid in [p for p in self._procs if p not in alive]:
            del self._procs[pid]

        out: dict[str, dict] = {}
        for key, root in roots.items():
            if root not in alive:
                continue
            seen, stack = set(), [root]
            while stack:                               # walk the tree (guard pid-reuse loops)
                pid = stack.pop()
                if pid in seen:
                    continue
                seen.add(pid)
                stack.extend(children.get(pid, []))
            cpu = ram = 0.0
            for pid in seen:
                pr = self._proc(pid)
                if pr is None:
                    continue
                try:
                    cpu += pr.cpu_percent(None)
                    ram += pr.memory_info().rss
                except psutil.Error:
                    self._procs.pop(pid, None)
            rp = self._proc(root)
            try:
                frozen = rp is not None and rp.status() == psutil.STATUS_STOPPED
            except psutil.Error:
                frozen = False
            out[key] = {"cpu": cpu / NCPU, "ram_mb": ram / 1048576,
                        "frozen": frozen, "procs": len(seen)}
        return out
