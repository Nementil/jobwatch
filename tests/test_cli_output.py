"""The console report must not crash on a title the output stream cannot encode."""
import io
import sys

import pytest

from jobwatch.cli import tolerant_output


def cp1252_stream() -> io.TextIOWrapper:
    """What sys.stdout is on Windows when output is redirected to a file or a pipe."""
    return io.TextIOWrapper(io.BytesIO(), encoding="cp1252")


def test_a_redirected_windows_stream_rejects_a_polish_title():
    # The failure being guarded against, so the next test proves something.
    stream = cp1252_stream()
    with pytest.raises(UnicodeEncodeError):
        stream.write("Młodszy tester")
        stream.flush()


def test_tolerant_output_lets_the_title_through(monkeypatch):
    stream = cp1252_stream()
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(sys, "stderr", cp1252_stream())

    tolerant_output()
    print("Młodszy tester, Łódź")
    stream.flush()

    assert stream.buffer.getvalue().decode("cp1252").strip() == "M?odszy tester, ?ód?"


def test_tolerant_output_accepts_a_stream_without_reconfigure(monkeypatch):
    # pytest's own capture, a GUI text widget: not every stdout is a TextIOWrapper.
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(sys, "stderr", io.StringIO())

    tolerant_output()
    print("Młodszy tester")

    assert sys.stdout.getvalue().strip() == "Młodszy tester"
