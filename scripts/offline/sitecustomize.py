"""Apply the offline checks at startup, including in Python child processes."""

import os
import socket
import sys

DNS_EVENTS = {
    "socket.getaddrinfo",
    "socket.gethostbyaddr",
    "socket.gethostbyname",
    "socket.gethostbyname_ex",
    "socket.getnameinfo",
}
PROCESS_EVENTS = {"subprocess.Popen", "os.exec", "os.posix_spawn", "os.system"}
SMOKE = os.environ.get("SLEEPYCREW_SMOKE") == "1"


def reject_network(event, args):
    if event in DNS_EVENTS or (event == "socket.__new__" and args[1] != socket.AF_UNIX):
        raise RuntimeError(f"Network access blocked in offline verification ({event})")
    if SMOKE and event in PROCESS_EVENTS:
        raise RuntimeError(f"Subprocess launches blocked in smoke test ({event})")


sys.addaudithook(reject_network)
