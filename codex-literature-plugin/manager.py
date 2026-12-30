"""Install and verify the local-literature plugin for this copy of the reader."""
import argparse
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import time

SOURCE = Path(__file__).resolve().parent
ROOT = SOURCE.parent
PLUGIN = "local-literature"
MARKET = "wenxianku-local"
MARKET_FILE = ".agents/plugins/marketplace.json"
FOLDER = "plugins/" + PLUGIN
FILES = (".codex-plugin/plugin.json", "server/main.py", "server/library.py",
         "server/semantic_worker.py", "server/trace_client.py",
         "skills/search-local-literature/SKILL.md",
         "skills/search-local-literature/agents/openai.yaml")
TOOLS = {"search_knowledge", "read_knowledge_card", "read_paper_overview", "read_fulltext",
         "get_citation", "library_status", "start_evidence_trace", "read_evidence_trace",
         "control_evidence_trace"}
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def find_codex():
    exe = shutil.which("codex.exe")
    if not exe and os.environ.get("LOCALAPPDATA"):
        parent = Path(os.environ["LOCALAPPDATA"]) / "OpenAI" / "Codex" / "bin"
        exe = max(parent.glob("*/codex.exe"), key=lambda p: p.stat().st_mtime, default=None)
    return str(exe or shutil.which("codex") or "")


def config(root):
    return {"mcpServers": {PLUGIN: {
        "command": str(root / ".venv" / "Scripts" / "python.exe"),
        "args": ["-B", "-u", "./server/main.py"], "cwd": ".",
        "env": {"LITERATURE_LIBRARY_ROOT": str(root), "PYTHONUTF8": "1",
                "PYTHONIOENCODING": "utf-8", "HF_HUB_OFFLINE": "1"},
        "startup_timeout_sec": 45, "tool_timeout_sec": 120}}}


def materialize(root=ROOT):
    """Create only the allowlisted Codex marketplace in this install's private state."""
    stage = root / ".state" / "codex-marketplace"
    if stage.resolve() != stage:
        raise ValueError("Plugin staging folder is a link. Choose a regular local installation folder.")
    changed = False
    for rel in [MARKET_FILE, *(FOLDER + "/" + f for f in FILES), FOLDER + "/.mcp.json"]:
        dest = stage / rel
        if dest.resolve() != dest:
            raise ValueError("Unexpected link in plugin staging area")
        data = (json.dumps(config(root), ensure_ascii=False, indent=2).encode("utf-8")
                if rel.endswith("/.mcp.json") else (SOURCE / rel).read_bytes())
        if dest.is_file() and dest.read_bytes() == data:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".new")
        if tmp.resolve() != tmp:
            raise ValueError("Unexpected link at plugin staging path")
        tmp.write_bytes(data)
        tmp.replace(dest)
        changed = True
    return stage, changed


def cli(exe, *args):
    result = subprocess.run([exe, "plugin", *args, "--json"], capture_output=True, timeout=90,
                            encoding="utf-8", errors="replace", creationflags=HIDDEN)
    if result.returncode:
        raise RuntimeError("codex plugin " + " ".join(args[:2]) + " failed. " +
                           (result.stderr.strip() or result.stdout.strip())[:420])
    return json.loads(result.stdout or "{}")


def rpc(command, packets, cwd, env=None, timeout=70):
    """Read responses for our requests only. Never log other clients or their settings."""
    p = subprocess.Popen(command, cwd=cwd, env=env, creationflags=HIDDEN, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                         encoding="utf-8", errors="replace")
    inbox = queue.Queue()

    def pump():
        for line in p.stdout:
            try:
                inbox.put(json.loads(line))
            except ValueError:
                continue
        inbox.put(None)

    threading.Thread(target=pump, daemon=True).start()
    deadline = time.monotonic() + timeout
    replies = []
    try:
        for packet in packets:
            p.stdin.write(json.dumps(packet) + "\n")
            p.stdin.flush()
            if "id" not in packet:
                continue
            while True:
                try:
                    item = inbox.get(timeout=max(.05,deadline-time.monotonic()))
                except queue.Empty as exc:
                    raise TimeoutError("Timed out verifying " + packet["method"]) from exc
                if item is None:
                    raise RuntimeError("Local process exited while verifying " + packet["method"])
                if item.get("id") == packet["id"] and "method" not in item:
                    if item.get("error"):
                        raise RuntimeError("Host rejected " + packet["method"] + ". Check the Codex CLI version.")
                    replies.append(item.get("result", {}))
                    break
        return replies
    finally:
        try:
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p.terminate()
            p.wait(timeout=5)


