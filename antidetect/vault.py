"""
Per-profile saved logins:  <profile>/vault.json
Passwords are encrypted with Windows DPAPI (bound to your Windows user, like Chrome).
On other OSes they are only base64-encoded - there is no OS key store to lean on.
"""
from __future__ import annotations
import base64, json, os, time, uuid

from .profile import Profile

_DPAPI, _PLAIN = "dpapi1:", "plain1:"

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    class _BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32, _kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    for _f in (_crypt32.CryptProtectData, _crypt32.CryptUnprotectData):
        _f.argtypes = [ctypes.POINTER(_BLOB), ctypes.c_void_p, ctypes.POINTER(_BLOB),
                       ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_BLOB)]
        _f.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]

    def _dpapi(data: bytes, protect: bool) -> bytes:
        buf = ctypes.create_string_buffer(data, len(data))
        inb = _BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        out = _BLOB()
        fn = _crypt32.CryptProtectData if protect else _crypt32.CryptUnprotectData
        if not fn(ctypes.byref(inb), None, None, None, None, 0, ctypes.byref(out)):
            raise OSError("DPAPI call failed")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(out.pbData)


def encrypt(s: str) -> str:
    raw = s.encode("utf-8")
    if os.name == "nt":
        try:
            return _DPAPI + base64.b64encode(_dpapi(raw, True)).decode()
        except Exception:
            pass
    return _PLAIN + base64.b64encode(raw).decode()


def decrypt(s: str) -> str:
    if s.startswith(_DPAPI):
        if os.name != "nt":
            raise ValueError("encrypted with Windows DPAPI")
        return _dpapi(base64.b64decode(s[len(_DPAPI):]), False).decode("utf-8")
    if s.startswith(_PLAIN):
        return base64.b64decode(s[len(_PLAIN):]).decode("utf-8")
    raise ValueError("unknown password format")


class Vault:
    def __init__(self, p: Profile) -> None:
        self.path = p.dir / "vault.json"

    # ---- storage
    def _load(self) -> dict:
        try:
            d = json.loads(self.path.read_text("utf-8"))
        except (OSError, ValueError):
            d = {}
        d.setdefault("logins", [])
        d.setdefault("never", [])
        return d

    def _save(self, d: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=2), encoding="utf-8")
        tmp.replace(self.path)                       # atomic

    # ---- queries
    def status(self, origin: str, username: str, password: str) -> str:
        """'never' | 'same' | 'update' | 'new'"""
        d = self._load()
        if origin in d["never"]:
            return "never"
        for e in d["logins"]:
            if e["origin"] == origin and e["username"] == username:
                try:
                    return "same" if decrypt(e["password"]) == password else "update"
                except Exception:
                    return "update"
        return "new"

    def find(self, origin: str) -> list[dict]:
        """Decrypted logins for autofill, most recently used first."""
        out = []
        for e in sorted(self._load()["logins"], key=lambda x: x.get("last_used", 0), reverse=True):
            if e["origin"] != origin:
                continue
            try:
                out.append({"username": e["username"], "password": decrypt(e["password"])})
            except Exception:
                continue
        return out

    def list(self) -> list[dict]:
        """Entries WITHOUT passwords, for display."""
        return [{k: e[k] for k in ("id", "origin", "username", "created", "last_used")}
                for e in sorted(self._load()["logins"], key=lambda x: (x["origin"], x["username"]))]

    def get_password(self, entry_id: str) -> str:
        for e in self._load()["logins"]:
            if e["id"] == entry_id:
                return decrypt(e["password"])
        raise KeyError(entry_id)

    # ---- changes
    def save(self, origin: str, username: str, password: str) -> None:
        d, now = self._load(), time.time()
        for e in d["logins"]:
            if e["origin"] == origin and e["username"] == username:
                e["password"], e["last_used"] = encrypt(password), now
                break
        else:
            d["logins"].append({"id": uuid.uuid4().hex[:8], "origin": origin, "username": username,
                                "password": encrypt(password), "created": now, "last_used": now})
        self._save(d)

    def touch(self, origin: str, username: str) -> None:
        d = self._load()
        for e in d["logins"]:
            if e["origin"] == origin and e["username"] == username:
                e["last_used"] = time.time()
        self._save(d)

    def delete(self, entry_id: str) -> None:
        d = self._load()
        d["logins"] = [e for e in d["logins"] if e["id"] != entry_id]
        self._save(d)

    def never(self, origin: str) -> None:
        d = self._load()
        if origin not in d["never"]:
            d["never"].append(origin)
        self._save(d)
