"""Standalone allocation algorithm speaking only ``CONTRACT.md`` messages.

Python::

    from src.algorithm import AllocatorService
    algo = AllocatorService(config_dict, "dd")
    algo.on_state({"elevator_id": "E1", "time_s": 0.0, "floor": 0, "queue": []})
    algo.on_request({"request_id": "R1", "time_s": 3.1, "src": 0, "dst": 7})
    # -> {"request_id": "R1", "elevator_id": "E1"}

Command line (JSON Lines on stdin/stdout)::

    python -m src.algorithm --config data/example.config.json --algorithm dd
"""
from .service import ALGORITHM_NAMES, AllocatorService

__all__ = ["ALGORITHM_NAMES", "AllocatorService"]
