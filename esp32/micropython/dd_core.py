"""Portable Destination-Dispatch (DD) core.

This single module is the *source of truth* for

1. the **routing rule** every collective elevator follows at run time
   (``next_stop`` + ``service_stop``), and
2. the **allocation heuristic** (``simulate`` -> ``marginal_cost`` ->
   ``choose_elevator``) that predicts how a car would execute its route.

Because the estimator replays exactly the same routing rule the simulator
executes, the predicted costs are consistent with what really happens.

PORTABILITY CONTRACT
--------------------
The file is copied byte-for-byte to ``esp32/micropython/dd_core.py`` and
ported 1:1 to ``esp32/arduino/esp32_allocator/dd_core.h``.  Therefore it must
stay MicroPython compatible:

* no ``typing``, ``dataclasses``, ``enum``, f-string ``=`` specifiers, or
  third-party imports;
* only plain ``dict`` / ``list`` / ``float`` / ``int`` data.

``tests/test_firmware_parity.py`` fails if the copies drift apart.

DATA SHAPES (all JSON-serialisable)
-----------------------------------
elevator state::

    {"id": 0, "pos": 3.0, "dir": 1, "moving": False, "v": 0.0, "busy": 1.5,
     "cap": 12, "riders": [7, 9], "waiting": [[5, 0], [5, 11]],
     "phys": {...}}

    dir     -1 down, 0 idle, +1 up
    v       current speed (floors/s, >= 0) while moving
    busy    seconds before the car can start its next move (door cycle)
    riders  target floors of passengers already on board
    waiting [src, target] of passengers assigned but not yet picked up,
            in assignment order
    phys    optional per-car physics, overrides ``params``

physics (``params`` or ``car["phys"]``), CONTRACT.md Section 7::

    {"vmax": 1.0, "acc": 0.5, "door_open": 2.0, "door_close": 2.0,
     "board": 1.0}

    vmax/acc   max speed (floors/s); constant acceleration = deceleration
    board      expected boarding (= alighting) time of one passenger

Timing follows ``output.csv``: a passenger is picked up / dropped off the
moment the doors have finished opening at ``src`` / ``dst``.
"""

EPS = 1e-6
BIG = 1e12          # "infinite" cost that still serialises to JSON
MAX_ITERS = 1000    # safety guard for the route replay loop
NEW_ID = -1         # rider id used for the hypothetical new request


def sgn(x):
    if x > EPS:
        return 1
    if x < -EPS:
        return -1
    return 0


def _ahead(f, pos, d, include_here):
    """True if floor ``f`` lies strictly ahead of ``pos`` in direction ``d``
    (or exactly at ``pos`` when ``include_here``)."""
    delta = (f - pos) * d
    if delta > EPS:
        return True
    return include_here and abs(f - pos) <= EPS


def _pdir(w):
    """Travel direction of a waiting passenger ``[src, target, ...]``."""
    return sgn(w[1] - w[0])


# ---------------------------------------------------------------------------
# Routing rule (selective-collective with destination knowledge)
# ---------------------------------------------------------------------------
def _scan(pos, d, include_here, riders, waiting, load, cap):
    """Look for the next stop in direction ``d``.

    Priority:
      1. nearest rider drop-off ahead, or nearest pickup ahead whose
         passenger also travels in ``d`` (only if the car has free space);
      2. otherwise the *farthest* pickup ahead travelling against ``d``
         (the turnaround point of the sweep).
    Returns ``(floor, d)`` or ``None``.
    """
    best = None
    best_dist = 0.0
    for r in riders:
        if _ahead(r[0], pos, d, include_here):
            dist = abs(r[0] - pos)
            if best is None or dist < best_dist - EPS:
                best, best_dist = r[0], dist
    has_space = load < cap
    if has_space:
        for w in waiting:
            if _pdir(w) == d and _ahead(w[0], pos, d, include_here):
                dist = abs(w[0] - pos)
                if best is None or dist < best_dist - EPS:
                    best, best_dist = w[0], dist
    if best is not None:
        return (best, d)
    if has_space:
        far = None
        far_dist = 0.0
        for w in waiting:
            if _pdir(w) == -d and _ahead(w[0], pos, d, include_here):
                dist = abs(w[0] - pos)
                if far is None or dist > far_dist + EPS:
                    far, far_dist = w[0], dist
        if far is not None:
            return (far, d)
    return None


