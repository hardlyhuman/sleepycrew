"""Fail-closed weekly quota checks using Codex's local app-server protocol."""
import json
import math
import os
import selectors
import subprocess
import time
from .process import ProcessFailure, _stop

class QuotaUnavailable(ProcessFailure):
    pass

def weekly_left(result, now=None):
    now = time.time() if now is None else now
    buckets = result.get("rateLimitsByLimitId")
    bucket = buckets.get("codex") if isinstance(buckets, dict) else None
    if bucket is None and not buckets:
        bucket = result.get("rateLimits")
    if not isinstance(bucket, dict) or bucket.get("limitId") not in (None, "codex"):
        raise QuotaUnavailable("Codex weekly quota bucket unavailable")
    windows = []
    for window in (bucket.get("primary"), bucket.get("secondary")):
        if not isinstance(window, dict) or window.get("windowDurationMins") != 10080:
            continue
        used, reset = window.get("usedPercent"), window.get("resetsAt")
        if (isinstance(used, (int, float)) and not isinstance(used, bool) and
            math.isfinite(used) and 0 <= used <= 100 and isinstance(reset, (int, float)) and reset > now):
            windows.append(100 - used)
    if not windows:
        raise QuotaUnavailable("No valid, unexpired seven-day Codex quota window")
    return min(windows)

def read_live_weekly(timeout=12):
    """Read quota without inference. No cached-log fallback; fail if transport fails."""
    deadline = time.monotonic() + timeout
    try:
        proc = subprocess.Popen(["codex", "app-server", "--listen", "stdio://"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        raise QuotaUnavailable("Cannot launch Codex quota reader") from exc
    selector = selectors.DefaultSelector()
    buf = b""
    try:
        selector.register(proc.stdout, selectors.EVENT_READ)
        def request(message, request_id=None):
            nonlocal buf
            proc.stdin.write((json.dumps(message)+"\n").encode())
            proc.stdin.flush()
            if request_id is None:
                return
            while time.monotonic()<deadline:
                while b"\n" in buf:
                    line,buf=buf.split(b"\n",1)
                    try:
                        item=json.loads(line)
                    except ValueError:
                        continue
                    if item.get("id")==request_id:
                        if "error" in item or not isinstance(item.get("result"),dict):
                            raise QuotaUnavailable("Codex app-server quota request failed")
                        return item["result"]
                if not selector.select(max(0,deadline-time.monotonic())):
                    break
                chunk=os.read(proc.stdout.fileno(),65536)
                if not chunk:
                    break
                buf+=chunk
                if len(buf)>1000000:
                    raise QuotaUnavailable("Unexpectedly large quota protocol response")
            raise QuotaUnavailable("Codex quota response unavailable or timed out")
        request({"jsonrpc":"2.0","id":1,"method":"initialize",
                 "params":{"clientInfo":{"name":"sleepycrew","version":"0.1.1"}}},1)
        request({"jsonrpc":"2.0","method":"initialized","params":{}})
        result=request({"jsonrpc":"2.0","id":2,"method":"account/rateLimits/read","params":{}},2)
        return weekly_left(result)
    except (OSError, ValueError, TypeError) as exc:
        raise QuotaUnavailable("Codex quota reader failed; no coding allowed") from exc
    finally:
        selector.close()
        _stop(proc)
        for stream in (proc.stdin,proc.stdout):
            stream.close()

def enforce_weekly(left, reserve, buffer):
    if not (0 <= reserve <= 100 and 0 <= buffer <= 100-reserve):
        raise ValueError("Invalid reserve and safety buffer")
    if left <= reserve+buffer:
        raise QuotaUnavailable(f"Weekly quota {left:g}% remaining; stop threshold {reserve+buffer:g}% (reserve {reserve:g}%)")
    return left
