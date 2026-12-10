"""``python -m nsad_control`` - run the local demo backend."""
from __future__ import annotations

import argparse
import os
import sys

import uvicorn

from .app import create_app

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def main() -> None:
    parser = argparse.ArgumentParser(description="NSAD-Control demo backend (shadow mode, local only)")
    parser.add_argument("--host", default=os.environ.get("NSAD_CONTROL_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("NSAD_CONTROL_PORT", "8765")))
    args = parser.parse_args()
    if args.host not in LOOPBACK and "NSAD_CONTROL_ALLOW_RESTART" not in os.environ:
        # The restart endpoint replaces the process; never expose it beyond this machine by default.
        os.environ["NSAD_CONTROL_ALLOW_RESTART"] = "0"
        print(f"nsad_control: listening on {args.host}; backend restart endpoint disabled", file=sys.stderr)
    uvicorn.run(create_app(), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
