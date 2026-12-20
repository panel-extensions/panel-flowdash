import multiprocessing
import traceback
from pathlib import Path


def run_workers(target, tmp_path: Path, *args, count: int, timeout: int) -> None:
    """Release all workers together so their writes can race."""
    context = multiprocessing.get_context("spawn")
    start = context.Event()
    workers = [
        context.Process(target=_worker, args=(target, start, tmp_path, i, *args))
        for i in range(count)
    ]
    for worker in workers:
        worker.start()
    start.set()
    for worker in workers:
        worker.join(timeout)
    for worker in workers:
        if worker.is_alive():
            worker.terminate()
    errors = sorted(tmp_path.glob("error-*.txt"))
    assert not errors, errors[0].read_text()
    assert [w.exitcode for w in workers] == [0] * count


def _worker(target, start, tmp_path: Path, index: int, *args) -> None:
    start.wait(60)
    try:
        target(tmp_path, index, *args)
    except BaseException:
        (tmp_path / f"error-{index}.txt").write_text(traceback.format_exc())
        raise
