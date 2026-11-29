"""Embedded RetroRoms sign-in window.

Runs in a separate process (started by the GUI) because pywebview owns its own
GUI loop. The helper shows the normal site login, waits until the signed-in BDA
page is rendered, captures the cookies and the 24-hour counter, then closes.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from .limits import parse_usage_text
from .util import write_atomic

LOGIN_TITLE = "RetroRoms sign-in \u2014 close this window when you are signed in"
LOGIN_URL = "https://bda.retroroms.info/login/start?go=/"

_FINISH_JS = r"""
(function () {
  if (!document.body) return;
  const started = Date.now();
  const tick = function () {
    if (document.getElementById('rd-finish')) return;
    const text = document.body ? (document.body.innerText || '') : '';
    const signedIn = /sign out|of\s+\d+\s+(files?|downloads?)/i.test(text);
    if (!signedIn) {
      if (Date.now() - started < 120000) setTimeout(tick, 1000);
      return;
    }
    const bar = document.createElement('div');
    bar.id = 'rd-finish';
    bar.style.cssText = 'position:fixed;right:16px;bottom:16px;z-index:2147483647;' +
      'background:#1d4ed8;color:#fff;padding:10px 14px;border-radius:8px;' +
      'font:14px system-ui,sans-serif;box-shadow:0 4px 14px rgba(0,0,0,.35);' +
      'display:flex;gap:10px;align-items:center;';
    const label = document.createElement('span');
    label.textContent = 'Signed in? Read allowance and close.';
    const button = document.createElement('button');
    button.textContent = 'Finish sign-in';
    button.style.cssText = 'background:#fff;color:#1d4ed8;border:0;' +
      'border-radius:6px;padding:6px 10px;font-weight:600;cursor:pointer;';
    button.onclick = function () {
      if (window.pywebview && window.pywebview.api) {
        button.disabled = true;
        button.textContent = 'Reading allowance...';
        window.pywebview.api.finish();
      }
    };
    bar.appendChild(label);
    bar.appendChild(button);
    document.body.appendChild(bar);
  };
  tick();
})();
"""


def cookies_to_header(cookies) -> str:  # noqa: ANN001
    """Turn pywebview's SimpleCookie list into a Cookie header value."""
    pairs: list[str] = []
    for cookie in cookies or []:
        try:
            items = cookie.items()
        except AttributeError:
            continue
        for name, morsel in items:
            value = getattr(morsel, "value", morsel)
            pairs.append(f"{name}={value}")
    return "; ".join(pairs)


def write_netscape_cookies(path: Path, header: str,
                           domain: str = ".retroroms.info") -> bool:
    """Save a Cookie header as a Netscape cookies.txt file (plain text)."""
    lines = ["# Netscape HTTP Cookie File"]
    for part in str(header or "").split(";"):
        name, separator, value = part.strip().partition("=")
        if not separator or not name:
            continue
        lines.append(f"{domain}\tTRUE\t/\tTRUE\t0\t{name}\t{value}")
    if len(lines) == 1:
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, "\n".join(lines) + "\n")
        return True
    except OSError:
        return False


