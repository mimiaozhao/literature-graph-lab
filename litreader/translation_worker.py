"""JSON-line Argos worker. Only --install permits network access."""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import re
import site
import socket
import sys


def prepare(install=False):
    dependency = os.environ.get("LITREADER_TRANSLATION_DEPS")
    if dependency:
        if not Path(dependency).is_dir():
            raise ValueError("TRANSLATION_DEPENDENCY_MISSING: configured dependency directory does not exist")
        sys.path.insert(0, dependency)
        site.addsitedir(dependency)
    if not install:
        def blocked(*args, **kwargs):
            raise ValueError("OFFLINE_ASSET_MISSING: translation attempted network access; run model setup")
        socket.create_connection = blocked
        socket.getaddrinfo = blocked
        socket.socket.connect = blocked
        socket.socket.connect_ex = blocked
    # These settings are also enforced when this worker is called directly.
    os.environ.update(ARGOS_MODEL_PROVIDER="OPENNMT", ARGOS_DEVICE_TYPE="cpu", ARGOS_CHUNK_TYPE="MINISBD")


def translate(text, source, target):
    from argostranslate import package, translate as argos
    installed = package.get_installed_packages()
    if not any(p.from_code == source and p.to_code == target for p in installed):
        raise ValueError("MODEL_NOT_INSTALLED: offline language pair is not installed")
    languages = {language.code: language for language in argos.get_installed_languages()}
    translation = languages[source].get_translation(languages[target])
    if translation is None:
        raise ValueError("MODEL_NOT_INSTALLED: no direct offline translation is available")
    return {"translated_text": translation.translate(text)}


def install():
    from argostranslate import package, settings
    from packaging.version import Version
    package.update_package_index()
    if not settings.local_package_index.is_file():
        raise ValueError("MODEL_INSTALL_FAILED: could not retrieve the Argos package index")
    available = package.get_available_packages()
    installed = package.get_installed_packages()
    for source, target in (("en", "zh"), ("zh", "en")):
        if any(p.from_code == source and p.to_code == target for p in installed):
            continue
        matches = [p for p in available if p.from_code == source and p.to_code == target]
        if not matches:
            raise ValueError("MODEL_NOT_AVAILABLE: " + source + " → " + target)
        chosen = max(matches, key=lambda p: Version(p.package_version))
        package.install_from_path(chosen.download())
    # MiniSBD may download its own models. Warm them now, while network access
    # is explicit, so runtime translation can fail closed with sockets blocked.
    samples = [translate("The material recovers after loading.", "en", "zh"),
               translate("材料在加载后恢复。", "zh", "en")]
    return {"installed_pairs": ["en-zh", "zh-en"], "samples": samples}


def response(operation):
    try:
        with contextlib.redirect_stdout(sys.stderr):
            result = operation()
        return {"ok": True, "result": result}
    except Exception as exc:
        match = re.match(r"([A-Z][A-Z0-9_]+):", str(exc))
        code = match[1] if match else "TRANSLATION_DEPENDENCY_MISSING" if isinstance(exc, ImportError) else "TRANSLATION_FAILED"
        return {"ok": False, "error": {"code": code, "message": str(exc)}}


def main():
    install_mode = "--install" in sys.argv
    prepared = response(lambda: prepare(install_mode))
    if not prepared["ok"]:
        print(json.dumps(prepared, ensure_ascii=False), flush=True)
        return 2
    if install_mode:
        result = response(install)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        return 0 if result["ok"] else 2
    for line in sys.stdin:
        def handle():
            request = json.loads(line)
            if request.get("op") != "translate":
                raise ValueError("INVALID_OPERATION: expected translate")
            return translate(request["text"], request["source"], request["target"])
        print(json.dumps(response(handle), ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
