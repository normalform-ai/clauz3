"""Text predicates that contracts can use and the prover can decide."""

import string

_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def fold_ascii_case(text: str) -> str:
    """Lowercase the ASCII letters ``A``-``Z`` and leave every other character.

    Unlike ``str.lower`` and ``str.casefold`` this never changes a string's
    length and never touches a non-ASCII character.

    >>> fold_ascii_case("GATTaca-Ä")
    'gattaca-Ä'
    """
    return text.translate(_ASCII_LOWER)


def contains_ignoring_ascii_case(text: str, needle: str) -> bool:
    """Whether ``needle`` occurs in ``text``, ignoring the case of ASCII letters.

    The letters ``A``-``Z`` and ``a``-``z`` match either case. Every other
    character, including accented and non-Latin letters, must match exactly.
    Use it in a relation lambda where a plain ``needle in text`` would let a
    differently cased spelling through, such as a lowercase DNA sequence
    checked against an uppercase motif:

    >>> contains_ignoring_ascii_case("ttgacagctagctcagtcc", "GACAGC")
    True
    >>> "GACAGC" in "ttgacagctagctcagtcc"
    False
    >>> contains_ignoring_ascii_case("GATTACA", "ttx")
    False
    >>> contains_ignoring_ascii_case("anything", "")
    True
    >>> contains_ignoring_ascii_case("STRASSE", "straße")
    False

    In a relation lambda the prover needs ``needle`` to be a fixed string, a
    literal or a contract argument; ``text`` may be any string of the matched
    effect. See "Relation Lambda Syntax" in ``docs/reference/python-subset.md``.
    """
    return fold_ascii_case(needle) in fold_ascii_case(text)
