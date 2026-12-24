"""Check an installed distribution without network or model calls."""
from __future__ import annotations

import hashlib
import importlib
import json
from pathlib import Path, PurePosixPath
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def system_runtime_files(python_home: Path) -> set[Path]:
    """Accept the system runtime only as a complete pair from Windows System32."""
    import ctypes

    private = {python_home / name for name in ("vcruntime140.dll", "vcruntime140_1.dll")}
    if any(path.exists() for path in private):
        return set()
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    name = ctypes.create_unicode_buffer(32768)
    if not kernel.GetSystemDirectoryW(name, len(name)):
        raise ctypes.WinError(ctypes.get_last_error())
    for path in private:
        system = Path(name.value) / path.name
        if not system.is_file():
            raise FileNotFoundError(system)
        ctypes.WinDLL(str(system), winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
    return private


def main() -> int:
    expected_python = ROOT / ".runtime/python/cpython-3.11.9-windows-x86_64-none"
    if (sys.version_info[:3] != (3, 11, 9)
            or Path(sys.base_prefix).resolve() != expected_python.resolve()
            or Path(sys.prefix).resolve() != (ROOT / ".venv").resolve()):
        raise ValueError("Verification must use this app's private Python environment")
    payload = json.loads((ROOT / "PAYLOAD.json").read_text(encoding="utf-8"))
    files = payload["files"]
    system_files = system_runtime_files(expected_python)
    for relative, expected in files.items():
        source = PurePosixPath(relative)
        if source.is_absolute() or ".." in source.parts:
            raise ValueError("Invalid installed-file path")
        target = ROOT.joinpath(*source.parts)
        if target in system_files:
            continue
        with target.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual != expected:
            raise ValueError(f"Installed file does not match release payload: {relative}")
    for relative in payload.get("initial_seeds", {}):
        source = PurePosixPath(relative)
        if source.is_absolute() or ".." in source.parts or source.parts[0] not in {"configs", "data"}:
            raise ValueError("Invalid configuration or sample seed path")
    manifest = json.loads((ROOT / "INSTALLATION.json").read_text(encoding="utf-8"))
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    if manifest["product_id"] != "shujian-cube" or manifest["version"] != version:
        raise ValueError("Installed release version does not match")
    lock = ROOT / "scripts/release/requirements-windows-x64.lock"
    if hashlib.sha256(lock.read_bytes()).hexdigest() != manifest["requirements_sha256"]:
        raise ValueError("The installed dependency lock does not match its manifest")
    for relative in (
        "assets/brand/shujian-cube-mark.png", "assets/brand/shujian-cube.ico",
        "lib/webapp.py", "lib/components/editable_chat/index.html",
        "lib/components/review_workspace/index.html",
        "lib/components/workflow_stream/index.html",
        "lib/components/workflow_conversation/index.html", "lib/components/workflow_conversation/panel.js",
        "lib/components/workflow_monitor/index.html", "lib/components/workflow_monitor/board.js",
        "lib/components/workflow_monitor/publication.js", "lib/components/workflow_monitor/settlement.js",
        "lib/presentation/streamlit/workflow_canvas_frontend/index.html",
        "scripts/start_all.vbs", "scripts/release/start_browser.vbs",
        "configs/backends.yaml", "configs/preferences.yaml",
    ):
        if not (ROOT / relative).is_file():
            raise FileNotFoundError(relative)
    for name in (
        "streamlit.web.bootstrap", "webview", "openai", "anthropic", "distilabel",
        "lib.cli", "lib.contexts.models.api", "lib.contexts.workflows.api",
        "lib.contexts.datasets.api", "lib.contexts.review.api", "lib.contexts.documents.api",
    ):
        importlib.import_module(name)
    # The reading editor imports its sentence boundary vocabulary lazily.
    from lib.contexts.review.contracts import review_fragments
    if review_fragments("Avg. 列为均值。下一行。", version=2) != ["Avg. 列为均值。", "下一行。"]:
        raise RuntimeError("The installed reading editor split a column abbreviation")
    receipt = {
        "version": manifest["version"], "source_tree": manifest["source_tree"],
        "requirements_sha256": manifest["requirements_sha256"],
        "python_version": sys.version.split()[0],
        "python_executable": sys.executable, "status": "runtime_verified",
        "verified_payload_files": len(files) - len(system_files),
        "system_runtime_files": sorted(path.name for path in system_files),
        "preserved_seed_files": len(payload.get("initial_seeds", {})),
        "model_api_calls": 0,
    }
    path = ROOT / ".runtime/verified.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
