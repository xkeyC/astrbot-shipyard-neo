# Browser in the Sandbox: camoufox-cli

The sandbox's browser is **camoufox-cli** driving **Camoufox**, a Firefox build that spoofs its fingerprint in the browser itself (navigator, screen, fonts, WebGL, timezone/locale with a proxy) and shows no automation flags (`navigator.webdriver` is false). It is installed with its browser; do not run `camoufox-cli install`. There is no display, so it runs headless. Run every command through `exec_command` (or `astrbot_execute_shell`).

## First: Read Its Guide

The installed version prints its own usage guide; read it once per conversation before the first browser command, and prefer it over anything remembered:

```
exec_command {"cmd": "camoufox-cli skill"}
```

## The Loop

1. `camoufox-cli open <url>` — starts the browser daemon on first use and opens the page.
2. `camoufox-cli snapshot -i` — the accessibility tree of interactive elements, each with a ref such as `[ref=e3]`.
3. Act on refs: `camoufox-cli click @e3`, `camoufox-cli fill @e5 "text"`, `camoufox-cli press Enter`, `camoufox-cli select @e7 "option"`.
4. Snapshot again after anything that changes the page: refs are valid only for the snapshot that produced them.
5. `camoufox-cli close` when done (an idle daemon also stops after 30 minutes).

```
exec_command {"cmd": "camoufox-cli open https://example.com && camoufox-cli snapshot -i"}
exec_command {"cmd": "camoufox-cli click @e1 && camoufox-cli snapshot -i"}
exec_command {"cmd": "mkdir -p /workspace/shots && camoufox-cli screenshot --full /workspace/shots/page.png"}
```

Other commands (see the guide for all): `text @ref`, `eval "js expression"`, `pdf <file>`, `scroll down 800`, `wait @ref|<ms>|--url <pattern>`, `tabs` / `switch <i>`, `cookies export|import`.

## Sessions, Identity, Proxy

- `--session <name>`: separate browsers (own fingerprint and cookies). `--tab <name>`: another page in the same browser (shared cookies/login).
- `--persistent [path]`: keeps one fingerprint and the cookies across daemon restarts (default `~/.camoufox-cli/profiles/<session>`, in the workspace, so it survives container recycling).
- `--proxy <url>`: route through a proxy; GeoIP then matches timezone and locale to the exit IP (`--no-geoip` to turn that off). `--locale en-US` forces a locale.

## Results

- Give `screenshot` and `pdf` absolute paths under `/workspace`: the browser daemon resolves a relative path against the directory it was first started in, not the current command's. Then send the file with `send_message_to_user` or read an image with `astrbot_file_read_tool` (`shots/page.png` or `/workspace/shots/page.png`).
- The guide `camoufox-cli skill` prints may build tab names with `openssl rand`; `openssl` is installed.
- The fingerprint does not hide the IP or unnatural behaviour: pace actions like a person, and stop and tell the user when a site still blocks or asks for a CAPTCHA.

## Python API

For scripted runs, `camoufox-python` is a Python with the `camoufox` package (Playwright API on Camoufox):

```
exec_command {"cmd": "camoufox-python scrape.py"}
```

```python
from camoufox.sync_api import Camoufox

with Camoufox(headless=True) as browser:
    page = browser.new_page()
    page.goto("https://example.com")
    page.screenshot(path="example.png", full_page=True)
```

The default `python` does not have `camoufox` or Playwright.
