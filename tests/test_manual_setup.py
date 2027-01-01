"""Run the bucket-policy block from manual_setup.md against a fake AWS CLI."""
import json
import os
import re
import stat
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FAKE_AWS = """#!/usr/bin/env python3
import os, sys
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


def policy_block():
    with open(os.path.join(ROOT, "manual_setup.md"), encoding="utf-8") as fh:
        blocks = re.findall(r"^```bash\n(.*?)^```", fh.read(), re.M | re.S)
    return next(b for b in blocks if "put-bucket-policy" in b)


class BucketPolicyBlockTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fake = os.path.join(tmp.name, "aws")
        with open(fake, "w") as fh:
            fh.write(FAKE_AWS)
        os.chmod(fake, stat.S_IRWXU)
        self.policy = os.path.join(tmp.name, "policy.json")
        self.env = dict(os.environ, PATH=tmp.name + os.pathsep + os.environ["PATH"],
                        FAKE_POLICY=self.policy, CUR_BUCKET="example-bucket",
                        CUR_REGION="us-east-1")

    def write(self, statements):
        with open(self.policy, "w") as fh:
            json.dump({"Version": "2012-10-17", "Statement": statements}, fh)

    def run_block(self, **env):
        return subprocess.run(["bash", "-c", policy_block()], env=dict(self.env, **env),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def sids(self):
        with open(self.policy) as fh:
            return [s.get("Sid") for s in json.load(fh)["Statement"]]

    def test_keeps_data_exports_statement(self):
        self.write([DELIVERY])
        self.assertEqual(self.run_block().returncode, 0)
        self.assertEqual(self.sids(), [DELIVERY["Sid"], "DenyInsecureTransport"])

    def test_bucket_without_policy(self):
        self.assertEqual(self.run_block().returncode, 0)
        self.assertEqual(self.sids(), ["DenyInsecureTransport"])

    def test_rerun_does_not_duplicate(self):
        self.write([DELIVERY])
        self.run_block()
        self.run_block()
        self.assertEqual(self.sids(), [DELIVERY["Sid"], "DenyInsecureTransport"])

    def test_read_failure_leaves_policy_untouched(self):
        self.write([DELIVERY])
        self.assertNotEqual(self.run_block(FAKE_DENY="1").returncode, 0)
        self.assertEqual(self.sids(), [DELIVERY["Sid"]])
