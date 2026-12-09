"""live/ (the folder uploaded to the server) must match the project exactly.

If this test fails, run ``python -m scripts.sync_live`` and re-run the tests.
"""

from __future__ import annotations

import unittest

from scripts.sync_live import diff


class LiveFolderInSync(unittest.TestCase):
    def test_live_matches_project(self) -> None:
        missing, changed, extra = diff()
        self.assertEqual(
            (missing, changed, extra),
            ([], [], []),
            "live/ is out of date - run: python -m scripts.sync_live",
        )


if __name__ == "__main__":
    unittest.main()
