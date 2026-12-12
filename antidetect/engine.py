"""
Engine adapter: turns a Profile into Camoufox launch options.
Everything browser-specific lives here, so the engine is swappable.
"""
from __future__ import annotations
import pickle

from .profile import Profile


def _load_or_create_fingerprint(p: Profile):
    """
    Persist the fingerprint so the profile looks like the same device every launch.
    Returns None if the installed Camoufox can't take a custom fingerprint,
    in which case Camoufox generates its own (less stable across launches).
    """
    if p.fingerprint_file.exists():
        try:
            return pickle.loads(p.fingerprint_file.read_bytes())
        except Exception:
            pass
    try:
        from camoufox.fingerprints import generate_fingerprint
        fp = generate_fingerprint(os=p.os)
    except Exception:
        return None
    p.dir.mkdir(parents=True, exist_ok=True)
    p.fingerprint_file.write_bytes(pickle.dumps(fp))
    return fp

def build_options(p: Profile, headless: bool = False, lite: bool = False,
                  no_images: bool = False, passwords: bool = False) -> dict:
    opts: dict = dict(
        persistent_context=True,
        user_data_dir=str(p.data_dir),
        headless=headless,          # keep False for real use; headless scores worse
        os=p.os,
        humanize=True,              # human-like cursor movement (clicks, hovers)
        enable_cache=True,          # a real browser has a cache; Camoufox default is off
    )
    if p.proxy:
        opts["proxy"] = p.proxy.playwright()
        # geoip matches timezone/locale/geolocation to the proxy IP AND makes WebRTC
        # report the proxy IP. A fully blocked WebRTC is itself a bot signal, so we
        # let it through instead of block_webrtc=True.
        opts["geoip"] = True
    else:
        opts["block_webrtc"] = True  # no proxy: don't leak the real IP

    # Camoufox bundles uBlock Origin by default; start without it.
    try:
        from camoufox import DefaultAddons
        opts["exclude_addons"] = [DefaultAddons.UBO]
    except ImportError:
        pass                         # older Camoufox: option doesn't exist

    prefs: dict = {}
    if lite:
        # Lighter on CPU. NOTE: a 30 fps cap is a (small) fingerprint difference.
        prefs.update({"layout.frame_rate": 30, "dom.ipc.processCount": 2})
    if passwords:
        # Saving/autofill is handled by our own manager (autofill.py), which works even
        # when this Firefox build hides its built-in prompt. Turn Firefox's off so you
        # never get two prompts.
        prefs.update({"signon.rememberSignons": False, "signon.autofillForms": False})
    if prefs:
        opts["firefox_user_prefs"] = prefs
    if no_images:
        opts["block_images"] = True

    fp = _load_or_create_fingerprint(p)
    if fp is not None:
        opts["fingerprint"] = fp
        opts["i_know_what_im_doing"] = True   # silences Camoufox's LeakWarning
    return opts