# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Jayson Leach
"""Command line. ``build`` is the user trigger for the neuPrint pull."""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from pathlib import Path

from fly_assets.cache import verify_cache
from fly_assets.fetch import pull_neurons
from fly_assets.serve import AssetServer
from fly_assets.token import TOKEN_HELP, TokenError, resolve_token


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fly-assets")
    sub = parser.add_subparsers(dest="cmd", required=True)

    build = sub.add_parser("build", help="pull neuPrint and write the cache")
    build.add_argument("--cache", type=Path, required=True)

    check = sub.add_parser("check", help="recompute the row hash and C3 layout")
    check.add_argument("--cache", type=Path, required=True)

    sub.add_parser("token-status", help="say whether a token is visible, not its value")

    serve = sub.add_parser("serve", help="serve the cache on 127.0.0.1")
    serve.add_argument("--cache", type=Path, required=True)
    serve.add_argument(
        "--fetch",
        action="store_true",
        help="on a cache miss, query neuPrint for one skeleton or one synapse set",
    )

    args = parser.parse_args(argv)
    if args.cmd == "token-status":
        _token, source = resolve_token()
        if source is None:
            print(TOKEN_HELP, file=sys.stderr)
            return 2
        print(f"neuPrint token: present from {source}")
        return 0
    if args.cmd == "build":
        try:
            summary = pull_neurons(args.cache)
        except TokenError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        except Exception as exc:  # noqa: BLE001 - one line, credential already scrubbed
            print(str(exc), file=sys.stderr)
            return 1
        print(json.dumps(summary, indent=2, sort_keys=True))
        return 0
    if args.cmd == "check":
        if not args.cache.is_dir():
            print(
                f"no cache at {args.cache}. The neuPrint pull has not been run. {TOKEN_HELP}",
                file=sys.stderr,
            )
            return 2
        problems = verify_cache(args.cache)
        if problems:
            print("\n".join(problems), file=sys.stderr)
            return 1
        print(f"{args.cache}: row hash and C3 manifest match the files")
        return 0
    if args.cmd == "serve":
        # Per-launch bearer token for this process. Not the neuPrint token, and not written down.
        serve_token = secrets.token_urlsafe(24)
        server = AssetServer(args.cache, serve_token, fetch_enabled=args.fetch)
        port = server.start()
        sys.stdout.write(json.dumps({"port": port, "token": serve_token}) + "\n")
        sys.stdout.flush()
        try:
            server.thread.join()
        except KeyboardInterrupt:
            pass
        finally:
            server.stop()
        return 0
    parser.error(f"unknown command {args.cmd}")
    return 2
