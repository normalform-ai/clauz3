from unsoundtrusted import contracts as notes
from unsoundtrusted.effects import write_note

import clauz3


@clauz3.guarantee(notes.writes_only("note.txt; touch extra.txt"))
def main() -> None:
    write_note("note.txt; touch extra.txt", "hello")
