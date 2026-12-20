from pathlib import Path

DATA = Path(__file__).parents[1] / "data"


PAGE = "https://rivers.example/annual"


CSV = "https://rivers.example/stations.csv"


def recorded(self, target, **kwargs):
    if target == CSV:
        return CSV, "csv", (DATA / "stations.csv").read_bytes()
    assert target == PAGE
    return PAGE, "html", (DATA / "web-tables.html").read_bytes()