def next_stop(pos, d, moving, riders, waiting, load, cap):
    """Decide where a collective car goes next.

    ``riders``  list of ``[target, rid]``
    ``waiting`` list of ``[src, target, rid]``
    Returns ``(floor, travel_direction)`` or ``None`` when there is no work.
    A moving car never considers its current position (it cannot stop
    instantly) and never reverses before stopping.
    """
    if not riders and not waiting:
        return None
    here_ok = not moving
    if d == 0:
        if here_ok:
            for w in waiting:
                if abs(w[0] - pos) <= EPS:
                    return (w[0], 0)
        best = None
        best_dist = 0.0
        for r in riders:
            dist = abs(r[0] - pos)
            if best is None or dist < best_dist - EPS or (abs(dist - best_dist) <= EPS and r[0] < best):
                best, best_dist = r[0], dist
        for w in waiting:
            dist = abs(w[0] - pos)
            if best is None or dist < best_dist - EPS or (abs(dist - best_dist) <= EPS and w[0] < best):
                best, best_dist = w[0], dist
        d = sgn(best - pos)
        if d == 0:
            d = 1
    res = _scan(pos, d, here_ok, riders, waiting, load, cap)
    if res is not None:
        return res
    return _scan(pos, -d, True, riders, waiting, load, cap)


def service_stop(f, d, riders, waiting, load, cap):
    """Decide what happens when the doors open at floor ``f``.

    Returns ``(alight_ids, board_ids, new_direction)``.
    Passengers board only if they travel in the car's new direction, in
    assignment order, up to the remaining capacity.
    """
    alight = []
    remaining = []
    for r in riders:
        if abs(r[0] - f) <= EPS:
            alight.append(r[1])
        else:
            remaining.append(r)
    load_after = load - len(alight)
    here = []
    for w in waiting:
        if abs(w[0] - f) <= EPS:
            here.append(w)

    if remaining:
        new_d = sgn(remaining[0][0] - f)
    else:
        new_d = None
        if d != 0:
            for w in here:
                if _pdir(w) == d:
                    new_d = d
                    break
            if new_d is None:
                for w in waiting:
                    if _ahead(w[0], f, d, False):
                        new_d = d
                        break
        if new_d is None:
            if here:
                new_d = _pdir(here[0])
            else:
                new_d = d

    board = []
    space = cap - load_after
    for w in here:
        if space <= 0:
            break
        if _pdir(w) == new_d:
            board.append(w[2])
            space -= 1

    if len(remaining) + len(board) == 0 and len(waiting) - len(board) == 0:
        new_d = 0
    return alight, board, new_d



# ---------------------------------------------------------------------------
# Kinematics: constant acceleration, cruise at vmax, symmetric deceleration
# ---------------------------------------------------------------------------
def travel_time(dist, v0, vmax, acc):
    """Seconds to cover ``dist`` floors starting at speed ``v0`` and ending at
    rest (trapezoidal profile, triangular when ``vmax`` is not reached)."""
    if dist <= EPS:
        return 0.0
    if v0 > vmax:
        v0 = vmax
    vp = (acc * dist + 0.5 * v0 * v0) ** 0.5
    if vp > vmax:
        vp = vmax
    if vp < v0:
        # already too fast to stop in time (rounding only): brake uniformly
        return 2.0 * dist / v0
    d1 = (vp * vp - v0 * v0) / (2.0 * acc)
    d3 = vp * vp / (2.0 * acc)
    d2 = dist - d1 - d3
    if d2 < 0.0:
        d2 = 0.0
    return (vp - v0) / acc + d2 / vp + vp / acc


def stop_distance(v, acc):
    """Floors needed to brake from speed ``v`` to rest."""
    return v * v / (2.0 * acc)


def _phys(car, params):
    ph = car.get("phys")
    if ph is None:
        ph = params
    return ph


