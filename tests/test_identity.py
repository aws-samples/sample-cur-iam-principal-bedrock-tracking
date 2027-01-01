import os
import tempfile
import unittest

from cost_governance.adapters import InputError
from cost_governance.identity import (UNATTRIBUTED, load_identity_map, parse_principal,
                                      resolve)
from tests.helpers import IDENTITY_SAMPLE, write_csv

ACCT = "111122223333"
SSO = "arn:aws:sts::%s:assumed-role/AWSReservedSSO_Dev_abc/alice@example.com" % ACCT
USER = "arn:aws:iam::%s:user/ci-bot" % ACCT
USER_PATH = "arn:aws:iam::%s:user/automation/ci-bot" % ACCT
ROLE = "arn:aws:iam::%s:role/service-role/BatchRole" % ACCT
SHARED = "arn:aws:sts::%s:assumed-role/SharedRole/job-7" % ACCT


def _map(rows):
    tmp = tempfile.TemporaryDirectory()
    path = write_csv(os.path.join(tmp.name, "m.csv"),
                     ["principal_id", "team", "project", "developer"], rows)
    mapping = load_identity_map(path)
    tmp.cleanup()
    return mapping


class ParsePrincipalTest(unittest.TestCase):
    def test_assumed_role(self):
        p = parse_principal(SSO)
        self.assertEqual((p["kind"], p["account"], p["role"], p["session"]),
                         ("assumed-role", ACCT, "AWSReservedSSO_Dev_abc", "alice@example.com"))

    def test_user_with_path(self):
        p = parse_principal(USER_PATH)
        self.assertEqual((p["kind"], p["user"]), ("user", "ci-bot"))

    def test_role_with_path(self):
        p = parse_principal(ROLE)
        self.assertEqual((p["kind"], p["role"]), ("role", "BatchRole"))

    def test_non_arn(self):
        self.assertEqual(parse_principal("alice@example.com")["kind"], "other")
        self.assertEqual(parse_principal("arn:broken")["kind"], "other")


class ResolveTest(unittest.TestCase):
    def setUp(self):
        self.mapping = load_identity_map(IDENTITY_SAMPLE)

    def test_sso_session_name_maps_to_developer(self):
        r = resolve(SSO, self.mapping)
        self.assertEqual((r["team"], r["project"], r["developer"], r["mapped_by"]),
                         ("platform", "agent-infra", "alice@example.com", "session"))

    def test_same_key_maps_claude_code_user_id(self):
        r = resolve("alice@example.com", self.mapping)
        self.assertEqual((r["team"], r["mapped_by"]), ("platform", "exact"))

    def test_iam_user_arn(self):
        for arn in (USER, USER_PATH):
            r = resolve(arn, self.mapping)
            self.assertEqual((r["team"], r["developer"], r["mapped_by"]),
                             ("product", "ci-bot (automation)", "user"))

    def test_role_level_mapping_keeps_session_as_developer(self):
        mapping = _map([["role/SharedRole", "data", "doc-pipeline", ""]])
        r = resolve(SHARED, mapping)
        self.assertEqual((r["team"], r["developer"], r["mapped_by"]), ("data", "job-7", "role"))

    def test_role_prefix_matches_iam_role_arn(self):
        mapping = _map([["role/BatchRole", "data", "doc-pipeline", ""]])
        r = resolve(ROLE, mapping)
        self.assertEqual((r["team"], r["developer"], r["mapped_by"]), ("data", "role/BatchRole", "role"))

    def test_bare_names_never_match_users_or_roles(self):
        # A bare key only matches exact strings and role session names.
        mapping = _map([["BatchRole", "data", "p", ""], ["ci-bot", "data", "p", ""]])
        self.assertEqual(resolve(ROLE, mapping)["team"], UNATTRIBUTED)
        self.assertEqual(resolve(USER, mapping)["team"], UNATTRIBUTED)

    def test_user_key_does_not_capture_same_named_session(self):
        mapping = _map([["user/job-7", "data", "p", ""]])
        self.assertEqual(resolve(SHARED, mapping)["team"], UNATTRIBUTED)

    def test_console_role_arn_with_path_matches_assumed_role(self):
        # CUR reports the session ARN; the map uses the role ARN copied from the IAM console.
        mapping = _map([["arn:aws:iam::%s:role/service-role/SharedRole" % ACCT, "data", "p", ""]])
        r = resolve(SHARED, mapping)
        self.assertEqual((r["team"], r["developer"], r["mapped_by"]), ("data", "job-7", "role"))

    def test_account_qualified_role_arn_does_not_match_other_account(self):
        mapping = _map([["arn:aws:iam::%s:role/SharedRole" % ACCT, "data", "p", ""]])
        other = "arn:aws:sts::444455556666:assumed-role/SharedRole/eve"
        self.assertEqual(resolve(other, mapping)["team"], UNATTRIBUTED)

    def test_account_qualified_beats_any_account_role_key(self):
        mapping = _map([["arn:aws:iam::%s:role/SharedRole" % ACCT, "acct-team", "p", ""],
                        ["role/SharedRole", "any-team", "p", ""]])
        self.assertEqual(resolve(SHARED, mapping)["team"], "acct-team")

    def test_user_arn_with_path_in_map(self):
        mapping = _map([[USER_PATH, "product", "p", ""]])
        self.assertEqual(resolve(USER_PATH, mapping)["team"], "product")
        self.assertEqual(resolve(USER, mapping)["team"], "product")

    def test_exact_arn_beats_session_and_role(self):
        mapping = _map([[SSO, "exact-team", "p1", ""],
                        ["alice@example.com", "session-team", "p2", ""],
                        ["role/AWSReservedSSO_Dev_abc", "role-team", "p3", ""]])
        self.assertEqual(resolve(SSO, mapping)["team"], "exact-team")

    def test_session_beats_role(self):
        mapping = _map([["alice@example.com", "session-team", "p2", ""],
                        ["role/AWSReservedSSO_Dev_abc", "role-team", "p3", ""]])
        self.assertEqual(resolve(SSO, mapping)["team"], "session-team")

    def test_case_insensitive(self):
        mapping = _map([["ALICE@Example.com", "platform", "p", ""]])
        self.assertEqual(resolve(SSO, mapping)["team"], "platform")

    def test_unmapped_shared_role_is_unattributed(self):
        r = resolve(SHARED, self.mapping)
        self.assertEqual((r["team"], r["project"], r["mapped_by"]),
                         (UNATTRIBUTED, UNATTRIBUTED, "unmapped"))
        self.assertEqual(r["developer"], "job-7")

    def test_empty_principal_is_unattributed(self):
        r = resolve("", self.mapping)
        self.assertEqual((r["team"], r["developer"]), (UNATTRIBUTED, "(no principal)"))

    def test_no_identity_map_means_everything_unattributed(self):
        self.assertEqual(resolve(SSO, {})["team"], UNATTRIBUTED)

    def test_duplicate_key_rejected(self):
        with self.assertRaises(InputError):
            _map([["a@example.com", "t1", "p", ""], ["A@example.com", "t2", "p", ""]])

    def test_missing_columns_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_csv(os.path.join(tmp, "m.csv"), ["principal_id", "team"], [["a", "t"]])
            with self.assertRaises(InputError):
                load_identity_map(path)


if __name__ == "__main__":
    unittest.main()
