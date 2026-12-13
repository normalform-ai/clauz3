set shell := ["bash", "-cu"]

example-justfiles := `find examples -mindepth 2 -maxdepth 2 -name Justfile | sort | paste -sd' ' -`
example-roots := `find examples -mindepth 1 -maxdepth 1 -type d | sort | paste -sd: -`
fixture-roots := `find tests/fixtures -mindepth 1 -maxdepth 1 -type d | sort | paste -sd: -`
stdlib-justfiles := `find src/clauz3/stdlib -name Justfile | sort | paste -sd' ' -`

# Every proof case is proved once, by pytest's exact-conclusion tables, and
# the Justfiles' lint and runtime checks run under pytest too
# (tests/test_bundled_suites.py), so the per-Justfile suites are not repeated.
test: pytest check node-test

# Install a user-wide clauz3 command backed by this checkout's source.
install-editable:
    uv tool install --editable .

# Refresh the editable tool and its dependencies after package metadata changes.
reinstall:
    uv tool install --editable . --reinstall

# CLAUZ3_STABLE_REPO, _DIR, _PORT and _SLACK_REPO override the defaults;
# docs/development/testing-builds.md describes both recipes.

# Update and reinstall the global clauz3 from ~/repos/clauz3 main, then serve it on 8765.
stable bridges="":
    scripts/dev-server.sh stable {{quote(bridges)}}

# Serve a branch, PR number or worktree path on a free port, leaving the global install alone.
try target dir="":
    CLAUZ3_INVOCATION_DIR={{quote(invocation_directory())}} scripts/dev-server.sh try {{quote(target)}} {{quote(dir)}}

# One worker per core; tests stay isolated because each worker is its own process.
pytest:
    uv run pytest -n auto

web-assets := "src/clauz3/sessions/web src/clauz3/approvals/web"

# Syntax-check the web scripts and run their node unit tests.
node-test:
    for script in `find {{web-assets}} -name '*.js' | sort`; do \
        node --check "$script" || exit "$?"; \
    done
    node --test tests/web/*.test.mjs

# Re-record the tutorial video, README GIF and workspace screenshot.
# Runs the real agent: needs its login, ffmpeg and Playwright's Chromium.
docs-videos:
    uv run --with playwright python scripts/record_ui_videos.py

# The fast CI tier for changes that touch only web assets.
ui-test: node-test
    uv run pytest -n auto tests/test_workspace.py tests/test_workspace_files.py tests/test_workspace_libraries.py tests/test_approval_profiles.py tests/test_start.py

differential runs="8" rows="3":
    uv run python -m clauz3.differential --root . --runs {{runs}} --max-rows {{rows}}

# Prove a trivial program through the session worker with every core busy.
load-test:
    uv run pytest -s -m load tests/test_proof_under_load.py

# The explicit marker overrides pyproject.toml's default corpus exclusion.
differential-test:
    uv run pytest -s -m differential_corpus tests/test_differential_corpus.py

check:
    uv run ruff check .
    uv run ruff format --check .
    MYPYPATH="src:src/clauz3/stdlib/auth:src/clauz3/stdlib/google_workspace:{{example-roots}}:{{fixture-roots}}" uv run mypy src tests examples
    uv run python -m clauz3.libraries.contract_schema --output docs/reference/contracts.linkml.json --check
    uv run python -c "from clauz3.libraries.manifest import main; main()"

# Regenerate the LinkML catalog without importing the trusted libraries.
contract-schema:
    uv run python -m clauz3.libraries.contract_schema --output docs/reference/contracts.linkml.json

# The example and bundled-library Justfiles end to end, as `clauz3 test` runs
# them. Not part of `just test`: pytest already covers everything they check.
examples:
    for justfile in {{example-justfiles}}; do \
        just -f "$justfile" test || exit "$?"; \
    done

stdlib:
    for justfile in {{stdlib-justfiles}}; do \
        just -f "$justfile" test || exit "$?"; \
    done

docs:
    uv run --group docs mkdocs build --strict

serve-docs port="8077":
    uv run --group docs mkdocs serve --dev-addr 127.0.0.1:{{port}}

# Manifest runtime validation is generated from the library-owned LinkML schema.
library-schema:
    uv run --no-project --with linkml==1.12.0 python docs/scripts/library-schema.py

library-schema-check:
    uv run --no-project --with linkml==1.12.0 python docs/scripts/library-schema.py --check
