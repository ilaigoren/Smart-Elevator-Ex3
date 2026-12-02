// Host-side harness that runs the ESP32 C++ port (dd_core.h) on scenarios
// written by tests/test_firmware_parity.py and prints decisions + costs.
//
// stdin format (whitespace separated):
//   n_scenarios
//   per scenario:
//     src target n_cars
//     per car: id pos dir moving v busy cap vmax acc door_open door_close board
//              n_riders r... n_waiting (src dst)...
// stdout: one line per scenario: "<best_id> <cost_0> <cost_1> ..."
#include <cstdio>
#include "../../esp32/arduino/esp32_allocator/dd_core.h"

int main() {
  int ns;
  if (scanf("%d", &ns) != 1) return 1;
  static dd::CarState cars[dd::MAX_CARS];
  double costs[dd::MAX_CARS];
  for (int s = 0; s < ns; ++s) {
    int src, target, n;
    if (scanf("%d %d %d", &src, &target, &n) != 3) return 1;
    for (int i = 0; i < n; ++i) {
      dd::CarState& c = cars[i];
      int moving;
      if (scanf("%d %lf %d %d %lf %lf %d", &c.id, &c.pos, &c.dir, &moving, &c.v, &c.busy, &c.cap) != 7) return 1;
      c.moving = moving != 0;
      if (scanf("%lf %lf %lf %lf %lf", &c.p.vmax, &c.p.acc, &c.p.door_open, &c.p.door_close, &c.p.board) != 5)
        return 1;
      if (scanf("%d", &c.nRiders) != 1) return 1;
      for (int k = 0; k < c.nRiders; ++k) if (scanf("%d", &c.riders[k]) != 1) return 1;
      if (scanf("%d", &c.nWaiting) != 1) return 1;
      for (int k = 0; k < c.nWaiting; ++k) if (scanf("%d %d", &c.wsrc[k], &c.wdst[k]) != 2) return 1;
    }
    int best = dd::choose_elevator(cars, n, src, target, costs);
    printf("%d", best);
    for (int i = 0; i < n; ++i) printf(" %.9f", costs[i]);
    printf("\n");
  }
  return 0;
}
