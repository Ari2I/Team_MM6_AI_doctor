"""Download a bounded set of public guidelines, never request-specific data."""

from hashlib import sha256
import json
import re
from time import monotonic, sleep
import httpx
from llm_rag.ml2.official import _get
from .application import catalog

DEFAULT_SCOPE = "25,169,295,306,309,313,359,655,708,891"


def scope(cfg):
    ids = sorted(set(x.strip() for x in (cfg.get("RAG_CLINICAL_IDS") or DEFAULT_SCOPE).split(",")))
    if not all(re.fullmatch(r"[0-9]+", x) for x in ids):
        raise ValueError("Invalid RAG_CLINICAL_IDS")
    return ids


def fetch(operation, **params):
    for attempt in range(3):
        try:
            return _get(operation, deadline=monotonic() + 90, **params)
        except (httpx.HTTPError, OSError, TimeoutError):
            if attempt == 2:
                raise
            sleep(2**attempt)


def download(folder, ids):
    rows = fetch("GetJsonClinrecs")
    manifest = []
    for number in ids:
        matches = [r for r in rows if str(r["code"]) == number]
        active = [r for r in matches if r["status"] == 0 and r["apply_status"] == "Применяется"]
        if not matches or len(active) > 1:
            raise ValueError(f"Missing or ambiguous guideline {number}")
        if not active:
            continue
        row = active[0]
        key = row["id"]
        if not re.fullmatch(number + r"_[0-9]+", key):
            raise ValueError("Invalid edition id")
        data = fetch("GetClinrec", id=key)
        if any(data[k] != row[k] for k in ("id", "name", "status", "apply_status")):
            raise ValueError(f"Inconsistent passport {key}")
        if int(data["adult"]) + 2 * int(data["child"]) != row["age"]:
            raise ValueError(f"Inconsistent population {key}")
        raw = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
        (folder / (key + ".raw.json")).write_bytes(raw)
        manifest.append(dict(edition=key, source_sha256=sha256(raw).hexdigest()))
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return catalog(folder)