def run_login_window(output: Path, url: str | None = None) -> int:
    output = Path(output)
    url = (url or os.environ.get("RDOWNLOADER_LOGIN_URL") or LOGIN_URL).strip()
    force_usage = os.environ.get("RDOWNLOADER_LOGIN_FORCE_USAGE") == "1"
    payload = {"cookie": "", "url": "", "error": "", "used": None, "limit": None,
               "usage_text": ""}

    try:
        import webview
    except Exception as error:  # noqa: BLE001 - report to the parent process
        payload["error"] = f"Embedded browser unavailable: {error}"
        _write(output, payload)
        return 1

    window = webview.create_window(LOGIN_TITLE, url, width=1100, height=820)
    state = {"done": False, "captured": False}

    def read_text() -> str:
        try:
            value = window.evaluate_js(
                "document.body ? document.body.innerText : ''") or ""
        except Exception:  # noqa: BLE001 - page may still be navigating
            return ""
        return str(value)

    def save_snapshot() -> bool:
        """Capture cookies and the counter while the native window still exists."""
        if state["captured"]:
            return bool(payload["cookie"])
        try:
            current = window.get_current_url() or ""
            cookies = window.get_cookies() or []
        except Exception:  # noqa: BLE001 - window is going away
            return False
        payload["url"] = current
        payload["cookie"] = cookies_to_header(cookies)
        text = read_text()
        usage = parse_usage_text(text)
        if usage is not None:
            payload["used"], payload["limit"] = usage
            payload["usage_text"] = text[:500]
        state["captured"] = True
        _write(output, payload)
        return bool(payload["cookie"])

    def finalize() -> None:
        if state["done"]:
            return
        save_snapshot()
        state["done"] = True
        try:
            window.destroy()
        except Exception:  # noqa: BLE001 - already gone
            pass

    def finish() -> None:
        """Manual fallback used by the in-page button."""
        try:
            cookies = window.get_cookies() or []
        except Exception:  # noqa: BLE001
            cookies = []
        if not cookies:
            try:
                window.evaluate_js(
                    "alert('Please sign in first, then click Finish sign-in.')")
            except Exception:  # noqa: BLE001
                pass
            return
        threading.Thread(target=finalize, daemon=True).start()

    def on_closed(_window=None) -> None:  # noqa: ANN001
        if state["done"]:
            return
        save_snapshot()
        state["done"] = True
        if not payload["cookie"] and not payload["error"]:
            payload["error"] = "No session was captured."
        _write(output, payload)

    def on_loaded(_window=None) -> None:  # noqa: ANN001
        if state["done"]:
            return
        try:
            current = window.get_current_url() or ""
            cookies = window.get_cookies() or []
        except Exception:  # noqa: BLE001 - page may still be navigating
            return
        if not cookies:
            return
        if not (force_usage or "bda.retroroms.info" in current):
            return

        # The OAuth page sets non-session cookies. Wait for the signed-in BDA
        # page: "Sign out" and/or the "N of 100 ... last 24 hours" banner.
        deadline = time.monotonic() + 15.0
        signed_without_usage = False
        while time.monotonic() < deadline and not state["done"]:
            text = read_text()
            usage = parse_usage_text(text)
            if usage is not None:
                save_snapshot()
                time.sleep(1.0)   # let the user see the page
                finalize()
                return
            if "sign out" in text.lower():
                signed_without_usage = True
            time.sleep(0.5)

        if signed_without_usage:
            save_snapshot()
            threading.Thread(target=_inject_finish, daemon=True).start()

    def _inject_finish() -> None:
        try:
            window.evaluate_js(_FINISH_JS)
        except Exception:  # noqa: BLE001
            pass

    try:
        window.expose(finish)
        window.events.closed += on_closed
        window.events.loaded += on_loaded
    except Exception:  # noqa: BLE001 - older pywebview
        pass

    def monitor() -> None:
        if os.name == "nt":
            time.sleep(1.0)
            try:
                import ctypes

                hwnd = ctypes.windll.user32.FindWindowW(None, LOGIN_TITLE)
                if hwnd:
                    ctypes.windll.user32.ShowWindow(hwnd, 5)
                    ctypes.windll.user32.SetForegroundWindow(hwnd)
            except Exception:  # noqa: BLE001
                pass
        started = time.monotonic()
        auto_close = float(os.environ.get("RDOWNLOADER_LOGIN_AUTO_CLOSE", "0") or 0)
        while not state["done"]:
            time.sleep(0.5)
            if auto_close and time.monotonic() - started >= auto_close:
                finalize()
                return

    try:
        webview.start(monitor, debug=False, private_mode=True)
    except Exception as error:  # noqa: BLE001
        payload["error"] = f"Embedded browser failed: {error}"

    if not state["done"]:
        save_snapshot()
        state["done"] = True
    if not payload["cookie"] and not payload["error"]:
        payload["error"] = "No session was captured. Sign in first."
    _write(output, payload)
    return 0 if payload["cookie"] else 2


def _write(path: Path, payload: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, json.dumps(payload))
    except OSError:
        pass
