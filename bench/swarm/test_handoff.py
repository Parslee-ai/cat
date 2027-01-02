import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import handoff


class Handoff(unittest.TestCase):
    def test_only_the_pinned_bundle_can_reach_the_runner(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()

            def fake_build(language, dest, phase):
                dest.mkdir()
                (dest / "lexer").write_bytes(b"executable")
                (dest / "dependency").write_bytes(b"context")

            with patch.object(handoff, "build", fake_build), patch.object(
                handoff, "context", return_value={"commit": "base"}
            ) as context, patch.object(handoff.exact, "execute") as execute:
                execute.return_value = [(handoff.SUITES["rust"][1], True)]
                digest = handoff.produce(folder, "A", "rust")
                execute.reset_mock()
                for key, machine, language in [
                    ("wrong", "B", "rust"),
                    (digest, "A", "rust"),
                    (digest, "B", "csharp"),
                ]:
                    with self.assertRaises(ValueError):
                        handoff.receive(folder, key, machine, language)
                for change in (
                    {"commit": "new"},
                    {"commit": "base", "image_version": "new"},
                ):
                    context.return_value = change
                    with self.assertRaises(ValueError):
                        handoff.receive(folder, digest, "B", "rust")
                context.return_value = {"commit": "base"}
                (folder / "rust/dependency").write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "bundle mismatch"):
                    handoff.receive(folder, digest, "B", "rust")
                execute.assert_not_called()

    @unittest.skipUnless(os.getenv("CAT_HANDOFF_LOCAL"), "requires .NET 10 and rustc")
    def test_local_rehearsal_preserves_named_failures(self):
        for language in handoff.SUITES:
            with self.subTest(language=language), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp).resolve()
                digest = handoff.produce(folder, "simulated-first", language)
                handoff.receive(folder, digest, "simulated-second", language)
