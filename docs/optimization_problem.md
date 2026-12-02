# Formal Problem Definition: Online Destination-Dispatch Elevator Allocation

## 1. Setting

A building has floors $\mathcal{F} = \{f_{\min}, \dots, f_{\max}\}$ and a group of
identical cars $E = \{e_1, \dots, e_K\}$. Passengers do not press up/down hall buttons.
They key their **destination** on a lobby or hall panel, and the system immediately
names the car they must take. That assignment is irrevocable: the panel has already
shown the car letter.

A request (destination call) is

$$
r_i = (t_i,\; s_i,\; d_i), \qquad s_i, d_i \in \mathcal{F},\; s_i \neq d_i,
$$

where $t_i$ is the call time, $s_i$ the origin floor and $d_i$ the destination floor.
The passenger's travel direction is $\delta_i = \operatorname{sgn}(d_i - s_i) \in \{-1, +1\}$.
Requests arrive **online**: at time $t$ the controller knows only $\{r_i : t_i \le t\}$.

## 2. Physical parameters (per car, from the contract `SimulationConfig`)

| Symbol | Meaning | Contract key (`Elevator`) |
|---|---|---|
| $F_k$ | floors car $k$ stops at (may skip floors) | `floors` |
| $C_k$ | car capacity (passengers) | `max_persons` |
| $v_k$ | maximum speed (floors/s) | `max_speed_floors_per_s` |
| $a_k$ | constant acceleration = deceleration (floors/s²) | `acceleration_floors_per_s2` |
| $\tau_o$, $\tau_c$ | door opening / closing time | `door_open_s`, `door_close_s` |
| $b_i$ | boarding (= alighting) time of passenger $i$ | `boarding_time_s` |

$b_i = \max(b_{\min}, \mu + \sigma z_i)$ with $z_i \sim \mathcal N(0,1)$ drawn from a generator seeded by
the config `seed`, one draw per request in request order.

Travel time over a distance $D = |a-b|$ floors, starting at speed $u$ and ending at rest
(trapezoidal profile; triangular when $v_k$ is not reached):

$$
\hat v = \min\!\Big(v_k,\ \sqrt{a_k D + u^2/2}\Big),\qquad
T_{\text{trip}} = \frac{\hat v - u}{a_k} + \frac{D - \frac{\hat v^2 - u^2}{2a_k} - \frac{\hat v^2}{2a_k}}{\hat v} + \frac{\hat v}{a_k}.
$$

From rest this is $D/v_k + v_k/a_k$ when $D \ge v_k^2/a_k$, else $2\sqrt{D/a_k}$. A moving car cannot
stop within its braking distance $u^2/(2a_k)$.

Dwell time of a stop with alighting set $A$ and boarding set $B$:

$$
T_{\text{dwell}} = \tau_o + \sum_{i \in A \cup B} b_i + \tau_c .
$$

Pickup and drop-off happen when the doors have finished opening (contract `output.csv`).
A request $r_i$ may only be assigned to a car with $s_i, d_i \in F_k$.

## 3. State variables (car $k$ at time $t$)

| Variable | Domain | Meaning |
|---|---|---|
| $x_k(t)$ | $[f_{\min}, f_{\max}] \subset \mathbb{R}$ | position (fractional between floors) |
| $\mathit{dir}_k(t)$ | $\{-1, 0, +1\}$ | committed travel direction (0 = idle) |
| $\phi_k(t)$ | {IDLE, STARTING, MOVING, STOPPING, DOORS\_OPENING, DOORS\_OPEN, DOORS\_CLOSING} | motion/door phase |
| $\beta_k(t)$ | $\mathbb{R}_{\ge 0}$ | remaining time before the car can move again (*busy*) |
| $R_k(t)$ | multiset of floors | destinations of passengers **on board** (load $L_k = \lvert R_k \rvert$) |
| $W_k(t)$ | ordered list of $(s,d)$ | passengers **assigned but not yet picked up** |
| $Q_k(t)$ | set of floors | queued stops $= R_k \cup \{s : (s,\cdot) \in W_k\}$ |

