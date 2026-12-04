#!/usr/bin/env python3
"""Rootless lifecycle fixtures; no Unraid services or host files are touched."""

import json
import os
import pathlib
import shutil
import subprocess
import tarfile
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = (
    ROOT
    / "plugins/source/rotshield/usr/local/emhttp/plugins/rotshield/scripts/api-lifecycle.sh"
)
NAME = "unraid-api-plugin-rotshield"


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.home = self.root / "usr/local/unraid-api"
        self.nodes = self.home / "node_modules"
        self.nodes.mkdir(parents=True)
        (self.nodes / "other").mkdir()
        (self.nodes / "other/data").write_text("keep")
        (self.home / "package.json").write_text(
            '{"name":"api","peerDependencies":{"other":"*"}}\n'
        )
        self.payload = self.root / "usr/local/emhttp/plugins/rotshield/api"
        (self.payload / "dist").mkdir(parents=True)
        (self.payload / "package.json").write_text(
            json.dumps({"name": NAME, "main": "dist/index.js"})
        )
        (self.payload / "dist/index.js").write_text("payload")
        self.config = (
            self.root / "boot/config/plugins/dynamix.my.servers/configs/api.json"
        )
        self.config.parent.mkdir(parents=True)
        self.config.write_text('{"plugins":["other"],"setting":42}\n')
        self.archive = self.config.parent.parent / "node_modules-for-v4.37.5.tar.xz"
        self.vendor = (
            self.root / "usr/local/share/dynamix.unraid.net/config/vendor_archive.json"
        )
        self.vendor.parent.mkdir(parents=True)
        self.vendor.write_text(
            json.dumps(
                {
                    "api_version": "4.37.5",
                    "vendor_store_path": "/boot/config/plugins/dynamix.my.servers/"
                    + self.archive.name,
                }
            )
        )
        self.bin = self.root / "usr/local/bin"
        self.bin.mkdir(parents=True)
        self.cli = self.bin / "unraid-api"
        self.cli.write_text("""#!/bin/bash
case "$1" in
status) [ ! -f "$TEST_RUNNING" ] || echo online ;;
stop) rm -f "$TEST_RUNNING" ;;
start) if [ -f "$TEST_FAIL" ]; then rm "$TEST_FAIL"; exit 1; fi; touch "$TEST_RUNNING" ;;
esac
""")
        self.cli.chmod(0o755)
        self.running = self.root / "running"
        self.fail = self.root / "fail"
        self.env = dict(
            os.environ,
            ROTSHIELD_API_TEST_ROOT=str(self.root),
            TEST_RUNNING=str(self.running),
            TEST_FAIL=str(self.fail),
        )
        self.make_archive()

    def make_archive(self):
        with tarfile.open(self.archive, "w:xz") as tar:
            tar.add(self.nodes, arcname="node_modules")

    def run_action(self, action, success=True):
        p = subprocess.run(
            ["bash", str(SCRIPT), action], env=self.env, capture_output=True, text=True
        )
        self.assertEqual(p.returncode == 0, success, p.stderr)
        return p

    def test_install_restore_idempotence_remove(self):
        self.running.touch()
        self.run_action("install")
        self.assertTrue(self.running.exists())
        self.assertEqual((self.nodes / NAME / "dist/index.js").read_text(), "payload")
        self.assertEqual(
            json.loads(self.config.read_text())["plugins"], ["other", NAME]
        )
        self.assertEqual(
            json.loads((self.home / "package.json").read_text())["peerDependencies"][
                "other"
            ],
            "*",
        )
        self.assertIn(
            "node_modules/" + NAME + "/dist/index.js",
            tarfile.open(self.archive).getnames(),
        )
        before = self.archive.stat().st_mtime_ns
        self.run_action("install")
        self.assertEqual(before, self.archive.stat().st_mtime_ns)
        shutil.rmtree(self.nodes)
        with tarfile.open(self.archive) as tar:
            tar.extractall(self.home, filter="data")
        self.assertEqual((self.nodes / NAME / "dist/index.js").read_text(), "payload")
        self.run_action("remove")
        self.assertFalse((self.nodes / NAME).exists())
        self.assertEqual((self.nodes / "other/data").read_text(), "keep")
        self.assertEqual(
            json.loads(self.config.read_text()), {"plugins": ["other"], "setting": 42}
        )
        self.assertNotIn(
            "node_modules/" + NAME + "/dist/index.js",
            tarfile.open(self.archive).getnames(),
        )

    def test_archive_only_dependency_is_preserved(self):
        (self.nodes / "archived-only").mkdir()
        (self.nodes / "archived-only/data").write_text("persistent")
        self.make_archive()
        shutil.rmtree(self.nodes / "archived-only")
        self.run_action("install")
        with tarfile.open(self.archive) as tar:
            self.assertEqual(
                tar.extractfile("node_modules/archived-only/data").read(), b"persistent"
            )
        self.run_action("remove")
        with tarfile.open(self.archive) as tar:
            self.assertEqual(
                tar.extractfile("node_modules/archived-only/data").read(), b"persistent"
            )

    def test_start_failure_rolls_back(self):
        self.running.touch()
        original = self.archive.read_bytes()
        config = self.config.read_bytes()
        package = (self.home / "package.json").read_bytes()
        self.fail.touch()
        self.run_action("install", False)
        self.assertTrue(self.running.exists())
        self.assertFalse((self.nodes / NAME).exists())
        self.assertEqual(self.archive.read_bytes(), original)
        self.assertEqual(self.config.read_bytes(), config)
        self.assertEqual((self.home / "package.json").read_bytes(), package)

    def test_archive_failure_preserves_previous_state(self):
        mockbin = self.root / "mockbin"
        mockbin.mkdir()
        tar = mockbin / "tar"
        tar.write_text(
            '#!/bin/bash\ncase "$1" in -cJf) exit 1;; esac\nexec /bin/tar "$@"\n'
        )
        tar.chmod(0o755)
        self.env["PATH"] = str(mockbin) + os.pathsep + self.env["PATH"]
        original = self.archive.read_bytes()
        self.run_action("install", False)
        self.assertEqual(self.archive.read_bytes(), original)
        self.assertFalse((self.nodes / NAME).exists())
        self.assertEqual(json.loads(self.config.read_text())["plugins"], ["other"])

    def test_graphql_failure_rolls_back_without_key_in_argv(self):
        self.running.touch()
        credentials = self.config.parent.parent / "myservers.cfg"
        credentials.write_text('apikey="secret-test-key"\n')
        mockbin = self.root / "mockbin"
        mockbin.mkdir()
        curl = mockbin / "curl"
        curl.write_text(
            '#!/bin/bash\ncase "$*" in *secret-test-key*) exit 99;; esac\necho \'{"errors":[{"message":"missing"}]}\'\n'
        )
        curl.chmod(0o755)
        self.env["PATH"] = str(mockbin) + os.pathsep + self.env["PATH"]
        self.env["ROTSHIELD_API_ATTEMPTS"] = "1"
        self.env["ROTSHIELD_API_INTERVAL"] = "0"
        original = self.archive.read_bytes()
        result = self.run_action("install", False)
        self.assertNotIn("secret-test-key", result.stderr)
        self.assertEqual(self.archive.read_bytes(), original)
        self.assertTrue(self.running.exists())
        self.assertFalse((self.nodes / NAME).exists())

    def test_absent_api_is_harmless(self):
        shutil.rmtree(self.home)
        self.run_action("install")

    def test_invalid_configuration_unchanged(self):
        self.config.write_text("{broken")
        original = self.archive.read_bytes()
        self.run_action("install", False)
        self.assertEqual(self.archive.read_bytes(), original)
        self.assertFalse((self.nodes / NAME).exists())


if __name__ == "__main__":
    unittest.main()
