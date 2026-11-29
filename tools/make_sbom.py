"""Write a minimal CycloneDX JSON SBOM from installed Python packages."""

from __future__ import annotations

import argparse
import json
import re
import uuid
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _app_version() -> str:
    try:
        return metadata.version("rdownloader")
    except metadata.PackageNotFoundError:
        import tomllib

        project = Path(__file__).resolve().parents[1] / "pyproject.toml"
        data = tomllib.loads(project.read_text(encoding="utf-8"))
        return str(data["project"]["version"])


def build_sbom() -> dict:
    components: dict[str, dict[str, str]] = {}
    for distribution in metadata.distributions():
        name = distribution.metadata.get("Name")
        version = distribution.version
        if not name or not version:
            continue
        canonical = _canonical(name)
        if canonical == "rdownloader" or canonical in components:
            continue
        purl = f"pkg:pypi/{canonical}@{version}"
        components[canonical] = {
            "type": "library",
            "bom-ref": purl,
            "name": name,
            "version": version,
            "purl": purl,
        }

    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds").replace(
        "+00:00", "Z")
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.4",
        "serialNumber": f"urn:uuid:{uuid.uuid4()}",
        "version": 1,
        "metadata": {
            "timestamp": timestamp,
            "tools": [{
                "vendor": "RDownloader",
                "name": "tools/make_sbom.py",
                "version": "1",
            }],
            "component": {
                "type": "application",
                "name": "rdownloader",
                "version": _app_version(),
            },
        },
        "components": [components[key] for key in sorted(components)],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", "--output", default="sbom.json",
                        help="output file (default: %(default)s)")
    args = parser.parse_args(argv)

    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(build_sbom(), ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    print(f"Wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
