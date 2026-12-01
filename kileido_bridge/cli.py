"""Command-line entry points for the bridge process. KiCad's IPC API (kicad_reader, through
kipy) is imported only by the commands that talk to a running KiCad: `dump --board` reads a
saved board with KiCad's own Python alone (board_file), so that Python can run it."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import flex_checks
from .board_specs import read_appearance
from .model import to_jsonable
from .protocol import snapshot_frames
from .server import DEFAULT_PORT, BridgeServer


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m kileido_bridge")
    commands = parser.add_subparsers(dest="command", required=True)
    dump = commands.add_parser("dump", help="Read the open KiCad board into OUTPUT.kls (Blender) or .json")
    dump.add_argument("output", type=Path)
    dump.add_argument("--timeout-ms", type=int, default=3000)
    dump.add_argument("--board", type=Path, metavar="BOARD.kicad_pcb",
                      help="read this saved board instead, with no KiCad running (KiCad's Python reads it)")
    bridge = commands.add_parser("bridge", help="Serve the open KiCad board live to Blender")
    bridge.add_argument("--port", type=int, default=DEFAULT_PORT)
    bridge.add_argument("--connections", type=int, default=4)
    bridge.add_argument("--poll-ms", type=int, default=200)
    return parser


def _read(args: argparse.Namespace):
    """(snapshot, saved board path): the saved board named by --board, else the board open in KiCad."""
    if args.board is not None:
        from . import board_file
        from .hatch import on_path  # PATH only, never the current folder
        return board_file.read(args.board, kicad_cli=on_path("kicad-cli")), str(args.board.resolve())
    from .kicad_reader import connect_board, read_snapshot, saved_board_path
    board = connect_board(timeout_ms=args.timeout_ms)
    return read_snapshot(board), saved_board_path(board)


def _run_dump(args: argparse.Namespace) -> int:
    try:
        snapshot, board_path = _read(args)
    except Exception as exc:
        print(f"KiCad read failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    if args.output.suffix == ".kls":  # binary frames: what Blender's "Load dump" reads
        appearance = read_appearance(board_path)
        args.output.write_bytes(b"".join(snapshot_frames(
            snapshot, board_path=board_path, appearance=appearance,
            flex=flex_checks.report(snapshot, appearance.get("flex_stack", {})))))
    else:  # JSON: for people and debugging
        args.output.write_text(json.dumps(to_jsonable(snapshot), indent=2), encoding="utf-8")
    print(json.dumps({"board_name": snapshot.board_name,
                      "counts": {"tracks": len(snapshot.tracks), "arcs": len(snapshot.arcs),
                                 "vias": len(snapshot.vias), "pads": len(snapshot.pads),
                                 "footprints": len(snapshot.footprints), "zone_fills": len(snapshot.zones)},
                      "read_timings_ms": snapshot.read_timings_ms,
                      "warnings": snapshot.warnings,
                      "output": str(args.output)}))
    return 0


def _run_bridge(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    from .kicad_reader import connect_reader
    from .loop import BridgeRuntime
    if args.poll_ms < 20 or args.connections < 1:
        parser.error("--poll-ms must be at least 20 and --connections at least 1")
    server = BridgeServer(port=args.port)
    runtime = BridgeRuntime(server,
                            connector=lambda: connect_reader(connections=args.connections),
                            poll_interval_s=args.poll_ms / 1000)
    print(json.dumps({"host": "127.0.0.1", "port": server.port, "token": server.token}), flush=True)
    try:
        runtime.run_forever()
    except KeyboardInterrupt:
        pass  # Ctrl+C is the normal way to stop the bridge
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "dump":
        return _run_dump(args)
    return _run_bridge(args, parser)  # the only other subcommand; argparse rejects unknown ones
