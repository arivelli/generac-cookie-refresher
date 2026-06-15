#!/usr/bin/env python3
"""Keep the Generac MobileLink session cookie fresh.

Strategy
--------
Generac added a captcha to its Azure AD B2C login, which is why the ha-generac
integration is cookie-only. We sidestep that by driving a *persistent* browser
profile: you log in once by hand (via noVNC), and from then on re-opening the
dashboard is a silent SSO refresh that does not trigger a captcha. After each
refresh we dump the cookies for app.mobilelinkgen.com into a file that the
patched ha-generac coordinator re-reads on every poll.

If the silent refresh ever fails (session fully dead / captcha), we leave the
old cookie untouched, flag it on a Home Assistant sensor, and wait for you to
log in again through noVNC.
"""
import json
import os
import sys
import time
import urllib.request

from playwright.sync_api import sync_playwright

OPTIONS_FILE = "/data/options.json"
SECRETS_FILE = "/config/secrets.yaml"
PROFILE_DIR = os.environ.get("PROFILE_DIR", "/data/profile")
APP_ORIGIN = "https://app.mobilelinkgen.com"
# As of 2026-06 MobileLink auth moved from Azure B2C to Auth0 (Ecobee tenant).
AUTH_HOST = "auth.ecobee.com"
STATE_ENTITY = "sensor.generac_cookie_refresher"

# Re-enable copy/paste on pages that try to block it. Capture-phase listeners
# registered before the page's own scripts stop propagation, so the site never
# gets to call preventDefault() on these events — paste works normally again.
ANTI_PASTE_BLOCK_JS = r"""
(() => {
  const events = [
    'copy', 'cut', 'paste', 'contextmenu', 'selectstart',
    'beforecopy', 'beforecut', 'beforepaste'
  ];
  const free = (e) => e.stopImmediatePropagation();
  for (const t of [window, document]) {
    for (const evt of events) {
      t.addEventListener(evt, free, true);
    }
  }
})();
"""


def log(msg: str) -> None:
    print(f"[generac-refresher] {msg}", flush=True)


def load_options() -> dict:
    defaults = {
        "refresh_interval_hours": 6,
        "dashboard_url": "https://app.mobilelinkgen.com/",
        "cookie_file": "/config/.generac_cookie",
    }
    try:
        with open(OPTIONS_FILE, encoding="utf-8") as f:
            defaults.update(json.load(f))
    except FileNotFoundError:
        log(f"{OPTIONS_FILE} not found, using defaults")
    return defaults


