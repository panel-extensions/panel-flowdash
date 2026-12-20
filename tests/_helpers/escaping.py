import html
import re

import panel as pn


def _inner_html(pane) -> str:
    """The HTML the browser inserts for *pane*, after the one decode its model applies."""
    if isinstance(pane, pn.ui.Alert):
        sent = pane._process_param_change({"object": pane.object})["object"]
    else:
        sent = pane._transform_object(pane.object)["object"]
    return html.unescape(sent)


PAYLOAD = r"Q3 <img src=x onerror=alert(1)> *draft* $$x$$ \(\href{javascript:alert(1)}{x}\)"


_TEX = re.compile(r"\$\$|\\\(|\\\[|\\begin\{")


def _shown(markup: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", markup)).split())
