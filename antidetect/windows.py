"""Arrange profile windows (Windows). Layout math is pure and testable anywhere."""
from __future__ import annotations
import math, os, time
from dataclasses import dataclass


@dataclass
class Monitor:
    index: int
    primary: bool
    x: int
    y: int
    w: int
    h: int

    @property
    def label(self) -> str:
        return f"Monitor {self.index + 1}{' (primary)' if self.primary else ''} - {self.w}x{self.h}"


def compute_layout(n: int, area: tuple[int, int, int, int], mode: str = "grid",
                   per_row: int = 0, gap: int = 4,
                   min_w: int = 450, min_h: int = 200) -> list[tuple[int, int, int, int]]:
    """Visible-frame rectangles (x, y, w, h) for n windows inside area.
    Firefox can't go below ~450px wide, so cells never get narrower than min_w;
    if that means they don't fit, they overlap evenly instead of going off-screen."""
    ax, ay, aw, ah = area
    if n <= 0:
        return []

    if mode == "cascade":
        w, h, step = int(aw * 0.6), int(ah * 0.75), 40
        room = max(0, min(aw - w, ah - h))
        return [(ax + (i * step) % (room + 1), ay + (i * step) % (room + 1), w, h)
                for i in range(n)]

    max_cols = max(1, aw // min_w)
    if per_row > 0:
        cols = min(per_row, n)
    else:
        best = None
        for c in range(1, min(n, max_cols) + 1):
            r = math.ceil(n / c)
            score = (c * r - n) * 0.35 + abs(math.log((aw / c) / (ah / r)))
            if best is None or score < best[0]:
                best = (score, c)
        cols = best[1]
    rows = math.ceil(n / cols)

    cw = max(min(min_w, aw), (aw - gap * (cols - 1)) / cols)
    ch = max(min(min_h, ah), (ah - gap * (rows - 1)) / rows)
    sx = cw + gap if cols * cw + gap * (cols - 1) <= aw + 0.5 or cols == 1 else (aw - cw) / (cols - 1)
    sy = ch + gap if rows * ch + gap * (rows - 1) <= ah + 0.5 or rows == 1 else (ah - ch) / (rows - 1)
    return [(ax + round((i % cols) * sx), ay + round((i // cols) * sy), round(cw), round(ch))
            for i in range(n)]


def place_rect(cur_w: int, cur_h: int, monitor: Monitor, slot: int = 0,
               step: int = 40) -> tuple[int, int, int, int]:
    """Where to put a window of the given size on `monitor`: same size (clamped to the
    monitor), top-left, each successive profile (slot) cascaded by `step` px."""
    w, h = min(cur_w, monitor.w), min(cur_h, monitor.h)
    room = max(0, min(monitor.w - w, monitor.h - h))
    off = (slot * step) % (room + 1)
    return monitor.x + off, monitor.y + off, w, h


def keep_on_monitor(get_pids, get_monitor, slot: int = 0, place=None, sleep=time.sleep,
                    clock=time.time, poll: float = 0.5, stable_for: float = 10.0,
                    give_up: float = 120.0, no_proc_grace: float = 20.0,
                    max_fixes: int = 12) -> str:
    """Firefox restores its own saved window position while it starts up and can drag a
    window back to the old monitor after we moved it. So keep checking, and move it again,
    until the windows have stayed on the target monitor for `stable_for` seconds.
    Returns why it stopped: stable | gone | no-monitor | fighting | error | timeout."""
    place = place or place_on_monitor
    t0, stable_since, fixes = clock(), None, 0
    had_proc, no_proc_since = False, None
    while clock() - t0 < give_up:
        sleep(poll)
        pids = get_pids()
        if not pids:
            if had_proc:
                return "gone"                          # profile was closed
            no_proc_since = no_proc_since if no_proc_since is not None else clock()
            if clock() - no_proc_since > no_proc_grace:
                return "gone"                          # never started
            continue
        had_proc = True
        mon = get_monitor()
        if mon is None:
            return "no-monitor"                        # monitor was unplugged
        try:
            found, moved = place(pids, mon, slot)
        except Exception:
            return "error"
        if not found:
            continue                                   # window not drawn yet
        if moved:
            fixes += 1
            stable_since = None                        # it moved: start the stability clock over
            if fixes > max_fixes:
                return "fighting"
        elif stable_since is None:
            stable_since = clock()
        elif clock() - stable_since >= stable_for:
            return "stable"
    return "timeout"


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    dwmapi = ctypes.windll.dwmapi
    HMONITOR = wintypes.HANDLE

    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                    ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT),
                    ("rcWork", RECT), ("dwFlags", wintypes.DWORD)]

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    MONITORENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, HMONITOR, wintypes.HDC,
                                         ctypes.POINTER(RECT), wintypes.LPARAM)

    for fn, args, res in [
        ("IsWindowVisible", [wintypes.HWND], wintypes.BOOL),
        ("GetWindow", [wintypes.HWND, wintypes.UINT], wintypes.HWND),
        ("GetWindowLongW", [wintypes.HWND, ctypes.c_int], ctypes.c_long),
        ("GetWindowThreadProcessId", [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
        ("GetClassNameW", [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
        ("GetWindowRect", [wintypes.HWND, ctypes.POINTER(RECT)], wintypes.BOOL),
        ("IsIconic", [wintypes.HWND], wintypes.BOOL),
        ("IsZoomed", [wintypes.HWND], wintypes.BOOL),
        ("ShowWindow", [wintypes.HWND, ctypes.c_int], wintypes.BOOL),
        ("SetWindowPos", [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                          ctypes.c_int, ctypes.c_int, wintypes.UINT], wintypes.BOOL),
        ("EnumWindows", [WNDENUMPROC, wintypes.LPARAM], wintypes.BOOL),
        ("EnumDisplayMonitors", [wintypes.HDC, ctypes.POINTER(RECT), MONITORENUMPROC,
                                 wintypes.LPARAM], wintypes.BOOL),
        ("GetMonitorInfoW", [HMONITOR, ctypes.POINTER(MONITORINFO)], wintypes.BOOL),
    ]:
        f = getattr(user32, fn)
        f.argtypes, f.restype = args, res
    dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD,
                                             ctypes.c_void_p, wintypes.DWORD]
    dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

    GW_OWNER, GWL_EXSTYLE, WS_EX_TOOLWINDOW = 4, -20, 0x80
    SW_RESTORE, DWMWA_EXTENDED_FRAME_BOUNDS = 9, 9
    SWP_NOZORDER, SWP_NOACTIVATE, SWP_ASYNCWINDOWPOS = 0x0004, 0x0010, 0x4000

    def available() -> bool:
        return True

    def enable_dpi_awareness() -> None:
        """Call BEFORE creating the Tk window so pixel coordinates are real."""
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                user32.SetProcessDPIAware()
            except Exception:
                pass

    def list_monitors() -> list[Monitor]:
        found: list[tuple[bool, RECT]] = []

        @MONITORENUMPROC
        def cb(hmon, hdc, lprc, lparam):
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                found.append((bool(mi.dwFlags & 1), mi.rcWork))
            return True

        user32.EnumDisplayMonitors(None, None, cb, 0)
        found.sort(key=lambda t: not t[0])           # primary first
        return [Monitor(i, prim, r.left, r.top, r.right - r.left, r.bottom - r.top)
                for i, (prim, r) in enumerate(found)]

    def _top_windows() -> list[tuple[int, int, str, int]]:
        """(hwnd, pid, class, area) of visible, un-owned, non-tool top-level windows."""
        found = []

        @WNDENUMPROC
        def cb(hwnd, lparam):
            if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, GW_OWNER):
                return True
            if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            buf = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, buf, 64)
            r = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            found.append((hwnd, pid.value, buf.value, (r.right - r.left) * (r.bottom - r.top)))
            return True

        user32.EnumWindows(cb, 0)
        return found

    def _pick(wins, pids: set[int]):
        mine = [w for w in wins if w[1] in pids]
        main = [w for w in mine if w[2] == "MozillaWindowClass"] or mine
        return max(main, key=lambda w: w[3])[0] if main else None

    def _place(hwnd, x: int, y: int, w: int, h: int) -> None:
        """Position the VISIBLE frame; Win10/11 add ~7px invisible resize borders."""
        restored = False
        if user32.IsIconic(hwnd) or user32.IsZoomed(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
            restored = True
        for _ in range(2 if restored else 1):
            r, f = RECT(), RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS,
                                            ctypes.byref(f), ctypes.sizeof(f)) != 0:
                f = r
            lo, to = f.left - r.left, f.top - r.top
            ro, bo = r.right - f.right, r.bottom - f.bottom
            user32.SetWindowPos(hwnd, None, x - lo, y - to, w + lo + ro, h + to + bo,
                                SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS)

    def place_on_monitor(pids: set[int], monitor: Monitor, slot: int = 0) -> tuple[int, int]:
        """Put every window of a profile on `monitor`, keeping its size.
        Returns (windows found and ready, windows that had to be moved)."""
        wins = [w for w in _top_windows() if w[1] in pids]
        wins = [w for w in wins if w[2] == "MozillaWindowClass"] or wins
        found = moved = 0
        for hwnd, _pid, _cls, _area in wins:
            if user32.IsIconic(hwnd) or user32.IsZoomed(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
                time.sleep(0.25)
            f = RECT()
            if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS,
                                            ctypes.byref(f), ctypes.sizeof(f)) != 0:
                user32.GetWindowRect(hwnd, ctypes.byref(f))
            w, h = f.right - f.left, f.bottom - f.top
            if w < 300 or h < 200:
                continue                                  # still being created
            found += 1
            cx, cy = f.left + w // 2, f.top + h // 2
            if monitor.x <= cx < monitor.x + monitor.w and monitor.y <= cy < monitor.y + monitor.h:
                continue                                  # already on the right monitor
            _place(hwnd, *place_rect(w, h, monitor, slot))
            moved += 1
        return found, moved

    def arrange(items: list[tuple[str, set[int]]], monitor: Monitor, mode: str = "grid",
                per_row: int = 0, gap: int = 4) -> tuple[int, list[str]]:
        """items: (profile name, pids). Returns (placed, names with no window found)."""
        wins = _top_windows()
        resolved, missing = [], []
        for name, pids in items:
            hwnd = _pick(wins, pids)
            (resolved if hwnd else missing).append((name, hwnd) if hwnd else name)
        rects = compute_layout(len(resolved), (monitor.x, monitor.y, monitor.w, monitor.h),
                               mode, per_row, gap)
        for (_, hwnd), rect in zip(resolved, rects):
            _place(hwnd, *rect)
        return len(resolved), missing

else:
    def available() -> bool:
        return False

    def enable_dpi_awareness() -> None:
        pass

    def list_monitors() -> list[Monitor]:
        return []

    def place_on_monitor(*a, **k) -> tuple[int, int]:
        return 0, 0

    def arrange(*a, **k):
        raise RuntimeError("Arrange windows is Windows-only for now")
