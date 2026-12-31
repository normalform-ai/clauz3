r"""Warnings about literal values in a guarantee that are easy to misread.

A proof is about the exact string in the guarantee. A person approving it reads
glyphs, and two different strings can look the same. These checks point at the
characters, so the approver can compare the value with the one they meant.

They look only at the text of the request. A plain ASCII lookalike such as
``exarnple.com`` is flagged only when the string it resembles is also in the
guarantees; on its own it is just another name.
"""

import ast
import re
import unicodedata
from collections.abc import Iterable, Sequence

#: A value longer than this gets a warning. The cards never shorten a value,
#: but a long one wraps, and its end is what decides where it points.
LONG_VALUE = 100

#: Cyrillic and Greek letters drawn like a Latin one, and that Latin letter.
#: Spelled as escapes so this table can itself be read.
_LATIN_TWINS = {
    "\u0430": "a",
    "\u0435": "e",
    "\u043e": "o",
    "\u0440": "p",
    "\u0441": "c",
    "\u0443": "y",
    "\u0445": "x",
    "\u0456": "i",
    "\u0458": "j",
    "\u0455": "s",
    "\u04bb": "h",
    "\u0501": "d",
    "\u04cf": "l",
    "\u051b": "q",
    "\u051d": "w",
    "\u0410": "A",
    "\u0412": "B",
    "\u0415": "E",
    "\u041a": "K",
    "\u041c": "M",
    "\u041d": "H",
    "\u041e": "O",
    "\u0420": "P",
    "\u0421": "C",
    "\u0422": "T",
    "\u0423": "Y",
    "\u0425": "X",
    "\u0406": "I",
    "\u0408": "J",
    "\u0405": "S",
    "\u03bf": "o",
    "\u03b1": "a",
    "\u03bd": "v",
    "\u03c1": "p",
    "\u0391": "A",
    "\u0392": "B",
    "\u0395": "E",
    "\u0396": "Z",
    "\u0397": "H",
    "\u0399": "I",
    "\u039a": "K",
    "\u039c": "M",
    "\u039d": "N",
    "\u039f": "O",
    "\u03a1": "P",
    "\u03a4": "T",
    "\u03a5": "Y",
    "\u03a7": "X",
}
_SKELETON = str.maketrans(
    {**_LATIN_TWINS, "0": "o", "O": "o", "\u041e": "o", "\u039f": "o"}
    | {"1": "l", "I": "l", "|": "l", "\u0406": "l", "\u0399": "l"}
)
#: Characters that draw nothing although Python calls them printable: the rest of
#: Unicode's Default_Ignorable_Code_Point property, as inclusive ranges.
_BLANK_RANGES = (
    (0x034F, 0x034F),  # combining grapheme joiner
    (0x115F, 0x1160),  # Hangul fillers
    (0x17B4, 0x17B5),  # Khmer inherent vowels
    (0x180B, 0x180F),  # Mongolian variation selectors
    (0x3164, 0x3164),  # Hangul filler
    (0xFE00, 0xFE0F),  # variation selectors
    (0xFFA0, 0xFFA0),  # half-width Hangul filler
    (0xE0000, 0xE0FFF),  # tags and more variation selectors
)
_LOOKALIKE_SCRIPTS = ("CYRILLIC", "GREEK", "ARMENIAN", "CHEROKEE")


def value_warnings(guarantees: Sequence[str]) -> dict[str, list[str]]:
    r"""The warnings for each guarantee that has any, by its expression.

    >>> spoofed = "emails.only(['bob@ex\\u0430mple.com'])"
    >>> for warning in value_warnings([spoofed])[spoofed]:
    ...     print(warning)
    'bob@ex\u0430mple.com' mixes alphabets: U+0430 CYRILLIC SMALL LETTER A
    """
    warnings: dict[str, list[str]] = {guarantee: [] for guarantee in guarantees}
    seen: dict[str, tuple[str, str]] = {}
    for guarantee in warnings:
        for value in _string_values(guarantee):
            warnings[guarantee] += _single_value_warnings(value)
            twin, owner = seen.setdefault(_skeleton(value), (value, guarantee))
            if twin != value:
                # The agent chooses the order, so neither is known to be genuine:
                # warn beside both.
                for place in dict.fromkeys((owner, guarantee)):
                    warnings[place].append(
                        f"{_shown(twin)} and {_shown(value)} look alike "
                        "but are different"
                    )
    return {guarantee: found for guarantee, found in warnings.items() if found}


