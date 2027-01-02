"""Input files must be closed when a row is rejected (Windows cannot delete open files)."""
import builtins
import os
import tempfile
import unittest
from unittest import mock

from cost_governance.adapters import CLAUDE_CODE_REQUIRED, CUR_REQUIRED, InputError, \
    read_claude_code_csv, read_cur_csv
from cost_governance.identity import load_identity_map
from cost_governance.reconcile import load_reference


class ClosedOnErrorTest(unittest.TestCase):
    def assert_closed_after_error(self, reader, header, row):
        opened = []

        def spy(*args, **kwargs):
            opened.append(builtins.open(*args, **kwargs))
            return opened[-1]

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "in.csv")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(",".join(header) + "\n" + row + "\n" + row + "\n")
            with mock.patch("cost_governance.adapters.open", spy, create=True):
                # Not assertRaises: it clears the traceback frames, which closes the
                # reader and hides the leak.
                try:
                    reader(path)
                except InputError as exc:
                    error = exc  # keeps the traceback, and so the reader, alive
                else:
                    self.fail("InputError not raised")
                closed = [fh.closed for fh in opened]
            for fh in opened:
                fh.close()
        self.assertEqual(closed, [True], error)

    def test_cur(self):
        self.assert_closed_after_error(read_cur_csv, CUR_REQUIRED, "bad,u,p,1,x")

    def test_claude_code(self):
        self.assert_closed_after_error(read_claude_code_csv, CLAUDE_CODE_REQUIRED,
                                       "bad,u,m,1,1,x")

    def test_identity_map(self):
        self.assert_closed_after_error(load_identity_map, ("principal_id", "team", "project"),
                                       "a,,p")

    def test_reference(self):
        self.assert_closed_after_error(
            load_reference, ("billing_period", "line_item_line_item_type", "unblended_cost"),
            "bad,Usage,x")
