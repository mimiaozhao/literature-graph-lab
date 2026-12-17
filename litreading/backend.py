"""Small process boundary around the optional, heavier reading dependencies."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading


OPERATIONS = {"build", "query", "trace", "trace_many", "layers", "validate", "cards"}
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


class ReadingBackendError(RuntimeError):
    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def _resolve(value: str | Path, base: Path) -> Path:
    path = Path(value).expanduser()
    return (path if path.is_absolute() else base / path).resolve()


def _model_snapshot(path: Path) -> Path:
    """Accept either a FastEmbed snapshot directory or its existing cache root."""
    if (path / "config.json").is_file() and any(path.rglob("*.onnx")):
        return path
    candidates = sorted(path.glob("models--Qdrant--paraphrase-multilingual-MiniLM-L12-v2-onnx-Q/snapshots/*"))
    for candidate in candidates:
        if (candidate / "config.json").is_file() and any(candidate.rglob("*.onnx")):
            return candidate.resolve()
    raise ReadingBackendError("MODEL_NOT_FOUND", f"No local embedding model found at {path}")


class ReadingBackend:
    def __init__(self, project_root: str | Path, config: dict | None = None):
        self.project_root = Path(project_root).resolve()
        self.config = dict((config or {}).get("reading", {}))
        bundled = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe"
        configured_python = self.config.get("python_executable")
        self.python = _resolve(configured_python, self.project_root) if configured_python else bundled if bundled.is_file() else Path(sys.executable)
        dependency = self.config.get("dependency_path")
        legacy_deps = self.project_root.parent / "rag_test/.deps"
        self.dependency_path = _resolve(dependency, self.project_root) if dependency else legacy_deps if legacy_deps.is_dir() else None
        model = self.config.get("model_path")
        legacy_models = self.project_root.parent / "rag_test/models"
        self.model_path = _resolve(model, self.project_root) if model else legacy_models if legacy_models.is_dir() else None
        self.lexical_only = bool(self.config.get("lexical_only", False))
        self.timeout = float(self.config.get("worker_timeout_seconds", 900))

    def call(self, operation: str, root: str | Path, **kwargs) -> dict:
        if operation not in OPERATIONS:
            raise ReadingBackendError("INVALID_OPERATION", f"Unsupported reading operation: {operation}")
        package = Path(root).resolve()
        if not package.is_dir():
            raise ReadingBackendError("PACKAGE_NOT_FOUND", f"Reading package does not exist: {package}")
        if operation in {"cards", "trace", "trace_many", "layers"}:
            from .card_reader import cards
            from . import rag_engine
            from .trace_reader import trace_many
            import re
            allowed = {"cards": {"card_ids", "offset", "limit"}, "trace": {"identifier"}, "trace_many": {"identifiers", "saved_cards"},'layers':{'level'}}
            if set(kwargs) - allowed[operation]:
                raise ReadingBackendError("INVALID_PARAMETERS", "Unsupported reading parameters")
            if operation == "trace" and (not isinstance(kwargs.get("identifier"), str) or not kwargs["identifier"].strip()):
                raise ReadingBackendError("INVALID_PARAMETERS", "Trace identifier must be nonempty text")
            from .layer_reader import layers
            read = {"cards": cards, "trace": rag_engine.trace, "trace_many": trace_many,'layers':layers}[operation]
            with _locks_guard:
                lock = _locks.setdefault(str(package).casefold(), threading.Lock())
            try:
                with lock:
                    return read(package, **kwargs)
            except ValueError as exc:
                match = re.match(r"([A-Z][A-Z0-9_]+):", str(exc))
                raise ReadingBackendError(match.group(1) if match else "READING_FAILED", str(exc)) from exc
            except Exception as exc:
                raise ReadingBackendError("READING_FAILED", "Unable to read " + operation + ": " + str(exc)) from exc
        if not self.python.is_file():
            raise ReadingBackendError("PYTHON_NOT_FOUND", f"Reading Python runtime does not exist: {self.python}")
        settings = {"dependency_path": str(self.dependency_path) if self.dependency_path else None,
                    "lexical_only": self.lexical_only}
        if operation == "build" and not kwargs.get("lexical_only", self.lexical_only):
            if self.model_path is None:
                raise ReadingBackendError("MODEL_NOT_FOUND", "Configure reading.model_path with an existing local embedding model")
            settings["model_path"] = str(_model_snapshot(self.model_path))
        request = {"op": operation, "root": str(package), "params": kwargs, "settings": settings}
        environment = os.environ.copy()
        # Dependency paths are added only inside the child, keeping the API's
        # versions of numpy, pydantic and httpx untouched.
        module_root = str(Path(__file__).resolve().parents[1])
        environment.update(PYTHONPATH=module_root, PYTHONIOENCODING="utf-8", PYTHONUTF8="1",
                           HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
        with _locks_guard:
            lock = _locks.setdefault(str(package).casefold(), threading.Lock())
        try:
            # Qdrant local storage may only have one owner. Releasing the child
            # process on every call also releases native model resources.
            with lock:
                completed = subprocess.run(
                    [str(self.python), "-m", "litreading.worker"],
                    input=json.dumps(request, ensure_ascii=False), encoding="utf-8", errors="replace",
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(self.project_root),
                    env=environment, timeout=self.timeout, check=False,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
        except subprocess.TimeoutExpired as exc:
            raise ReadingBackendError("WORKER_TIMEOUT", f"Reading worker exceeded {self.timeout:g} seconds") from exc
        except OSError as exc:
            raise ReadingBackendError("WORKER_START_FAILED", str(exc)) from exc
        try:
            payload = json.loads(completed.stdout)
        except (ValueError, TypeError) as exc:
            raise ReadingBackendError("INVALID_WORKER_RESPONSE", "Reading worker did not return JSON",
                                      {"returncode": completed.returncode, "stderr": completed.stderr[-4000:]}) from exc
        if not isinstance(payload, dict):
            raise ReadingBackendError("INVALID_WORKER_RESPONSE", "Reading worker response must be an object")
        if completed.returncode or not payload.get("ok"):
            error = payload.get("error") or {}
            raise ReadingBackendError(error.get("code", "WORKER_FAILED"), error.get("message", "Reading worker failed"),
                                      {"returncode": completed.returncode, "stderr": completed.stderr[-4000:]})
        return payload["result"]


def safe_source_file(root: str | Path, relative_path: str | Path) -> Path:
    """Resolve only PDF/page/object files declared by this package's source map.

    Indexes, model files, audit logs and arbitrary sibling paths are never public.
    Legacy absolute source metadata resolves to the managed original.pdf copy.
    """
    package = Path(root).resolve()
    requested = _resolve(relative_path, package)
    if not requested.is_relative_to(package):
        raise ReadingBackendError("UNSAFE_SOURCE_PATH", "Source file is outside the reading package")
    source = json.loads((package / "source_map.json").read_text(encoding="utf-8-sig"))
    declared = [source.get("paper", {}).get("source_path", "source/original.pdf")]
    declared.extend(p.get("image_path") for p in source.get("pages", []))
    declared.extend(n.get("asset_path") for n in source.get("nodes", []))
    allowed = {_resolve(p, package) for p in declared if p}
    legacy_source = _resolve(declared[0], package)
    if not legacy_source.is_relative_to(package):
        allowed.add(package / "source/original.pdf")
    if requested not in allowed or requested.suffix.lower() not in {".pdf", ".png", ".jpg", ".jpeg", ".webp"}:
        raise ReadingBackendError("SOURCE_FILE_NOT_PUBLIC", "File is not a declared PDF or source image")
    if not requested.is_file():
        raise ReadingBackendError("SOURCE_FILE_NOT_FOUND", "Declared source file does not exist")
    return requested
