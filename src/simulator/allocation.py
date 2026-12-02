"""How the simulator reaches an allocation algorithm through the contract.

Before each ``Request`` the simulator (acting as the edge device) reports an
``ElevatorState`` for every car, then sends the ``Request`` and waits for the
``Response`` (``CONTRACT.md`` Section 1).  Two transports:

* :class:`InProcessClient` - a contract algorithm object with ``handle()``
  (e.g. :class:`src.algorithm.AllocatorService`), no serialisation;
* :class:`SubprocessClient` - any program speaking JSON Lines on
  stdin/stdout (e.g. ``python -m src.algorithm``, or another team's
  allocator).  The ``SimulationConfig`` is sent as the first line.

Every ``Response`` is validated against the schema and rule 8 before use.
"""
from __future__ import annotations

import json
import queue
import shlex
import subprocess
import sys
import threading
import time
from typing import Mapping, Optional, Sequence

from ..core.config import SimulationConfig
from ..core.contract import ContractError
from ..core.esp32_bridge import BridgeError, HardwareBridge
from ..core.models import AllocationResult, CallRequest


def _split_command(command: str) -> list[str]:
    """Split a command line; on Windows keep backslashes and drop the quotes
    around tokens such as ``"C:\\Program Files\\Python\\python.exe"``."""
    if sys.platform != "win32":
        return shlex.split(command)
    out = []
    for tok in shlex.split(command, posix=False):
        if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in "\"'":
            tok = tok[1:-1]
        out.append(tok)
    return out


class InProcessClient:
    name = "LOCAL"

    def __init__(self, algorithm) -> None:
        self.algorithm = algorithm

    def send(self, message: Mapping) -> None:
        self.algorithm.handle(dict(message))

    def request(self, message: Mapping) -> dict:
        resp = self.algorithm.handle(dict(message))
        if resp is None:
            raise ContractError("algorithm returned no Response")
        return resp

    @property
    def costs(self) -> list[float]:
        return list(getattr(self.algorithm, "last_costs", []))

    def close(self) -> None:
        pass


class SubprocessClient:
    """JSON Lines allocator in a child process."""

    name = "EXTERNAL"

    def __init__(self, command: str | Sequence[str], config: SimulationConfig, timeout_sec: float = 10.0) -> None:
        argv = _split_command(command) if isinstance(command, str) else list(command)
        if argv and argv[0] in ("python", "python3", "py"):
            argv[0] = sys.executable            # the interpreter running the simulator
        self.timeout = timeout_sec
        try:
            self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1)
        except OSError as exc:
            raise BridgeError(f"cannot start allocator {argv!r}: {exc}") from exc
        self._lines: "queue.Queue[Optional[str]]" = queue.Queue()
        self._stderr: list[str] = []
        threading.Thread(target=self._pump, args=(self.proc.stdout, self._lines), daemon=True).start()
        threading.Thread(target=self._drain_err, daemon=True).start()
        self.send(config.to_dict())

    @staticmethod
    def _pump(stream, q) -> None:
        for line in stream:
            q.put(line)
        q.put(None)

    def _drain_err(self) -> None:
        for line in self.proc.stderr:
            self._stderr.append(line.rstrip())

    def send(self, message: Mapping) -> None:
        try:
            self.proc.stdin.write(json.dumps(message, separators=(",", ":")) + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise BridgeError(f"allocator process exited: {self._why()}") from exc

    def request(self, message: Mapping) -> dict:
        self.send(message)
        try:
            line = self._lines.get(timeout=self.timeout)
        except queue.Empty:
            raise BridgeError(f"allocator gave no Response within {self.timeout}s") from None
        if line is None:
            raise BridgeError(f"allocator process exited: {self._why()}")
        try:
            return json.loads(line)
        except json.JSONDecodeError as exc:
            raise ContractError(f"allocator wrote invalid JSON: {line.strip()[:200]}") from exc

    def _why(self) -> str:
        time.sleep(0.05)
        return "; ".join(self._stderr[-3:]) or f"exit code {self.proc.poll()}"

    costs: list[float] = []

    def close(self) -> None:
        if self.proc.poll() is None:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=5)
            except Exception:
                self.proc.kill()


class ContractBridge(HardwareBridge):
    """Allocation through contract messages (``ElevatorState`` + ``Request``
    -> ``Response``).  ``allocate`` receives contract ``ElevatorState`` dicts."""

    contract_states = True

    def __init__(self, client, config: SimulationConfig) -> None:
        self.client = client
        self.config = config
        self.name = client.name
        self._index = {e.id: i for i, e in enumerate(config.elevators)}

    def allocate(self, request: CallRequest, states: Sequence[dict]) -> AllocationResult:
        t0 = time.perf_counter()
        for s in states:
            self.client.send(s)
        req = request.to_contract()
        resp = self.client.request(req)
        self.config.check_response(req, resp)                        # schema + rule 8
        return AllocationResult(self._index[resp["elevator_id"]], (time.perf_counter() - t0) * 1000.0,
                                self.name, self.client.costs)

    def close(self) -> None:
        self.client.close()
