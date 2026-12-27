#!/usr/bin/env python3
# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Verify Odoo Apps Store metadata, icons, store HTML, dependencies, and text hygiene."""

import ast
import re
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
EXPECTED_EMAIL = "hola@timbro.do"

CONNECTOR_MODULES = (
    "timbro",
    "l10n_do_timbro",
    "l10n_do_timbro_pos",
    "l10n_do_timbro_pos_restaurant",
    "l10n_do_timbro_pos_self_order",
    "payment_timbro",
    "payment_timbro_invoicing",
    "pos_timbro",
    "pos_self_order_timbro",
)

FORBIDDEN_DEPENDENCIES = {
    "l10n_do_timbro_portal",
    "atiende_commerce",
    "pos_outside_order_print",
    "attachment_object_storage",
}

BINARY_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".pdf", ".woff", ".woff2"})

SECRET_PREFIX_REGEX = re.compile(r"\b(?:ghp_|gho_|github_pat_|xoxb-)")


class StoreCheckError(RuntimeError):
    """Raised when a repository artifact fails Apps Store or hygiene checks."""


def _check_icon(icon_path: Path, module: str) -> None:
    if not icon_path.is_file():
        raise StoreCheckError(f"{module}: missing static/description/icon.png")
    data = icon_path.read_bytes()
    if len(data) < 24 or not data.startswith(PNG_SIGNATURE):
        raise StoreCheckError(f"{module}: static/description/icon.png is not a valid PNG")
    width, height = struct.unpack(">II", data[16:24])
    if (width, height) != (256, 256):
        raise StoreCheckError(f"{module}: icon.png must be 256x256, found {width}x{height}")


def _check_store_html(index_path: Path, module: str) -> None:
    if not index_path.is_file():
        raise StoreCheckError(f"{module}: missing static/description/index.html")
    html = index_path.read_text(encoding="utf-8")
    if re.search(r"<script\b", html, re.IGNORECASE):
        raise StoreCheckError(f"{module}: static/description/index.html must not contain <script>")
    if re.search(r"https?://", html, re.IGNORECASE):
        raise StoreCheckError(f"{module}: static/description/index.html must not contain external http(s) links")
    expected_mailto = f"mailto:{EXPECTED_EMAIL}"
    if expected_mailto.lower() not in html.lower():
        raise StoreCheckError(f"{module}: static/description/index.html must include {expected_mailto}")


def _check_manifest(manifest_path: Path, module: str) -> dict:
    manifest = ast.literal_eval(manifest_path.read_text(encoding="utf-8"))
    name = manifest.get("name", "")
    if not isinstance(name, str) or not name or len(name) > 25:
        raise StoreCheckError(f"{module}: manifest name must be 1-25 characters, got {name!r}")
    if not name.isascii() or re.search(r"indexa|odoo", name, re.IGNORECASE):
        raise StoreCheckError(f"{module}: manifest name breaks Odoo Apps Store rules: {name!r}")

    version = manifest.get("version", "")
    if not isinstance(version, str) or not version.startswith("20.0."):
        raise StoreCheckError(f"{module}: manifest version must start with '20.0.', got {version!r}")
    if manifest.get("license") != "LGPL-3":
        raise StoreCheckError(f"{module}: manifest license must be 'LGPL-3', got {manifest.get('license')!r}")
    if manifest.get("installable") is not True:
        raise StoreCheckError(f"{module}: manifest installable must be True")

    depends = set(manifest.get("depends", []))
    forbidden_deps = depends & FORBIDDEN_DEPENDENCIES
    if forbidden_deps:
        raise StoreCheckError(f"{module}: forbidden dependencies {sorted(forbidden_deps)}")
    return manifest


def _scan_text_files(root: Path) -> None:
    ignored_dirs = {".git", "node_modules", "__pycache__", ".venv"}
    for path in sorted(root.rglob("*")):
        if any(part in ignored_dirs for part in path.parts):
            continue
        if path.is_symlink():
            raise StoreCheckError(f"Symlink is not allowed in public repository: {path.relative_to(root)}")
        if not path.is_file():
            continue
        if path.suffix.lower() in BINARY_SUFFIXES:
            continue
        raw = path.read_bytes()
        if b"\x00" in raw:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise StoreCheckError(f"Unexpected non-UTF-8 file: {path.relative_to(root)}") from exc
        rel = path.relative_to(root)
        if rel == Path("tools/check_store.py"):
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if match := SECRET_PREFIX_REGEX.search(line):
                raise StoreCheckError(f"Forbidden token prefix {match.group(0)!r} in {rel}:{lineno}")


def verify_repository(root: Path = ROOT) -> None:
    found_modules = sorted(path.parent.name for path in root.glob("*/__manifest__.py"))
    if found_modules != sorted(CONNECTOR_MODULES):
        raise StoreCheckError(f"Module set mismatch: expected {sorted(CONNECTOR_MODULES)}, got {found_modules}")

    manifests = {}
    for module in CONNECTOR_MODULES:
        mod_dir = root / module
        manifests[module] = _check_manifest(mod_dir / "__manifest__.py", module)
        _check_icon(mod_dir / "static/description/icon.png", module)
        _check_store_html(mod_dir / "static/description/index.html", module)

    req_path = root / "requirements.txt"
    if not req_path.is_file():
        raise StoreCheckError("Repository is missing requirements.txt")
    req_lines = {
        line.strip()
        for line in req_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    for module, manifest in manifests.items():
        for dep in manifest.get("external_dependencies", {}).get("python", []):
            if dep.startswith("timbro-") and dep not in req_lines:
                raise StoreCheckError(f"{module}: Python dependency {dep!r} missing from requirements.txt")

    for required in (
        "README.md",
        "README.es.md",
        "docs/reference.md",
        "docs/referencia.md",
        "docs/guia-de-configuracion.md",
        "docs/assets/wordmark-on-light.svg",
        "docs/assets/wordmark-on-dark.svg",
    ):
        if not (root / required).is_file():
            raise StoreCheckError(f"Repository is missing {required}")

    _scan_text_files(root)


def main() -> int:
    try:
        verify_repository()
    except StoreCheckError as error:
        print(f"Store check failed: {error}", file=sys.stderr)
        return 1
    print(f"Store check passed for {len(CONNECTOR_MODULES)} modules.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