def check_server(folder, root):
    entry = read(folder / ".mcp.json")
    if entry != config(root):
        raise ValueError("The plugin is bound to another library. Run deploy.ps1 in the intended folder.")
    params = entry["mcpServers"][PLUGIN]
    init = {"protocolVersion":"2025-06-18","capabilities":{},
            "clientInfo":{"name":"literature-deploy-check","version":"1.0"}}
    _, listed, status = rpc([params["command"], *params["args"]], [
        {"jsonrpc":"2.0","id":1,"method":"initialize","params":init},
        {"jsonrpc":"2.0","method":"notifications/initialized","params":{}},
        {"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}},
        {"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"library_status","arguments":{}}}
    ], folder, {**os.environ, **params["env"]}, timeout=135)
    if {t["name"] for t in listed.get("tools", [])} != TOOLS or status.get("isError"):
        raise RuntimeError("The local plugin cannot read the library or its tool list is incomplete.")
    data = status.get("structuredContent")
    if not data:
        data = json.loads(status["content"][0]["text"])
    if Path(data["library_root"]).resolve() != root or data.get("read_only") is not True:
        raise RuntimeError("Plugin database identity check failed")
    return data["knowledge_cards"]


def check_host(exe, version):
    init = {"clientInfo":{"name":"literature-deploy-check","version":version},
            "capabilities":{"experimentalApi":True}}
    _, status = rpc([exe,"app-server","--stdio"], [
        {"id":1,"method":"initialize","params":init},
        {"method":"initialized"},
        {"id":2,"method":"mcpServerStatus/list","params":{"serverName":PLUGIN,"detail":"toolsAndAuthOnly"}}
    ], ROOT)
    server = next((s for s in status.get("data",[]) if s.get("name")==PLUGIN), {})
    if (server.get("serverInfo",{}).get("version") != version or server.get("toolsError")
            or set(server.get("tools",{})) != TOOLS):
        raise RuntimeError("Codex did not load all nine local-literature tools. Check plugin support, then run deploy.ps1 again.")


def manage(install):
    version = read(SOURCE / FOLDER / ".codex-plugin/plugin.json")["version"]
    result = {"ready":False,"name":PLUGIN,"version":version}
    exe = find_codex()
    if not exe:
        return {**result,"message":"Install a Codex CLI with plugin support, then run deploy.ps1 again."}
    if not (ROOT / ".state/literature.sqlite3").is_file():
        return {**result,"message":"Initialize the library with deploy.ps1 first."}
    stage = ROOT / ".state" / "codex-marketplace"
    home = Path(os.environ.get("CODEX_HOME") or Path.home()/".codex")
    cache = home / "plugins/cache" / MARKET / PLUGIN / version
    if install:
        sources = cli(exe, "marketplace", "list").get("marketplaces", [])
        known = next((s for s in sources if s.get("name")==MARKET),None)
        if known and Path(known.get("root") or ".").resolve()!=stage.resolve():
            raise RuntimeError("A different wenxianku-local marketplace is already registered. Keep its library or ask the user before switching.")
        stage, changed = materialize()
        if not known:
            cli(exe,"marketplace","add",str(stage))
        if not known or changed or not cache_matches(cache):
            cli(exe,"add",PLUGIN+"@"+MARKET)
    if not cache_matches(cache):
        return {**result,"message":"The Codex plugin is missing or outdated. Run deploy.ps1 without -Check."}
    result["knowledge_cards"]=check_server(cache,ROOT)
    check_host(exe,version)
    result.update(ready=True,tools=len(TOOLS))
    return result


def cache_matches(cache):
    try:
        return (read(cache/".mcp.json")==config(ROOT)
                and all((cache/name).read_bytes()==(SOURCE/FOLDER/name).read_bytes() for name in FILES))
    except (ValueError,OSError):
        return False


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    parser=argparse.ArgumentParser()
    parser.add_argument("--install",action="store_true")
    args=parser.parse_args()
    try:
        outcome=manage(args.install)
    except Exception as exc:
        outcome={"ready":False,"name":PLUGIN,"message":str(exc)[:600]}
    print(json.dumps(outcome,ensure_ascii=True))
    sys.exit(0 if outcome["ready"] else 2)