# ---------------------------------------------------------------------------
# Route replay / cost estimation
# ---------------------------------------------------------------------------
def simulate(car, params, extra=None, trace=None):
    """Replay the car's future route under the routing rule.

    ``extra`` optionally adds one hypothetical new request ``[src, target]``;
    ``trace`` (a list) receives every stop floor in order.
    Returns a dict with:
        cost        sum of predicted drop-off times (s from now) of every
                    passenger on board or assigned to the car
        stops       number of door cycles until the route is empty
        finish      time (s from now) at which the car becomes idle
        new_pickup  predicted pickup time of ``extra`` (or -1)
        new_arrival predicted drop-off time of ``extra`` (or -1)
    """
    ph = _phys(car, params)
    vmax = ph["vmax"]
    acc = ph["acc"]
    door_open = ph["door_open"]
    door_close = ph["door_close"]
    board_t = ph["board"]

    pos = float(car["pos"])
    d = int(car["dir"])
    moving = bool(car.get("moving", False))
    v0 = 0.0
    if moving:
        v0 = float(car.get("v", 0.0))
    t = float(car.get("busy", 0.0))
    cap = int(car["cap"])

    riders = []
    k = 0
    for tg in car["riders"]:
        riders.append([tg, k])
        k += 1
    waiting = []
    for w in car["waiting"]:
        waiting.append([w[0], w[1], k])
        k += 1
    if extra is not None:
        waiting.append([extra[0], extra[1], NEW_ID])

    load = len(riders)
    total = 0.0
    stops = 0
    new_pickup = -1.0
    new_arrival = -1.0
    out = {"cost": BIG, "stops": 0, "finish": BIG, "new_pickup": -1.0, "new_arrival": -1.0}

    it = 0
    while riders or waiting:
        it += 1
        if it > MAX_ITERS:
            return out
        scan_pos = pos
        if moving and d != 0:
            # a moving car can only stop at or beyond its braking point
            scan_pos = pos + d * (stop_distance(v0, acc) - 2.0 * EPS)
        ns = next_stop(scan_pos, d, moving, riders, waiting, load, cap)
        if ns is None:
            return out
        f = ns[0]
        travel_d = ns[1]
        t += travel_time(abs(f - pos), v0, vmax, acc)
        d = travel_d
        pos = float(f)
        moving = False
        v0 = 0.0

        res = service_stop(f, d, riders, waiting, load, cap)
        alight = res[0]
        board = res[1]
        if not alight and not board:
            return out  # would loop forever -> treat as infeasible
        if trace is not None:
            trace.append(f)

        t_open = t + door_open
        for rid in alight:
            total += t_open
            if rid == NEW_ID:
                new_arrival = t_open

        new_riders = []
        for r in riders:
            if abs(r[0] - f) > EPS:
                new_riders.append(r)
        new_waiting = []
        for w in waiting:
            if w[2] in board:
                new_riders.append([w[1], w[2]])
                if w[2] == NEW_ID:
                    new_pickup = t_open
            else:
                new_waiting.append(w)
        riders = new_riders
        waiting = new_waiting
        load = len(riders)

        t = t_open + board_t * (len(alight) + len(board)) + door_close
        d = res[2]
        stops += 1

    out["cost"] = total
    out["stops"] = stops
    out["finish"] = t
    out["new_pickup"] = new_pickup
    out["new_arrival"] = new_arrival
    return out


def marginal_cost(car, src, target, params):
    """Increase of the car's total predicted completion time caused by
    inserting request ``(src, target)``.  This equals the new passenger's own
    journey time plus the delay imposed on everybody already assigned."""
    base = simulate(car, params)
    withr = simulate(car, params, [src, target])
    if base["cost"] >= BIG or withr["cost"] >= BIG:
        return BIG, withr
    return withr["cost"] - base["cost"], withr


def choose_elevator(states, src, target, params):
    """Return ``(best_id, costs)``; ties resolve to the lowest list index.
    Callers pass only cars that stop at both ``src`` and ``target``."""
    best_id = -1
    best_cost = BIG
    costs = []
    for st in states:
        c = marginal_cost(st, src, target, params)[0]
        costs.append(c)
        if best_id < 0 or c < best_cost - 1e-9:
            best_id = st["id"]
            best_cost = c
    return best_id, costs


def handle_allocate(payload):
    """Wire-protocol entry point shared by the ESP32 firmware and its PC
    emulator.  ``payload`` = {"req": {"id", "src", "dst"}, "elevators": [...],
    "params": {...}}; ``params`` may be omitted when every car carries ``phys``."""
    req = payload["req"]
    dst = req.get("dst")
    if dst is None:
        dst = req["target"]
    best, costs = choose_elevator(payload["elevators"], req["src"], dst, payload.get("params"))
    return {"request_id": req.get("id", -1), "elevator_id": best, "costs": costs, "algo": "DD"}
