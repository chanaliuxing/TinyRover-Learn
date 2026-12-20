"""Transaction and worker-lock helpers shared by offline candidate queues."""

from contextlib import contextmanager
import fcntl
import time

from trainer_lifecycle import check_stop


@contextmanager
def immediate_transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        if db.in_transaction:
            db.rollback()
        raise


@contextmanager
def locked_worker(path, stop_signal=None):
    # Preserve the existing lock name so older text workers and new workers serialize.
    with open(str(path) + ".pretrained.lock", "ab") as lock:
        if stop_signal is None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        else:
            while True:
                check_stop(stop_signal)
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    time.sleep(0.05)
                else:
                    break
            check_stop(stop_signal)
        yield
