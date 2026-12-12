"""
Chrome-style password manager that does not depend on Firefox's own UI.

 capture : an init script watches submit / Enter / click on forms holding a password
           and reports through console.debug (tagged with a random per-launch marker).
 prompt  : the runner drops ipc/prompt.<token>.json; the manager window asks you and
           answers with ipc/answer.<token>.json. The password never touches disk
           until you click Save (it stays in this process's memory).
 autofill: on page load, if the vault has a login for the site's origin, fill it.
"""
from __future__ import annotations
import json, secrets, sys, time, uuid
from urllib.parse import urlsplit

from .profile import Profile
from .vault import Vault

CAPTURE_JS = r'''
(() => {
  try { if (window.top !== window) return; } catch (e) { return; }
  const MARK = "__MARK__";
  const send = (o) => { try { console.debug(MARK + JSON.stringify(o)); } catch (e) {} };
  const USER_TYPES = ["text", "email", "tel", ""];
  const looksUser = (el) => (el.type || "").toLowerCase() === "email" ||
    /user|email|login|ident|account/i.test((el.name || "") + " " + (el.id || "") + " " + (el.autocomplete || ""));
  const visible = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const passwordField = (scope) => {
    const pws = Array.from(scope.querySelectorAll('input[type="password"]')).filter((e) => e.value);
    if (!pws.length) return null;
    return pws.length >= 3 ? pws[1] : pws[0];          // old / new / confirm -> take "new"
  };
  const userBefore = (pw) => {
    const inputs = Array.from((pw.form || document).querySelectorAll("input"));
    for (let i = inputs.indexOf(pw) - 1; i >= 0; i--) {
      const el = inputs[i];
      if (USER_TYPES.includes((el.type || "").toLowerCase()) && el.value) return el.value;
    }
    return "";
  };
  const handle = (scope) => {
    if (!scope || !scope.querySelector) return;
    const pw = passwordField(scope);
    if (pw) { send({ t: "login", user: userBefore(pw), pass: pw.value }); return; }
    if (Array.from(scope.querySelectorAll('input[type="password"]')).some(visible)) return;
    const u = Array.from(scope.querySelectorAll("input")).find((el) =>
      el.value && USER_TYPES.includes((el.type || "").toLowerCase()) && looksUser(el) && visible(el));
    if (u) send({ t: "user", user: u.value });          // step 1 of a multi-step login
  };
  document.addEventListener("submit", (e) => handle(e.target), true);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target && e.target.tagName === "INPUT") handle(e.target.form || document);
  }, true);
  document.addEventListener("click", (e) => {
    const b = e.target && e.target.closest ? e.target.closest("button, input[type=submit], input[type=image]") : null;
    if (!b) return;
    const t = (b.getAttribute("type") || "").toLowerCase();
    if (t && t !== "submit" && t !== "image") return;   // skips "show password" toggles
    handle(b.form || document);
  }, true);
})();
'''

FILL_JS = r'''
(cred) => {
  const USER_TYPES = ["text", "email", "tel", ""];
  const vis = (el) => { const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== "hidden"; };
  const setv = (el, v) => { el.value = v;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true })); };
  let fills = 0;
  const attempt = () => {
    if (fills >= 5) return true;
    const pw = Array.from(document.querySelectorAll('input[type="password"]'))
      .find((e) => vis(e) && !e.value && e.autocomplete !== "new-password");
    if (!pw) return false;
    const inputs = Array.from((pw.form || document).querySelectorAll("input"));
    for (let i = inputs.indexOf(pw) - 1; i >= 0; i--) {
      const el = inputs[i];
      if (USER_TYPES.includes((el.type || "").toLowerCase()) && vis(el)) {
        if (!el.value && cred.user) setv(el, cred.user);
        break;
      }
    }
    setv(pw, cred.pass);
    fills++;
    return true;
  };
  if (attempt()) return true;
  const mo = new MutationObserver(() => { if (attempt()) mo.disconnect(); });   // login form rendered later
  mo.observe(document.documentElement, { childList: true, subtree: true });
  setTimeout(() => mo.disconnect(), 30000);
  return false;
}
'''


