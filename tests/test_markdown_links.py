import html

import panel as pn


def test_markdown_turns_a_bare_url_into_a_link():
    model = pn.ui.Markdown("Data from https://example.com/data.csv").get_root()
    assert '<a href="https://example.com/data.csv">' in html.unescape(model.text)
