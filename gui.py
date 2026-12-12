"""Tkinter manager: bulk create, start/stop/freeze, resource monitor, arrange windows."""
from __future__ import annotations
import json, os, tempfile, threading, time
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
from pathlib import Path

import psutil

from antidetect import cookies as cookie_tools, launcher, windows
from antidetect.profile import Profile, ROOT
from antidetect.proxy import parse_proxy, ProxyParseError
from antidetect.resources import ResourceMonitor
from antidetect.vault import Vault

SETTINGS_FILE = ROOT / "settings.json"
DEFAULTS = dict(lite=True, no_images=False, passwords=True, delay=1.5, cpu_cap=85,
                layout="grid", per_row=0, gap=4, monitor=0, launch_monitor=-1)


def load_settings() -> dict:
    d = dict(DEFAULTS)
    try:
        d.update(json.loads(SETTINGS_FILE.read_text("utf-8")))
    except Exception:
        pass
    return d


def save_settings(d: dict) -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(d, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- helpers
def parse_proxy_lines(text: str):
    """-> (items[(raw, Proxy)], errors[(raw, msg)]), deduped, skips blanks/#comments."""
    seen, items, errs = set(), [], []
    for line in text.splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#"):
            continue
        try:
            p = parse_proxy(raw)
        except ProxyParseError as e:
            errs.append((raw, str(e)))
            continue
        if p not in seen:
            seen.add(p)
            items.append((raw, p))
    return items, errs


def rewrite_file_without(path: Path, consumed_raw: set[str]) -> None:
    """Remove only consumed lines; write temp file then atomic replace."""
    lines = path.read_text(encoding="utf-8").splitlines()
    keep = [l for l in lines if l.strip() not in consumed_raw]
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(keep) + ("\n" if keep else ""))
    os.replace(tmp, path)


def delete_profile(p: Profile) -> None:
    launcher.stop(p)
    for _ in range(5):                      # Windows file locks: retry
        p.delete_files()
        if not p.dir.exists():
            return
        time.sleep(0.5)


# ---------------------------------------------------------------- bulk dialog
class BulkCreateDialog(tk.Toplevel):
    def __init__(self, master, on_done):
        super().__init__(master)
        self.title("Bulk create profiles")
        self.on_done = on_done
        self.proxy_file: Path | None = None
        self.geometry("620x640")
        self.transient(master)
        self.grab_set()

        top = ttk.Frame(self, padding=10)
        top.pack(fill="x")
        self.prefix = tk.StringVar(value="Profile")
        self.group = tk.StringVar()
        self.os = tk.StringVar(value="auto")
        self.count = tk.IntVar(value=5)

        ttk.Label(top, text="Name prefix").grid(row=0, column=0, sticky="w")
        ttk.Entry(top, textvariable=self.prefix, width=22).grid(row=0, column=1, padx=6)
        ttk.Label(top, text="OS").grid(row=0, column=2, sticky="e", padx=(20, 0))
        ttk.Combobox(top, textvariable=self.os, width=10, state="readonly",
                     values=["auto", "windows", "macos", "linux"]).grid(row=0, column=3, padx=6)
        ttk.Label(top, text="Group").grid(row=1, column=0, sticky="w", pady=6)
        ttk.Entry(top, textvariable=self.group, width=22).grid(row=1, column=1, padx=6)
        ttk.Label(top, text="Count").grid(row=1, column=2, sticky="e", padx=(20, 0))
        ttk.Spinbox(top, from_=1, to=500, textvariable=self.count, width=8).grid(row=1, column=3, padx=6)

        ttk.Label(self, text="Proxies, one per line (optional - one profile is created per proxy; "
                             "Count is ignored when proxies are given):").pack(anchor="w", padx=10)
        self.proxies = tk.Text(self, height=9, undo=True)
        self.proxies.pack(fill="both", expand=True, padx=10, pady=(0, 8))

        ttk.Label(self, text="Auto-open links for all new profiles, one per line (optional):").pack(anchor="w", padx=10)
        self.links = tk.Text(self, height=5, undo=True)
        self.links.pack(fill="both", expand=True, padx=10, pady=(0, 8))

        mid = ttk.Frame(self, padding=(10, 0))
        mid.pack(fill="x")
        ttk.Button(mid, text="Load from proxy.txt", command=self.load_file).pack(side="left")
        self.remove = tk.BooleanVar(value=True)
        ttk.Checkbutton(mid, text="Remove them from proxy.txt after creating",
                        variable=self.remove).pack(side="left", padx=10)

        bot = ttk.Frame(self, padding=10)
        bot.pack()
        ttk.Button(bot, text="Create", command=self.create).pack(side="left", padx=6)
        ttk.Button(bot, text="Cancel", command=self.destroy).pack(side="left", padx=6)

    def load_file(self):
        path = filedialog.askopenfilename(title="Select proxy.txt",
                                          filetypes=[("Text", "*.txt"), ("All", "*.*")])
        if not path:
            return
        self.proxy_file = Path(path)
        self.proxies.delete("1.0", "end")
        self.proxies.insert("1.0", self.proxy_file.read_text(encoding="utf-8"))

    def create(self):
        items, errs = parse_proxy_lines(self.proxies.get("1.0", "end"))
        if errs:
            msg = "\n".join(f"- {r}  ({m})" for r, m in errs[:10])
            if not messagebox.askyesno("Bad proxy lines",
                                       f"{len(errs)} line(s) could not be parsed and will be skipped:\n\n{msg}\n\nContinue?",
                                       parent=self):
                return
        urls = [u.strip() for u in self.links.get("1.0", "end").splitlines() if u.strip()]
        urls = [u if "://" in u or u.startswith("about:") else "https://" + u for u in urls]
        n = len(items) if items else self.count.get()
        os_name = "windows" if self.os.get() == "auto" else self.os.get()
        prefix = self.prefix.get().strip() or "Profile"

        created: list[Profile] = []
        try:
            for i in range(n):
                created.append(Profile.create(
                    f"{prefix} {i + 1}", group=self.group.get().strip(), os=os_name,
                    proxy=items[i][1] if items else None, start_urls=list(urls)))
        except Exception as e:                      # roll back partial batch
            for p in created:
                p.delete_files()
            messagebox.showerror("Create failed", str(e), parent=self)
            return

        if items and self.remove.get() and self.proxy_file:
            try:
                rewrite_file_without(self.proxy_file, {raw for raw, _ in items})
            except Exception as e:
                messagebox.showwarning("proxy.txt", f"Profiles created, but proxy.txt not updated:\n{e}", parent=self)

        self.on_done()
        self.destroy()


