"""Checks run on the release wheel and the versioned CDN path."""

import io
import shutil
from http.client import HTTPMessage

import pytest

from panel_flowdash.ui.compiled import DIST_PATH

from ._components import ROOT, load

cdn = load("_test_cdn", ROOT / "scripts/cdn.py")


def _wheel(tmp_path, version):
    info = tmp_path / f"panel_flowdash-{version}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Name: panel-flowdash\nVersion: {version}\n")
    shutil.copytree(DIST_PATH, tmp_path / "panel_flowdash/dist")
    return tmp_path


@pytest.mark.parametrize("version", ["1.2.3", "1.2.3rc4"])
def test_release_tag_matches_wheel(tmp_path, version):
    cdn.check(_wheel(tmp_path, version), f"v{version}")


@pytest.mark.parametrize(
    ("version", "tag"),
    [
        ("1.2.3rc4", "v1.2.3"),
        ("1.2.3rc4", "v1.2.3rc5"),
        ("1.2.3", "1.2.3"),
        ("0.0.0", "v0.0.0"),
        ("1.2.3.dev5", "v1.2.3.dev5"),
        ("1.2.3+local", "v1.2.3+local"),
    ],
)
def test_reject_unpublishable_tags(tmp_path, version, tag):
    with pytest.raises(ValueError, match="release tag"):
        cdn.check(_wheel(tmp_path, version), tag)


def test_reject_incomplete_dist(tmp_path):
    wheel = _wheel(tmp_path, "1.2.3")
    (wheel / "panel_flowdash/dist/css/admin-kit.css").unlink()
    with pytest.raises(ValueError, match=r"manifest\.json"):
        cdn.check(wheel, "v1.2.3")


@pytest.mark.parametrize(
    "bad_header", [None, "Content-Type", "Access-Control-Allow-Origin", "Cache-Control"]
)
def test_smoke_checks_packaged_files_and_headers(monkeypatch, bad_header):
    root = "https://cdn.holoviz.org/panel-flowdash/v1.2.3rc4/"
    types = {".js": "text/javascript", ".css": "text/css", ".json": "application/json"}
    fetched = []

    def fetch(request, timeout):
        assert request.full_url.startswith(root)
        assert request.get_header("Origin")
        path = DIST_PATH / request.full_url.removeprefix(root)
        fetched.append(path.suffix)
        response = io.BytesIO(path.read_bytes())
        response.status = 200
        response.headers = HTTPMessage()
        response.headers["Content-Type"] = types[path.suffix]
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        if bad_header:
            del response.headers[bad_header]
        return response

    monkeypatch.setattr(cdn, "urlopen", fetch)
    if bad_header:
        with pytest.raises(ValueError, match=bad_header):
            cdn.smoke(DIST_PATH, "v1.2.3rc4")
    else:
        cdn.smoke(DIST_PATH, "v1.2.3rc4")
        assert sorted(fetched) == sorted(types)
