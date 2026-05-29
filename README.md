# Honda Bosch Forward Radar (36802-TBA) — CAN Reverse Engineering

Read-only reverse engineering of the stock **Bosch front radar (`36802-TBA-*`)** used by Honda
Sensing on the **Honda Civic (2019–2021)** and related Bosch-with-radar Hondas. The goal of this
research is to enable openpilot **longitudinal control while keeping the factory AEB (automatic
emergency braking) intact** — i.e. *adding* driver assistance without removing the car's safety net.

All findings here were obtained **passively** (listen-only CAN sniffing) plus published openpilot/
opendbc source. No firmware was modified to obtain them, and no CAN frames were transmitted.

> ## ⚠️ READ THIS FIRST — research-stage, do NOT act on it yet
>
> This is a working reverse-engineering **notebook**, not a validated integration or a build guide. It
> documents a vehicle **safety system** (forward radar + automatic emergency braking). Several
> load-bearing facts are **still unconfirmed** (see the Status table below) — most importantly, **no
> real AEB event was ever observed in any data here**, so how the radar behaves during an actual
> emergency stop is *not known* and remains bench-only.
>
> **Building or deploying a CAN intercept/override based on this can DISABLE YOUR CAR'S BRAKING if any
> assumption is wrong.** The whole premise of the work is to *preserve* factory AEB; an unvalidated
> build does the opposite. Do **not** splice, transmit, override, or disable anything on a real vehicle
> from this document. Confirm every claim independently and validate on a bench before touching a car.
>
> The **only** thing here that is safe to reproduce as-is is the **passive, listen-only sniffing** (the
> included tool physically cannot transmit). Everything beyond observation is unproven. **No warranty;
> you assume all risk.**

---

## CAN bus layout (Honda Bosch-with-radar)

| openpilot bus | Physical bus | Role |
|---|---|---|
| 0 | ACC-CAN (radar side) | radar object/track frames (`0x280`…); openpilot's logical radar bus |
| 1 | F-CAN B (powertrain) | where the radar's ACC control (`0x1DF`) is acted on |
| 2 | ACC-CAN (camera side) | mirrors bus 0 — the comma relay bridges them, so captures taken at the camera harness see the object frames here |

The stock radar is the ACC controller — it commands gas/brake in parallel with the camera. This is
why a camera-harness tap cannot reach the radar's control commands, and why naive openpilot
longitudinal on these cars just UDS-disables the radar (which **disables AEB**).

## Object / track frames (sniff-decoded, bus 0)

The radar publishes track data the camera-side never exposes to openpilot by default:

| CAN ID(s) | Content |
|---|---|
| `0x280`–`0x287` | per-track cluster A (slot 0 = `0x280` = primary/lead) |
| `0x240`–`0x247` | per-track cluster B (radar-bus; **not** the camera lane-lines that share these IDs) |
| `0x2C8` / `0x2C9` | small track cluster |
| `0x400` / `0x401` | object frame heartbeat + status |

### Range — `0x280` bytes 0:1 (big-endian), **quantized to 10 m**

```
range_meters = ((b0:b1 >> 9) * 10) + 10
# bin 0 = 10 m, bin 1 = 20 m, bin 4 = 50 m
```

- The low 9 bits are flags (bit 6 = strong-return), **not** range.
- Calibration: tape-measured static targets at 10 / 20 / 50 m mapped exactly to bins 0 / 1 / 4.
- A continuous-approach drive confirmed the field steps in **512-count (= 10 m) increments only** —
  there is no sub-10 m resolution on this field. (Static points alone can't reveal this because
  10/20/50 m all land on bin boundaries; continuous motion is what exposes the quantization.)
- **No-object sentinel:** `b0:b1 == 0xFEF0`.
- **Far-field only:** with the ego vehicle stationary in a cluttered environment, the radar drops the
  track to sentinel below ~20 m — it would not range a target approaching from 10 m to contact.

The radar's *fine and close-range* ranging is internal to its own AEB and is **not published** on
this CAN interface. The 10 m object range is suitable for lead-presence / UI, not closed-loop control.

### Azimuth — `0x280` bytes 4:5

Signed about `0x8000` (center). Left = positive, right = negative; range-invariant. Confirmed with a
target held at fixed distance and moved left/right of boresight.

### Relative velocity — `0x280` byte 6

Centered at `0x7D` (= 0, stationary). Deviates with closing/opening rate.

### `0x2C8` carries **no** range

