"""The terminal QR renderer, ported from tatr's tests/test_web_qr.py."""

import io

import pytest
import segno

from clauz3.approvals import qr as qrmod

URL = f"http://192.168.1.23:8765/#key={'a' * 43}"


class Terminal(io.StringIO):
    def __init__(self, *, tty: bool = True, encoding: str = "utf-8") -> None:
        super().__init__()
        self._tty = tty
        self._encoding = encoding

    def isatty(self) -> bool:
        return self._tty

    @property
    def encoding(self) -> str:  # type: ignore[override]
        return self._encoding


def test_cells_map_all_half_block_color_pairs() -> None:
    text = qrmod.render_cells(qrmod.matrix_cells([[1, 1, 0, 0], [1, 0, 1, 0]]))
    assert text == (
        "\x1b[30;40m▀\x1b[30;47m▀\x1b[37;40m▀\x1b[37;47m▀" + qrmod.RESET + "\n"
    )


def test_an_odd_final_row_is_padded_with_light_modules() -> None:
    assert qrmod.matrix_cells([[1, 0]]) == [[(True, False), (False, False)]]


def test_uses_exact_url_medium_correction_and_standard_border(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    class StubQR:
        def symbol_size(self, *, border: int) -> tuple[int, int]:
            seen["symbol_border"] = border
            return 3, 3

        def matrix_iter(self, *, border: int):  # type: ignore[no-untyped-def]
            seen["matrix_border"] = border
            return iter(((0, 0, 0), (0, 1, 0), (0, 0, 0)))

    def make_qr(content: str, **options: object) -> StubQR:
        seen["content"] = content
        seen["options"] = options
        return StubQR()

    monkeypatch.setattr(segno, "make_qr", make_qr)
    assert qrmod.terminal_qr(URL) is not None
    assert seen == {
        "content": URL,
        "options": {"error": "M", "boost_error": False},
        "symbol_border": 4,
        "matrix_border": 4,
    }


def test_a_share_url_renders_compactly() -> None:
    result = qrmod.terminal_qr(URL)
    assert result is not None
    text, width = result
    lines = text.splitlines()
    assert width == 45
    assert len(lines) == 23
    assert {line.count("▀") for line in lines} == {width}


@pytest.mark.parametrize(
    ("tty", "encoding", "columns", "term"),
    [
        (False, "utf-8", 80, "xterm"),  # redirected output: never draw the credential
        (True, "ascii", 80, "xterm"),
        (True, "utf-8", 44, "xterm"),  # too narrow to scan
        (True, "utf-8", 80, "dumb"),
    ],
)
def test_skips_ineligible_output(
    monkeypatch: pytest.MonkeyPatch, tty: bool, encoding: str, columns: int, term: str
) -> None:
    monkeypatch.setenv("TERM", term)
    stream = Terminal(tty=tty, encoding=encoding)
    assert not qrmod.render_share_qr(stream, URL, columns=columns)
    assert stream.getvalue() == ""


def test_draws_explicit_color_blocks_on_a_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TERM", "xterm")
    stream = Terminal()
    assert qrmod.render_share_qr(stream, URL, columns=80)
    assert "\x1b[" in stream.getvalue()
    assert "▀" in stream.getvalue()


def test_keeps_its_colors_under_no_color(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("NO_COLOR", "1")
    stream = Terminal()
    assert qrmod.render_share_qr(stream, URL, columns=80)
    assert "\x1b[30;40m" in stream.getvalue()


def test_handles_only_data_overflow(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TERM", "xterm")
    stream = Terminal()

    def overflow(*_args: object, **_kwargs: object) -> None:
        raise segno.DataOverflowError

    monkeypatch.setattr(segno, "make_qr", overflow)
    assert not qrmod.render_share_qr(stream, "too long", columns=80)
    assert stream.getvalue() == ""

    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(segno, "make_qr", broken)
    with pytest.raises(RuntimeError, match="unexpected"):
        qrmod.render_share_qr(stream, "broken", columns=80)


def test_an_unsized_terminal_draws_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TERM", "xterm")

    class Unsized(Terminal):
        def fileno(self) -> int:
            raise OSError("no size")

    stream = Unsized()
    assert not qrmod.render_share_qr(stream, URL)
    assert stream.getvalue() == ""
