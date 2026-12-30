from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from litgraph import browser_downloads, browser_options
from litgraph.api import create_app
from litgraph.downloads import DownloadAdapter
from litgraph.service import LiteratureLab


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "LOCALAPPDATA"):
        monkeypatch.setenv(variable, str(tmp_path / variable))
    monkeypatch.setattr(browser_options, "_registered_path", lambda _: None)
    monkeypatch.setattr(browser_downloads.shutil, "which", lambda _: None)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return tmp_path


def install(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path


@pytest.mark.parametrize("browser", list(browser_options.BROWSERS))
def test_desktop_discovery_and_node_install_locations(desktop, browser):
    root = desktop / "LOCALAPPDATA"
    if browser == "opera":
        root /= "Programs"
    browser_exe = install(root / browser_options.BROWSERS[browser][1])
    assert browser_options.installed_browser(browser) == browser_exe
    assert browser_downloads.node_binary({}) is None
    node = install(desktop / "ProgramFiles/nodejs/node.exe")
    assert browser_downloads.node_binary({}) == str(node)
    assert browser_downloads.node_binary({"node_path": "missing-node.exe"}) == str(node)


def test_windows_browser_options_are_read_only_and_connection_is_explicit(desktop, monkeypatch):
    install(desktop / "ProgramFiles/BraveSoftware/Brave-Browser/Application/brave.exe")
    # Exercise explicit legacy SDK adapter separately from the default reader.
    from litgraph.downloads import DownloadAdapter
    lab = LiteratureLab(desktop / "新文献库",downloader=DownloadAdapter(desktop/'compat'))
    launched = []

    def launch(browser, state_dir):
        launched.append(browser)
        return "ws://127.0.0.1:53751/devtools/browser/dedicated-session-id"

    def connect(self):
        self._last_status = {"status": "connected", "endpoint": self.endpoint}
        return self._last_status

    monkeypatch.setattr(browser_options, "launch_browser", launch)
    monkeypatch.setattr(browser_downloads.BrowserDownloadClient, "connect", connect)
    with TestClient(create_app(lab=lab)) as client:
        prefix = "/api/v1/browser/"
        options = client.get(prefix + "options").json()
        assert options["selected"] == "brave" and options["can_search_without_browser"]
        assert options["node_available"] is False
        assert client.get(prefix + "status").json()["status"] == "disabled"
        assert client.post(prefix + "connect", json={"browser": "brave"}).json()["error"] == "node_runtime_not_found"
        assert client.post(prefix + "connect").json()["status"] == "disabled"
        for invalid in [{"browser": "../malware"}, {"browser": "firefox"}, {"browser": "brave", "path": "any.exe"}]:
            assert client.post(prefix + "connect", json=invalid).status_code == 422
        assert client.post(prefix + "connect", json={"browser": "brave"},
                           headers={"Origin": "https://untrusted.example"}).status_code == 403
        assert not launched
        install(desktop / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe")
        assert client.get(prefix + "options").json()["node_available"]
        for _ in range(2):
            connected = client.post(prefix + "connect", json={"browser": "brave"}).json()
            assert connected == {"browser": "brave", "browser_label": "Brave", "status": "connected"}
            assert connected == client.get(prefix + "status").json()
        assert launched == ["brave"]
        assert client.post(prefix + "connect", json={"browser": "chrome"}).json()["error"] == "browser_busy"
        assert client.post(prefix + "disconnect").json()["status"] == "disconnected"
        assert client.get(prefix + "status").json()["status"] == "disabled"
        assert not (lab.root / "config.local.json").exists()


def test_new_install_uses_the_regular_browser_without_debugging(desktop,monkeypatch):
    install(desktop/"ProgramFiles/Google/Chrome/Application/chrome.exe")
    monkeypatch.setattr(browser_options,"launch_browser",lambda *a:pytest.fail("no dedicated profile"))
    root=desktop/'普通 下载'
    with TestClient(create_app(lab=LiteratureLab(root))) as client:
        assert client.get('/api/v1/browser/status').json()['daily']
        assert client.post('/api/v1/browser/daily/chrome').json()['browser']=='chrome'
        assert client.post('/api/v1/browser/daily/not-installed').status_code==422
        assert client.post('/api/v1/browser/daily/default',headers={'Origin':'https://untrusted.example'}).status_code==403
    with TestClient(create_app(lab=LiteratureLab(root))) as client:
        assert client.get('/api/v1/browser/status').json()['browser']=='chrome'


def test_launch_reuses_only_its_own_loopback_profile(desktop, monkeypatch):
    edge = install(desktop / "ProgramFiles(x86)/Microsoft/Edge/Application/msedge.exe")
    profile = desktop / "browser-profiles/edge"
    active = profile / "DevToolsActivePort"
    endpoint = "ws://127.0.0.1:55791/devtools/browser/example-id"
    launches = []

    def launch(command, **kwargs):
        launches.append(command)
        assert command[0] == str(edge)
        assert f"--user-data-dir={profile}" in command
        assert "--remote-debugging-port=0" in command
        assert "--remote-debugging-address=127.0.0.1" in command
        assert command[-1] == "about:blank"
        active.write_text("55791\n/devtools/browser/example-id", encoding="utf8")
        return SimpleNamespace(poll=lambda: None)

    def version(self, url):
        assert url == "http://127.0.0.1:55791/json/version"
        return httpx.Response(200, json={"webSocketDebuggerUrl": endpoint})

    monkeypatch.setattr(browser_options.subprocess, "Popen", launch)
    monkeypatch.setattr(httpx.Client, "get", version)
    assert browser_options.launch_browser("edge", desktop) == endpoint
    assert browser_options.launch_browser("edge", desktop) == endpoint
    assert len(launches) == 1
    monkeypatch.setattr(httpx.Client, "get", lambda *a: httpx.Response(200, json={"webSocketDebuggerUrl": "ws://other"}))
    with httpx.Client() as client:
        assert browser_options._running_endpoint(client, profile) is None


def test_unavailable_browser_and_failed_connection_preserve_configured_client(desktop, monkeypatch):
    settings = {"enabled": True, "active_port_file": str(desktop / "Microsoft/Edge/User Data/DevToolsActivePort")}
    adapter = DownloadAdapter(desktop / "state", {"download": {"browser": settings, "sources": ["browser"]}})
    install(desktop / "ProgramFiles/nodejs/node.exe")
    options = adapter.browser_options()
    assert options["selected"] == "configured" and "Edge" in options["browsers"][0]["label"]
    assert not options["can_search_without_browser"]
    assert adapter.connect_browser("chrome")["error"] == "browser_not_installed"
    monkeypatch.setattr(browser_options, "launch_browser", lambda *_: "ws://127.0.0.1:9374/devtools/browser/session")
    monkeypatch.setattr(browser_downloads.BrowserDownloadClient, "connect", lambda self: {"status":"disconnected"})
    assert adapter.connect_browser("chrome")["status"] == "disconnected"
    assert adapter.browser_settings is settings
    assert adapter.browser_options()["selected"] == "configured"


def test_closed_optional_window_does_not_block_open_access(desktop, monkeypatch):
    adapter = DownloadAdapter(desktop / "state")
    browser = SimpleNamespace(status=lambda: {"status": "disconnected"}, close=lambda: None)
    adapter._browser_choice = "edge"
    adapter._browser_client = browser
    adapter.browser_settings = {"enabled": True}
    requested = []

    def unavailable(paper, source, path, **kwargs):
        requested.append(source)
        return {"success": False, "error": "not_found"}

    monkeypatch.setattr(adapter, "_worker", unavailable)
    result = adapter.download({"id": "fixture", "doi": "10.1016/example.2026.123"}, desktop / "out")
    assert "openalex_oa" in requested
    assert result["error"] == "no_verified_pdf_available"
    assert result["status"] != "waiting_user"
