"""Shared class contract (``CONTRACT.md``): schema validation + CSV formats.

This module is the *only* place that knows the wire formats.  The request
generator, the allocation algorithm and the simulator each depend on it, and
on nothing of each other.

* :func:`validate` checks any ``$defs`` message (``Request``, ``Response``,
  ``ElevatorState``, ...) against ``docs/elevator-contract.schema.json``.
* :func:`read_requests_csv` / :func:`write_requests_csv` - ``requests.csv``
  (Section 11): header ``request_id,time_s,src,dst``, sorted by ``time_s``.
* :func:`read_output_csv` / :func:`write_output_csv` - ``output.csv``
  (Section 12): three rows (``ASSIGN``/``PICKUP``/``DROPOFF``) per request.
"""
from __future__ import annotations

import csv
import io
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import IO, Any, Iterable, Mapping

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "docs" / "elevator-contract.schema.json"

REQUESTS_HEADER = ("request_id", "time_s", "src", "dst")
OUTPUT_HEADER = ("request_id", "time_s", "src", "dst", "elevator_id", "event", "floor")
EVENTS = ("ASSIGN", "PICKUP", "DROPOFF")
_EVENT_ORDER = {e: i for i, e in enumerate(EVENTS)}


def safe_console() -> None:
    """Let CLIs print non-ASCII paths (e.g. a Hebrew user folder) on consoles
    whose code page cannot encode them, instead of crashing after the work."""
    import sys

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass


class ContractError(ValueError):
    """A message, file or configuration violates ``CONTRACT.md``."""


# ------------------------------------------------------------------ schema
@lru_cache(maxsize=1)
def schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def _validator(definition: str):
    from jsonschema import Draft202012Validator

    s = schema()
    if definition not in s["$defs"]:
        raise KeyError(f"unknown contract definition '{definition}'")
    return Draft202012Validator({"$schema": s["$schema"], "$ref": f"#/$defs/{definition}", "$defs": s["$defs"]})


def schema_errors(obj: Any, definition: str = "SimulationConfig") -> list[str]:
    """Every schema violation of ``obj`` as ``"<json path>: <message>"`` (empty = valid)."""
    out = []
    for err in sorted(_validator(definition).iter_errors(obj), key=lambda e: list(e.absolute_path)):
        path = "$" + "".join(f"[{p!r}]" if isinstance(p, int) else f".{p}" for p in err.absolute_path)
        out.append(f"{path}: {err.message}")
    return out


def validate(obj: Any, definition: str) -> Any:
    """Raise :class:`ContractError` unless ``obj`` matches ``$defs/<definition>``."""
    errors = schema_errors(obj, definition)
    if errors:
        raise ContractError(f"invalid {definition}: " + "; ".join(errors[:5]))
    return obj


def message_kind(obj: Mapping) -> str:
    """Classify a JSON message by its required keys (used by the JSONL runner)."""
    if "building" in obj and "seed" in obj:
        return "SimulationConfig"
    if "queue" in obj and "elevator_id" in obj:
        return "ElevatorState"
    if "request_id" in obj and "elevator_id" in obj:
        return "Response"
    if "request_id" in obj:
        return "Request"
    raise ContractError(f"unrecognised message with keys {sorted(obj)}")


# ---------------------------------------------------------------- helpers
def natural_key(rid: str) -> tuple:
    """``R2`` sorts before ``R10``; breaks ties between ``output.csv`` rows
    (whose order the contract leaves open)."""
    return tuple(int(t) if t.isdigit() else t for t in re.split(r"(\d+)", rid))


def fmt_time(t: float) -> str:
    return f"{t:.2f}"


