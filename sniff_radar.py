#!/usr/bin/env python3
"""
Stock-radar CAN sniff — READ ONLY. Sends NOTHING.

A safe, listen-only all-bus CAN logger for characterizing a Honda Bosch forward
radar (or any CAN device). The panda is forced into SAFETY_SILENT (listen-only)
so it physically cannot transmit — no CAN frame, no UDS, no ACK. Every frame on
every bus is written to a labeled CSV for offline analysis.

This is the only safe-to-run-as-is tool in this repository. It observes; it never
acts. There is no can_send() anywhere below, by design — do not add one.

Usage (panda on USB, car ignition ON, openpilot/pandad NOT running):
  python sniff_radar.py --label baseline   --secs 30 --out captures/baseline.csv
  python sniff_radar.py --label lead_10m    --secs 20 --out captures/s10.csv

Ctrl-C stops early and still writes what was captured + the summary.
"""
import argparse
import os
import sys
import time
import csv

# Known frames on a Honda Bosch (36802-TBA) ACC-CAN, from passive decode. Display-only:
# used to annotate the live summary so you can confirm the radar bus is alive. Changes
# NO capture behavior and sends NOTHING.
#   range scale on 0x280 is QUANTIZED to 10 m: meters = ((b0:b1 BE16) >> 9) * 10 + 10
#   (see the project README; fine/close-range ranging is NOT published on this bus).
KNOWN_RADAR_IDS = {
    0x280: "PRIMARY TRACK (range b0:b1 BE16 ~10m bins; azimuth b4:b5 signed/0x8000; vRel b6 ctr 0x7D; sentinel 0xFEF0)",
    0x2C8: "track cluster (presence/azimuth/vRel/status — NO range field)",
    0x400: "object-frame heartbeat (~50 Hz)",
    0x1DF: "ACC_CONTROL (powertrain bus): accel/gas/brake + AEB bits — radar's control frame, not an object frame",
}
KNOWN_RADAR_RANGES = {  # (lo, hi, label) inclusive
    (0x280, 0x287, "per-track cluster A"),
    (0x240, 0x247, "per-track cluster B (radar bus)"),
}


def known_label(addr):
    if addr in KNOWN_RADAR_IDS:
        return KNOWN_RADAR_IDS[addr]
    for lo, hi, lbl in KNOWN_RADAR_RANGES:
        if lo <= addr <= hi:
            return lbl
    return None


def get_panda():
    try:
        from panda import Panda
    except ImportError:
        # openpilot-tree fallback
        sys.path.insert(0, "/data/openpilot/third_party/panda")
        sys.path.insert(0, "/data/openpilot")
        from panda import Panda
    return Panda


def warn_if_pandad():
    try:
        import subprocess
        r = subprocess.run(["pgrep", "-f", "pandad"], capture_output=True, text=True)
        if r.returncode == 0:
            print("!! WARNING: pandad appears to be RUNNING. Two processes can't own the panda.")
            print("   Kill openpilot first, then retry.")
            return False
    except Exception:
        pass
    return True


def main():
    ap = argparse.ArgumentParser(description="READ-ONLY all-bus CAN logger (listen-only).")
    ap.add_argument("--out", required=True, help="Output CSV path (parent dir auto-created)")
    ap.add_argument("--label", required=True, help="Scene label, e.g. baseline / lead_20m")
    ap.add_argument("--secs", type=float, default=20.0, help="Capture duration in seconds (default 20)")
    args = ap.parse_args()

    Panda = get_panda()
    warn_if_pandad()

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)

    p = Panda()
    # ---- SAFETY: force listen-only. SAFETY_SILENT (mode 0) disables ALL TX in panda firmware. ----
    p.set_safety_mode(Panda.SAFETY_SILENT)
    # NEVER call p.can_send() in this script. There is no can_send() below — by design.

    try:
        print(f"panda type={p.get_type().hex()}  safety=SILENT(listen-only)")
    except Exception as e:
        print(f"panda opened (type read failed: {e})  safety=SILENT(listen-only)")

    bus_counts, unique_ids = {}, {}
    total = 0
    t0 = time.monotonic()
    print(f"capturing label='{args.label}' for {args.secs:.0f}s ... (Ctrl-C to stop early)")
    try:
        with open(args.out, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["t_mono", "bus", "addr_hex", "dlc", "data_hex", "label"])
            while time.monotonic() - t0 < args.secs:
                for addr, _, data, bus in p.can_recv():        # RX ONLY
                    b = bus & 0x0F
                    w.writerow([f"{time.monotonic() - t0:.4f}", b, f"{addr:03X}", len(data), data.hex(), args.label])
                    bus_counts[b] = bus_counts.get(b, 0) + 1
                    unique_ids.setdefault(b, set()).add(addr)
                    total += 1
                time.sleep(0.005)
    except KeyboardInterrupt:
        print("\n(stopped early)")
    finally:
        p.close()

    print(f"\nwrote {args.out}  ({total} frames in {time.monotonic()-t0:.1f}s)")
    if total == 0:
        print("NO CAN TRAFFIC. Check: car ignition ON? harness seated? pandad killed?")
    else:
        for b in sorted(bus_counts):
            print(f"  bus {b}: {bus_counts[b]:6d} frames, {len(unique_ids[b]):3d} unique IDs  "
                  f"[{', '.join(f'{a:03X}' for a in sorted(unique_ids[b])[:12])}{' ...' if len(unique_ids[b])>12 else ''}]")
        print("\n  known-frame check:")
        seen_any = False
        for b in sorted(unique_ids):
            for a in sorted(x for x in unique_ids[b] if known_label(x) is not None):
                seen_any = True
                print(f"    bus {b}  {a:03X}  {known_label(a)}")
        if not seen_any:
            print("    (none of the known radar IDs seen — wrong bus, radar asleep, or relay not exposing the radar side)")


if __name__ == "__main__":
    main()
