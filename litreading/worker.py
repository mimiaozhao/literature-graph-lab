"""One JSON request per isolated reading process. No model downloads."""
from __future__ import annotations

import contextlib
import json
from pathlib import Path
import re
import site
import sys


def _dispatch(request: dict) -> dict:
    settings = request.get("settings") or {}
    dependency = settings.get("dependency_path")
    if dependency:
        path = Path(dependency).resolve()
        if not path.is_dir():
            raise ValueError("DEPENDENCY_NOT_FOUND: configured dependency directory does not exist")
        sys.path.insert(0, str(path))
        site.addsitedir(str(path))  # pywin32 bootstrap is needed by Qdrant on Windows.
    from . import rag_engine

    root = Path(request["root"]).resolve()
    if not root.is_dir():
        raise ValueError("PACKAGE_NOT_FOUND: reading package does not exist")
    operation = request.get("op")
    params = dict(request.get("params") or {})
    supported = {
        "build": {"lexical_only"}, "query": {"question", "top_k", "level", "source_only"},
        "trace": {"identifier"}, "layers": {"level"}, "validate": set(),
    }
    if operation not in supported:
        raise ValueError("INVALID_OPERATION: unsupported reading operation")
    if set(params) - supported[operation]:
        raise ValueError("INVALID_PARAMETERS: unsupported reading parameters")
    if operation == "build":
        params.setdefault("lexical_only", bool(settings.get("lexical_only", False)))
        if type(params["lexical_only"]) is not bool:
            raise ValueError("INVALID_PARAMETERS: lexical_only must be boolean")
        params.update(model_path=settings.get("model_path"), allow_download=False)
    if operation == "query":
        if not isinstance(params.get("question"), str) or not params["question"].strip():
            raise ValueError("INVALID_PARAMETERS: question must be nonempty text")
        top_k = params.get("top_k", 5)
        if type(top_k) is not int or not 1 <= top_k <= 50:
            raise ValueError("INVALID_PARAMETERS: top_k must be an integer in 1..50")
        if params.get("level", "auto") not in ["auto", *rag_engine.LEVELS]:
            raise ValueError("INVALID_PARAMETERS: invalid reading level")
        if type(params.get("source_only", False)) is not bool:
            raise ValueError("INVALID_PARAMETERS: source_only must be boolean")
    if operation == "trace" and not isinstance(params.get("identifier"), str):
        raise ValueError("INVALID_PARAMETERS: identifier must be text")
    if operation == "layers" and params.get("level") not in [None, *rag_engine.LEVELS]:
        raise ValueError("INVALID_PARAMETERS: invalid reading level")
    return getattr(rag_engine, operation)(root, **params)


def main() -> int:
    try:
        request = json.load(sys.stdin)
        if not isinstance(request, dict):
            raise ValueError("INVALID_REQUEST: request must be a JSON object")
        # Third-party imports occasionally print diagnostics. Preserve stdout
        # exclusively for the single machine-readable response.
        with contextlib.redirect_stdout(sys.stderr):
            result = _dispatch(request)
        response = {"ok": True, "result": result}
        code = 0
    except Exception as exc:
        message = str(exc)
        match = re.match(r"([A-Z][A-Z0-9_]+):", message)
        error_code = match.group(1) if match else "DEPENDENCY_UNAVAILABLE" if isinstance(exc, ImportError) else "READING_FAILED"
        response = {"ok": False, "error": {"code": error_code, "message": message, "type": type(exc).__name__}}
        code = 2
    print(json.dumps(response, ensure_ascii=False, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
