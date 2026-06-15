# ha-generac patch

Two edits so the integration re-reads a cookie file each poll instead of
freezing the cookie at setup. Backwards-compatible: if the file is missing it
falls back to the config-entry cookie.

## `custom_components/generac/api.py`

Add a public setter on `GeneracApiClient` (just before `async_get_data`):

```python
def update_session_cookie(self, cookie: str) -> None:
    """Allow the cookie to be refreshed at runtime (e.g. from the refresher addon)."""
    self._session_cookie = cookie
```

## `custom_components/generac/coordinator.py`

Add the constant near the top:

```python
# Cookie file kept fresh by the generac-cookie-refresher addon. Optional: when
# absent the integration falls back to the cookie stored in the config entry.
COOKIE_FILE = "/config/.generac_cookie"
```

And refresh the cookie before each poll:

```python
async def _async_update_data(self):
    """Update data via library."""
    await self._maybe_refresh_cookie()
    try:
        _LOGGER.debug("Refreshing data for generac")
        items = await self.api.async_get_data()
        self.is_online = items is not None
        return items
    except Exception as exception:
        raise UpdateFailed() from exception

async def _maybe_refresh_cookie(self):
    """Pick up a fresh cookie written by the refresher addon, if present.

    Falls back silently to the cookie stored in the config entry when the
    file is missing, so existing setups keep working unchanged.
    """

    def _read():
        try:
            with open(COOKIE_FILE, encoding="utf-8") as f:
                return f.read().strip()
        except FileNotFoundError:
            return None

    cookie = await self.hass.async_add_executor_job(_read)
    if cookie:
        self.api.update_session_cookie(cookie)
```
