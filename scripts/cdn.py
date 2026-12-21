"""Check the unpacked release wheel before upload and sample its assets on the CDN."""

import argparse
import json
import os
import re
from importlib.metadata import distributions
from pathlib import Path
from urllib.request import Request, urlopen


def check(wheel: Path, tag: str) -> None:
    """Reject tags that would publish assets under a different URL than the package uses."""
    (package,) = distributions(path=[str(wheel)])
    release = re.fullmatch(r"v\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?", tag)
    if not release or tag == "v0.0.0" or tag != f"v{package.version}":
        raise ValueError(
            f"Expected a release tag matching wheel version {package.version}, got {tag}"
        )
    dist = wheel / "panel_flowdash/dist"
    files = {path.relative_to(dist).as_posix() for path in dist.rglob("*") if path.is_file()}
    manifest = json.loads((dist / "manifest.json").read_bytes())
    extensions = {Path(name).suffix for name in manifest}
    if files != {*manifest, "manifest.json"} or extensions != {".js", ".css"}:
        raise ValueError("Wheel dist does not match the JS and CSS assets in manifest.json")


def smoke(dist: Path, tag: str) -> None:
    """Fetch one file of each type, checking the response a cross-origin app would get."""
    manifest = json.loads((dist / "manifest.json").read_bytes())
    samples = {
        "manifest.json": "application/json",
        next(name for name in manifest if name.endswith(".js")): "text/javascript",
        next(name for name in manifest if name.endswith(".css")): "text/css",
    }
    origin = "https://example.org"
    for name, mime in samples.items():
        url = f"https://cdn.holoviz.org/panel-flowdash/{tag}/{name}"
        with urlopen(Request(url, headers={"Origin": origin}), timeout=30) as response:
            headers = response.headers
            if response.status != 200 or response.read() != (dist / name).read_bytes():
                raise ValueError(f"{url}: expected HTTP 200 and the packaged file")
            if headers.get_content_type() != mime:
                raise ValueError(f"{url}: unexpected Content-Type: {headers['Content-Type']}")
            if headers.get("Access-Control-Allow-Origin") not in ("*", origin):
                raise ValueError(f"{url}: missing or invalid Access-Control-Allow-Origin")
            if "immutable" not in headers.get("Cache-Control", ""):
                raise ValueError(f"{url}: expected immutable Cache-Control")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["check", "smoke"])
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    run = check if args.command == "check" else smoke
    run(args.directory, os.environ["GITHUB_REF_NAME"])
