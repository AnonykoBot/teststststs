"""
Runs ONE profile in its own process:
    python -m antidetect.runner <profile_id> [--headless] [--lite] [--noimages] [--passwords]
Blocks until the user closes every window, then exits.
"""
from __future__ import annotations
import os, shutil, sys
from contextlib import ExitStack

import psutil
from camoufox.sync_api import Camoufox

from .autofill import LoginAssistant
from .cookies import serve_ipc
from .engine import build_options
from .profile import Profile


def _lower_priority() -> None:
    """Child processes (node driver + Firefox) inherit this priority class."""
    try:
        psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 10)
    except Exception:
        pass


def run(profile_id: str, headless: bool = False, lite: bool = False,
        no_images: bool = False, passwords: bool = False) -> int:
    p = Profile.load(profile_id)
    p.data_dir.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(p.ipc_dir, ignore_errors=True)       # drop stale requests
    p.ipc_dir.mkdir(parents=True, exist_ok=True)
    p.pid_file.write_text(str(os.getpid()))
    if lite:
        _lower_priority()
    try:
        opts = build_options(p, headless, lite, no_images, passwords)
        with ExitStack() as stack:
            try:
                ctx = stack.enter_context(Camoufox(**opts))
            except TypeError:
                # older Camoufox without these kwargs: let it make its own fingerprint
                opts.pop("fingerprint", None)
                opts.pop("i_know_what_im_doing", None)
                ctx = stack.enter_context(Camoufox(**opts))

            assistant = None
            if passwords:
                assistant = LoginAssistant(ctx, p)
                assistant.install()                     # before any page loads

            urls = p.start_urls or ["about:blank"]
            for i, url in enumerate(urls):
                page = ctx.pages[0] if (i == 0 and ctx.pages) else ctx.new_page()
                try:
                    page.goto(url, timeout=45_000, wait_until="domcontentloaded")
                except Exception as e:
                    print(f"[{p.name}] failed to open {url}: {e}", file=sys.stderr)

            # pump Playwright events + answer manager requests until every window is closed
            try:
                while ctx.pages:
                    ctx.pages[0].wait_for_timeout(1000)
                    serve_ipc(ctx, p)
                    if assistant:
                        assistant.poll()
            except Exception:
                pass    # browser closed underneath us
        return 0
    finally:
        p.pid_file.unlink(missing_ok=True)


if __name__ == "__main__":
    a = sys.argv
    sys.exit(run(a[1], headless="--headless" in a, lite="--lite" in a,
                 no_images="--noimages" in a, passwords="--passwords" in a))