# ---------------------------------------------------------------- arrange dialog
class ArrangeDialog(tk.Toplevel):
    def __init__(self, master, settings: dict, targets: list[Profile]):
        super().__init__(master)
        self.title("Arrange windows")
        self.settings, self.targets = settings, targets
        self.transient(master)
        self.grab_set()
        self.resizable(False, False)

        self.mons = windows.list_monitors()
        labels = [m.label for m in self.mons]
        self.monitor = tk.StringVar(value=labels[min(settings["monitor"], len(labels) - 1)])
        self.layout = tk.StringVar(value="Cascade" if settings["layout"] == "cascade" else "Grid")
        self.per_row = tk.IntVar(value=settings["per_row"])
        self.gap = tk.IntVar(value=settings["gap"])

        f = ttk.Frame(self, padding=14)
        f.pack()
        ttk.Label(f, text=f"{len(targets)} running profile(s) will be arranged").grid(
            row=0, column=0, columnspan=2, pady=(0, 10), sticky="w")
        ttk.Label(f, text="Monitor").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Combobox(f, textvariable=self.monitor, values=labels, state="readonly",
                     width=30).grid(row=1, column=1, pady=3)
        ttk.Label(f, text="Layout").grid(row=2, column=0, sticky="w", pady=3)
        ttk.Combobox(f, textvariable=self.layout, values=["Grid", "Cascade"], state="readonly",
                     width=12).grid(row=2, column=1, sticky="w", pady=3)
        ttk.Label(f, text="Windows per row (0 = auto)").grid(row=3, column=0, sticky="w", pady=3)
        ttk.Spinbox(f, from_=0, to=20, textvariable=self.per_row, width=6).grid(row=3, column=1, sticky="w", pady=3)
        ttk.Label(f, text="Gap (px)").grid(row=4, column=0, sticky="w", pady=3)
        ttk.Spinbox(f, from_=0, to=40, textvariable=self.gap, width=6).grid(row=4, column=1, sticky="w", pady=3)
        b = ttk.Frame(f)
        b.grid(row=5, column=0, columnspan=2, pady=(12, 0))
        ttk.Button(b, text="Arrange", command=self.apply).pack(side="left", padx=5)
        ttk.Button(b, text="Close", command=self.destroy).pack(side="left", padx=5)

    def apply(self):
        labels = [m.label for m in self.mons]
        mon = self.mons[labels.index(self.monitor.get())]
        mode = self.layout.get().lower()
        try:
            per_row, gap = int(self.per_row.get()), int(self.gap.get())
        except tk.TclError:
            return
        self.settings.update(monitor=mon.index, layout=mode, per_row=per_row, gap=gap)
        save_settings(self.settings)
        items = [(p.name, set(launcher.process_tree_pids(p))) for p in self.targets]
        try:
            placed, missing = windows.arrange(items, mon, mode, per_row, gap)
        except Exception as e:
            messagebox.showerror("Arrange failed", str(e), parent=self)
            return
        if missing:
            messagebox.showinfo("Arrange", f"Arranged {placed}. No window found yet for:\n" +
                                "\n".join(missing), parent=self)


