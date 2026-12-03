"""Compact terminal QR codes for the remote-control share URL.

Ported from tatr's renderer: two QR modules per character cell, drawn with an
upper half block whose foreground is the top module and background the bottom
one, in explicit black and white so any terminal theme keeps the contrast.
tatr draws through rich; clauz3 writes the same standard ANSI colors itself.

The QR holds the remote credential, so it is drawn only on an interactive
terminal that can show it faithfully: never to a pipe, a file or a log.
"""

import os
from collections.abc import Sequence
from typing import TextIO

import segno

BLOCK = "\N{UPPER HALF BLOCK}"
RESET = "\x1b[0m"
#: (top dark, bottom dark) -> foreground;background, in standard ANSI colors.
_CELL_STYLES = {
    (False, False): "37;47",
    (False, True): "37;40",
    (True, False): "30;47",
    (True, True): "30;40",
}


def matrix_cells(matrix: Sequence[Sequence[int]]) -> list[list[tuple[bool, bool]]]:
    """Pair rows of QR modules into (top, bottom) cells, padding with light.

    >>> matrix_cells([[1, 1, 0, 0], [1, 0, 1, 0]])
    [[(True, True), (True, False), (False, True), (False, False)]]
    >>> matrix_cells([[1, 0]])
    [[(True, False), (False, False)]]
    """
    light = [0] * len(matrix[0])
    return [
        [
            (bool(top), bool(bottom))
            for top, bottom in zip(
                matrix[row],
                matrix[row + 1] if row + 1 < len(matrix) else light,
                strict=True,
            )
        ]
        for row in range(0, len(matrix), 2)
    ]


def render_cells(cells: list[list[tuple[bool, bool]]]) -> str:
    """ANSI text for paired cells, each line reset at its end.

    >>> render_cells([[(True, False)]]) == "\\x1b[30;47m" + BLOCK + RESET + "\\n"
    True
    """
    return "".join(
        "".join(f"\x1b[{_CELL_STYLES[cell]}m{BLOCK}" for cell in line) + RESET + "\n"
        for line in cells
    )


def terminal_qr(url: str) -> tuple[str, int] | None:
    """The QR for exactly ``url`` and its width in cells, or ``None`` if too long."""
    try:
        qr = segno.make_qr(url, error="M", boost_error=False)
    except segno.DataOverflowError:
        return None
    width, _height = qr.symbol_size(border=4)
    matrix = [list(row) for row in qr.matrix_iter(border=4)]
    return render_cells(matrix_cells(matrix)), int(width)


def _can_show(stream: TextIO) -> bool:
    if not stream.isatty() or os.environ.get("TERM") == "dumb":
        return False
    encoding = getattr(stream, "encoding", None)
    if encoding is None:
        return False
    try:
        BLOCK.encode(encoding)
    except (LookupError, UnicodeEncodeError):
        return False
    return True


def render_share_qr(stream: TextIO, url: str, *, columns: int | None = None) -> bool:
    """Draw the QR for ``url`` on ``stream`` if it can be scanned there.

    Returns ``False``, writing nothing, for a stream that is not an interactive
    terminal, a ``TERM=dumb`` terminal, an encoding without the half block, or
    a terminal narrower than the code. ``NO_COLOR`` is ignored on purpose: the
    colors are the data.
    """
    if not _can_show(stream):
        return False
    result = terminal_qr(url)
    if result is None:
        return False
    text, width = result
    if columns is None:
        try:
            columns = os.get_terminal_size(stream.fileno()).columns
        except OSError:  # some ptys report no size: leave it to the sheet
            return False
    available = columns
    if width > available:
        return False
    stream.write(text)
    stream.flush()
    return True
