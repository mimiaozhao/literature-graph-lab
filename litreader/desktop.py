"""Windows desktop window; the persistent backend owns long-running jobs."""
from __future__ import annotations

import argparse
import os
import sys
import webbrowser
import traceback
from urllib.parse import quote
from pathlib import Path


from .server import ensure_server


def main(argv=None):
    parser = argparse.ArgumentParser(description="文献阅读器")
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--port", type=int)
    parser.add_argument("--ensure-only", action="store_true", help="Start/check the backend and print its actual URL")
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--review", help="Open a specific reader review session")
    options = parser.parse_args(argv)
    base = ensure_server(options.root, options.port)
    if options.ensure_only:
        print(base)
        return 0
    page = base + "/reader/" + ("?review=" + quote(options.review, safe="") if options.review else "")
    if options.browser:
        webbrowser.open(page)
        return 0
    try:
        import webview
    except ImportError as exc:
        raise RuntimeError("桌面组件尚未安装，请运行 setup-reader.ps1。") from exc
    webview.settings['ALLOW_DOWNLOADS'] = True
    window = webview.create_window("文献阅读器 · Literature Atlas", page, width=1440, height=930,
                                   min_size=(1000, 640), text_select=True)
    webview.start(gui="edgechromium", debug=False)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        log = Path(__file__).resolve().parents[1] / ".state" / "reader" / "desktop.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as stream:
            traceback.print_exc(file=stream)
        if os.name == "nt" and "--ensure-only" not in sys.argv:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, str(exc), "文献阅读器启动失败", 0x10)
        elif sys.stderr:
            print(str(exc), file=sys.stderr)
        raise SystemExit(1)

