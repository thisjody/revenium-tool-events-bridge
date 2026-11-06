"""Following the input file: restarts, replacement, truncation, oversized and blank lines."""

import os

import pytest

from conftest import RecordingSender
from helpers import tool_line
from revenium_tool_events import Bridge, Config, Store


def test_a_file_replaced_while_stopped_is_read_from_the_start(tmp_path):
    src = tmp_path / "in.jsonl"
    src.write_bytes(tool_line(1))
    sender = RecordingSender()
    b1 = Bridge(Store(str(tmp_path / "s.db")), sender)
    b1.process_file(str(src)); b1.flush(); b1.close()
    # A new file (new inode) at the same path, longer than the old offset.
    new = tmp_path / "in.new"
    new.write_bytes(tool_line(2) + tool_line(3))
    os.replace(new, src)
    b2 = Bridge(Store(str(tmp_path / "s.db")), sender)
    b2.process_file(str(src)); b2.flush()
    tids = [tid for tid, _ in sender.sends]
    assert len(tids) == 3 and len(set(tids)) == 3


def test_a_restart_on_the_same_file_resumes_and_reads_appends(tmp_path):
    src = tmp_path / "in.jsonl"
    src.write_bytes(tool_line(1))
    sender = RecordingSender()
    b1 = Bridge(Store(str(tmp_path / "s.db")), sender)
    b1.process_file(str(src)); b1.flush(); b1.close()
    b2 = Bridge(Store(str(tmp_path / "s.db")), sender)
    assert b2.process_file(str(src)) == 0          # nothing new; offset == size must not restart from 0
    with open(src, "ab") as fh:
        fh.write(tool_line(2))
    assert b2.process_file(str(src)) == 1
    b2.flush()
    assert len(sender.sends) == 2


def _cfg_lines(tmp_path, data, config, restart=False):
    src = tmp_path / "in.jsonl"
    src.write_bytes(data)
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, config)
    n = bridge.process_file(str(src))
    bridge.flush()
    if restart:
        bridge.close()
        bridge = Bridge(Store(str(tmp_path / "s.db")), sender, config)
        assert bridge.process_file(str(src)) == 0
        bridge.flush()
    return n, sender


def test_an_oversized_line_between_good_lines_keeps_the_offset_right(tmp_path):
    big = b'{"x": "' + b"z" * 5000 + b'"}\n'
    n, sender = _cfg_lines(tmp_path, tool_line(1) + big + tool_line(2), Config(max_line_bytes=4096), restart=True)
    assert n == 2 and len(sender.sends) == 2


def test_a_line_of_exactly_the_limit_is_read(tmp_path):
    line = tool_line(1)
    n, sender = _cfg_lines(tmp_path, line, Config(max_line_bytes=len(line)))
    assert n == 1 and len(sender.sends) == 1


def test_an_oversized_line_longer_than_one_chunk_is_skipped_whole(tmp_path):
    big = b'{"x": "' + b"z" * (3 * 1024 * 1024) + b'"}\n'
    n, sender = _cfg_lines(tmp_path, big + tool_line(1), Config(max_line_bytes=1024), restart=True)
    assert len(sender.sends) == 1


def test_a_blank_line_advances_the_offset(tmp_path):
    n, sender = _cfg_lines(tmp_path, tool_line(1) + b"\n" + tool_line(2), None, restart=True)
    assert len(sender.sends) == 2


@pytest.mark.parametrize("last", [b"\n", b'{"x": "' + b"z" * 5000 + b'"}\n'])
def test_the_offset_after_a_final_blank_or_oversized_line_survives_a_restart(tmp_path, last):
    _, sender = _cfg_lines(tmp_path, tool_line(1) + last, Config(max_line_bytes=4096), restart=True)
    assert len(sender.sends) == 1


def test_an_unfinished_oversized_line_reads_zero_lines(tmp_path):
    n, _ = _cfg_lines(tmp_path, b'{"x": "' + b"z" * 5000, Config(max_line_bytes=1024))
    assert n == 0


def test_a_missing_input_reads_zero_lines(tmp_path):
    assert Bridge(Store(str(tmp_path / "s.db")), None).process_file(str(tmp_path / "nope")) == 0


def test_a_file_truncated_in_place_while_stopped_is_read_from_0(tmp_path):
    src = tmp_path / "in.jsonl"
    src.write_bytes(tool_line(1) + tool_line(2))
    sender = RecordingSender()
    b1 = Bridge(Store(str(tmp_path / "s.db")), sender)
    b1.process_file(str(src)); b1.flush(); b1.close()
    with open(src, "r+b") as fh:            # same inode, shorter content
        fh.truncate(0); fh.write(tool_line(3))
    b2 = Bridge(Store(str(tmp_path / "s.db")), sender)
    assert b2.process_file(str(src)) == 1
    b2.flush()
    assert len(sender.sends) == 3
    b2.close()
    b3 = Bridge(Store(str(tmp_path / "s.db")), sender)   # and the stored file id survives the restart
    assert b3.process_file(str(src)) == 0
