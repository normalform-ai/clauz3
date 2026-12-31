# A deliberately unsound trusted layer

**Do not install, copy or register this.** It exists to show a proof that holds
while the real effect does more than the contract says. The threat-model page
(`docs/explanation/threat-model.md`) walks through it and
`tests/test_unsound_stub.py` runs it.

`write_note` declares its path correctly, and its contract reads the declared
path correctly. Its body pastes that path into a shell command, so a path such
as `note.txt; touch extra.txt` writes a second file that no contract sees.
