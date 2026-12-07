// dd_core.h - C++ port of src/core/dd_core.py (Destination Dispatch core).
//
// Header-only, no Arduino or heap dependencies: it compiles both for the
// ESP32 (Arduino core) and on a PC with g++ (tests/cpp/dd_core_harness.cpp),
// which is how tests/test_firmware_parity.py proves the C++ port makes the
// same decisions and costs as the Python reference.
//
// Keep this file in lock-step with dd_core.py: every function below has the
// same name, arguments, and control flow as its Python twin.
#pragma once

#include <math.h>

namespace dd {

static const double DD_EPS = 1e-6;
static const double BIG = 1e12;
static const int MAX_ITERS = 1000;
static const int NEW_ID = -1;
static const int MAX_PAX = 64;    // passengers (riders + waiting) per car (~3.5 KB stack in simulate)
static const int MAX_CARS = 16;

// CONTRACT.md Section 7 physics (python: car["phys"] / params)
struct Params {
  double vmax, acc, door_open, door_close, board;
};

struct CarState {
  int id;
  double pos;
  int dir;
  bool moving;
  double v;                 // current speed while moving (floors/s)
  double busy;
  int cap;
  int nRiders;
  int riders[MAX_PAX];      // target floors
  int nWaiting;
  int wsrc[MAX_PAX];        // [src, target] pairs
  int wdst[MAX_PAX];
  Params p;                 // per-car physics
};

struct Rider { int target; int rid; };
struct Wait { int src; int target; int rid; };

struct Stop { bool valid; int floor; int dir; };

struct SimResult {
  double cost;
  int stops;
  double finish;
  double new_pickup;
  double new_arrival;
};

inline int sgn(double x) {
  if (x > DD_EPS) return 1;
  if (x < -DD_EPS) return -1;
  return 0;
}

inline bool ahead(double f, double pos, int d, bool include_here) {
  double delta = (f - pos) * d;
  if (delta > DD_EPS) return true;
  return include_here && fabs(f - pos) <= DD_EPS;
}

inline int pdir(const Wait& w) { return sgn((double)(w.target - w.src)); }

// ---------------------------------------------------------------- routing
inline Stop scan(double pos, int d, bool include_here, const Rider* riders, int nr,
                 const Wait* waiting, int nw, int load, int cap) {
  bool found = false;
  int best = 0;
  double best_dist = 0.0;
  for (int i = 0; i < nr; ++i) {
    if (ahead(riders[i].target, pos, d, include_here)) {
      double dist = fabs(riders[i].target - pos);
      if (!found || dist < best_dist - DD_EPS) { found = true; best = riders[i].target; best_dist = dist; }
    }
  }
  bool has_space = load < cap;
  if (has_space) {
    for (int i = 0; i < nw; ++i) {
      if (pdir(waiting[i]) == d && ahead(waiting[i].src, pos, d, include_here)) {
        double dist = fabs(waiting[i].src - pos);
        if (!found || dist < best_dist - DD_EPS) { found = true; best = waiting[i].src; best_dist = dist; }
      }
    }
  }
  if (found) return Stop{true, best, d};
  if (has_space) {
    bool ffound = false;
    int far = 0;
    double far_dist = 0.0;
    for (int i = 0; i < nw; ++i) {
      if (pdir(waiting[i]) == -d && ahead(waiting[i].src, pos, d, include_here)) {
        double dist = fabs(waiting[i].src - pos);
        if (!ffound || dist > far_dist + DD_EPS) { ffound = true; far = waiting[i].src; far_dist = dist; }
      }
    }
    if (ffound) return Stop{true, far, d};
  }
  return Stop{false, 0, 0};
}

inline Stop next_stop(double pos, int d, bool moving, const Rider* riders, int nr,
                      const Wait* waiting, int nw, int load, int cap) {
  if (nr == 0 && nw == 0) return Stop{false, 0, 0};
  bool here_ok = !moving;
  if (d == 0) {
    if (here_ok) {
      for (int i = 0; i < nw; ++i)
        if (fabs(waiting[i].src - pos) <= DD_EPS) return Stop{true, waiting[i].src, 0};
    }
    bool found = false;
    int best = 0;
    double best_dist = 0.0;
    for (int i = 0; i < nr; ++i) {
      double dist = fabs(riders[i].target - pos);
      if (!found || dist < best_dist - DD_EPS || (fabs(dist - best_dist) <= DD_EPS && riders[i].target < best)) {
        found = true; best = riders[i].target; best_dist = dist;
      }
    }
    for (int i = 0; i < nw; ++i) {
      double dist = fabs(waiting[i].src - pos);
      if (!found || dist < best_dist - DD_EPS || (fabs(dist - best_dist) <= DD_EPS && waiting[i].src < best)) {
        found = true; best = waiting[i].src; best_dist = dist;
      }
    }
    d = sgn(best - pos);
    if (d == 0) d = 1;
  }
  Stop r = scan(pos, d, here_ok, riders, nr, waiting, nw, load, cap);
  if (r.valid) return r;
  return scan(pos, -d, true, riders, nr, waiting, nw, load, cap);
}

// Writes alighting/boarding rider ids; returns the new direction.
inline int service_stop(int f, int d, const Rider* riders, int nr, const Wait* waiting, int nw,
                        int load, int cap, int* alight, int* na, int* board, int* nb) {
  *na = 0; *nb = 0;
  int n_remaining = 0;
  int first_remaining_target = 0;
  for (int i = 0; i < nr; ++i) {
    if (fabs((double)(riders[i].target - f)) <= DD_EPS) {
      alight[(*na)++] = riders[i].rid;
    } else {
      if (n_remaining == 0) first_remaining_target = riders[i].target;
      ++n_remaining;
    }
  }
  int load_after = load - *na;
  int here[MAX_PAX];
  int nh = 0;
  for (int i = 0; i < nw; ++i)
    if (fabs((double)(waiting[i].src - f)) <= DD_EPS) here[nh++] = i;

  int new_d = 0;
  bool decided = false;
  if (n_remaining > 0) {
    new_d = sgn((double)(first_remaining_target - f));
    decided = true;
  } else {
    if (d != 0) {
      for (int k = 0; k < nh; ++k)
        if (pdir(waiting[here[k]]) == d) { new_d = d; decided = true; break; }
      if (!decided) {
        for (int i = 0; i < nw; ++i)
          if (ahead(waiting[i].src, f, d, false)) { new_d = d; decided = true; break; }
      }
    }
    if (!decided) new_d = (nh > 0) ? pdir(waiting[here[0]]) : d;
  }

  int space = cap - load_after;
  for (int k = 0; k < nh; ++k) {
    if (space <= 0) break;
    if (pdir(waiting[here[k]]) == new_d) { board[(*nb)++] = waiting[here[k]].rid; --space; }
  }
  if (n_remaining + *nb == 0 && nw - *nb == 0) new_d = 0;
  return new_d;
}

// ------------------------------------------------------------ kinematics
inline double travel_time(double dist, double v0, double vmax, double acc) {
  if (dist <= DD_EPS) return 0.0;
  if (v0 > vmax) v0 = vmax;
  double vp = sqrt(acc * dist + 0.5 * v0 * v0);
  if (vp > vmax) vp = vmax;
  if (vp < v0) return 2.0 * dist / v0;
  double d1 = (vp * vp - v0 * v0) / (2.0 * acc);
  double d3 = vp * vp / (2.0 * acc);
  double d2 = dist - d1 - d3;
  if (d2 < 0.0) d2 = 0.0;
  return (vp - v0) / acc + d2 / vp + vp / acc;
}

inline double stop_distance(double v, double acc) { return v * v / (2.0 * acc); }

// ------------------------------------------------------------ estimation
inline bool contains(const int* a, int n, int v) {
  for (int i = 0; i < n; ++i) if (a[i] == v) return true;
  return false;
}

// has_extra/extra_src/extra_dst add one hypothetical request.
inline SimResult simulate(const CarState& car, bool has_extra = false,
                          int extra_src = 0, int extra_dst = 0) {
  SimResult out{BIG, 0, BIG, -1.0, -1.0};
  const Params& p = car.p;
  double pos = car.pos;
  int d = car.dir;
  bool moving = car.moving;
  double v0 = moving ? car.v : 0.0;
  double t = car.busy;
  int cap = car.cap;

  Rider riders[MAX_PAX];
  Wait waiting[MAX_PAX];
  int nr = 0, nw = 0, k = 0;
  for (int i = 0; i < car.nRiders && nr < MAX_PAX; ++i) riders[nr++] = Rider{car.riders[i], k++};
  for (int i = 0; i < car.nWaiting && nw < MAX_PAX; ++i) waiting[nw++] = Wait{car.wsrc[i], car.wdst[i], k++};
  if (has_extra) {
    if (nw >= MAX_PAX) return out;
    waiting[nw++] = Wait{extra_src, extra_dst, NEW_ID};
  }

  int load = nr;
  double total = 0.0;
  int stops = 0;
  double new_pickup = -1.0, new_arrival = -1.0;
  int alight[MAX_PAX], board[MAX_PAX];
  int it = 0;

  while (nr > 0 || nw > 0) {
    if (++it > MAX_ITERS) return out;
    double scan_pos = pos;
    if (moving && d != 0) scan_pos = pos + d * (stop_distance(v0, p.acc) - 2.0 * DD_EPS);
    Stop ns = next_stop(scan_pos, d, moving, riders, nr, waiting, nw, load, cap);
    if (!ns.valid) return out;
    int f = ns.floor;
    t += travel_time(fabs(f - pos), v0, p.vmax, p.acc);
    d = ns.dir;
    pos = (double)f;
    moving = false;
    v0 = 0.0;

    int na = 0, nb = 0;
    int new_d = service_stop(f, d, riders, nr, waiting, nw, load, cap, alight, &na, board, &nb);
    if (na == 0 && nb == 0) return out;

    double t_open = t + p.door_open;
    for (int i = 0; i < na; ++i) {
      total += t_open;
      if (alight[i] == NEW_ID) new_arrival = t_open;
    }

    Rider nr_buf[MAX_PAX];
    Wait nw_buf[MAX_PAX];
    int nnr = 0, nnw = 0;
    for (int i = 0; i < nr; ++i)
      if (fabs((double)(riders[i].target - f)) > DD_EPS) nr_buf[nnr++] = riders[i];
    for (int i = 0; i < nw; ++i) {
      if (contains(board, nb, waiting[i].rid)) {
        nr_buf[nnr++] = Rider{waiting[i].target, waiting[i].rid};
        if (waiting[i].rid == NEW_ID) new_pickup = t_open;
      } else {
        nw_buf[nnw++] = waiting[i];
      }
    }
    for (int i = 0; i < nnr; ++i) riders[i] = nr_buf[i];
    for (int i = 0; i < nnw; ++i) waiting[i] = nw_buf[i];
    nr = nnr; nw = nnw;
    load = nr;

    t = t_open + p.board * (na + nb) + p.door_close;
    d = new_d;
    ++stops;
  }
  out.cost = total;
  out.stops = stops;
  out.finish = t;
  out.new_pickup = new_pickup;
  out.new_arrival = new_arrival;
  return out;
}

inline double marginal_cost(const CarState& car, int src, int target) {
  SimResult base = simulate(car);
  SimResult withr = simulate(car, true, src, target);
  if (base.cost >= BIG || withr.cost >= BIG) return BIG;
  return withr.cost - base.cost;
}

// Returns the chosen car id; fills costs[0..n-1].
inline int choose_elevator(const CarState* cars, int n, int src, int target, double* costs) {
  int best_id = -1;
  double best_cost = BIG;
  for (int i = 0; i < n; ++i) {
    double c = marginal_cost(cars[i], src, target);
    costs[i] = c;
    if (best_id < 0 || c < best_cost - 1e-9) { best_id = cars[i].id; best_cost = c; }
  }
  return best_id;
}

}  // namespace dd
