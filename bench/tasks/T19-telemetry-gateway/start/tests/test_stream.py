"""Sichtbare Tests für den inkrementellen Stream-Decoder."""

from __future__ import annotations

from pathlib import Path

import pytest

from gateway.errors import TruncatedFrame
from gateway.stream import FrameDecoder

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def read_fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_mixed_stream_decodes_all_frames() -> None:
    decoder = FrameDecoder()
    frames = decoder.feed(read_fixture("mixed_v1_v2.bin"))
    decoder.finish()
    assert [frame["version"] for frame in frames] == [1, 2, 1]
    assert [frame["type"] for frame in frames] == ["position", "position", "temperature"]
    assert decoder.stats.frames_total == 3
    assert decoder.stats.frames_by_version == {"1": 2, "2": 1}
    assert decoder.errors == []


def test_byte_at_a_time_matches_whole_stream() -> None:
    raw = read_fixture("mixed_v1_v2.bin")
    whole = FrameDecoder()
    expected = whole.feed(raw)
    whole.finish()

    chunked = FrameDecoder()
    actual = []
    for index in range(len(raw)):
        actual.extend(chunked.feed(raw[index : index + 1]))
    chunked.finish()
    assert actual == expected


def test_partial_tail_is_reported_on_finish() -> None:
    decoder = FrameDecoder()
    raw = read_fixture("mixed_v1_v2.bin")
    assert len(decoder.feed(raw[:-3])) == 2
    with pytest.raises(TruncatedFrame):
        decoder.finish()
    assert decoder.stats.truncated_frames == 1


def test_corrupt_frame_is_counted_and_skipped() -> None:
    decoder = FrameDecoder()
    raw = read_fixture("bad_v1_checksum.bin") + read_fixture("v2_door.bin")
    frames = decoder.feed(raw)
    decoder.finish()
    assert len(frames) == 1
    assert frames[0]["type"] == "door"
    assert decoder.stats.checksum_errors >= 1
    assert decoder.stats.resyncs >= 1