`0x2C8` is multiplexed presence/azimuth/velocity/status only; its azimuth is a 2-bit field — far too
coarse to encode range. Honda 4-bit checksum validated 1801/1801 frames.

## The radar's ACC control frame — `0x1DF` (ACC_CONTROL)

This is the radar's gas/brake command, and it **also carries the AEB state** as bits in the same frame:

| Signal | Bit | Note |
|---|---|---|
| `GAS_COMMAND` | b7, len 16 | |
| `ACCEL_COMMAND` | b31, len 11 | 0.01 m/s² |
| `BRAKE_REQUEST` | b34 | |
| `CONTROL_ON` | b23, len 3 | |
| `AEB_STATUS` | b33 | |
| `AEB_PREPARE` | b43 | set ~1 s before AEB |
| `AEB_BRAKING` | b47 | set when AEB is braking |
| `CHECKSUM` | b59, len 4 | Honda checksum |
| `COUNTER` | b61, len 2 | |

There is **no separate `0x370`-style AEB message** (a common mis-label); the AEB state openpilot knows
about lives in these `0x1DF` bits. Whether a distinct radar-private hard-brake frame also exists is
**unconfirmed** and a noted open item.

## Keep-AEB architecture (the point of all this)

To run openpilot longitudinal while keeping factory AEB, the intercept must be **signal-aware on
`0x1DF`**, not a blanket message forward/override:

1. **Override** `ACCEL_COMMAND` / `GAS_COMMAND` / `BRAKE_REQUEST` with openpilot's command on normal frames.
2. **Preserve** the radar's `AEB_*` bits untouched, and yield (back off) when they assert.
3. **Recompute** the Honda checksum + maintain counter continuity after merging.
4. **Do not** UDS-disable the radar or send tester-present keepalive (that is what kills AEB in the
   naive approach).

### Interpose point — the radar connector (no dash teardown needed)

The radar is the *source* of `0x1DF`, and its connector (Honda **A74**, 8-pin, behind the front
grille) carries the control bus. Interposing in-line there catches 100% of the radar's control output
at the source — a single clean endpoint, no need to reach the instrument-cluster gateway behind the dash.

| A74 pin | Wire | Signal |
|---|---|---|
| 1 | Red | IG1 (+12 V, ignition) |
| 3 | Pink | ACC-CAN_L |
| 4 | Blue | ACC-CAN_H |
| 6 | Green | F-CAN B_L (radar↔gateway) |
| 7 | Yellow | F-CAN B_H |
| 8 | Black | GND |

*(Pinout is community-sourced; verify on your own unit before relying on it. Confirm which pair
carries `0x1DF` with a bench sniff before committing to a harness.)*

## Method notes

- Captures were **listen-only** (panda `SAFETY_SILENT`) — physically cannot transmit.
- Absolute range was calibrated with tape-measured static targets; **continuous motion** (a slow
  approach) is what reveals a field's true quantization step.
- A spare radar unit on the bench (powered via A74) is the safe way to characterize AEB-bit behavior
  without provoking AEB on a road.

## Tools

- `sniff_radar.py` — read-only, all-bus CAN logger (forces the panda into listen-only; never
  transmits). This is the only artifact here that is safe to run as-is.
- `stock_radar_candidate.dbc` — candidate DBC of the **verified** decode (`0x280` track + `0x1DF`
  control), published for independent verification. `RANGE` decodes to tape-measured 10/20/50 m
  (10 m-quantized); azimuth/vRel are decoded-but-**uncalibrated**; the `0x1DF` AEB-event behavior is
  **unconfirmed**. cantools-validated. **Corrections / PRs welcome** — load it in cabana against a
  capture and check it.

## Status

| Item | State |
|---|---|
| Bus map | confirmed |
| Object range (`0x280`, 10 m bins) | confirmed |
| Azimuth / vRel (`0x280`) | confirmed |
| `0x2C8` carries no range | confirmed |
| `0x1DF` bit layout + checksum | confirmed live (100% over ~6,800 real ACC frames) |
| Separate AEB/brake frame | ruled out for ACC braking (real logs, to −2.4 m/s²); a *true* AEB-event frame remains unconfirmed (no AEB event in any log) — needs a bench test |
| Fine / close-range ranging | ruled out — no sub-10 m field on the bus (hundreds of real leads); internal to radar |

## License

MIT (see `LICENSE`).

---

*Independent community reverse-engineering, for research and educational purposes only. Not affiliated
with or endorsed by Honda or Bosch. Trademarks belong to their respective owners.*
