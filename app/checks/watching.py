import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager


@contextmanager
def watching[T](read: Callable[[], T], every: float) -> Iterator[list[T]]:
    """Collect readings during the block. Raises if a reading fails or none was taken."""
    readings: list[T] = []
    errors: list[Exception] = []
    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(every):
            try:
                readings.append(read())
            except Exception as error:
                errors.append(error)
                return

    thread = threading.Thread(target=loop)
    thread.start()
    try:
        yield readings
    finally:
        stop.set()
        thread.join()
    if errors:
        raise RuntimeError("a reading failed, so the result cannot be trusted") from errors[0]
    if not readings:
        raise RuntimeError("no reading was taken")
