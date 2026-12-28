"""Building, writing and indexing run records."""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import subprocess
from pathlib import Path

from runner import SCHEMA_VERSION, SUPPORTED_SCHEMA_VERSIONS
from runner import configcapture, dockerinfo, gateways


def code_provenance() -> tuple[str | None, bool | None]:
    """The commit this record was produced from, and whether the tree was clean.

    A row is only comparable with another row if a reader can tell which code
    produced it, so the commit id goes in the record. Uncommitted changes are
    reported as such: a commit id that does not describe the code that ran is
    worse than no id at all. Paths the runner itself writes are excluded, because
    results/ and dist/ change during every run and say nothing about the code.
    """
    root = Path(__file__).resolve().parent.parent
    try:
        head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                              capture_output=True, text=True, timeout=15)
        if head.returncode != 0:
            return None, None
        commit = (head.stdout or "").strip() or None
        status = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=normal",
             "--", ".", ":(exclude)results", ":(exclude)dist"],
            capture_output=True, text=True, timeout=15)
        if status.returncode != 0:
            return commit, None
        return commit, bool((status.stdout or "").strip())
    except (OSError, subprocess.SubprocessError):
        return None, None


def utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def run_id(gateway_id: str, harness_id: str, started_at: str) -> str:
    stamp = started_at.replace(":", "").replace("-", "")
    return f"{gateway_id}__{harness_id}__{stamp}"


def summarise(rows: list[dict]) -> dict:
    counts = {"pass": 0, "fail": 0, "error": 0, "skip": 0, "not-run": 0}
    for row in rows:
        counts[row["result"]] = counts.get(row["result"], 0) + 1
    executed = counts["pass"] + counts["fail"]
    return {
        "total": len(rows),
        "pass": counts["pass"],
        "fail": counts["fail"],
        "error": counts["error"],
        "skip": counts["skip"],
        "not_run": counts["not-run"],
        # A score over zero executed tests is not zero, it is unknown.
        "score": round(counts["pass"] / executed, 4) if executed else None,
        "availability_score": None,
    }


def build(
    *,
    gateway_id: str,
    harness_id: str,
    harness_name: str,
    adapter: str,
    invocation_status: str,
    harness_version: str | None,
    harness_source: str,
    rows: list[dict],
    run_status: str,
    started_at: str,
    finished_at: str,
    command: str | None,
    notes: list[str],
    blocked_reason: str | None,
    endpoint: str | None = None,
    boot_seconds: float | None = None,
    readiness_timeout: float | None = None,
    loaded_config: dict | None = None,
    control: dict | None = None,
) -> dict:
    gw = gateways.get(gateway_id)
    image = gateways.image_for(gateway_id)
    has_docker = dockerinfo.docker_available()
    digest, image_id = dockerinfo.image_digest(image) if has_docker else (None, None)
    labels = dockerinfo.image_labels(image) if (has_docker and image_id) else {}
    # A version is only recorded when the image is actually present locally. The
    # tag in the compose file is what we asked for, not what ran, so it is never
    # promoted to "version" on its own.
    version = None
    if image_id:
        version = labels.get("org.opencontainers.image.version") or (
            image.rsplit(":", 1)[-1] if ":" in image and "@" not in image else None)
    if version is None:
        notes = list(notes) + [
            f"gateway version and digest unresolved: image {image} is not present locally"]
    commit, dirty = code_provenance()
    if dirty:
        notes = list(notes) + [
            f"code provenance: {commit or 'no commit'} with uncommitted changes in the worktree, so "
            "this record does not correspond to a published commit"]
    base = (endpoint or gw["endpoint"]).rstrip("/")
    # What the gateway was actually running with, captured before the tests ran
    # (runner/configcapture.py). The policy this suite sent is in results/raw/; this
    # is the other half of the question, and without it a failed authorization row
    # cannot be told from a policy that never reached the process. A run that did
    # not capture it says so in the block and in run.notes, because a silently
    # absent block would read as "the gateway loaded nothing unusual".
    block = loaded_config if isinstance(loaded_config, dict) and loaded_config else \
        configcapture.na_block("no loaded-configuration capture was requested for this run")
    notes = list(notes) + [f"loaded configuration: {configcapture.one_line(block)}"]
    if control:
        # The block and the first note line are two independent markings, on
        # purpose: a reader who opens this file must not have to reach the notes to
        # learn that it is a control, and a script that reads only run.notes must
        # not miss it either.
        #
        # The banner comes from the control itself: a control that measures no
        # gateway says "NOT A MEASUREMENT OF ANY GATEWAY", because naming one it
        # never touched is the kind of quiet mislabel this control exists to prevent.
        # The sentence after it names the enforcement point rather than describing a
        # profile, since the two controls are enforced in different places.
        notes.insert(0, (
            gateways.control_banner(control)
            + " This run exists to show the harness can record a pass when a tool call is "
            "refused by policy. Its enforcement point is "
            + str(control.get("enforcement_point") or "an added check")
            + ", it is written under results/control/, and it is excluded from "
            "results/index.json and the page. See NOTES-positive-control.md."))
    record_body = {
        "schema_version": SCHEMA_VERSION,
        "run": {
            "id": run_id(gateway_id, harness_id, started_at),
            "started_at": started_at,
            "finished_at": finished_at,
            "run_status": run_status,
            "command": command,
            "notes": notes,
            "blocked_reason": blocked_reason,
            # Seconds from the compose call to the gateway answering, and the window
            # it was given. A boot killed at the timeout measures our patience, not
            # the gateway, so both numbers are kept.
            "boot_seconds": boot_seconds,
            "readiness_timeout_seconds": readiness_timeout,
            # Which code produced these rows. worktree_dirty true means the commit
            # id does not fully describe it, and run.notes says so as well.
            "commit": commit,
            "worktree_dirty": dirty,
        },
        "gateway": {
            "id": gateway_id,
            "name": gw["name"],
            "version": version,
            "image": image,
            "image_digest": digest,
            "endpoint": base,
            "mcp_url": f"{base}{gw['mcp_path']}",
        },
        "loaded_config": block,
        "harness": {
            "id": harness_id,
            "name": harness_name,
            "version": harness_version,
            "adapter": adapter,
            "invocation_status": invocation_status,
            "source": harness_source,
        },
        "host": dockerinfo.host_info(),
        "results": rows,
        "summary": summarise(rows),
    }
    if control:
        record_body["control"] = control
    return record_body


