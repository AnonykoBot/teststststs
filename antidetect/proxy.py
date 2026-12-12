"""Proxy parsing. Accepts the common formats found in proxy.txt files."""
from __future__ import annotations
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Proxy:
    scheme: str
    host: str
    port: int
    username: str = ""
    password: str = ""

    def playwright(self) -> dict:
        d = {"server": f"{self.scheme}://{self.host}:{self.port}"}
        if self.username:
            d["username"] = self.username
            d["password"] = self.password
        return d

    def to_dict(self) -> dict:
        return self.__dict__.copy()

    @staticmethod
    def from_dict(d: dict) -> "Proxy":
        return Proxy(**d)

    def __str__(self) -> str:
        auth = f"{self.username}:***@" if self.username else ""
        return f"{self.scheme}://{auth}{self.host}:{self.port}"


class ProxyParseError(ValueError):
    pass


def parse_proxy(line: str, default_scheme: str = "http") -> Proxy:
    """
    Supported:
      host:port
      host:port:user:pass
      user:pass@host:port
      scheme://host:port
      scheme://user:pass@host:port
    """
    raw = line.strip()
    if not raw:
        raise ProxyParseError("empty line")

    scheme = default_scheme
    m = re.match(r"^(https?|socks5h?|socks4)://(.+)$", raw, re.I)
    if m:
        scheme, raw = m.group(1).lower(), m.group(2)
    if scheme == "socks5h":
        scheme = "socks5"

    user = pwd = ""
    if "@" in raw:
        cred, hostport = raw.rsplit("@", 1)
        user, _, pwd = cred.partition(":")
        parts = hostport.split(":")
        if len(parts) != 2:
            raise ProxyParseError(f"bad host:port in {line!r}")
        host, port = parts
    else:
        parts = raw.split(":")
        if len(parts) == 2:
            host, port = parts
        elif len(parts) == 4:
            host, port, user, pwd = parts
        else:
            raise ProxyParseError(f"unrecognized format: {line!r}")

    if not host or not port.isdigit() or not (0 < int(port) < 65536):
        raise ProxyParseError(f"bad host/port in {line!r}")
    return Proxy(scheme, host, int(port), user, pwd)


def parse_proxy_list(text: str) -> tuple[list[Proxy], list[tuple[str, str]]]:
    """Returns (proxies, errors). Dedupes, skips blanks and # comments."""
    seen, good, bad = set(), [], []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            p = parse_proxy(line)
        except ProxyParseError as e:
            bad.append((line, str(e)))
            continue
        if p not in seen:
            seen.add(p)
            good.append(p)
    return good, bad
