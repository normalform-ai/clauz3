"""Docs runtime tests against an in-process fake ``gog``; Google is never called.

The suite is unittest, like the Gmail one, because ``clauz3 test`` runs it
from an installed wheel where pytest may be absent. The effects module's
doctests run here too.
"""

import ast
import doctest
import inspect
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import deal

from clauz3.contract_metadata import describe_call

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import fake_gog  # noqa: E402
from cz3tools.google_workspace.docs.trusted import (  # noqa: E402
    contracts,
    effects,
)
from cz3tools.google_workspace.docs.trusted.schemas import Doc  # noqa: E402

#: Every gog Docs subcommand the library may run. None shares a document,
#: changes permissions, or touches Drive files other than creating one.
ALLOWED_SUBCOMMANDS = {"create", "info", "cat", "write", "find-replace"}


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None
) -> unittest.TestSuite:
    tests.addTests(doctest.DocTestSuite(effects))
    return tests


class FakeGogTestCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="fake-gog-")
        self.addCleanup(temporary.cleanup)
        self.log = Path(temporary.name) / "gog.log"
        environment = patch.dict(os.environ, {"FAKE_GOG_LOG": str(self.log)})
        environment.start()
        self.addCleanup(environment.stop)
        # Answer gog in process: no executable is looked up, so the real gog
        # cannot be reached however PATH or the platform resolves commands.
        runner = patch.object(effects.subprocess, "run", fake_gog.run)
        runner.start()
        self.addCleanup(runner.stop)
        for name in ("FAKE_GOG_REPLIES", "FAKE_GOG_FAIL"):
            os.environ.pop(name, None)

    def argvs(self) -> list[object]:
        return [call["argv"] for call in fake_gog.calls(self.log)]

    def created(self) -> Doc:
        return effects.create_doc("Meeting notes 2026-12-12")


class CreateTests(FakeGogTestCase):
    def test_creates_a_new_doc_and_marks_it_created(self) -> None:
        doc = self.created()
        self.assertEqual(
            self.argvs(),
            [
                [
                    "docs",
                    "create",
                    "--no-input",
                    "--json",
                    "--",
                    "Meeting notes 2026-12-12",
                ]
            ],
        )
        self.assertEqual(doc.id, "1newDocId")
        self.assertEqual(doc.title, "Meeting notes 2026-12-12")
        self.assertEqual(doc.origin, "created")
        self.assertEqual(doc.url, "https://docs.google.com/document/d/1newDocId/edit")

    def test_a_title_like_a_flag_is_passed_after_the_separator(self) -> None:
        os.environ["FAKE_GOG_REPLIES"] = (
            '{"create": {"file": {"id": "1x", "name": "--parent=1secret"}}}'
        )
        doc = effects.create_doc("--parent=1secret")
        self.assertEqual(
            self.argvs()[0],
            ["docs", "create", "--no-input", "--json", "--", "--parent=1secret"],
        )
        self.assertEqual(doc.url, "")

    def test_surrounding_whitespace_is_refused_before_gog_runs(self) -> None:
        with self.assertRaisesRegex(deal.PreContractError, "space, tab or newline"):
            effects.create_doc(" Notes")
        # Rarer whitespace the precondition does not name is refused at run
        # time, still before gog runs.
        with self.assertRaisesRegex(ValueError, "whitespace"):
            effects.create_doc("Notes\u00a0")
        self.assertEqual(self.argvs(), [])

    def test_a_title_gog_changed_is_an_error(self) -> None:
        os.environ["FAKE_GOG_REPLIES"] = (
            '{"create": {"file": {"id": "1x", "name": "Other"}}}'
        )
        with self.assertRaisesRegex(ValueError, "gog created 'Other'"):
            effects.create_doc("Notes")

    def test_an_unusable_document_id_is_an_error(self) -> None:
        for reported in ('""', '"-1x"'):
            os.environ["FAKE_GOG_REPLIES"] = (
                '{"create": {"file": {"id": ' + reported + ', "name": "Notes"}}}'
            )
            with self.assertRaisesRegex(ValueError, "unusable document ID"):
                effects.create_doc("Notes")

    def test_a_non_string_document_id_is_an_error(self) -> None:
        os.environ["FAKE_GOG_REPLIES"] = (
            '{"create": {"file": {"id": null, "name": "Notes"}}}'
        )
        with self.assertRaisesRegex(ValueError, "did not report the document"):
            effects.create_doc("Notes")


class OpenAndReadTests(FakeGogTestCase):
    def test_open_looks_up_metadata_and_marks_it_named(self) -> None:
        doc = effects.open_doc("1namedDocId")
        self.assertEqual(
            self.argvs(),
            [["docs", "info", "--no-input", "--json", "--", "1namedDocId"]],
        )
        self.assertEqual(
            (doc.id, doc.title, doc.origin), ("1namedDocId", "Team notes", "named")
        )

    def test_open_refuses_a_different_document(self) -> None:
        with self.assertRaisesRegex(ValueError, "reported document '1namedDocId'"):
            effects.open_doc("1otherDocId")

    def test_read_returns_the_text(self) -> None:
        self.assertEqual(effects.read_doc("1namedDocId"), "Agenda\n1. Status\n")
        self.assertEqual(
            self.argvs(), [["docs", "cat", "--no-input", "--json", "--", "1namedDocId"]]
        )

    def test_unexpected_output_is_an_error(self) -> None:
        os.environ["FAKE_GOG_REPLIES"] = '{"cat": ["not", "an", "object"]}'
        with self.assertRaisesRegex(ValueError, "unexpected Docs result"):
            effects.read_doc("1namedDocId")


