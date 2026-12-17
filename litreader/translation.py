"""Offline translation adapter and versioned cache, separate from source text."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import queue
import re
import sqlite3
import subprocess
import threading
from typing import Protocol


PAIRS = (("en", "zh"), ("zh", "en"))
PROTECTION_VERSION = "scientific-spans-5"
# Splitting around protected spans guarantees exact retention even if the model
# would mistranslate placeholders. Ordinary prose is the only model input.
PROTECTED = re.compile(
    r"\$\$[\s\S]*?\$\$|(?<!\\)\$[^$\n]+\$|\\\([\s\S]*?\\\)|\\\[[\s\S]*?\\\]"
    r"|https?://[^\s<>]+|\b10\.\d{4,9}/[^\s<>]+"
    r"|(?i:\b(?:DOI|ISBN|ISSN|arXiv)\s*[:：]\s*)"
    r"|(?<![A-Za-z0-9_])[+−-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+−-]?\d+)?"
    r"(?:\s*[×x]\s*10\s*\^?\s*[−-]?\d+)?"
    r"(?:\s*(?:%|‰|°\s*[CF]|℃|K|GPa|MPa|kPa|Pa|kN|mN|N|mm|µm|μm|nm|cm|m|kJ|MJ|mJ|"
    r"kg|mg|g|ms|min|Hz|kHz|MHz|s|h|J|W|eV|V|A)(?:[/·]\s*[A-Za-zµμ]+)?"
    r"(?:\s*(?:\^\s*[−-]?\d+|[⁰¹²³⁴⁵⁶⁷⁸⁹⁻]+))?(?![A-Za-z]))?"
    r"|\b[A-Za-zα-ωΑ-Ω](?:[_^][A-Za-z0-9{}]+)?\s*(?:=|≤|≥|≈)\s*"
    r"[A-Za-z0-9α-ωΑ-Ω_{}\\.+*/^()−-]+"
)


def normalize_pdf_text(text, source="en"):
    """Join PDF line wraps, preserving paragraph/list boundaries and math."""
    spans = {}
    prefix = "ZXQLAYOUT"
    while prefix in text:
        prefix += "X"
    def protect(match):
        token = prefix + str(len(spans)) + "QXZ"
        spans[token] = match.group(0)
        return token
    original = text.replace("\r\n", "\n").replace("\r", "\n")
    # Record list boundaries before numbers are protected as scientific spans.
    value = PROTECTED.sub(protect, original)
    value = re.sub(r"\u00ad[ \t]*\n[ \t]*", "", value)
    if source == "en":
        compounds = {"high", "low", "twin", "self", "multi", "single", "double", "two", "three", "energy", "load", "strain", "stress", "non", "quasi"}
        value = re.sub(r"([A-Za-z]+)-[ \t]*\n[ \t]*([a-z]+)",
                       lambda m: m[1] + ("-" if m[1].lower() in compounds else "") + m[2], value)
    parts = re.split(r"(\n[ \t]*\n+)", value)
    for index in range(0, len(parts), 2):
        lines = parts[index].split("\n")
        joined = lines[0]
        for line in lines[1:]:
            start = re.match(re.escape(prefix)+r"\d+QXZ",line.lstrip())
            visible = line.lstrip()
            if start:
                visible = spans[start[0]]+visible[start.end():]
            boundary = re.match(r"(?:[•●▪]|[-*]\s|\d+[.)]\s)", visible)
            joined += ("\n" if boundary else " " if source == "en" else "") + line.strip()
        parts[index] = joined
    value = "".join(parts)
    return re.sub(re.escape(prefix)+r"\d+QXZ",lambda m:spans[m[0]],value)


class TranslationAdapter(Protocol):
    """Replaceable offline engine contract."""
    def model_versions(self) -> dict[str, str]: ...
    def translate(self, text: str, source: str, target: str) -> str: ...


class ArgosAdapter:
    def __init__(self, root: Path, config: dict):
        self.root = root
        self.state = root / ".state" / "reader" / "translation"
        self.packages = self.state / "packages"
        self.packages.mkdir(parents=True, exist_ok=True)
        from litreading.backend import ReadingBackend
        local_python = root / ".venv" / "Scripts" / "python.exe"
        backend = ReadingBackend(root, {})
        configured = config.get("python_executable")
        self.python = Path(configured) if configured else local_python if local_python.is_file() else backend.python
        if not self.python.is_absolute():
            self.python = root / self.python
        dependency = config.get("dependency_path")
        self.dependency = Path(dependency) if dependency else None
        if self.dependency is not None and not self.dependency.is_absolute():
            self.dependency = root / self.dependency
        self.timeout = float(config.get("timeout_seconds", 600))
        self.lock = threading.RLock()
        self.process = None
        self.responses = queue.Queue()
        self.error_stream = None
        self.active_versions = None

    def model_versions(self):
        versions = {}
        for file in self.packages.glob("*/metadata.json"):
            try:
                metadata = json.loads(file.read_text(encoding="utf-8-sig"))
                source, target = metadata.get("from_code"), metadata.get("to_code")
                if (source, target) not in PAIRS:
                    continue
                model = file.parent / "model" / "model.bin"
                if not model.is_file():
                    continue
                stat = model.stat()
                identity = str(metadata.get("package_version", "unknown")) + ":" + hashlib.sha256(
                    file.read_bytes() + str((stat.st_size, stat.st_mtime_ns)).encode()).hexdigest()[:16]
                versions[source + "-" + target] = identity
            except (OSError, ValueError):
                continue
        return versions

    def available(self):
        candidates = [self.python.parent.parent / "Lib" / "site-packages" / "argostranslate"]
        if self.dependency:
            candidates.insert(0, self.dependency / "argostranslate")
        return any(p.is_dir() for p in candidates) or importlib.util.find_spec("argostranslate") is not None

    def _environment(self, install=False):
        env = os.environ.copy()
        env.update(PYTHONPATH=str(Path(__file__).resolve().parents[1]), PYTHONIOENCODING="utf-8", PYTHONUTF8="1",
            ARGOS_PACKAGES_DIR=str(self.packages), ARGOS_MODEL_PROVIDER="OPENNMT", ARGOS_DEVICE_TYPE="cpu",
            ARGOS_CHUNK_TYPE="MINISBD", ARGOS_INTER_THREADS="1", ARGOS_INTRA_THREADS="4",
            XDG_DATA_HOME=str(self.state / "data"), XDG_CONFIG_HOME=str(self.state / "config"),
            XDG_CACHE_HOME=str(self.state / "cache"), HF_HUB_OFFLINE="0" if install else "1",
            HF_HUB_DISABLE_TELEMETRY="1")
        if self.dependency:
            env["LITREADER_TRANSLATION_DEPS"] = str(self.dependency)
        return env

    def _start(self):
        versions = self.model_versions()
        if self.process and (versions != self.active_versions or self.process.poll() is not None):
            self.close()
        if self.process and self.process.poll() is None:
            return
        if not self.python.is_file():
            raise ValueError("PYTHON_NOT_FOUND: translation runtime does not exist")
        self.responses = queue.Queue()
        self.error_stream = (self.state / "worker.log").open("a", encoding="utf-8")
        self.process = subprocess.Popen([str(self.python), "-u", "-m", "litreader.translation_worker"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.error_stream,
            text=True, encoding="utf-8", bufsize=1, cwd=str(self.root), env=self._environment(),
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        self.active_versions = versions
        stream, responses = self.process.stdout, self.responses

        def read_responses():
            for line in stream:
                responses.put(line)
            responses.put(None)

        threading.Thread(target=read_responses, daemon=True, name="translation-output").start()

    def translate(self, text, source, target):
        with self.lock:
            self._start()
            request = {"op": "translate", "text": text, "source": source, "target": target}
            try:
                self.process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
                self.process.stdin.flush()
                line = self.responses.get(timeout=self.timeout)
                if line is None:
                    self.close()
                    raise ValueError("TRANSLATION_FAILED: offline worker exited; inspect translation/worker.log")
                response = json.loads(line)
            except queue.Empty as exc:
                self.close()
                raise ValueError("TRANSLATION_TIMEOUT: offline worker timed out") from exc
            except (BrokenPipeError, OSError, json.JSONDecodeError) as exc:
                self.close()
                raise ValueError("TRANSLATION_FAILED: " + str(exc)) from exc
            if not response.get("ok"):
                error = response.get("error", {})
                raise ValueError(error.get("code", "TRANSLATION_FAILED") + ": " + error.get("message", ""))
            return response["result"]["translated_text"]

    def install_models(self):
        """The sole network-enabled operation; install both pairs and SBD assets."""
        with self.lock:
            self.close()
            try:
                completed = subprocess.run([str(self.python), "-m", "litreader.translation_worker", "--install"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(self.root),
                    env=self._environment(install=True), timeout=max(self.timeout, 1800),
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                response = json.loads(completed.stdout)
            except subprocess.TimeoutExpired as exc:
                raise ValueError("MODEL_INSTALL_TIMEOUT: translation setup timed out") from exc
            except (OSError, ValueError) as exc:
                raise ValueError("MODEL_INSTALL_FAILED: " + str(exc)) from exc
            if completed.returncode or not response.get("ok"):
                error = response.get("error", {})
                raise ValueError(error.get("code", "MODEL_INSTALL_FAILED") + ": " + error.get("message", completed.stderr[-2000:]))
            return response["result"]

    def close(self):
        with self.lock:
            process, self.process = self.process, None
            if process:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
                for stream in (process.stdin, process.stdout):
                    if stream:
                        stream.close()
            if self.error_stream:
                self.error_stream.close()
                self.error_stream = None


class TranslationService:
    def __init__(self, root, config=None, *, adapter=None):
        self.root = Path(root).resolve()
        settings = config or {}
        settings = settings.get("translation", settings.get("reader", {}).get("translation", settings))
        self.adapter = adapter or ArgosAdapter(self.root, settings)
        glossary = settings.get("glossary_path")
        self.glossary = Path(glossary) if glossary else Path(__file__).with_name("translation_glossary.json")
        if not self.glossary.is_absolute():
            self.glossary = self.root / self.glossary
        self.state = self.root / ".state" / "reader" / "translation"
        self.state.mkdir(parents=True, exist_ok=True)
        self.database = self.state / "cache.sqlite3"
        self.lock = threading.RLock()
        with sqlite3.connect(self.database) as db:
            db.execute("CREATE TABLE IF NOT EXISTS translations(key TEXT PRIMARY KEY, result TEXT NOT NULL)")

    def _glossary(self):
        if not self.glossary.is_file():
            return {}
        try:
            glossary = json.loads(self.glossary.read_text(encoding="utf-8-sig"))
            if not isinstance(glossary, dict):
                raise ValueError("expected a terminology mapping")
            for term, entry in glossary.items():
                if (not isinstance(term, str) or not isinstance(entry, dict) or
                        not isinstance(entry.get("translation"), str) or not entry["translation"].strip() or
                        not isinstance(entry.get("alternatives", []), list) or
                        any(not isinstance(value, str) or not value for value in entry.get("alternatives", []))):
                    raise ValueError("invalid terminology entry: " + str(term))
            return glossary
        except (OSError, ValueError) as exc:
            raise ValueError("TRANSLATION_GLOSSARY_INVALID: " + str(exc)) from exc

    def status(self):
        versions = self.adapter.model_versions()
        available = self.adapter.available() if hasattr(self.adapter, "available") else True
        with sqlite3.connect(self.database) as db:
            count = db.execute("SELECT COUNT(*) FROM translations").fetchone()[0]
        return {"engine": "argos", "offline": True, "available": available,
                "ready": available and all(a + "-" + b in versions for a, b in PAIRS),
                "models": versions, "cache_entries": count,
                "missing_pairs": [a + "-" + b for a, b in PAIRS if a + "-" + b not in versions]}

    def translate(self, text, source="en", target="zh"):
        aliases = {"zh-CN": "zh", "zh-cn": "zh", "zh-Hans": "zh"}
        source, target = aliases.get(source, source), aliases.get(target, target)
        if not isinstance(text, str) or not text.strip() or len(text) > 50000:
            raise ValueError("INVALID_TRANSLATION_TEXT: provide nonempty text up to 50000 characters")
        if source not in {"en", "zh"} or target not in {"en", "zh"}:
            raise ValueError("UNSUPPORTED_LANGUAGE_PAIR: only English and simplified Chinese are configured")
        if source == target:
            return {"translated_text": text, "source": source, "target": target,
                    "engine": "identity", "model_version": "identity", "cached": False}
        versions = self.adapter.model_versions()
        version = versions.get(source + "-" + target)
        if version is None:
            raise ValueError("MODEL_NOT_INSTALLED: install the offline " + source + " → " + target + " model in Settings")
        if hasattr(self.adapter, "available") and not self.adapter.available():
            raise ValueError("TRANSLATION_DEPENDENCY_MISSING: install argostranslate in the configured Python runtime")
        glossary = self._glossary()
        glossary_hash = hashlib.sha256(json.dumps(glossary, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        key = hashlib.sha256(json.dumps([PROTECTION_VERSION, version, glossary_hash, source, target, text], ensure_ascii=False).encode()).hexdigest()
        with self.lock:
            with sqlite3.connect(self.database) as db:
                row = db.execute("SELECT result FROM translations WHERE key=?", (key,)).fetchone()
            if row:
                return {**json.loads(row[0]), "cached": True}
            normalized = normalize_pdf_text(text, source)
            pieces = []
            cursor = 0

            def prose(fragment):
                if not fragment or not fragment.strip() or not re.search(r"[A-Za-z\u3400-\u9fff]", fragment):
                    return fragment
                prefix = re.match(r"^[\s.,;:!?，。；：！？]*", fragment).group(0)
                leading = prefix
                trailing = fragment[len(fragment.rstrip()):]
                content = fragment[len(prefix):].strip()
                if not content:
                    return fragment
                translated = self.adapter.translate(content, source, target)
                if not isinstance(translated, str) or not translated.strip():
                    raise ValueError("TRANSLATION_EMPTY: offline model returned no text")
                if source=="zh":
                    return leading+translated.strip()+trailing
                for term, entry in glossary.items():
                    if re.search(r"(?i)(?<![A-Za-z])" + re.escape(term) + r"s?(?![A-Za-z])", fragment):
                        for alternative in sorted(entry.get("alternatives", []), key=len, reverse=True):
                            translated = re.sub(re.escape(alternative), lambda match: entry["translation"], translated, flags=re.I)
                return leading + translated.strip() + trailing

            spans = {}
            marker = "ZXQSPAN"
            while marker in normalized:
                marker += "X"
            def mask(match):
                token = marker + format(len(spans), "X") + "QXZ"
                spans[token] = match.group(0)
                return token
            reverse={entry["translation"]:term for term,entry in glossary.items()
                     if source=="zh" and entry.get("bidirectional") is True and entry["translation"] in normalized}
            if reverse:
                # The Chinese model frequently deletes long opaque markers.
                # Short independent labels retain the grammar of the sentence.
                terms="|".join(re.escape(t) for t in sorted(reverse,key=len,reverse=True))
                protected=re.compile(PROTECTED.pattern+"|"+terms)
                placeholders=(ch*3 for ch in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ' if ch*3 not in normalized.upper())
                identifiers=[]
                def technical(match):
                    token=next(placeholders,None)
                    if token is None:
                        token=marker+format(len(spans),"X")+"QXZ"
                    if match[0] not in reverse:
                        identifiers.append(token)
                    spans[token]=reverse.get(match[0],match[0])
                    return " "+token+" "
                masked=protected.sub(technical,normalized)
            else:
                protected=PROTECTED
                masked = protected.sub(mask, normalized)
            translated = masked.strip() if normalized in reverse else prose(masked)
            if reverse:
                short=[key for key in spans if len(key)==3]
                pattern=re.compile(r"(?<![A-Za-z])(?:"+"|".join([*short,marker+r"[0-9A-F]+QXZ"])+r")(?![A-Za-z])")
                emitted=pattern.findall(translated)
                numeric=set(identifiers)
                context_preserved=(len(emitted)==len(spans) and set(emitted)==set(spans)
                                   and [k for k in emitted if k in numeric]==identifiers)
            else:
                pattern=re.compile(re.escape(marker)+r"[0-9A-F]+QXZ")
                context_preserved = pattern.findall(translated)==list(spans)
            if context_preserved:
                translated=pattern.sub(lambda m:spans[m[0]],translated)
            else:
                # Models that alter markers fall back to exact scientific spans.
                for match in protected.finditer(normalized):
                    pieces.extend([prose(normalized[cursor:match.start()]), reverse.get(match[0],match[0])])
                    cursor = match.end()
                pieces.append(prose(normalized[cursor:]))
                translated = " ".join(p.strip() for p in pieces if p.strip()) if reverse else "".join(pieces)
            result = {"translated_text": translated, "source": source, "target": target,
                      "normalized_text": normalized, "linebreaks_normalized": normalized != text,
                      "context_preserved": context_preserved,
                      "engine": "argos", "model_version": version, "glossary_hash": glossary_hash, "cached": False}
            with sqlite3.connect(self.database) as db:
                db.execute("INSERT OR REPLACE INTO translations VALUES(?,?)", (key, json.dumps(result, ensure_ascii=False)))
            return result

    def install_models(self):
        if not hasattr(self.adapter, "install_models"):
            raise ValueError("MODEL_INSTALL_UNSUPPORTED: this translator has no installation operation")
        self.adapter.install_models()
        return self.status()

    def close(self):
        if hasattr(self.adapter, "close"):
            self.adapter.close()
