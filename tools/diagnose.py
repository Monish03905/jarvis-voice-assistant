#!/usr/bin/env python3
"""Create a shareable diagnostics bundle (zip) for JARVIS troubleshooting."""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config as cfg  # noqa: E402
from backend import diagnostics  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="Folder for the bundle (default: data/diagnostics)")
    parser.add_argument("--no-logs", action="store_true", help="Skip the redacted log tail")
    args = parser.parse_args()

    data = diagnostics.collect(include_logs=True, include_network=True)
    logs = data.pop("log_tail", [])

    out = Path(args.out) if args.out else Path(cfg.DATA_DIR) / "diagnostics"
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = out / f"jarvis-diagnostics-{stamp}.zip"

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr(
            "diagnostics.json", json.dumps(data, indent=2, ensure_ascii=False),
        )
        if logs and not args.no_logs:
            bundle.writestr("jarvis.log.tail", "\n".join(logs))

    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
