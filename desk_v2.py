#!/usr/bin/env python3
"""Staged Paper Desk v2 entrypoint. PAPER-TRADING ONLY, read-only public APIs, never places orders.

  python3 desk_v2.py --shadow --data-dir /tmp/paper-desk-v2-shadow --seed-from /workspace/paper-desk/state.json
  python3 desk_v2.py --once            # live cutover only, after P243 closes and the user approves
  add --deploy to --once to rebuild UI/x402 after the lock is released (never in shadow mode)
"""
import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from paper_desk import live  # noqa: E402
from paper_desk.store import LIVE_DIR  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--shadow", action="store_true", help="shadow mode: data dir must not be the live dir; no deploys")
    ap.add_argument("--data-dir", default=None)
    ap.add_argument("--seed-from", default=None, help="copy this state.json into an empty data dir")
    ap.add_argument("--once", action="store_true", help="one live pass on the live dir (cutover)")
    ap.add_argument("--deploy", action="store_true", help="with --once: run ui_build/snapshot + publish after unlock")
    ap.add_argument("--no-deploy", action="store_true", help="never deploy (default)")
    a = ap.parse_args(argv)

    if a.shadow:
        if not a.data_dir:
            ap.error("--shadow requires --data-dir")
        dd = os.path.realpath(a.data_dir)
        if dd == LIVE_DIR or dd.startswith(LIVE_DIR + os.sep):
            print("refusing: shadow data dir must be outside the live Paper Desk dir", file=sys.stderr)
            return 2
        if a.deploy:
            print("refusing: --deploy is not allowed in shadow mode", file=sys.stderr)
            return 2
        rep = live.run_pass(dd, shadow=True, seed_from=a.seed_from)
    elif a.once:
        dd = os.path.realpath(a.data_dir or LIVE_DIR)
        rep = live.run_pass(dd, shadow=False, allow_live=(dd == LIVE_DIR))
        # lock is released inside run_pass before any UI work
        if a.deploy and not a.no_deploy and rep.get("status") == "ok" and dd == LIVE_DIR:
            subprocess.run([sys.executable, os.path.join(HERE, "ui_build.py")], cwd=HERE, timeout=120)
    else:
        ap.error("choose --shadow or --once")
    print(json.dumps(rep, indent=1, default=str))
    return 0 if rep.get("status") in ("ok", "locked") else 1


if __name__ == "__main__":
    sys.exit(main())