class EditTests(FakeGogTestCase):
    def test_append_sends_the_text_unchanged_on_stdin(self) -> None:
        text = "--looks-like-a-flag\nquotes ' \" and $(not-a-command)\n"
        effects.append_text(self.created(), text)
        write = fake_gog.calls(self.log)[1]
        self.assertEqual(
            write["argv"],
            ["docs", "write", "--no-input", "--json", "--file=-", "--", "1newDocId"],
        )
        self.assertEqual(write["stdin"], text)

    def test_replace_matches_case_and_returns_the_count(self) -> None:
        count = effects.replace_text(self.created(), "Risks", "Risks and blockers")
        self.assertEqual(count, 1)
        self.assertEqual(
            self.argvs()[1],
            [
                "docs",
                "find-replace",
                "--no-input",
                "--json",
                "--match-case",
                "--",
                "1newDocId",
                "Risks",
                "Risks and blockers",
            ],
        )

    def test_failure_propagates_without_a_retry(self) -> None:
        doc = self.created()
        os.environ["FAKE_GOG_FAIL"] = "write"
        with self.assertRaises(subprocess.CalledProcessError):
            effects.append_text(doc, "text")
        self.assertEqual(len(self.argvs()), 2)


class EncodingTests(FakeGogTestCase):
    def test_non_ascii_text_round_trips_as_utf8(self) -> None:
        os.environ["FAKE_GOG_REPLIES"] = json.dumps(
            {"create": {"file": {"id": "1x", "name": "Café notes ✓"}}}
        )
        # fake_gog.run refuses any encoding but UTF-8, whatever the locale.
        doc = effects.create_doc("Café notes ✓")
        effects.append_text(doc, "Ünïcödé agenda — 議題\n")
        self.assertEqual(doc.title, "Café notes ✓")
        self.assertEqual(
            fake_gog.calls(self.log)[1]["stdin"], "Ünïcödé agenda — 議題\n"
        )


class FakeGogShapeTests(FakeGogTestCase):
    def test_the_fake_refuses_an_unexpected_argument_shape(self) -> None:
        # The effects' argv is checked exactly, not merely by subcommand.
        with self.assertRaises(subprocess.CalledProcessError):
            effects._gog("write", "--no-input", "--json", "--", "1newDocId")


class NeverSharesTests(FakeGogTestCase):
    def test_the_tool_set_is_pinned(self) -> None:
        tree = ast.parse(inspect.getsource(effects))
        trusted = {
            node.name
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and any(ast.unparse(d) == "clauz3.trusted" for d in node.decorator_list)
        }
        self.assertEqual(
            trusted,
            {"create_doc", "open_doc", "read_doc", "append_text", "replace_text"},
        )

    def test_every_tool_runs_only_document_subcommands(self) -> None:
        doc = self.created()
        effects.append_text(doc, "text")
        effects.replace_text(doc, "a", "b")
        effects.read_doc(doc.id)
        effects.open_doc("1namedDocId")
        used = {argv[1] for argv in self.argvs()}  # type: ignore[index]
        self.assertEqual(used, ALLOWED_SUBCOMMANDS)

    def test_the_manifest_states_the_property(self) -> None:
        manifest = (
            HERE.parent / "cz3tools/google_workspace/docs/clauz3.yaml"
        ).read_text()
        self.assertIn("no tool\n  that shares a document", manifest)


class DescriptionTests(unittest.TestCase):
    def test_every_docs_contract_has_a_renderable_description(self) -> None:
        arguments: dict[str, list[object]] = {
            "no_guarantees": [],
            "read_only": [],
            "only_read_docs": [["1namedDocId"]],
            "reads_at_most": [1],
            "only_new_docs": [],
            "only_edit_docs": [["1namedDocId"]],
            "no_edits": [],
            "docs_created_at_most": [1],
            "only_titles": [["Meeting notes"]],
            "titles_start_with": ["Meeting notes "],
            "no_text_contains": ["secret"],
        }
        public = {
            name
            for name, value in inspect.getmembers(contracts, inspect.isfunction)
            if value.__module__ == contracts.__name__
        }
        self.assertEqual(public, set(arguments))
        for name, args in arguments.items():
            with self.subTest(name=name):
                result = describe_call(getattr(contracts, name), args=args, kwargs={})
                self.assertIsNotNone(result)

    def test_an_empty_banned_substring_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "nonempty substring"):
            contracts.no_text_contains("")

    def test_an_empty_title_prefix_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "nonempty prefix"):
            contracts.titles_start_with("")

    def test_no_text_contains_says_it_is_per_call(self) -> None:
        result = describe_call(contracts.no_text_contains, args=["x"], kwargs={})
        assert result is not None
        self.assertIn("No single text", str(result["text"]))


if __name__ == "__main__":
    unittest.main()
