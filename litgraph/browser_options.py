"""Discover installed Windows browsers and open a project-owned login window."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import time

import httpx

from .browser_downloads import read_active_endpoint


# Only these IDs cross the HTTP boundary. The client never supplies an
# executable, profile directory, debugging port, or navigation target.
BROWSERS = {
    "edge": ("Microsoft Edge", "Microsoft/Edge/Application/msedge.exe"),
    "chrome": ("Google Chrome", "Google/Chrome/Application/chrome.exe"),
    "brave": ("Brave", "BraveSoftware/Brave-Browser/Application/brave.exe"),
    "vivaldi": ("Vivaldi", "Vivaldi/Application/vivaldi.exe"),
    "chromium": ("Chromium", "Chromium/Application/chrome.exe"),
    "opera": ("Opera", "Opera/opera.exe"),
}


def _registered_path(filename):
    if os.name != "nt":
        return None
    import winreg

    app_key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths" + "\\" + filename
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, app_key) as key:
                value = winreg.QueryValueEx(key, None)[0]
            if not isinstance(value, str):
                continue
            path = Path(os.path.expandvars(value.strip('"')))
            if path.is_absolute() and path.drive.endswith(":") and path.name.lower() == filename and path.is_file():
                return path
        except (OSError, ValueError):
            continue
    return None


def installed_browser(browser):
    relative = Path(BROWSERS[browser][1])
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "LOCALAPPDATA"):
        base = os.environ.get(variable)
        if not base:
            continue
        root = Path(base)
        if variable == "LOCALAPPDATA" and browser == "opera":
            root /= "Programs"
        candidate = root / relative
        candidates = [candidate]
        if browser == "opera":
            candidates.append(candidate.with_name("launcher.exe"))
        for path in candidates:
            try:
                if path.is_file():
                    return path
            except OSError:
                continue
    # Chromium and Chrome use the same executable name. Do not alias them.
    if browser != "chromium":
        return _registered_path(relative.name)
    return None


def browser_label(browser, settings):
    if browser != "configured":
        return BROWSERS[browser][0]
    port_file = str(settings.get("active_port_file", "")).replace("\\", "/").lower()
    for brand, relative in BROWSERS.values():
        if "/" + relative.split("/Application/")[0].lower() + "/" in port_file:
            return f"{brand}（已有配置）"
    return "已配置的本机连接"


def browser_options(settings, selected, node_available):
    configured = settings.get("browser", {})
    choices = []
    if configured.get("enabled"):
        choices.append({"id": "configured", "label": browser_label("configured", configured),
                        "available": True})
    for browser, (label, _) in BROWSERS.items():
        choices.append({"id": browser, "label": label, "available": bool(installed_browser(browser))})
    default = next((row["id"] for row in choices if row["available"]), None)
    sources = settings.get("sources")
    return {"browsers": choices, "selected": selected or default, "node_available": node_available,
            "can_search_without_browser": sources is None or any(s != "browser" for s in sources)}


def _running_endpoint(client, profile):
    # DevToolsActivePort may survive a crash. Reuse it only if the browser
    # currently advertises that exact endpoint via its loopback version page.
    try:
        endpoint = read_active_endpoint(profile / "DevToolsActivePort")
        address = endpoint.split("/devtools/")[0].replace("ws://", "http://")
        response = client.get(address + "/json/version")
        metadata = response.json() if response.status_code == 200 else None
        if isinstance(metadata, dict) and metadata.get("webSocketDebuggerUrl") == endpoint:
            return endpoint
    except (ValueError, httpx.HTTPError):
        pass
    return None


def launch_browser(browser, state_dir):
    executable = installed_browser(browser)
    if executable is None:
        raise ValueError("browser_not_installed")
    profile = state_dir / "browser-profiles" / browser
    try:
        profile.mkdir(parents=True, exist_ok=True)
        if profile.resolve() != profile:
            raise ValueError("browser_launch_failed")
        with httpx.Client(timeout=0.5, trust_env=False, follow_redirects=False) as client:
            existing = _running_endpoint(client, profile)
            if existing:
                return existing
            process = subprocess.Popen(
                [str(executable), f"--user-data-dir={profile}", "--remote-debugging-address=127.0.0.1",
                 "--remote-debugging-port=0", "--no-first-run", "--no-default-browser-check",
                 "--new-window", "about:blank"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                endpoint = _running_endpoint(client, profile)
                if endpoint:
                    return endpoint
                if process.poll() not in (None, 0):
                    raise ValueError("browser_launch_failed")
                time.sleep(0.2)
    except OSError as exc:
        raise ValueError("browser_launch_failed") from exc
    raise ValueError("browser_launch_timeout")
