import os
import signal
import subprocess

class ProcessFailure(RuntimeError):
    pass

def _stop(proc):
    # The group can still contain descendants even if its leader has exited.
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass

def run_command(argv, prompt, cwd, timeout, env=None):
    """Run a bounded, non-shell subprocess; stop its process group on interrupt."""
    if timeout <= 0:
        raise ProcessFailure("Deadline reached")
    try:
        proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace",
                                start_new_session=True, env=env)
    except OSError as exc:
        raise ProcessFailure(f"Unable to launch {argv[0]}: {exc}") from exc
    try:
        out, err = proc.communicate(prompt, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        _stop(proc)
        proc.communicate()
        raise ProcessFailure(f"{argv[0]} timed out after {timeout:.0f}s") from exc
    except BaseException:
        _stop(proc)
        proc.communicate()
        raise
    if proc.returncode:
        # Include bounded diagnostic output, not the prompt or full provider log.
        raise ProcessFailure(f"{argv[0]} exited {proc.returncode}: {err[-800:].strip()}")
    if len(out) > 500000:
        raise ProcessFailure(f"{argv[0]} returned unexpectedly large output")
    return out