def origin_of(url: str) -> str | None:
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.netloc:
        return None
    return f"{u.scheme}://{u.netloc}"


class LoginAssistant:
    PENDING_TTL = 600           # seconds to wait for your answer

    def __init__(self, ctx, p: Profile) -> None:
        self.ctx, self.p, self.vault = ctx, p, Vault(p)
        self.mark = "AB" + secrets.token_hex(6) + ":"     # random: pages can't forge reports
        self.pending: dict[str, dict] = {}
        self.last_user: dict[str, tuple[str, float]] = {}

    def _log(self, msg: str) -> None:
        print(f"[{self.p.name}] {msg}", file=sys.stderr, flush=True)

    # ---------------------------------------------------------------- wiring
    def install(self) -> None:
        self.ctx.add_init_script(script=CAPTURE_JS.replace("__MARK__", self.mark))
        self.ctx.on("page", self._attach)
        for pg in self.ctx.pages:
            self._attach(pg)
        self._log("password manager active")

    def _attach(self, page) -> None:
        page.on("console", lambda msg, pg=page: self._on_console(pg, msg))
        page.on("domcontentloaded", self._on_loaded)

    # ---------------------------------------------------------------- capture
    def _on_console(self, page, msg) -> None:
        try:
            text = msg.text
            if not text.startswith(self.mark):
                return
            data = json.loads(text[len(self.mark):])
            origin = origin_of(page.url)            # trust the real URL, not the payload
            if not origin:
                return
            if data.get("t") == "user" and data.get("user"):
                self.last_user[origin] = (str(data["user"])[:200], time.time())
            elif data.get("t") == "login":
                self._on_login(origin, data)
        except Exception as e:
            self._log(f"password manager error: {e}")

    def _on_login(self, origin: str, data: dict) -> None:
        user = str(data.get("user") or "")[:200]
        pw = str(data.get("pass") or "")[:500]
        if not pw:
            return
        if not user:
            u, ts = self.last_user.get(origin, ("", 0.0))
            if time.time() - ts < 600:
                user = u
        status = self.vault.status(origin, user, pw)
        if status == "never":
            return
        if status == "same":
            self.vault.touch(origin, user)
            return
        for e in self.pending.values():
            if (e["origin"], e["user"], e["pw"]) == (origin, user, pw):
                return                                # submit + Enter + click fire together
        token = uuid.uuid4().hex[:12]
        self.pending[token] = {"origin": origin, "user": user, "pw": pw, "ts": time.time()}
        d = self.p.ipc_dir
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / f"prompt.{token}.tmp"
        tmp.write_text(json.dumps({"token": token, "origin": origin, "username": user,
                                   "kind": status}), encoding="utf-8")
        tmp.replace(d / f"prompt.{token}.json")
        self._log(f"login captured for {origin} - answer the prompt in the manager window")

    # ---------------------------------------------------------------- answers
    def poll(self) -> None:
        now = time.time()
        for token in list(self.pending):
            ent, ans = self.pending[token], self.p.ipc_dir / f"answer.{token}.json"
            if ans.exists():
                try:
                    answer = json.loads(ans.read_text("utf-8")).get("answer")
                except (OSError, ValueError):
                    continue
                if answer == "save":
                    self.vault.save(ent["origin"], ent["user"], ent["pw"])
                    self._log(f"saved login for {ent['origin']}")
                elif answer == "never":
                    self.vault.never(ent["origin"])
                self._finish(token)
            elif now - ent["ts"] > self.PENDING_TTL:
                self._finish(token)

    def _finish(self, token: str) -> None:
        self.pending.pop(token, None)
        for name in (f"prompt.{token}.json", f"answer.{token}.json"):
            try:
                (self.p.ipc_dir / name).unlink(missing_ok=True)
            except OSError:
                pass

    # ---------------------------------------------------------------- autofill
    def _on_loaded(self, page) -> None:
        try:
            origin = origin_of(page.url)
            if not origin:
                return
            entries = self.vault.find(origin)
            if entries:
                e = entries[0]
                page.evaluate(FILL_JS, {"user": e["username"], "pass": e["password"]})
        except Exception as ex:
            self._log(f"autofill error: {ex}")
