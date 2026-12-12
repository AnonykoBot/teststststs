"""Profile model + JSON-on-disk store (swap for SQLite in the next phase)."""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
from pathlib import Path
import json, shutil, time, uuid

from .proxy import Proxy

ROOT = Path.home() / ".antibrowser"
PROFILES_DIR = ROOT / "profiles"


@dataclass
class Profile:
    id: str
    name: str
    group: str = ""
    os: str = "windows"            # windows | macos | linux
    proxy: Proxy | None = None
    start_urls: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)

    # ---- paths ----
    @property
    def dir(self) -> Path:
        return PROFILES_DIR / self.id

    @property
    def data_dir(self) -> Path:      # browser user-data-dir (cookies, storage...)
        return self.dir / "data"

    @property
    def fingerprint_file(self) -> Path:
        return self.dir / "fingerprint.pkl"

    @property
    def ipc_dir(self) -> Path:       # manager <-> runner request/response files
        return self.dir / "ipc"

    @property
    def pid_file(self) -> Path:
        return self.dir / "run.pid"

    # ---- persistence ----
    def save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        d = asdict(self)
        d["proxy"] = self.proxy.to_dict() if self.proxy else None
        tmp = self.dir / "profile.json.tmp"
        tmp.write_text(json.dumps(d, indent=2), encoding="utf-8")
        tmp.replace(self.dir / "profile.json")      # atomic

    @staticmethod
    def load(profile_id: str) -> "Profile":
        d = json.loads((PROFILES_DIR / profile_id / "profile.json").read_text("utf-8"))
        d["proxy"] = Proxy.from_dict(d["proxy"]) if d.get("proxy") else None
        return Profile(**d)

    @staticmethod
    def create(name: str, **kw) -> "Profile":
        p = Profile(id=uuid.uuid4().hex[:12], name=name, **kw)
        p.save()
        return p

    @staticmethod
    def all() -> list["Profile"]:
        if not PROFILES_DIR.exists():
            return []
        out = []
        for d in sorted(PROFILES_DIR.iterdir()):
            if (d / "profile.json").exists():
                out.append(Profile.load(d.name))
        return out

    def delete_files(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)