def _string_values(expression: str) -> list[str]:
    """The distinct string literals in ``expression``, in source order.

    A service that verifies nothing also shows guarantees that are not calls.
    Those are checked as one value, so nothing goes unchecked.

    >>> _string_values("fs.only([clauz3.FilePath('a.md'), 'b.md'], 3, 'b.md')")
    ['a.md', 'b.md']
    >>> _string_values("only bob")
    ['only bob']
    """
    try:
        tree = ast.parse(expression, mode="eval")
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return [expression]
    if not isinstance(tree.body, ast.Call):
        return [expression]
    constants = sorted(
        (
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ),
        key=lambda node: (node.lineno, node.col_offset),
    )
    return list(dict.fromkeys(str(node.value) for node in constants))


def _single_value_warnings(value: str) -> list[str]:
    r"""What is easy to misread in one value.

    >>> _single_value_warnings("bob@example.com ")
    ["'bob@example.com ' starts or ends with whitespace"]
    >>> print(*_single_value_warnings("n\u202eotes"))
    'n\u202eotes' has hidden characters: U+202E RIGHT-TO-LEFT OVERRIDE
    >>> [_single_value_warnings(v) for v in ("Jos\u00e9", "\u8868.pdf", "a\nb")]
    [[], [], []]
    """
    shown = _shown(value)
    found = []
    if hidden := [
        ch
        for before, ch in zip(" " + value, value, strict=False)
        if _is_hidden(ch)
        and ch not in "\n\t"
        # Emoji are commonly followed by this one, which asks for the colour form.
        and not (ch == "\ufe0f" and unicodedata.category(before) == "So")
    ]:
        found.append(f"{shown} has hidden characters: {_names(hidden)}")
    if styled := [ch for ch in value if _is_styled_ascii(ch)]:
        found.append(
            f"{shown} has styled versions of ordinary characters: {_names(styled)}"
        )
    if mixed := _disguised(value):
        found.append(f"{shown} mixes alphabets: {_names(mixed)}")
    if value != value.strip():
        found.append(f"{shown} starts or ends with whitespace")
    if len(value) > LONG_VALUE:
        found.append(
            f"{shown} is {len(value)} characters long: read it to the end in the call"
        )
    return found


def _is_hidden(ch: str) -> bool:
    return not ch.isprintable() or any(
        first <= ord(ch) <= last for first, last in _BLANK_RANGES
    )


def _is_styled_ascii(ch: str) -> bool:
    """Whether ``ch`` is a compatibility form of ASCII, such as a full-width letter."""
    plain = unicodedata.normalize("NFKC", ch)
    return (
        not ch.isascii()
        and ch.isprintable()
        and plain.isascii()
        and (len(plain) == 1 or plain.isalnum())
    )


def _disguised(value: str) -> list[str]:
    r"""The letters of ``value`` that pass for Latin ones.

    Either every letter from a script with lookalikes has a Latin twin, or a
    word mixes such a script with Latin. An ordinary name in those scripts, even
    with a Latin file extension, does neither.

    >>> [len(_disguised(v)) for v in ("p\u0430ypal", "\u0430.txt")]
    [1, 1]
    >>> _disguised("\u043e \u043f\u0440\u043e\u0435\u043a\u0442\u0435.txt")
    []
    """
    foreign = [ch for ch in value if _script(ch) in _LOOKALIKE_SCRIPTS]
    if all(ch in _LATIN_TWINS for ch in foreign) and sum(map(str.isalpha, value)) > 1:
        return foreign
    return [
        ch
        for word in re.findall(r"[^\W_]+", value)
        if "LATIN" in map(_script, word)
        for ch in word
        if _script(ch) in _LOOKALIKE_SCRIPTS
    ]


def _script(ch: str) -> str:
    return unicodedata.name(ch, "").split(" ", 1)[0] if ch.isalpha() else ""


def _skeleton(value: str) -> str:
    r"""``value`` with characters that look alike made the same.

    >>> _skeleton("bob@exarnple.com") == _skeleton("bob@example.com")
    True
    >>> _skeleton("b\u043eb@example.com ") == _skeleton("bob@example.com")
    True
    """
    visible = "".join(
        ch for ch in unicodedata.normalize("NFKC", value) if not _is_hidden(ch)
    )
    plain = visible.strip().translate(_SKELETON)
    return plain.replace("rn", "m").replace("vv", "w")


def _names(characters: Iterable[str]) -> str:
    return ", ".join(
        f"U+{ord(ch):04X} {unicodedata.name(ch, 'unnamed control character')}"
        for ch in dict.fromkeys(characters)
    )


def _shown(value: str) -> str:
    """``value`` with every non-ASCII character escaped, its middle cut if long."""
    if len(value) > LONG_VALUE:
        return f"{ascii(value[:40])}...{ascii(value[-40:])}"
    return ascii(value)
