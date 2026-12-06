"""Export license metadata and bundled license texts from the locked environment.

Run after uv sync --locked: uv run --locked python scripts/license_inventory.py --out docs/licenses/dependencies
Platform-specific packages not installed on this host are listed separately, not certified.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata as metadata
import json
import platform
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def inventory(out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    lock = tomllib.loads((ROOT / "uv.lock").read_text("utf-8"))
    rows, absent, errors = [], [], []
    for package in lock["package"]:
        name = package["name"]
        if name == "sborshchik":
            continue
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            absent.append({"name": name, "version": package["version"], "status": "not installed on this platform"})
            continue
        if dist.version != package["version"]:
            errors.append(f"{name}: installed {dist.version}, lock {package['version']}")
        meta = dist.metadata
        license_name = meta.get("License-Expression") or meta.get("License") or "; ".join(
            c for c in meta.get_all("Classifier", []) if "License" in c)
        files = []
        for entry in dist.files or []:
            if not re.search(r"license|licence|copying|notice", str(entry), re.I):
                continue
            source = dist.locate_file(entry)
            if not source.is_file() or source.suffix in {".py", ".pyc"}:
                continue
            data = source.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            relative = Path(name) / (digest[:12] + "-" + Path(entry).name)
            target = out / relative
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(data)
            files.append({"path": relative.as_posix(), "sha256": digest, "distribution_path": str(entry)})
        if not license_name and not files:
            errors.append(f"{name}: no license declaration or bundled license text")
        rows.append({"name": name, "version": dist.version, "license": license_name,
                     "project_urls": meta.get_all("Project-URL", []), "texts": files})
    result = {"environment": {"python": platform.python_version(), "system": platform.system(),
                              "machine": platform.machine()},
              "lock_sha256": hashlib.sha256((ROOT / "uv.lock").read_bytes()).hexdigest(),
              "packages": rows, "not_installed": absent, "errors": errors}
    (out / "manifest.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", "utf-8")
    print(json.dumps({"installed": len(rows), "not_installed": len(absent), "errors": errors}, ensure_ascii=False))
    return bool(errors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    raise SystemExit(inventory(parser.parse_args().out))
