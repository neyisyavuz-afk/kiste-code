"""Kommandozeilenschnittstelle des Telemetrie-Gateways."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .errors import ProtocolError
from .stream import FrameDecoder


def _read_input(path: str) -> bytes:
    if path == "-":
        return sys.stdin.buffer.read()
    return Path(path).read_bytes()


def _render_frame(frame: dict, as_json: bool) -> str:
    if as_json:
        return json.dumps(frame, ensure_ascii=False, separators=(",", ":"))
    payload = frame["payload"]
    return (
        f"v{frame['version']} {frame['type']} "
        f"{payload.get('device_id', '?')} {payload.get('timestamp_ms', '?')}"
    )


def _decode(path: str, as_json: bool) -> int:
    try:
        raw = _read_input(path)
    except OSError as error:
        print(f"gateway: cannot read {path}: {error}", file=sys.stderr)
        return 1

    decoder = FrameDecoder()
    frames = decoder.feed(raw)
    finish_error: ProtocolError | None = None
    try:
        decoder.finish()
    except ProtocolError as error:
        finish_error = error

    for frame in frames:
        print(_render_frame(frame, as_json))
    for error in decoder.errors:
        print(f"gateway: {type(error).__name__}: {error}", file=sys.stderr)

    if decoder.errors or finish_error is not None:
        return 2
    return 0


def _stats(path: str, as_json: bool) -> int:
    try:
        raw = _read_input(path)
    except OSError as error:
        print(f"gateway: cannot read {path}: {error}", file=sys.stderr)
        return 1

    decoder = FrameDecoder()
    decoder.feed(raw)
    try:
        decoder.finish()
    except ProtocolError:
        pass

    snapshot = decoder.stats.snapshot()
    if as_json:
        print(json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")))
    else:
        for key, value in snapshot.items():
            print(f"{key}: {value}")
    return 2 if decoder.errors else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gateway",
        description="Nordlicht Telemetrie-Gateway: Frames prüfen und decodieren.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    decode_parser = subparsers.add_parser("decode", help="Frames als JSON oder Text ausgeben")
    decode_parser.add_argument("path", help="Binärdatei oder - für stdin")
    decode_parser.add_argument("--json", action="store_true", help="eine JSON-Zeile je Frame")

    stats_parser = subparsers.add_parser("stats", help="Betriebszähler eines Streams ausgeben")
    stats_parser.add_argument("path", help="Binärdatei oder - für stdin")
    stats_parser.add_argument("--json", action="store_true", help="Zähler als JSON-Objekt")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "decode":
        return _decode(args.path, args.json)
    if args.command == "stats":
        return _stats(args.path, args.json)
    parser.error("unknown command")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