# ---------------------------------------------------------------- password dialogs
class SavePasswordDialog(tk.Toplevel):
    """Chrome-style 'Save password?' prompt, shown in the manager window."""

    def __init__(self, master, profile_name: str, req: dict, on_answer):
        super().__init__(master)
        self.on_answer, self.answered = on_answer, False
        self.title("Save password?")
        self.resizable(False, False)
        self.attributes("-topmost", True)
        head = "Update saved password?" if req.get("kind") == "update" else "Save password?"
        f = ttk.Frame(self, padding=16)
        f.pack()
        ttk.Label(f, text=head, font=("TkDefaultFont", 11, "bold")).grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(f, text=f"Profile:   {profile_name}").grid(row=1, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Label(f, text=f"Site:        {req.get('origin', '')}").grid(row=2, column=0, columnspan=3, sticky="w")
        ttk.Label(f, text=f"Username: {req.get('username') or '(none)'}").grid(row=3, column=0, columnspan=3, sticky="w")
        b = ttk.Frame(f)
        b.grid(row=4, column=0, columnspan=3, pady=(14, 0))
        ttk.Button(b, text="Save", command=lambda: self.answer("save")).pack(side="left", padx=4)
        ttk.Button(b, text="Not now", command=lambda: self.answer("no")).pack(side="left", padx=4)
        ttk.Button(b, text="Never for this site", command=lambda: self.answer("never")).pack(side="left", padx=4)
        self.protocol("WM_DELETE_WINDOW", lambda: self.answer("no"))

    def answer(self, a: str):
        if not self.answered:
            self.answered = True
            self.on_answer(a)
            self.destroy()


class LoginsDialog(tk.Toplevel):
    """View / copy / delete the saved logins of one profile."""

    def __init__(self, master, profile: Profile):
        super().__init__(master)
        self.title(f"Saved logins - {profile.name}")
        self.geometry("620x340")
        self.vault = Vault(profile)
        self.tree = ttk.Treeview(self, columns=("site", "user", "last"), show="headings", selectmode="browse")
        for key, title, w in (("site", "Site", 260), ("user", "Username", 200), ("last", "Last used", 130)):
            self.tree.heading(key, text=title)
            self.tree.column(key, width=w, anchor="w")
        self.tree.pack(fill="both", expand=True, padx=8, pady=8)
        b = ttk.Frame(self, padding=(8, 0, 8, 8))
        b.pack(fill="x")
        ttk.Button(b, text="Copy password", command=self.copy).pack(side="left", padx=3)
        ttk.Button(b, text="Delete", command=self.delete).pack(side="left", padx=3)
        ttk.Button(b, text="Close", command=self.destroy).pack(side="right", padx=3)
        self.refresh()

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        for e in self.vault.list():
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(e["last_used"]))
            self.tree.insert("", "end", iid=e["id"], values=(e["origin"], e["username"] or "(none)", when))

    def copy(self):
        sel = self.tree.selection()
        if not sel:
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(self.vault.get_password(sel[0]))
        except Exception as e:
            messagebox.showerror("Saved logins", f"Could not read this password:\n{e}", parent=self)

    def delete(self):
        sel = self.tree.selection()
        if sel and messagebox.askyesno("Delete login", "Delete this saved login?", parent=self):
            self.vault.delete(sel[0])
            self.refresh()