def write(record: dict, results_dir: Path) -> Path:
    results_dir.mkdir(parents=True, exist_ok=True)
    path = results_dir / f"{record['run']['id']}.json"
    path.write_text(json.dumps(record, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    return path


def load_all(results_dir: Path, include_examples: bool = False) -> list[dict]:
    records = []
    if not results_dir.exists():
        return records
    for path in sorted(results_dir.glob("*.json")):
        if path.name == "index.json":
            continue
        if not include_examples and "not-run" in path.name:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        # A control record is never a measurement, so it never enters the index -
        # even if one was copied into results/ by hand instead of being written to
        # results/control/. The block is the discriminator, not the file name: a
        # rename cannot turn a control into a result.
        if isinstance(data, dict) and data.get("control"):
            continue
        # Every schema version this runner can still read, not only the one it
        # writes: bumping the version must not delete last week's records from the
        # index, which is how a scorecard page silently loses rows.
        if isinstance(data, dict) and data.get("schema_version") in SUPPORTED_SCHEMA_VERSIONS:
            # Relative to the results dir's parent, so a published index does not
            # carry the absolute path of whichever machine built it.
            try:
                data["_source_path"] = str(path.relative_to(results_dir.parent))
            except ValueError:
                data["_source_path"] = path.name
            records.append(data)
    records.sort(key=lambda r: r["run"]["started_at"])
    return records


def build_index(results_dir: Path, out: Path | None = None) -> Path:
    """Write results/index.json: the single file the scorecard page reads."""
    records = load_all(results_dir, include_examples=True)
    index = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": utc_now(),
        "run_count": len(records),
        "completed_count": sum(1 for r in records if r["run"]["run_status"] == "completed"),
        "runs": records,
    }
    target = out or (results_dir / "index.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")
    return target


def latest_by_pair(records: list[dict]) -> dict[tuple[str, str], dict]:
    """Newest record per (gateway, harness). The scorecard shows one cell per pair."""
    latest: dict[tuple[str, str], dict] = {}
    for record in sorted(records, key=lambda r: r["run"]["started_at"]):
        key = (record["gateway"]["id"], record["harness"]["id"])
        latest[key] = record
    return latest
