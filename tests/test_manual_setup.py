"""Run the bucket-policy block from manual_setup.md against a fake AWS CLI."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FAKE_AWS = """import os, sys
args = sys.argv[1:]
path = os.environ["FAKE_POLICY"]
if args[1] == "get-bucket-policy":
    if os.environ.get("FAKE_DENY"):
        sys.exit("An error occurred (AccessDenied)")
    if not os.path.exists(path):
        sys.exit("An error occurred (NoSuchBucketPolicy)")
    print(open(path).read())
elif args[1] == "put-bucket-policy":
    with open(path, "w") as fh:
        fh.write(args[args.index("--policy") + 1])
"""

DELIVERY = {"Sid": "EnableAWSDataExportsToWriteToS3", "Effect": "Allow",
            "Principal": {"Service": "bcm-data-exports.amazonaws.com"},
            "Action": "s3:PutObject", "Resource": "arn:aws:s3:::example-bucket/*"}

# Shell functions, not executables on PATH: no shebang or execute bit needed, and an
# installed AWS CLI can never be picked up instead of the fake.
SHIMS = """aws() { "$TEST_PYTHON" "$FAKE_AWS" "$@"; }
python3() { "$TEST_PYTHON" "$@"; }
"""

# Resolve through PATH: on Windows a bare "bash" can start WSL instead of Git Bash.
BASH = shutil.which("bash")


def policy_block():
    with open(os.path.join(ROOT, "manual_setup.md"), encoding="utf-8") as fh:
        blocks = re.findall(r"^```bash\n(.*?)^```", fh.read(), re.M | re.S)
    return next(b for b in blocks if "put-bucket-policy" in b)


@unittest.skipIf(BASH is None or "system32" in BASH.lower(), "needs bash (Git Bash on Windows)")
class BucketPolicyBlockTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fake = os.path.join(tmp.name, "fake_aws.py")
        with open(fake, "w", encoding="utf-8") as fh:
            fh.write(FAKE_AWS)
        # A script file with LF endings avoids Windows command-line quoting and CRLF.
        self.script = os.path.join(tmp.name, "block.sh")
        with open(self.script, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(SHIMS + policy_block())
        self.policy = os.path.join(tmp.name, "policy.json")
        self.env = dict(os.environ, TEST_PYTHON=sys.executable.replace("\\", "/"),
                        FAKE_AWS=fake.replace("\\", "/"), FAKE_POLICY=self.policy,
                        CUR_BUCKET="example-bucket", CUR_REGION="us-east-1",
                        # Stop Git Bash rewriting arguments that look like paths.
                        MSYS_NO_PATHCONV="1", MSYS2_ARG_CONV_EXCL="*")

    def write(self, statements):
        with open(self.policy, "w") as fh:
            json.dump({"Version": "2012-10-17", "Statement": statements}, fh)

    def run_block(self, **env):
        return subprocess.run([BASH, self.script.replace("\\", "/")], env=dict(self.env, **env),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def assert_block_succeeds(self):
        result = self.run_block()
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))

    def sids(self):
        with open(self.policy) as fh:
            return [s.get("Sid") for s in json.load(fh)["Statement"]]

    def test_keeps_data_exports_statement(self):
        self.write([DELIVERY])
        self.assert_block_succeeds()
        self.assertEqual(self.sids(), [DELIVERY["Sid"], "DenyInsecureTransport"])

    def test_bucket_without_policy(self):
        self.assert_block_succeeds()
        self.assertEqual(self.sids(), ["DenyInsecureTransport"])

    def test_rerun_does_not_duplicate(self):
        self.write([DELIVERY])
        self.assert_block_succeeds()
        self.assert_block_succeeds()
        self.assertEqual(self.sids(), [DELIVERY["Sid"], "DenyInsecureTransport"])

    def test_read_failure_leaves_policy_untouched(self):
        self.write([DELIVERY])
        self.assertNotEqual(self.run_block(FAKE_DENY="1").returncode, 0)
        self.assertEqual(self.sids(), [DELIVERY["Sid"]])