def _int(value: str, column: str, line: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ContractError(f"line {line}: column '{column}' must be an integer, got {value!r}") from None


def _float(value: str, column: str, line: int) -> float:
    try:
        x = float(value)
    except (TypeError, ValueError):
        raise ContractError(f"line {line}: column '{column}' must be a number, got {value!r}") from None
    if x != x or x in (float("inf"), float("-inf")):
        raise ContractError(f"line {line}: column '{column}' must be finite")
    return x


def _reader(fh: IO[str], header: tuple[str, ...], name: str) -> csv.reader:
    r = csv.reader(fh)
    first = next(r, None)
    if first is None:
        raise ContractError(f"{name}: empty file (header '{','.join(header)}' required)")
    if first and first[0].startswith("﻿"):
        first[0] = first[0][1:]
    if tuple(first) != header:
        raise ContractError(f"{name}: header must be exactly '{','.join(header)}', got '{','.join(first)}'")
    return r


# ------------------------------------------------------------ requests.csv
def parse_requests_csv(text: str, name: str = "requests.csv") -> list[dict]:
    """Parse and validate ``requests.csv`` content into ``Request`` dicts.

    Checks: exact header, column count, types (schema ``RequestsCsvRow``),
    unique ``request_id`` and ascending ``time_s``.  Semantic rule 6
    (``src != dst``, served floors) needs the building, see
    :meth:`SimulationConfig.check_request`.
    """
    rows: list[dict] = []
    seen: set[str] = set()
    last_t = float("-inf")
    for i, rec in enumerate(_reader(io.StringIO(text), REQUESTS_HEADER, name), start=2):
        if not rec or rec == [""]:
            continue
        if len(rec) != len(REQUESTS_HEADER):
            raise ContractError(f"{name} line {i}: expected {len(REQUESTS_HEADER)} columns, got {len(rec)}")
        row = {"request_id": rec[0], "time_s": _float(rec[1], "time_s", i),
               "src": _int(rec[2], "src", i), "dst": _int(rec[3], "dst", i)}
        errs = schema_errors(row, "RequestsCsvRow")
        if errs:
            raise ContractError(f"{name} line {i}: " + "; ".join(errs))
        if row["request_id"] in seen:
            raise ContractError(f"{name} line {i}: duplicate request_id '{row['request_id']}'")
        if row["time_s"] < last_t:
            raise ContractError(f"{name} line {i}: rows must be sorted by time_s ascending")
        seen.add(row["request_id"])
        last_t = row["time_s"]
        rows.append(row)
    return rows


def read_requests_csv(path: str | Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        raise ContractError(f"requests file not found: {path}")
    return parse_requests_csv(path.read_text(encoding="utf-8"), path.name)


def sort_requests(rows: Iterable[Mapping]) -> list[dict]:
    """Contract order (Section 11): ``time_s`` ascending, then ``request_id``
    as a plain string - exactly what any reader's ``sorted()`` expects."""
    return sorted((dict(r) for r in rows), key=lambda r: (r["time_s"], r["request_id"]))


def requests_csv(rows: Iterable[Mapping]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(REQUESTS_HEADER)
    for r in sort_requests(rows):
        validate({k: r[k] for k in REQUESTS_HEADER}, "RequestsCsvRow")
        w.writerow([r["request_id"], fmt_time(r["time_s"]), r["src"], r["dst"]])
    return buf.getvalue()


def write_requests_csv(rows: Iterable[Mapping], path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(requests_csv(rows), encoding="utf-8", newline="")
    return path


# -------------------------------------------------------------- output.csv
def sort_output(rows: Iterable[Mapping]) -> list[dict]:
    """Chronological; at equal times ``ASSIGN`` < ``PICKUP`` < ``DROPOFF``."""
    return sorted((dict(r) for r in rows),
                  key=lambda r: (r["time_s"], _EVENT_ORDER[r["event"]], natural_key(r["request_id"])))


def output_csv(rows: Iterable[Mapping]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(OUTPUT_HEADER)
    for r in sort_output(rows):
        validate({k: r[k] for k in OUTPUT_HEADER}, "OutputCsvRow")
        w.writerow([r["request_id"], fmt_time(r["time_s"]), r["src"], r["dst"], r["elevator_id"],
                    r["event"], r["floor"]])
    return buf.getvalue()


def write_output_csv(rows: Iterable[Mapping], path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(output_csv(rows), encoding="utf-8", newline="")
    return path


def parse_output_csv(text: str, name: str = "output.csv") -> list[dict]:
    rows = []
    for i, rec in enumerate(_reader(io.StringIO(text), OUTPUT_HEADER, name), start=2):
        if not rec or rec == [""]:
            continue
        if len(rec) != len(OUTPUT_HEADER):
            raise ContractError(f"{name} line {i}: expected {len(OUTPUT_HEADER)} columns, got {len(rec)}")
        row = {"request_id": rec[0], "time_s": _float(rec[1], "time_s", i), "src": _int(rec[2], "src", i),
               "dst": _int(rec[3], "dst", i), "elevator_id": rec[4], "event": rec[5],
               "floor": _int(rec[6], "floor", i)}
        errs = schema_errors(row, "OutputCsvRow")
        if errs:
            raise ContractError(f"{name} line {i}: " + "; ".join(errs))
        rows.append(row)
    return rows


def read_output_csv(path: str | Path) -> list[dict]:
    path = Path(path)
    return parse_output_csv(path.read_text(encoding="utf-8"), path.name)


def check_output_consistency(rows: Iterable[Mapping]) -> dict[str, dict[str, dict]]:
    """Section 12 invariants; returns ``{request_id: {event: row}}``.

    Exactly one ASSIGN, PICKUP and DROPOFF per request, all naming the same
    elevator and the same ``src``/``dst``; ASSIGN and PICKUP at ``src``,
    DROPOFF at ``dst``; ``ASSIGN <= PICKUP <= DROPOFF``.
    """
    by_req: dict[str, dict[str, dict]] = {}
    for r in rows:
        ev = by_req.setdefault(r["request_id"], {})
        if r["event"] in ev:
            raise ContractError(f"request {r['request_id']}: duplicate {r['event']} row")
        ev[r["event"]] = dict(r)
    for rid, ev in by_req.items():
        if set(ev) != set(EVENTS):
            raise ContractError(f"request {rid}: expected rows {EVENTS}, got {sorted(ev)}")
        a, p, d = ev["ASSIGN"], ev["PICKUP"], ev["DROPOFF"]
        if len({a["elevator_id"], p["elevator_id"], d["elevator_id"]}) != 1:
            raise ContractError(f"request {rid}: rows name different elevators")
        if len({(x["src"], x["dst"]) for x in (a, p, d)}) != 1:
            raise ContractError(f"request {rid}: rows disagree on src/dst")
        if a["floor"] != a["src"] or p["floor"] != p["src"] or d["floor"] != d["dst"]:
            raise ContractError(f"request {rid}: ASSIGN/PICKUP must be at src and DROPOFF at dst")
        if not (a["time_s"] <= p["time_s"] <= d["time_s"]):
            raise ContractError(f"request {rid}: times must satisfy ASSIGN <= PICKUP <= DROPOFF")
    return by_req
