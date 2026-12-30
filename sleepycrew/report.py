import base64
import hashlib
import os
from datetime import datetime
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile

from .core import FULL, REVISION_STAGES, stages_for
from .workflow import load_manifest

_CSS = """
  body { margin: 1rem auto; padding: 0 1rem; max-width: 65rem;
         font: 1rem/1.5 system-ui, sans-serif; color: #1d2529; background: #fff; }
  main { overflow-wrap: anywhere; }
  h1, h2 { line-height: 1.2; }
  section { margin-top: 2rem; border-top: 1px solid #aeb8bc; }
  table { width: 100%; border-collapse: collapse; font-size: .875rem; }
  th, td { padding: .375rem; border-bottom: 1px solid #aeb8bc;
           vertical-align: top; text-align: left; }
  thead { background: #edf1f2; }
  a { color: #124c7c; }
  a:focus-visible { outline: 2px solid currentColor; outline-offset: 2px; }
  .task-text, .error { white-space: pre-wrap; }
  .error { margin: .25rem 0 0; }
"""
_CSS_HASH = base64.b64encode(hashlib.sha256(_CSS.encode()).digest()).decode("ascii")
_HEADER = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'sha256-{_CSS_HASH}'; base-uri 'none'; form-action 'none'">
<meta name="referrer" content="no-referrer">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SleepyCrew morning report</title>
<style>{_CSS}</style>
</head>
<body>
<main>
<h1>SleepyCrew morning report</h1>
"""


def _text(value):
    return escape(str(value), quote=True)


def _timestamp(value):
    if not isinstance(value, str) or len(value) <= 10:
        raise ValueError("Expected an ISO datetime")
    return datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)


def _duration(item):
    if item.get("status") not in ("complete", "failed"):
        return "Unavailable"
    try:
        elapsed = _timestamp(item.get("finished_at")) - _timestamp(item.get("started_at"))
    except (ValueError, TypeError):
        return "Unavailable"
    seconds = elapsed.total_seconds()
    return f"{seconds:g} s" if seconds >= 0 else "Unavailable"


def _artifact_link(directory, name):
    path = directory / name
    # The manifest loader validates task keys and callers supply fixed filenames.
    # Skip symlinks, including aliases to other files inside the run.
    if directory.is_symlink() or path.is_symlink() or not path.is_file():
        return ""
    return f'<a href="./{_text(directory.name)}/{_text(name)}">{_text(name)}</a>'


def _task_section(run, task, workflow):
    directory = run / task["key"]
    yield "<section>"
    yield f"<h2>{_text(task['project'])}</h2>"
    yield f"<p><strong>Status</strong> {_text(task['status'])}</p>"
    if task.get("verdict"):
        yield f"<p><strong>Review verdict</strong> {_text(task['verdict'])}</p>"
    yield f'<p class="task-text">{_text(task["text"])}</p>'
    yield (
        '<table><thead><tr><th scope="col">Stage</th><th scope="col">Agent</th>'
        '<th scope="col">Status</th><th scope="col">Duration</th>'
        '<th scope="col">Artifact</th></tr></thead><tbody>'
    )
    for stage in (*stages_for(workflow), *REVISION_STAGES):
        if stage in REVISION_STAGES and stage.name not in task["stages"]:
            continue
        item = task["stages"].get(stage.name, {})
        status = _text(item.get("status", "Unavailable"))
        if item.get("error"):
            status += f'<p class="error">{_text(item["error"])}</p>'
        yield (
            f'<tr><th scope="row">{_text(stage.name)}</th>'
            f"<td>{_text(item.get('agent') or stage.agent)}</td><td>{status}</td>"
            f"<td>{_duration(item)}</td><td>{_artifact_link(directory, stage.artifact)}</td></tr>"
        )
    yield "</tbody></table>"
    links = [
        link
        for name in ("CHANGES.patch", "CHANGES.stat", "REVISED.patch", "REVISED.stat")
        if (link := _artifact_link(directory, name))
    ]
    if links:
        yield f"<p><strong>Changes</strong> {', '.join(links)}</p>"
    yield "</section>"


def write_html_report(run: Path) -> Path:
    manifest = run / "manifest.json"
    if run.is_symlink() or manifest.is_symlink() or not manifest.is_file():
        raise ValueError("HTML reports require a regular manifest in the saved run directory")
    state = load_manifest(run, for_report=True)
    parts = [_HEADER, f"<p><strong>Run</strong> {_text(run.name)}</p>"]
    if state.get("updated_at"):
        parts.append(f"<p><strong>Updated</strong> {_text(state['updated_at'])}</p>")
    for task in state["tasks"]:
        parts.extend(_task_section(run, task, state.get("workflow", FULL)))
    if not state["tasks"]:
        parts.append("<p>No tasks in this run.</p>")
    parts.append("</main>\n</body>\n</html>\n")

    report = run / "REPORT.html"
    # Use a private temporary file so concurrent reports never share a writer.
    with NamedTemporaryFile(dir=run, prefix=".REPORT.html.", delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write("\n".join(parts).encode("utf-8", errors="backslashreplace"))
            output.close()
            os.replace(temporary, report)
        finally:
            temporary.unlink(missing_ok=True)
    return report
