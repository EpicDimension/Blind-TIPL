"""Reproducible North Star benchmark runner for Blind-A4."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from suites import (
    run_d0_core,
    run_hierarchy_xd,
    run_l0_deltas,
    run_mnemotechnics,
    run_throughput_corpus,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Blind-A4 North Star benchmark suites")
    parser.add_argument("--mode", choices=("smoke", "quick", "full"), default="quick")
    parser.add_argument("--save", type=Path, default=None, help="Optional JSON output path")
    args = parser.parse_args()

    rounds = {"smoke": 3, "quick": 15, "full": 50}[args.mode]
    rows = []
    rows.extend(run_d0_core(rounds))
    rows.extend(run_l0_deltas(rounds))
    rows.extend(run_hierarchy_xd(rounds))
    rows.extend(run_mnemotechnics(rounds))
    rows.extend(run_throughput_corpus(rounds))

    print("| Suite | Case | p50 (us) | p95 (us) | Extra |")
    print("|---|---|---:|---:|---|")
    for r in rows:
        extra = []
        if "ram_bytes" in r:
            extra.append(f"RAM={r['ram_bytes'] / 1024:.1f} KiB")
        if "disk_bytes" in r:
            extra.append(f"Disk={r['disk_bytes'] / 1024:.1f} KiB")
        if "pids_per_sec" in r:
            extra.append(f"{r['pids_per_sec']:,.0f} PIDs/s")
        print(
            f"| {r['suite']} | {r['case']} | {r['p50_us']:.2f} | {r['p95_us']:.2f} | {', '.join(extra)} |"
        )

    if args.save is not None:
        args.save.parent.mkdir(parents=True, exist_ok=True)
        args.save.write_text(json.dumps({"mode": args.mode, "rows": rows}, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
