from caprover_mcp.logs import (
    demux_docker_stream,
    redact,
    runtime_log_text,
    select_lines,
    sort_by_timestamp,
)

from .fake_caprover import docker_frames


def test_docker_frames_are_demuxed_and_ansi_stripped():
    raw = docker_frames((1, "\x1b[32mINFO\x1b[0m started\n"), (2, "ERROR boom é\n"))
    assert runtime_log_text(raw.hex()) == "INFO started\nERROR boom é\n"


def test_tty_logs_without_frames_are_kept():
    raw = b"plain line\nsecond\n"
    assert demux_docker_stream(raw) == raw


def test_non_hex_payload_is_treated_as_text():
    assert runtime_log_text("not hex at all") == "not hex at all"


def test_select_lines_tail_and_filter():
    lines = ["a info", "b ERROR x", "c error y", "d info", ""]
    assert select_lines(lines, tail=2) == ["c error y", "d info"]
    assert select_lines(lines, tail=10, contains="error") == ["b ERROR x", "c error y"]


def test_redact_hides_secret_values_but_not_short_ones():
    lines = ["connect postgres://u:s3cretpass@db", "flag on"]
    assert redact(lines, ["s3cretpass", "on"]) == [
        "connect postgres://u:[REDACTED]@db",
        "flag on",
    ]


def test_task_logs_are_merged_by_timestamp():
    lines = [
        "2026-11-29T07:17:55.98Z task2 b",
        "2026-11-29T07:17:27.381134362Z task1 a",
        "  continuation of a",
        "2026-11-29T07:17:55.9Z task1 later",
    ]
    assert sort_by_timestamp(lines) == [
        "2026-11-29T07:17:27.381134362Z task1 a",
        "  continuation of a",
        "2026-11-29T07:17:55.9Z task1 later",
        "2026-11-29T07:17:55.98Z task2 b",
    ]
    assert sort_by_timestamp(["no", "timestamps"]) == ["no", "timestamps"]