The tuple $\sigma_k = (x_k, \mathit{dir}_k, \text{moving}_k, \beta_k, C, R_k, W_k)$ is exactly the
JSON snapshot `Elevator.snapshot()` sends to the allocator, locally or to the ESP32.

## 4. Decision variables

For every request:

$$
y_{ik} \in \{0,1\}, \qquad \sum_{k=1}^{K} y_{ik} = 1 \quad \forall i,
$$

with $y_{ik} = 1$ iff $r_i$ is assigned to car $e_k$. The decision for $r_i$ is made at time
$t_i$ (online) and cannot be revised. The order in which a car visits its stops is
fixed by its **routing policy** (§6), so the controller's free decision is the assignment.

## 5. Objective

Let $T^{\text{pick}}_i$ and $T^{\text{arr}}_i$ be the pickup and arrival times of $r_i$.
The waiting time is $W_i = T^{\text{pick}}_i - t_i$, the ride time is
$T^{\text{arr}}_i - T^{\text{pick}}_i$, and the **total (journey) time** is

$$
J_i = T^{\text{arr}}_i - t_i = W_i + \text{ride}_i .
$$

The primary objective is to minimise total passenger time over the horizon:

$$
\boxed{\;\min_{y}\; \sum_{i} \big(T_{\text{arrival}}(r_i) - t_i\big) \;=\; \min_y \sum_i J_i\;}
$$

Secondary indicators, reported but not optimised: mean and p95 waiting time, number of
stops (a comfort proxy), and floors travelled (an energy proxy).

## 6. Constraints

1. **Assignment:** $\sum_k y_{ik} = 1$, decided at $t_i$ using only information available
   at $t_i$ (*causality / no future knowledge*).
2. **Capacity:** $L_k(t) \le C$ for all $k, t$. A passenger boards only if a place is free;
   otherwise they wait for the car's next visit.
3. **Precedence:** $t_i \le T^{\text{pick}}_i < T^{\text{arr}}_i$, with pickup at $s_i$ and
   drop-off at $d_i$ by the same car $k$ ($y_{ik}=1$). There are no transfers.
4. **Directional consistency (selective collective):** a passenger boards only when the
   car's direction after the stop equals $\delta_i$:
   $\mathit{dir}_k(T^{\text{pick}}_i{}^{+}) = \delta_i$. A car carrying passengers never
   reverses before all of them have alighted.
5. **Kinematics:** a moving car cannot stop at its current position or reverse in place.
   It decelerates into the next floor ahead ($\alpha/2$), and trips obey §2.
6. **Floor bounds:** $f_{\min} \le x_k(t) \le f_{\max}$.
7. **Door interlock:** the car moves only when $\phi_k \in$ {STARTING, MOVING, STOPPING}
   (doors closed). Transfers happen only in DOORS\_OPEN.

## 7. Online approximation used by the DD algorithm

The offline problem, where all $r_i$ are known in advance, is a capacitated multi-vehicle
dial-a-ride problem and is NP-hard. Online, we use a **myopic minimum-marginal-cost**
rule. When $r_i$ arrives, for each car $k$:

$$
\Delta_k(r_i) \;=\; \underbrace{\textstyle\sum_{j \in P_k \cup \{i\}} \hat J_j(\sigma_k \oplus r_i)}_{\text{predicted with the new call}}
\;-\; \underbrace{\textstyle\sum_{j \in P_k} \hat J_j(\sigma_k)}_{\text{predicted without it}},
\qquad
k^\star = \arg\min_k \Delta_k(r_i),
$$

where $P_k$ are the passengers already on or assigned to car $k$ and $\hat J$ are the
completion times predicted by replaying the car's routing policy forward (see
`docs/algorithm.md`). $\Delta_k$ is the new passenger's own predicted journey **plus the
delay it causes everyone already assigned to that car**. Choosing the minimum
$\Delta_k$ is therefore a greedy step on the global objective of §5.
