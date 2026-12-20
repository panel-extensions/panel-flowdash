from dataclasses import dataclass

import pandas as pd
import param
from panel.viewable import Viewer

from panel_flowdash import register


class SecretSource(param.Parameterized):
    """Stands in for a Lumen source, whose parameters hold a connection URI and a token."""

    uri = param.String(default="postgresql://u:hunter2@h/db")
    token = param.String(default="sk-secret")
    tables = param.Dict(default={"turbines": "SELECT 1", "farms": "SELECT 2"})


@dataclass
class Credentials:
    password: str = "hunter2"


class SecretText:
    """An object whose own text is a secret."""

    def __str__(self):
        return "sk-secret"

    __repr__ = __str__


def secret_frame():
    frame = pd.DataFrame({"x": [1, 2, 3], "o": [SecretSource(), SecretText(), Credentials()]})
    frame.attrs["uri"] = "postgresql://u:hunter2@h/db"
    return frame


@register(
    page=False,
    component=True,
    title="Secret source",
    config=["expr"],
    provides=[
        {"key": "source"},
        {"key": "sources"},
        {"key": "nested"},
        {"key": "text"},
        {"key": "frame", "type": "DataFrame"},
    ],
)
class SecretNode(Viewer):
    expr = param.String(
        default="x", metadata={"flowdash": {"widget": "code", "language": "python"}}
    )

    @param.output(param.Parameter)
    def source(self):
        return SecretSource(name="turbines")

    @param.output(param.Parameter)
    def sources(self):
        return {"main": SecretSource(), "creds": [Credentials()]}

    @param.output(param.Parameter)
    def nested(self):
        return {"a": [{"b": (SecretSource(), Credentials())}], "c": SecretText()}

    @param.output(param.Parameter)
    def text(self):
        return SecretText()

    @param.output(param.DataFrame)
    def frame(self):
        return secret_frame()

    def __panel__(self):
        return "secret"


NODE = "Demo/secret"
