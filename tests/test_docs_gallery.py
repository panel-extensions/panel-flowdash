"""Every project in examples/ has a gallery card, a page and a thumbnail in the docs."""

import importlib.util
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
GALLERY = ROOT / "docs" / "examples"
INDEX = GALLERY / "index.md"
THUMBNAILS = ROOT / "docs" / "assets" / "images" / "gallery"
SOURCE = "https://github.com/panel-extensions/panel-flowdash/tree/main/examples/{name}"
MAX_THUMBNAILS_BYTES = 500 * 1024

_CARD = re.compile(
    r"\[!\[[^\]]*\]\(\.\./assets/images/gallery/(?P<name>\w+)\.webp\)\]\((?P<page>[\w-]+\.md)\)"
)


def _load_script():
    path = ROOT / "scripts" / "gallery_thumbnails.py"
    spec = importlib.util.spec_from_file_location("gallery_thumbnails", path)
    module = importlib.util.module_from_spec(spec)
    # Its dataclass looks its module up in sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


script = _load_script()
EXAMPLES = script.example_dirs()
CARDS = {m["name"]: m["page"] for m in _CARD.finditer(INDEX.read_text(encoding="utf-8"))}


def test_every_example_has_a_card():
    assert sorted(CARDS) == EXAMPLES


def test_every_example_has_a_thumbnail_entry():
    assert sorted(script.EXAMPLES) == EXAMPLES


@pytest.mark.parametrize("name", EXAMPLES)
def test_example_has_a_thumbnail(name):
    assert (THUMBNAILS / f"{name}.webp").is_file()


@pytest.mark.parametrize("name", EXAMPLES)
def test_example_page_shows_how_to_run_it_and_its_source(name):
    page = GALLERY / CARDS[name]
    text = page.read_text(encoding="utf-8")
    assert f"flowdash serve examples/{name}" in text
    assert SOURCE.format(name=name) in text
    assert "## What it shows" in text
    assert re.search(r"!\[[^\]]+\]\(\.\./assets/images/", text), "no screenshot"


@pytest.mark.parametrize("name", EXAMPLES)
def test_example_page_is_in_the_nav(name):
    nav = (ROOT / "zensical.toml").read_text(encoding="utf-8")
    assert f'"examples/{CARDS[name]}"' in nav


def test_thumbnails_stay_small():
    size = sum(path.stat().st_size for path in THUMBNAILS.iterdir())
    assert size < MAX_THUMBNAILS_BYTES


@pytest.fixture
def unimportable_example(monkeypatch):
    shot = script.Shot(path="/", ready="", requires=("no_such_module_for_the_gallery",))
    monkeypatch.setattr(script, "EXAMPLES", {"needs_more": shot})


def test_thumbnails_skip_examples_missing_a_module_when_taking_all(unimportable_example, capsys):
    script.main([])
    assert "skipping needs_more: needs no_such_module_for_the_gallery" in capsys.readouterr().err


def test_thumbnails_refuse_a_named_example_missing_a_module(unimportable_example, capsys):
    with pytest.raises(SystemExit):
        script.main(["needs_more"])
    assert "needs_more needs no_such_module_for_the_gallery" in capsys.readouterr().err
