"""Quick CLI to test the engine before the GUI exists."""
import argparse

from antidetect import launcher
from antidetect.profile import Profile
from antidetect.proxy import parse_proxy


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("create")
    c.add_argument("name")
    c.add_argument("--proxy", help="host:port[:user:pass] | user:pass@host:port | scheme://...")
    c.add_argument("--url", action="append", default=[], help="start URL (repeatable)")
    c.add_argument("--os", default="windows", choices=["windows", "macos", "linux"])

    sub.add_parser("list")
    ck = sub.add_parser("cookies", help="export cookies to a Netscape file")
    ck.add_argument("id")
    ck.add_argument("out")
    for name in ("start", "stop", "delete"):
        s = sub.add_parser(name)
        s.add_argument("id")

    a = ap.parse_args()

    if a.cmd == "create":
        p = Profile.create(
            a.name, os=a.os, start_urls=a.url,
            proxy=parse_proxy(a.proxy) if a.proxy else None,
        )
        print("created", p.id)
    elif a.cmd == "list":
        for p in Profile.all():
            state = "RUNNING" if launcher.is_running(p) else "stopped"
            print(f"{p.id}  {p.name:<20} {state:<8} proxy={p.proxy or '-'}  urls={p.start_urls}")
    elif a.cmd == "start":
        print("pid", launcher.start(Profile.load(a.id)))
    elif a.cmd == "stop":
        print("stopped" if launcher.stop(Profile.load(a.id)) else "not running")
    elif a.cmd == "cookies":
        from antidetect import cookies
        p = Profile.load(a.id)
        text, n, src = cookies.export_netscape(p, live=launcher.is_running(p))
        open(a.out, "w", encoding="utf-8", newline="\n").write(text)
        print(f"{n} cookies ({src}) -> {a.out}")
    elif a.cmd == "delete":
        p = Profile.load(a.id)
        launcher.stop(p)
        p.delete_files()
        print("deleted")


if __name__ == "__main__":
    main()