# ---------------------------------------------------------------- main window
class App(tk.Tk):
    COLS = [("num", "#", 42), ("name", "Name", 150), ("group", "Group", 80), ("os", "OS", 65),
            ("proxy", "Proxy", 200), ("status", "Status", 75), ("cpu", "CPU %", 60),
            ("ram", "RAM MB", 70), ("urls", "Start URLs", 220)]

    def __init__(self):
        super().__init__()
        self.title("AntiBrowser")
        self.geometry("1100x540")
        self.settings = load_settings()
        self.profiles: list[Profile] = []
        self.stats: dict[str, dict] = {}
        self.sys_cpu = 0.0
        self._wake = threading.Event()
        self._prompt_open = False
        self._answered: set[str] = set()

        # ---- toolbar
        bar = ttk.Frame(self, padding=(6, 6, 6, 0))
        bar.pack(fill="x")
        for text, cmd in [("Bulk create", self.bulk_create), ("Start", self.start_sel),
                          ("Stop", self.stop_sel), ("Freeze", self.freeze_sel),
                          ("Resume", self.resume_sel), ("Export cookies", self.export_cookies_sel),
                          ("Saved logins", self.logins_sel),
                          ("Arrange windows", self.arrange_sel),
                          ("Delete", self.delete_sel), ("Select all", self.select_all)]:
            ttk.Button(bar, text=text, command=cmd).pack(side="left", padx=3)

        opt = ttk.Frame(self, padding=(6, 4))
        opt.pack(fill="x")
        self.v_lite = tk.BooleanVar(value=self.settings["lite"])
        self.v_img = tk.BooleanVar(value=self.settings["no_images"])
        self.v_pw = tk.BooleanVar(value=self.settings["passwords"])
        self.v_delay = tk.DoubleVar(value=self.settings["delay"])
        self.v_cap = tk.IntVar(value=self.settings["cpu_cap"])
        ttk.Checkbutton(opt, text="Lite mode (low priority, 30 fps cap)",
                        variable=self.v_lite).pack(side="left", padx=3)
        ttk.Checkbutton(opt, text="Block images", variable=self.v_img).pack(side="left", padx=8)
        ttk.Checkbutton(opt, text="Save passwords", variable=self.v_pw).pack(side="left", padx=8)
        ttk.Label(opt, text="Launch delay (s)").pack(side="left", padx=(12, 2))
        ttk.Spinbox(opt, from_=0, to=30, increment=0.5, width=5,
                    textvariable=self.v_delay).pack(side="left")
        ttk.Label(opt, text="Wait until CPU below (%)").pack(side="left", padx=(12, 2))
        ttk.Spinbox(opt, from_=30, to=100, increment=5, width=5,
                    textvariable=self.v_cap).pack(side="left")
        for v in (self.v_lite, self.v_img, self.v_pw, self.v_delay, self.v_cap):
            v.trace_add("write", lambda *a: self._save_opts())

        opt2 = ttk.Frame(self, padding=(6, 0, 6, 4))
        opt2.pack(fill="x")
        ttk.Label(opt2, text="Launch profiles on monitor").pack(side="left", padx=3)
        self.v_mon = tk.StringVar()
        self.cb_mon = ttk.Combobox(opt2, textvariable=self.v_mon, state="readonly", width=36,
                                   postcommand=self._refresh_monitors)
        self.cb_mon.pack(side="left", padx=6)
        self._refresh_monitors(initial=True)
        self.cb_mon.bind("<<ComboboxSelected>>", lambda e: self._pick_monitor())
        if not windows.available():
            self.cb_mon.state(["disabled"])

        self.info = ttk.Label(self, text="", padding=(8, 2))
        self.info.pack(fill="x")

        # ---- list
        self.tree = ttk.Treeview(self, columns=[c[0] for c in self.COLS],
                                 show="headings", selectmode="extended")
        for key, title, w in self.COLS:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=w, anchor="e" if key in ("num", "cpu", "ram") else "w",
                             stretch=(key != "num"))
        sb = ttk.Scrollbar(self, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda e: self.start_sel())
        self.tree.bind("<Control-a>", lambda e: (self.select_all(), "break")[1])
        self.tree.bind("<Delete>", lambda e: self.delete_sel())

        self.reload()
        threading.Thread(target=self._monitor_loop, daemon=True).start()
        self.after(1000, self._tick)

    # ------------------------------------------------------------ settings
    def _save_opts(self):
        try:
            self.settings.update(lite=bool(self.v_lite.get()), no_images=bool(self.v_img.get()),
                                 passwords=bool(self.v_pw.get()),
                                 delay=float(self.v_delay.get()), cpu_cap=int(self.v_cap.get()))
            save_settings(self.settings)
        except (tk.TclError, ValueError):
            pass        # half-typed spinbox value

    # ------------------------------------------------------------ monitor choice
    MON_DEFAULT = "Default (let Windows decide)"

    def _monitor_labels(self) -> list[str]:
        return [self.MON_DEFAULT] + [m.label for m in windows.list_monitors()]

    def _refresh_monitors(self, initial: bool = False):
        labels = self._monitor_labels()
        self.cb_mon["values"] = labels
        if initial:
            i = self.settings["launch_monitor"]
            self.v_mon.set(labels[i + 1] if 0 <= i + 1 < len(labels) else labels[0])

    def _pick_monitor(self):
        labels = self._monitor_labels()
        cur = self.v_mon.get()
        self.settings["launch_monitor"] = labels.index(cur) - 1 if cur in labels else -1
        save_settings(self.settings)

    def _place_when_ready(self, p: Profile, mon_idx: int, slot: int):
        """Firefox opens wherever it likes and may move itself back during startup, so
        keep moving the window until it has stayed on the chosen monitor for a while."""
        def get_monitor():
            mons = windows.list_monitors()
            return mons[mon_idx] if mon_idx < len(mons) else None

        windows.keep_on_monitor(lambda: set(launcher.process_tree_pids(p)), get_monitor, slot)

    # ------------------------------------------------------------ data
    def reload(self):
        """Re-read profiles from disk. Only on create/delete - NOT on a timer."""
        sel = set(self.tree.selection())
        self.profiles = Profile.all()
        self.tree.delete(*self.tree.get_children())
        for i, p in enumerate(self.profiles, 1):
            self.tree.insert("", "end", iid=p.id, values=(
                i, p.name, p.group, p.os, str(p.proxy) if p.proxy else "-",
                "stopped", "-", "-", ", ".join(p.start_urls)))
        keep = [i for i in sel if self.tree.exists(i)]
        if keep:
            self.tree.selection_set(keep)
        self._wake.set()
        self.apply_stats()

    def _monitor_loop(self):
        mon = ResourceMonitor()
        psutil.cpu_percent(None)
        while True:
            roots = {}
            for p in list(self.profiles):
                pid = launcher.running_pid(p)
                if pid:
                    roots[p.id] = pid
            try:
                self.stats = mon.sample(roots)
            except Exception:
                self.stats = {}
            self.sys_cpu = psutil.cpu_percent(None)
            self._wake.wait(2.0)
            self._wake.clear()

    def _set(self, iid, col, val):
        if self.tree.exists(iid) and self.tree.set(iid, col) != val:
            self.tree.set(iid, col, val)

    def apply_stats(self):
        stats = self.stats
        running = frozen = 0
        cpu = ram = 0.0
        for p in self.profiles:
            s = stats.get(p.id)
            if s:
                running += 1
                frozen += s["frozen"]
                cpu += s["cpu"]
                ram += s["ram_mb"]
                self._set(p.id, "status", "FROZEN" if s["frozen"] else "RUNNING")
                self._set(p.id, "cpu", f"{s['cpu']:.1f}")
                self._set(p.id, "ram", f"{s['ram_mb']:.0f}")
            else:
                self._set(p.id, "status", "stopped")
                self._set(p.id, "cpu", "-")
                self._set(p.id, "ram", "-")
        self.info.config(text=(f"{len(self.profiles)} profiles  |  {running} running ({frozen} frozen)  |  "
                               f"profiles CPU {cpu:.0f}%  RAM {ram / 1024:.1f} GB  |  "
                               f"system CPU {self.sys_cpu:.0f}%"))

    def _tick(self):
        self.apply_stats()
        self._check_prompts()
        self.after(1000, self._tick)

    def selected(self) -> list[Profile]:
        ids = set(self.tree.selection())
        return [p for p in self.profiles if p.id in ids]

    def run_bg(self, fn):
        def work():
            try:
                fn()
            finally:
                self._wake.set()
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------ actions
    def bulk_create(self):
        BulkCreateDialog(self, self.reload)

    def select_all(self):
        self.tree.selection_set(self.tree.get_children())

    def start_sel(self):
        sel = [p for p in self.selected() if not launcher.is_running(p)]
        if not sel:
            return
        lite, noimg = bool(self.v_lite.get()), bool(self.v_img.get())
        pw = bool(self.v_pw.get())
        mon_idx = self.settings["launch_monitor"] if windows.available() else -1
        try:
            delay, cap = float(self.v_delay.get()), int(self.v_cap.get())
        except tk.TclError:
            delay, cap = 1.5, 85

        def work():
            for i, p in enumerate(sel):
                try:
                    launcher.start(p, lite=lite, no_images=noimg, passwords=pw)
                    if mon_idx >= 0:
                        threading.Thread(target=self._place_when_ready, args=(p, mon_idx, i),
                                         daemon=True).start()
                except Exception as e:
                    self.after(0, lambda e=e, p=p: messagebox.showerror("Start failed", f"{p.name}: {e}"))
                self._wake.set()
                if i < len(sel) - 1:
                    time.sleep(delay)
                    t0 = time.time()        # let the CPU settle before the next launch
                    while psutil.cpu_percent(interval=0.5) > cap and time.time() - t0 < 25:
                        pass
        self.run_bg(work)

    def stop_sel(self):
        sel = self.selected()
        self.run_bg(lambda: [launcher.stop(p) for p in sel])

    def freeze_sel(self):
        sel = self.selected()
        self.run_bg(lambda: [launcher.freeze(p) for p in sel])

    def resume_sel(self):
        sel = self.selected()
        self.run_bg(lambda: [launcher.resume(p) for p in sel])

    def _check_prompts(self):
        """Runners post 'save this login?' requests; ask the user, one dialog at a time."""
        if self._prompt_open:
            return
        for p in self.profiles:
            if p.id not in self.stats or not p.ipc_dir.exists():
                continue
            for f in sorted(p.ipc_dir.glob("prompt.*.json")):
                if str(f) in self._answered:
                    continue
                try:
                    req = json.loads(f.read_text("utf-8"))
                except (OSError, ValueError):
                    continue
                self._answered.add(str(f))
                self._prompt_open = True

                def done(ans, p=p, req=req):
                    self._prompt_open = False
                    try:
                        (p.ipc_dir / f"answer.{req.get('token')}.json").write_text(
                            json.dumps({"answer": ans}), encoding="utf-8")
                    except OSError:
                        pass
                SavePasswordDialog(self, p.name, req, done)
                return

    def logins_sel(self):
        sel = self.selected()
        if len(sel) != 1:
            messagebox.showinfo("Saved logins", "Select exactly one profile.")
            return
        LoginsDialog(self, sel[0])

    def export_cookies_sel(self):
        sel = self.selected()
        if not sel:
            messagebox.showinfo("Export cookies", "Select one or more profiles first.")
            return
        folder = filedialog.askdirectory(title="Export cookies (Netscape) to folder")
        if not folder:
            return
        stats = dict(self.stats)

        def work():
            report, used = [], set()
            for p in sel:
                try:
                    live = p.id in stats and not stats[p.id]["frozen"]
                    text, n, src = cookie_tools.export_netscape(p, live)
                    base = name = cookie_tools.safe_filename(p.name) + "_cookies"
                    i = 2
                    while name.lower() in used:
                        name, i = f"{base}_{i}", i + 1
                    used.add(name.lower())
                    with open(Path(folder) / f"{name}.txt", "w", encoding="utf-8", newline="\n") as f:
                        f.write(text)
                    report.append(f"{p.name}: {n} cookies ({'live' if src == 'live' else 'from disk'})")
                except Exception as e:
                    report.append(f"{p.name}: FAILED - {e}")
            note = ("\n\nCookie files are as sensitive as passwords.\n"
                    "Stopped profiles only include cookies saved to disk (no session cookies).")
            self.after(0, lambda: messagebox.showinfo(
                "Export cookies", f"Saved to {folder}\n\n" + "\n".join(report) + note))
        self.run_bg(work)

    def delete_sel(self):
        sel = self.selected()
        if not sel:
            return
        if not messagebox.askyesno("Delete profiles",
                                   f"Permanently delete {len(sel)} profile(s) and all their data (cookies, storage)?"):
            return

        def work():
            for p in sel:
                delete_profile(p)
            self.after(0, self.reload)
        self.run_bg(work)

    def arrange_sel(self):
        if not windows.available():
            messagebox.showinfo("Arrange windows", "Arrange windows is Windows-only for now.")
            return
        targets = self.selected() or list(self.profiles)
        targets = [p for p in targets if p.id in self.stats]
        if not targets:
            messagebox.showinfo("Arrange windows", "No running profiles to arrange.")
            return
        ArrangeDialog(self, self.settings, targets)


if __name__ == "__main__":
    windows.enable_dpi_awareness()      # must run before the Tk window exists
    App().mainloop()
