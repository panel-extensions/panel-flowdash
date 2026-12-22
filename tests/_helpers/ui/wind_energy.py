from pathlib import Path

EXAMPLE = Path(__file__).parents[3] / "examples" / "wind_energy"


# The example's dashboards draw maps and charts of 72,000 turbines. The server
# has them ready in a second or two, but the browser takes over 20 s to render
# them on a busy Windows runner.
EXAMPLE_LOAD_TIMEOUT = 45000
