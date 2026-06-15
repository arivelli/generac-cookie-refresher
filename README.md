# Generac Cookie Refresher (Home Assistant addon)

Keeps the [ha-generac](https://github.com/binarydev/ha-generac) integration
logged in, so your Generac MobileLink sensors stop dropping to `unavailable`
and you never again have to copy a cookie out of your browser by hand.

## Why this exists

Generac added a **captcha** to its Azure AD B2C login, so `ha-generac` removed
username/password auth and now only accepts a **session cookie** you paste from
your browser. That cookie expires, and re-pasting it is the chore this addon
kills.

The trick: drive a **persistent** headless browser profile. You log in **once**
by hand through the built-in noVNC screen (solving a captcha if one appears).
After that, re-opening the dashboard is a **silent SSO refresh** — Azure B2C
hands back a fresh session without a captcha. The addon dumps the cookie to a
file that the (patched) integration re-reads on every poll.

```
┌─────────────────────────┐   writes    ┌────────────────────────┐
│ addon: persistent       │ ──────────▶ │ /config/.generac_cookie│
│ Chromium + noVNC        │             └────────────────────────┘
│ (silent SSO refresh)    │                        ▲ read every poll
└─────────────────────────┘                        └── ha-generac coordinator
```

## Requires a one-line-per-file patch to ha-generac

The stock integration freezes the cookie at setup. Two small edits make the
coordinator re-read `/config/.generac_cookie` each cycle (and fall back to the
config-entry cookie when the file is absent, so nothing breaks):

- `api.py` — add `update_session_cookie(self, cookie)`.
- `coordinator.py` — read `/config/.generac_cookie` in `_async_update_data`.

See `PATCH.md` for the exact diff. These are already applied in Adrian's fork.

## Install

1. Copy this folder to `/addons/local/generac_cookie_refresher/` on your HA host.
2. Settings → Add-ons → Add-on Store → ⋮ → **Check for updates**, then install
   **Generac Cookie Refresher** from the *Local add-ons* section.
3. Start the addon, then **open the Web UI / noVNC** and log in to MobileLink
   once. Leave it on the device dashboard.
4. Done. The addon refreshes every `refresh_interval_hours` (default 6).

## Options

| Option                  | Default                          | Notes |
|-------------------------|----------------------------------|-------|
| `refresh_interval_hours`| `6`                              | 1–168. Start at 6; tune once you see the real cookie lifetime in the log. |
| `dashboard_url`         | `https://app.mobilelinkgen.com/` | The page that triggers the SSO refresh. |
| `cookie_file`           | `/config/.generac_cookie`        | Must match `COOKIE_FILE` in the integration. |

## Status

The addon publishes `sensor.generac_cookie_refresher`:

- `ok` — cookie written; attributes show `last_refresh`, `earliest_expiry`,
  `cookie_bytes`.
- `needs_login` — silent refresh failed; open noVNC and log in again.
- `error` — unexpected failure (see addon log).

Wire an automation off `needs_login` to ping yourself on Telegram.
