import os


def seeds(*, default: int, full: int) -> range:
    return range(full if os.getenv("FLOWDASH_ALL_SEEDS") == "1" else default)
