"""JSON Lines runner for the standalone allocation algorithm.

One JSON object per line on stdin, classified by its keys:

* ``SimulationConfig`` - (re)initialises the algorithm.  Required as the
  first line when ``--config`` is not given.
* ``ElevatorState``    - updates the internal model; no output.
* ``Request``          - answered with one ``Response`` line on stdout.

Every message is validated against the contract schema; an invalid message
is reported on stderr and the runner exits with status 2 (a silent skip
would leave the caller waiting for a response).

Example::

    python -m src.algorithm --config data/example.config.json --algorithm dd <<EOF
    {"elevator_id": "E1", "time_s": 0, "floor": 0, "queue": []}
    {"request_id": "R1", "time_s": 3.1, "src": 0, "dst": 7}
    EOF
    {"request_id": "R1", "elevator_id": "E1"}
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import IO, Optional

from ..core.config import SimulationConfig
from ..core.contract import ContractError, message_kind, safe_console
from .service import ALGORITHM_NAMES, AllocatorService


def run(stdin: IO[str], stdout: IO[str], algorithm: str = "dd",
        config: Optional[SimulationConfig] = None) -> int:
    service = AllocatorService(config, algorithm) if config is not None else None
    for n, line in enumerate(stdin, start=1):
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
            if not isinstance(msg, dict):
                raise ContractError("each line must be a JSON object")
            if service is None:
                if message_kind(msg) != "SimulationConfig":
                    raise ContractError("the first message must be a SimulationConfig (or pass --config)")
                service = AllocatorService(msg, algorithm)
                continue
            out = service.handle(msg)
        except (json.JSONDecodeError, ContractError, ValueError, KeyError) as exc:
            print(f"algorithm: line {n}: {exc}", file=sys.stderr)
            return 2
        if out is not None:
            stdout.write(json.dumps(out, separators=(",", ":")) + "\n")
            stdout.flush()
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m src.algorithm",
                                 description="Contract allocation algorithm (JSON Lines on stdin/stdout)")
    ap.add_argument("--config", help="SimulationConfig JSON (otherwise the first stdin line)")
    ap.add_argument("--algorithm", default="dd", type=str.lower, choices=ALGORITHM_NAMES)
    a = ap.parse_args(argv)
    safe_console()
    try:
        cfg = SimulationConfig.load(a.config) if a.config else None
    except ContractError as exc:
        print(f"algorithm: {exc}", file=sys.stderr)
        return 2
    return run(sys.stdin, sys.stdout, a.algorithm, cfg)


if __name__ == "__main__":
    sys.exit(main())
