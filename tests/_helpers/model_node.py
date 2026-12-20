import pandas as pd
import param
from panel.viewable import Viewer
from pydantic_ai.messages import ModelResponse, TextPart

from panel_flowdash import register

MODEL = "Models/Model"


@register(
    page=False, component=True, title="Genes", provides=[{"key": "rows", "type": "DataFrame"}]
)
class Genes(Viewer):
    """Publishes a few genes, all of them or one subtype's."""

    subtype = param.String(default="All")

    @param.output(param.DataFrame)
    @param.depends("subtype")
    def rows(self):
        df = pd.DataFrame(
            {"gene": ["EGFR", "KRAS", "MET"], "hr": [1.28, 1.35, 1.41], "kind": ["a", "b", "a"]}
        )
        return df if self.subtype == "All" else df[df.kind == self.subtype]

    def __panel__(self):
        return "genes"


class Calls:
    """A FunctionModel that answers with the number of its call and what it was sent."""

    def __init__(self):
        self.messages: list[str] = []

    def __call__(self, messages, info):
        self.messages.append(messages[-1].parts[-1].content)
        self.settings = info.model_settings
        return ModelResponse(parts=[TextPart(f"Answer {len(self.messages)}.")])
