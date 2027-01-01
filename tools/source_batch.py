"""Share pure per-file analysis before it occupies a worker slot."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Lock


@contextmanager
def source_batch(analyze, *, jobs):
    """Yield submit(path, source, context) for one trusted, finite batch.

    The analyzer receives a logical path and immutable bytes, never a
    checkout. It must depend only on those arguments and the fixed toolchain.
    Each submission returns a callable that waits for the bytes or raises.
    """
    pending = {}
    lock = Lock()
    closed = False

    def run(path, source, context):
        result = analyze(path, source, context)
        if type(result) is not bytes:
            raise TypeError("analysis must return bytes")
        return result

    with ThreadPoolExecutor(max_workers=jobs) as workers:

        def submit(path, source, context):
            if type(path) is not str or not path:
                raise ValueError("expected a nonempty logical path")
            if type(source) is not bytes or type(context) is not bytes:
                raise TypeError("source and context must be bytes")
            # Compare the actual bytes. Never reopen a path after admission.
            key = (path, source, context)
            with lock:
                if closed:
                    raise RuntimeError("batch closed")
                if key not in pending:
                    pending[key] = workers.submit(run, *key)
                # A caller leaving must not cancel another caller's analysis.
                return pending[key].result

        try:
            yield submit
        finally:
            with lock:
                closed = True
                pending.clear()
