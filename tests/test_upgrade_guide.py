"""The upgrade guide generated from the release notes' Upgrading sections."""

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "generate_upgrade_guide.py"

NOTES = """\
# Release Notes

## 0.2.0 (unreleased)

### Security

- Not an upgrading note

### Upgrading from 0.1.0

- Rename `x` to `y`, see [Deprecations](#deprecations) and [Storage](concepts/storage.md#backups)

#### Stores

Stores migrate in place.

### Upgrading: a topic

One paragraph.

### Deprecations

- Nothing

## 0.1.0

### Upgrading from 0.1.0rc2

- Python 3.12

## 0.1.0 pre-releases

Intro that is not part of any section.

### Upgrading to 0.1.0rc10

- Requires panel-tiles 0.7.0 or newer

### Upgrading to 0.1.0rc9

- See [the docs](https://example.com/a.md)
"""


@pytest.fixture(scope="module")
def guide():
    spec = importlib.util.spec_from_file_location("generate_upgrade_guide", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_committed_guide_is_current(guide):
    assert guide.OUTPUT.read_text(encoding="utf-8") == guide.generate(), (
        "docs/how-to/upgrade.md is out of date: run python scripts/generate_upgrade_guide.py"
    )


def test_every_release_with_upgrading_sections_is_collected_newest_first(guide):
    releases = guide.parse(NOTES)
    page = guide.render(releases)
    headings = [line for line in page.splitlines() if line.startswith("## ")]
    assert headings[1:] == [
        "## 0.2.0 (unreleased)",
        "## 0.1.0",
        "## 0.1.0rc10",
        "## 0.1.0rc9",
    ]


def test_a_section_belongs_to_the_release_it_names_or_sits_under(guide):
    releases = {r.version: r for r in guide.parse(NOTES)}
    assert [s.title for s in releases["0.2.0"].sections] == [
        "Upgrading from 0.1.0",
        "Upgrading: a topic",
    ]
    assert [s.title for s in releases["0.1.0rc10"].sections] == ["Upgrading to 0.1.0rc10"]
    assert releases["0.1.0rc10"].anchor is None
    assert releases["0.2.0"].anchor == "020-unreleased"


def test_a_section_ends_at_the_next_heading_of_its_level_and_keeps_its_subsections(guide):
    page = guide.render(guide.parse(NOTES))
    section = page.split("### Upgrading from 0.1.0\n", 1)[1].split("### Upgrading: a topic", 1)[0]
    assert "#### Stores" in section
    assert "Stores migrate in place." in section
    assert "Not an upgrading note" not in page
    assert "Intro that is not part of any section" not in page
    assert "- Nothing" not in page


def test_links_point_at_the_same_places_from_the_guide(guide):
    page = guide.render(guide.parse(NOTES))
    assert "[Deprecations](../releases.md#deprecations)" in page
    assert "[Storage](../concepts/storage.md#backups)" in page
    assert "[the docs](https://example.com/a.md)" in page
    assert "[Release notes](../releases.md#020-unreleased)" in page
    assert (
        "[Release notes](https://github.com/panel-extensions/panel-flowdash/blob/v0.1.0rc9/"
        "docs/releases.md)"
    ) in page


def test_the_intro_names_the_newest_release_s_upgrading_from_sections(guide):
    page = guide.render(*guide._parse(NOTES))
    intro = " ".join(page.split("## 0.2.0 (unreleased)", 1)[0].split())
    assert (
        '3. Coming from 0.1.0, the 0.2.0 section "Upgrading from 0.1.0" covers the whole way '
        "in one list."
    ) in intro
    assert "[the 0.1.0 pre-releases](../releases.md#010-pre-releases) say it kept none" in intro
    assert "4. Install the release you want." in intro


def test_the_intro_leaves_out_steps_the_notes_give_nothing_for(guide):
    notes = "## 0.1.0rc1\n\n### Upgrading to 0.1.0rc1\n\n- a\n"
    intro = " ".join(guide.render(*guide._parse(notes)).split("## 0.1.0rc1", 1)[0].split())
    assert "Coming from" not in intro
    assert "unless the notes" not in intro
    assert "3. Install the release you want." in intro


def test_headings_and_links_in_fenced_blocks_are_kept_verbatim(guide):
    notes = (
        "## 0.2.0\n\n### Upgrading from 0.1.0\n\n```python\n# not a heading\n"
        "x = [a](#b)\n```\n\n- after the block\n\n### Other\n\n- left out\n"
    )
    page = guide.render(guide.parse(notes))
    section = page.split("### Upgrading from 0.1.0\n", 1)[1]
    assert "```python\n# not a heading\nx = [a](#b)\n```" in section
    assert "- after the block" in section
    assert "left out" not in page


def test_duplicate_headings_get_the_ids_markdown_gives_them(guide):
    notes = "## 0.2.0\n\n### Upgrading\n\n- a\n\n## 0.1.0\n\n### Upgrading\n\n- b\n"
    releases = {r.version: r for r in guide.parse(notes)}
    assert releases["0.2.0"].sections[0].anchor == "upgrading"
    assert releases["0.1.0"].sections[0].anchor == "upgrading_1"


def test_an_upgrading_section_outside_a_release_is_refused(guide):
    with pytest.raises(ValueError, match="names no release"):
        guide.parse("# Notes\n\n## Pre-releases\n\n### Upgrading from 0.1.0\n\n- a\n")


def test_check_reports_an_out_of_date_page(guide, tmp_path, monkeypatch):
    stale = tmp_path / "upgrade.md"
    stale.write_text("stale\n", encoding="utf-8")
    monkeypatch.setattr(guide, "OUTPUT", stale)
    monkeypatch.setattr(guide, "generate", lambda: "fresh\n")
    assert guide.main(["--check"]) == 1
    assert stale.read_text(encoding="utf-8") == "stale\n"
    assert guide.main([]) == 0
    assert guide.main(["--check"]) == 0
    assert stale.read_text(encoding="utf-8") == "fresh\n"
