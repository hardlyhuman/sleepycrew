"""Offline checks for the evidence register at the end of a research brief."""

import json
import re
from urllib.parse import urlsplit

MAX_RESEARCH_CHARS = 30_000
REGISTER_HEADING = "## Evidence register"
STATUSES = ("verified", "unverified", "unsupported")
FIELDS = {"id", "claim", "urls", "evidence_type", "uncertainty", "verification_status"}
CLAIM_ID = r"C[1-9][0-9]*"
FINDING = re.compile(rf"- \[({CLAIM_ID})\] \*\*(Verified|Unverified|Unsupported)\*\* (.+)")
HEADING = re.compile(r"#{1,6} \S.*")
DNS_LABEL = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")
AUTHORITY = re.compile(r"(?:[a-zA-Z0-9.-]+|\[[0-9a-fA-F:.]+\])(?::[0-9]+)?")
URL_CHARS = re.compile(r"[a-zA-Z0-9:/?#\[\]@!$&'()*+,;=._~%\-]+")
URL_PART = re.compile(r"[a-zA-Z0-9/?:@!$&'()*+,;=._~%\-]*")


def _is_source_url(value):
    if (
        not isinstance(value, str)
        or not URL_CHARS.fullmatch(value)
        or re.search(r"%(?![0-9a-fA-F]{2})", value)
    ):
        return False
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        return False
    if url.scheme not in ("http", "https") or not AUTHORITY.fullmatch(url.netloc) or port == 0:
        return False
    if not all(URL_PART.fullmatch(part) for part in (url.path, url.query, url.fragment)):
        return False
    if url.netloc.startswith("["):
        # urlsplit checks the syntax of bracketed IPv6 addresses.
        return True
    host = url.hostname.removesuffix(".")
    return len(host) <= 253 and all(DNS_LABEL.fullmatch(label) for label in host.split("."))


def _unique_fields(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("JSON objects must not repeat fields")
        obj[key] = value
    return obj


def validate_research(brief):
    """Return claim IDs grouped by status, or raise ValueError with a location and fix."""
    if len(brief) > MAX_RESEARCH_CHARS:
        raise ValueError(
            f"Research brief exceeds {MAX_RESEARCH_CHARS:,} characters. Shorten it and keep the full register."
        )
    body, heading, footer = brief.replace("\r\n", "\n").partition("\n" + REGISTER_HEADING + "\n")
    if not heading:
        raise ValueError(f"Research brief needs a final '{REGISTER_HEADING}' section.")
    opening, _, content = footer.lstrip("\n").partition("\n")
    payload, closing, tail = content.partition("\n```")
    if opening != "```json" or not closing or (tail and not tail.startswith("\n")) or tail.strip():
        raise ValueError("End the evidence register with one complete ```json fenced block.")
    try:
        entries = json.loads(payload, object_pairs_hook=_unique_fields)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Invalid register JSON on line {exc.lineno}, column {exc.colno}. {exc.msg}."
        ) from exc
    except RecursionError as exc:
        raise ValueError("Register JSON must be a flat array of claim objects with URL lists.") from exc
    if not isinstance(entries, list) or not entries:
        raise ValueError("The evidence register must be a nonempty JSON array of claim objects.")

    claims = {}
    by_status = {status: [] for status in STATUSES}
    for index, entry in enumerate(entries, 1):
        location = f"Evidence register entry {index}"
        if not isinstance(entry, dict):
            raise ValueError(f"{location} must be an object.")
        missing = FIELDS - entry.keys()
        if missing:
            raise ValueError(f"{location} is missing {', '.join(sorted(missing))}.")
        if entry.keys() - FIELDS:
            raise ValueError(f"{location} contains unknown fields. Use {', '.join(sorted(FIELDS))}.")
        claim_id = entry["id"]
        if not isinstance(claim_id, str) or not re.fullmatch(CLAIM_ID, claim_id):
            raise ValueError(f"{location} needs an ID like C1.")
        if claim_id in claims:
            raise ValueError(f"{location} repeats claim ID {claim_id}. Give each claim a unique ID.")
        for field in ("claim", "evidence_type", "uncertainty"):
            value = entry[field]
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{location} ({claim_id}) needs nonblank text for {field}.")
        urls = entry["urls"]
        if not isinstance(urls, list):
            raise ValueError(f"{location} ({claim_id}) needs a urls array.")
        for position, url in enumerate(urls, 1):
            if not _is_source_url(url):
                raise ValueError(
                    f"{location} ({claim_id}) URL {position} must be an absolute HTTP(S) URL without credentials."
                )
        status = entry["verification_status"]
        no_evidence = entry["evidence_type"].strip().lower() == "none"
        if status not in STATUSES:
            raise ValueError(f"{location} ({claim_id}) needs verification_status from {', '.join(STATUSES)}.")
        if status == "unsupported" and (urls or not no_evidence):
            raise ValueError(
                f"{location} ({claim_id}) is unsupported and needs empty urls and evidence_type set to 'none'."
            )
        if status != "unsupported" and (not urls or no_evidence):
            raise ValueError(
                f"{location} ({claim_id}) needs source URLs and an evidence type, or the unsupported status."
            )
        claims[claim_id] = (status, entry["claim"])
        by_status[status].append(claim_id)

    referenced = set()
    for number, line in enumerate(body.splitlines(), 1):
        line = line.rstrip()
        if not line or HEADING.fullmatch(line):
            continue
        match = FINDING.fullmatch(line)
        if not match:
            raise ValueError(
                f"Research brief line {number} needs a claim bullet such as '- [C1] **Verified** Claim text'."
            )
        claim_id, label, claim = match.groups()
        if claim_id not in claims:
            raise ValueError(f"Research brief line {number} references unknown claim {claim_id}.")
        status, registered_claim = claims[claim_id]
        if label.lower() != status or claim != registered_claim:
            raise ValueError(
                f"Research brief line {number} must match the register's status and claim text for {claim_id}."
            )
        referenced.add(claim_id)
    for claim_id in claims:
        if claim_id not in referenced:
            raise ValueError(f"Research brief needs a finding for registered claim {claim_id}.")
    return by_status


def simulated_brief(claim):
    """Generate an explicitly unsupported example without inventing citations."""
    entry = dict(
        id="C1",
        claim=claim,
        urls=[],
        evidence_type="none",
        uncertainty="Synthetic fixture only",
        verification_status="unsupported",
    )
    return f"- [C1] **Unsupported** {claim}\n\n{REGISTER_HEADING}\n\n```json\n{json.dumps([entry])}\n```"
