import os
import selectors
import signal
import subprocess
import time


class ProcessFailure(RuntimeError):
    pass


class ProviderLimit(ProcessFailure):
    pass


def _stop(proc):
    # The group can still contain descendants even if its leader has exited.
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def run_probe(argv, cwd, timeout, env):
    """Capture a small metadata response without exposing provider output on failure."""
    try:
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            env=env,
        )
    except OSError:
        raise ProcessFailure("could not start") from None
    deadline = time.monotonic() + timeout
    stdout, stderr = bytearray(), bytearray()
    try:
        with proc.stdout, proc.stderr, selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ, stdout)
            selector.register(proc.stderr, selectors.EVENT_READ, stderr)
            while selector.get_map() and time.monotonic() < deadline:
                for key, _ in selector.select(max(0, deadline - time.monotonic())):
                    chunk = os.read(key.fd, 8192)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    key.data.extend(chunk)
                    if len(stdout) + len(stderr) > 128 * 1024:
                        raise ProcessFailure("returned too much output")
            if not selector.get_map():
                code = proc.wait(timeout=max(0, deadline - time.monotonic()))
                # Some CLIs emit status exclusively on stderr. Prefer stdout
                # when present. The doctor parses markers and never prints either stream.
                output = stdout if stdout.strip() else stderr
                return code, output.decode("utf-8", errors="replace")
        raise ProcessFailure("timed out")
    except BaseException as exc:
        _stop(proc)
        proc.wait()
        if isinstance(exc, subprocess.TimeoutExpired):
            raise ProcessFailure("timed out") from None
        if isinstance(exc, OSError):
            raise ProcessFailure("could not read provider output") from None
        raise


def run_command(argv, prompt, cwd, timeout, env=None, monitor=None, poll_interval=20):
    """Run a bounded, non-shell subprocess; stop its process group on interrupt."""
    if timeout <= 0:
        raise ProcessFailure("Deadline reached")
    try:
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
            env=env,
        )
    except OSError as exc:
        raise ProcessFailure(f"Unable to launch {argv[0]}: {exc}") from exc
    deadline = time.monotonic() + timeout
    initial_input = prompt
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProcessFailure(f"{argv[0]} timed out after {timeout:.0f}s")
            try:
                out, err = proc.communicate(
                    initial_input, timeout=min(remaining, poll_interval) if monitor else remaining
                )
                break
            except subprocess.TimeoutExpired as exc:
                initial_input = None
                if time.monotonic() >= deadline or not monitor:
                    raise ProcessFailure(f"{argv[0]} timed out after {timeout:.0f}s") from exc
                monitor()
    except BaseException:
        _stop(proc)
        try:
            proc.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream:
                    stream.close()
        raise
    if proc.returncode:
        # Include bounded diagnostic output, not the prompt or full provider log.
        raise ProcessFailure(f"{argv[0]} exited {proc.returncode}: {err[-800:].strip()}")
    if len(out) > 500000:
        raise ProcessFailure(f"{argv[0]} returned unexpectedly large output")
    return out
