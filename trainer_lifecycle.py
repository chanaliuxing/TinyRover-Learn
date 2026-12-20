"""Manage only this invocation's isolated offline trainer process."""
import os
import signal
import subprocess
import time


class TrainerDeadline(Exception):
    pass


class StopRequested(Exception):
    def __init__(self, signum):
        self.signum = signum
        super().__init__("supervisor stop requested")


def check_stop(stop_signal):
    if stop_signal is not None:
        signum = stop_signal()
        if signum:
            raise StopRequested(signum)


def signal_group(group, sig):
    try:
        os.killpg(group, sig)
    except ProcessLookupError:
        pass


def terminate(process, grace):
    # This group was created by start_new_session for this child only.
    signal_group(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        pass
    # Also clean up descendants that remain in the trainer group.
    signal_group(process.pid, signal.SIGKILL)
    process.wait()


def run_trainer(command, *, env, seconds, stop_signal, grace=1.0):
    check_stop(stop_signal)
    deadline = time.monotonic() + seconds
    with subprocess.Popen(command, stdout=subprocess.DEVNULL, env=env,
                          start_new_session=True) as child:
        try:
            while True:
                check_stop(stop_signal)
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TrainerDeadline("offline trainer exceeded its per-attempt deadline")
                try:
                    code = child.wait(timeout=min(left, 0.05))
                except subprocess.TimeoutExpired:
                    continue
                check_stop(stop_signal)
                if code:
                    raise subprocess.CalledProcessError(code, command)
                return
        except BaseException:
            # Clean the group even when the child already exited.
            terminate(child, grace)
            raise