def post_ha_state(state: str, attributes: dict) -> None:
    """Best-effort status sensor via the Supervisor proxy. Never fatal."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return
    url = f"http://supervisor/core/api/states/{STATE_ENTITY}"
    body = json.dumps({"state": state, "attributes": attributes}).encode()
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    try:
        urllib.request.urlopen(req, timeout=10).read()
    except Exception as ex:  # noqa: BLE001 - status reporting must never crash us
        log(f"could not post HA state: {ex}")


def write_cookie_atomic(path: str, header: str) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(header)
    os.replace(tmp, path)


def build_cookie_header(cookies: list[dict]) -> tuple[str, int | None]:
    """Join cookies into a `Cookie:` header and return the earliest expiry."""
    pairs = [f"{c['name']}={c['value']}" for c in cookies]
    expiries = [int(c["expires"]) for c in cookies if c.get("expires", -1) > 0]
    earliest = min(expiries) if expiries else None
    return "; ".join(pairs), earliest


def _read_secret(key: str) -> str | None:
    """Minimal secrets.yaml reader (avoids a pyyaml dependency in the image)."""
    try:
        with open(SECRETS_FILE, encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if s.startswith(f"{key}:"):
                    val = s.split(":", 1)[1].strip()
                    if len(val) >= 2 and val[0] in "\"'" and val[-1] == val[0]:
                        val = val[1:-1]
                    return val
    except FileNotFoundError:
        return None
    return None


def load_credentials(opts: dict) -> tuple[str, str]:
    """Addon options first (generic/FOSS path); fall back to HA secrets.yaml."""
    email = (opts.get("generac_email") or "").strip() or (
        _read_secret("generac_username") or ""
    )
    password = opts.get("generac_password") or _read_secret("generac_password") or ""
    return email, password


def attempt_login(page, opts: dict) -> bool:
    """Drive the Auth0 (auth.ecobee.com) email-first login. Credentials never
    get logged. Returns True if we managed to submit the form (auth is then
    re-checked by the caller via the API probe)."""
    email, password = load_credentials(opts)
    if not email or not password:
        log("no credentials available (options / secrets.yaml); manual noVNC login needed.")
        return False

    # The app redirects to Auth0 client-side, which can land after networkidle.
    if AUTH_HOST not in page.url:
        try:
            page.wait_for_url(f"**{AUTH_HOST}/**", timeout=25_000)
        except Exception:
            pass
    if AUTH_HOST not in page.url:
        log(f"expected Auth0 login page, got {page.url}; not attempting auto-login.")
        return False

    log("attempting automated Auth0 login ...")
    # Type real keystrokes (press_sequentially) instead of fill(): the Auth0
    # form blocks paste / only registers the value via keyboard events, so a
    # DOM-level fill() submits as if the field were empty -> "wrong password".
    # Submit with Enter — the button's overlay label intercepts pointer events.
    page.wait_for_selector('input[name="username"]', timeout=30_000)
    user = page.locator('input[name="username"]')
    user.click()
    user.press_sequentially(email, delay=40)
    user.press("Enter")
    # Password step (Auth0 routes to /u/login/password).
    page.wait_for_selector('input[name="password"]', timeout=30_000)
    pwd = page.locator('input[name="password"]')
    pwd.click()
    pwd.press_sequentially(password, delay=40)
    pwd.press("Enter")
    # Auth0 bounces back to the app once tokens are issued.
    page.wait_for_url(f"**{APP_ORIGIN.split('//')[1]}/**", timeout=60_000)
    page.wait_for_load_state("networkidle")
    log("login form submitted; back on the app.")
    return True


def is_authenticated(context) -> bool:
    """Probe the real API with the current cookies. 200 == a valid session.

    Far more reliable than sniffing the URL: the MobileLink SPA happily renders
    at app.mobilelinkgen.com/ with only anonymous anti-forgery cookies, so the
    only trustworthy signal is whether the authenticated endpoint answers.
    """
    try:
        resp = context.request.get(
            f"{APP_ORIGIN}/api/v2/Apparatus/list", timeout=30_000
        )
        return resp.status == 200
    except Exception as ex:  # noqa: BLE001
        log(f"auth probe failed: {ex}")
        return False


def refresh(context, opts: dict) -> str:
    """Returns 'ok' | 'login_failed' | 'awaiting_manual'."""
    page = context.pages[0] if context.pages else context.new_page()
    log(f"navigating to {opts['dashboard_url']}")
    # Loading the dashboard drives the silent Auth0 SSO refresh.
    page.goto(opts["dashboard_url"], wait_until="networkidle", timeout=60_000)

    tried_login = False
    if not is_authenticated(context):
        email, password = load_credentials(opts)
        if email and password:
            tried_login = True
            try:
                attempt_login(page, opts)
            except Exception as ex:  # noqa: BLE001
                log(f"automated login failed: {ex}")

    if not is_authenticated(context):
        if tried_login:
            log("login with stored credentials FAILED (wrong/expired password?).")
            post_ha_state("login_failed", {"reason": "stored credentials rejected"})
            return "login_failed"
        log("NOT authenticated. Open the noVNC web UI and log in by hand.")
        post_ha_state("needs_login", {"reason": "manual login required"})
        return "awaiting_manual"

    cookies = context.cookies(APP_ORIGIN)
    header, earliest = build_cookie_header(cookies)
    write_cookie_atomic(opts["cookie_file"], header)

    expiry_iso = (
        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(earliest)) if earliest else "session"
    )
    log(f"wrote {len(header)} bytes to {opts['cookie_file']} (earliest expiry: {expiry_iso})")
    post_ha_state(
        "ok",
        {
            "last_refresh": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "cookie_bytes": len(header),
            "cookie_count": len(cookies),
            "earliest_expiry": expiry_iso,
        },
    )
    return "ok"


def main() -> int:
    opts = load_options()
    interval = max(1, int(opts["refresh_interval_hours"])) * 3600
    os.makedirs(PROFILE_DIR, exist_ok=True)
    log(f"profile={PROFILE_DIR} interval={opts['refresh_interval_hours']}h cookie_file={opts['cookie_file']}")

    with sync_playwright() as p:
        # Persistent context = the whole point: the Auth0 SSO session survives
        # restarts, so refreshes stay silent (no captcha).
        context = p.chromium.launch_persistent_context(
            PROFILE_DIR,
            headless=False,  # visible over VNC for the manual first login
            viewport={"width": 1280, "height": 900},
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        # Your browser, your clipboard: undo any site-side copy/paste blocking.
        context.add_init_script(ANTI_PASTE_BLOCK_JS)
        # Poll fast while waiting for a manual noVNC login (cookie written within
        # ~1 min). But after a rejected credential login, back off hard so we
        # don't hammer Auth0 and trip a lockout/captcha.
        retry_seconds = 60
        backoff_seconds = 1800
        try:
            while True:
                status = "awaiting_manual"
                try:
                    status = refresh(context, opts)
                except Exception as ex:  # noqa: BLE001 - keep the loop alive
                    log(f"refresh error: {ex}")
                    post_ha_state("error", {"error": str(ex)})
                if status == "ok":
                    log(f"sleeping {opts['refresh_interval_hours']}h")
                    time.sleep(interval)
                elif status == "login_failed":
                    log(
                        f"backing off {backoff_seconds // 60}min to avoid lockout — "
                        "fix generac_password in secrets.yaml or log in via noVNC."
                    )
                    time.sleep(backoff_seconds)
                else:
                    log(f"not authenticated yet; retrying in {retry_seconds}s")
                    time.sleep(retry_seconds)
        finally:
            context.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
