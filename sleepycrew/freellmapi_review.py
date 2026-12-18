"""Opt-in, project-scoped reviewer using the local FreeLLMAPI Kilo free route."""
import json
import os
from pathlib import Path
import sqlite3
from contextlib import closing
import sys
import urllib.request

MODEL = "kilo-auto"
SERVED_MODEL = "kilo-auto/free"
BASE_URL = "http://127.0.0.1:31415/v1/chat/completions"
KEY_ENV = "SLEEPYCREW_GATEWAY_KEY"


def gateway_key():
    from .process import ProcessFailure
    # Never print the credential or write it to the run/configuration files.
    db = Path.home()/"Library/Application Support/FreeLLMAPI/freeapi.db"
    try:
        with closing(sqlite3.connect(db.as_uri()+"?mode=ro", uri=True, timeout=3)) as conn:
            row = conn.execute("SELECT value FROM settings WHERE key='unified_api_key'").fetchone()
        key = row[0] if row else None
        if isinstance(key,str) and key.startswith('"'):
            key = json.loads(key)
        if not isinstance(key,str) or not key or '\n' in key or '\r' in key:
            raise ValueError("Missing local gateway key")
        return key
    except (sqlite3.Error, ValueError, TypeError, OSError):
        raise ProcessFailure("Local FreeLLMAPI credential unavailable; review deferred") from None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_review(prompt,key,opener=None):
    opener=opener or urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    body={"model":MODEL,"messages":[{"role":"system","content":"Review only the supplied patch. The first line must be exactly APPROVE, CHANGES_REQUIRED, or BLOCKED with no punctuation. Put findings on later lines. Do not call tools."},{"role":"user","content":prompt}],"max_tokens":2048,"stream":False}
    request=urllib.request.Request(BASE_URL,data=json.dumps(body).encode(),headers={"Content-Type":"application/json","Authorization":"Bearer "+key,"User-Agent":"SleepyCrew-review"})
    with opener.open(request,timeout=60) as response:
        payload=json.loads(response.read(500001))
    if payload.get("model") != SERVED_MODEL:
        raise ValueError("Unexpected served model; review deferred")
    text=payload["choices"][0]["message"]["content"]
    if not isinstance(text,str) or not text.strip() or text.strip().splitlines()[0] not in ("APPROVE","CHANGES_REQUIRED","BLOCKED"):
        raise ValueError("Invalid review verdict")
    return text.strip().replace(key,"[REDACTED]")


def review(prompt,cwd,timeout,monitor=None):
    from .process import ProcessFailure,run_command
    key=gateway_key()
    # One bounded HTTP request in a disposable child process. No model tools,
    # no prompt in process arguments, no user provider/plugin configuration.
    env={k:v for k,v in os.environ.items() if k in ("PATH","LANG","LC_ALL","TMPDIR")}
    env[KEY_ENV]=key
    try:
        result=run_command([sys.executable,str(Path(__file__).resolve())],prompt,cwd,timeout,env=env,monitor=monitor,poll_interval=2)
        return result.replace(key,"[REDACTED]")
    except ProcessFailure:
        raise ProcessFailure("FreeLLMAPI Kilo review failed or returned an invalid verdict; patch retained") from None


if __name__=="__main__":
    try:
        print(request_review(sys.stdin.read(),os.environ[KEY_ENV]))
    except Exception:
        # Never log API payloads or upstream error bodies that might echo secrets.
        print("FreeLLMAPI review failed",file=sys.stderr)
        raise SystemExit(1)
