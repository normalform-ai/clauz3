"""DELIBERATELY UNSOUND. A negative example: never copy or install this layer."""

import subprocess

import clauz3


@clauz3.requires(lambda path, text: len(path) > 0, message="path must be non-empty")
@clauz3.trusted
def write_note(path: str, text: str) -> None:
    """Write text to path. BUG: the shell reads path as part of a command."""
    subprocess.run(f"cat > {path}", shell=True, input=text, text=True, check=True)
