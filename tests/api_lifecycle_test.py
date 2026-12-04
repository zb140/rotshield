#!/usr/bin/env python3
"""Rootless lifecycle fixtures; no Unraid services or host files are touched."""

import json
import os
import pathlib
import shutil
import socket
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
        for dep in ("@nestjs/common", "@nestjs/graphql", "@unraid/shared"):
            directory = self.nodes / dep
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "package.json").write_text("{}")
        (self.home / "package.json").write_text(
            '{"name":"api","peerDependencies":{"other":"*"}}\n'
        )
        self.payload = self.root / "usr/local/emhttp/plugins/rotshield/api"
        (self.payload / "dist").mkdir(parents=True)
        (self.payload / "package.json").write_text(
            json.dumps(
                {
                    "name": NAME,
                    "version": "0.2.0",
                    "main": "dist/index.js",
                    "unraid": {"apiVersion": "1", "adapter": "nestjs"},
                }
            )
        )
        (self.payload / "dist/index.js").write_text("payload")
        (self.payload / "dist/index.d.ts").write_text("types")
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
echo "$*" >> "$TEST_LOG"
[ "$PM2_HOME" = "$TEST_PM2_HOME" ] && [ "$PM2_DISCRETE_MODE" = true ] && [ "${PATH%%:*}" = "$TEST_NATIVE_BIN" ] || { [ "$1" = plugins ] && [ "$2" = list ] || exit 2; }
case "$1" in

plugins) [ "$2" = list ] || exit 2; jq -r --slurpfile manifest "$TEST_MANIFEST" '\''"Installed plugins:", (.plugins[] as $name | ($manifest[0].peerDependencies[$name] // $manifest[0].dependencies[$name] // empty) as $version | "☑️ \\($name)@\\($version)")'\'' "$TEST_CONFIG" ;;
stop) rm -f "$TEST_RUNNING" ;;
start) touch "$TEST_RUNNING"; if [ -f "$TEST_FAIL" ]; then rm "$TEST_FAIL"; exit 1; fi ;;
*) exit 2 ;;
esac
""")
        self.cli.chmod(0o755)
        self.proc = self.root / "proc"
        self.proc.mkdir()
        daemon = self.proc / str(os.getpid())
        daemon.mkdir()
        (daemon / "cmdline").write_bytes(b"PM2 v5: God Daemon (/var/log/.pm2)\0")
        self.pm2_home = self.root / "var/log/.pm2"
        self.pm2_home.mkdir(parents=True)
        (self.pm2_home / "pm2.pid").write_text(str(os.getpid()))
        self.sockets = []
        for name in ("rpc.sock", "pub.sock"):
            sock = socket.socket(socket.AF_UNIX)
            sock.bind(str(self.pm2_home / name))
            self.sockets.append(sock)
            self.addCleanup(sock.close)
        self.node = self.bin / "node"
        self.node.write_text('#!/bin/sh\necho "$*" >> "$TEST_NODE_LOG"\nexec "$@"\n')
        self.node.chmod(0o755)
        self.pm2 = self.nodes / "pm2/bin/pm2"
        self.pm2.parent.mkdir(parents=True)
        self.pm2.write_text("""#!/bin/bash
[ "$PM2_HOME" = "$TEST_PM2_HOME" ] && [ "$PM2_DISCRETE_MODE" = true ] && [ "$1" = jlist ] || exit 2
echo jlist >> "$TEST_PM2_LOG"
if [ -f "$TEST_RESTARTED" ]; then echo invalid; exit 0; fi
if [ -f "$TEST_PM2_SEQUENCE" ]; then
    line=$(sed -n '1p' "$TEST_PM2_SEQUENCE")
    sed -i '1d' "$TEST_PM2_SEQUENCE"
    [ -z "$line" ] || { echo "$line"; exit 0; }
fi
if [ -f "$TEST_RUNNING" ]; then echo '[{"name":"unraid-api","pid":123,"pm2_env":{"status":"online"}}]'; else echo '[]'; fi
""")
        self.pm2.chmod(0o755)
        self.running = self.root / "running"
        self.fail = self.root / "fail"
        self.env = dict(
            os.environ,
            ROTSHIELD_API_TEST_ROOT=str(self.root),
            TEST_NODES=str(self.nodes),
            TEST_NATIVE_BIN=str(self.bin),
            TEST_MANIFEST=str(self.home / "package.json"),
            TEST_CONFIG=str(self.config),
            TEST_PM2_HOME=str(self.root / "var/log/.pm2"),
            TEST_PM2_LOG=str(self.root / "pm2.log"),
            TEST_NODE_LOG=str(self.root / "node.log"),
            TEST_PM2_SEQUENCE=str(self.root / "pm2-sequence"),
            TEST_RESTARTED=str(self.root / "restarted"),
            TEST_LOG=str(self.root / "cli.log"),
            ROTSHIELD_API_ATTEMPTS="2",
            ROTSHIELD_API_INTERVAL="0",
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

    def test_cold_boot_prepares_without_invoking_pm2(self):
        shutil.rmtree(self.pm2_home)
        shutil.rmtree(self.proc / str(os.getpid()))
        result = self.run_action("install")
        self.assertIn("PM2 environment uninitialized", result.stderr)
        self.assertIn("activation not verified", result.stderr)
        self.assertFalse((self.root / "pm2.log").exists())
        self.assertFalse((self.root / "node.log").exists())
        self.assertFalse((self.root / "cli.log").exists())
        self.assertEqual(
            json.loads((self.home / "package.json").read_text())["peerDependencies"][
                NAME
            ],
            "0.2.0",
        )
        shutil.rmtree(self.nodes)
        with tarfile.open(self.archive) as tar:
            tar.extractall(self.home, filter="data")
        self.assertEqual((self.nodes / NAME / "dist/index.js").read_text(), "payload")
        self.assertIn(NAME, json.loads(self.config.read_text())["plugins"])
        self.assertEqual(
            json.loads((self.home / "package.json").read_text())["peerDependencies"][
                NAME
            ],
            "0.2.0",
        )

    def test_absent_pm2_home_with_associated_process_fails_closed(self):
        shutil.rmtree(self.pm2_home)
        shutil.rmtree(self.proc / str(os.getpid()))
        process = self.proc / "123"
        process.mkdir()
        for args in (
            b"PM2 v5: God Daemon (/var/log/.pm2)\0",
            b"/usr/local/bin/node\0/usr/local/unraid-api/dist/main.js\0",
            b"/usr/local/bin/node\0/usr/local/unraid-api/dist/index.js\0",
        ):
            with self.subTest(args=args):
                (process / "cmdline").write_bytes(args)
                result = self.run_action("install", False)
                self.assertIn("ambiguous PM2 state", result.stderr)
                self.assertFalse((self.root / "pm2.log").exists())
                self.assertNotIn(
                    NAME,
                    json.loads((self.home / "package.json").read_text())[
                        "peerDependencies"
                    ],
                )

    def test_diagnostic_and_unrelated_pm2_processes_do_not_block_cold_boot(self):
        shutil.rmtree(self.pm2_home)
        shutil.rmtree(self.proc / str(os.getpid()))
        for index, args in enumerate(
            (
                b"/usr/bin/grep\0/usr/local/unraid-api/dist/main.js\0",
                b"/bin/bash\0-c\0cat /usr/local/unraid-api/dist/main.js\0",
                b"PM2 v7.0.1: God Daemon (/home/other/.pm2)\0",
                b"/usr/local/bin/node\0-e\0console.log('/usr/local/unraid-api/dist/main.js')\0",
            ),
            1,
        ):
            process = self.proc / str(index)
            process.mkdir()
            (process / "cmdline").write_bytes(args)
        result = self.run_action("install")
        self.assertIn("PM2 environment uninitialized", result.stderr)
        self.assertFalse((self.root / "node.log").exists())

    def test_api_startup_processes_block_cold_boot(self):
        shutil.rmtree(self.pm2_home)
        shutil.rmtree(self.proc / str(os.getpid()))
        process = self.proc / "123"
        process.mkdir()
        for args in (
            b"/usr/local/bin/node\0/usr/local/bin/unraid-api\0start\0",
            b"/usr/local/bin/node\0/usr/local/unraid-api/node_modules/pm2/bin/pm2\0jlist\0",
            b"/usr/local/bin/unraid-api\0start\0",
        ):
            with self.subTest(args=args):
                (process / "cmdline").write_bytes(args)
                self.assertIn(
                    "ambiguous PM2 state", self.run_action("install", False).stderr
                )

    def test_partial_pm2_environment_fails_closed(self):
        (self.pm2_home / "rpc.sock").unlink()
        result = self.run_action("install", False)
        self.assertIn("ambiguous PM2 state", result.stderr)
        self.assertFalse((self.root / "pm2.log").exists())

    def test_reused_daemon_pid_fails_closed(self):
        (self.proc / str(os.getpid()) / "cmdline").write_bytes(b"unrelated\0")
        result = self.run_action("install", False)
        self.assertIn("ambiguous PM2 state", result.stderr)
        self.assertFalse((self.root / "pm2.log").exists())

    def test_native_node_runs_pm2(self):
        self.running.touch()
        self.run_action("install")
        log = (self.root / "node.log").read_text()
        self.assertIn(str(self.pm2) + " jlist", log)
        for command in ("stop", "start", "plugins list"):
            self.assertIn(str(self.cli) + " " + command, log)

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
            '#!/bin/bash\ncase "$1" in -rf) exit 1;; esac\nexec /bin/tar "$@"\n'
        )
        tar.chmod(0o755)
        self.env["PATH"] = str(mockbin) + os.pathsep + self.env["PATH"]
        original = self.archive.read_bytes()
        self.run_action("install", False)
        self.assertEqual(self.archive.read_bytes(), original)
        self.assertFalse((self.nodes / NAME).exists())
        self.assertEqual(json.loads(self.config.read_text())["plugins"], ["other"])

    def test_plugin_list_failure_rolls_back(self):
        self.running.touch()
        self.cli.write_text(
            self.cli.read_text().replace(
                'plugins) [ "$2" = list ]', 'plugins) exit 1; [ "$2" = list ]'
            )
        )
        original = self.archive.read_bytes()
        result = self.run_action("install", False)
        self.assertIn("plugin-list command failure", result.stderr)
        self.assertEqual(self.archive.read_bytes(), original)
        self.assertTrue(self.running.exists())
        self.assertFalse((self.nodes / NAME).exists())

    def test_archive_only_does_not_restart(self):
        self.running.touch()
        self.run_action("install")
        with tarfile.open(self.archive, "w:xz") as tar:
            info = tarfile.TarInfo("node_modules/")
            info.type = tarfile.DIRTYPE
            tar.addfile(info)
            tar.add(self.nodes / "other", arcname="node_modules/other")
        self.fail.touch()
        self.run_action("install")
        self.assertTrue(self.fail.exists())
        self.assertTrue(self.running.exists())

    def test_unknown_status_fails_closed(self):
        (self.root / "pm2-sequence").write_text(
            '[{"name":"unraid-api","pm2_env":{"status":"unknown"}}]\n'
        )
        self.run_action("install", False)
        self.assertFalse((self.nodes / NAME).exists())

    def test_unsupported_version_fails_closed(self):
        data = json.loads(self.vendor.read_text())
        data["api_version"] = "4.37.6"
        self.vendor.write_text(json.dumps(data))
        self.run_action("install", False)
        self.assertFalse((self.nodes / NAME).exists())

    def test_vendor_path_discovery_and_remove_on_other_version(self):
        self.run_action("install")
        alternate = self.root / "alternate/custom-vendor.tar.xz"
        alternate.parent.mkdir()
        self.archive.rename(alternate)
        data = json.loads(self.vendor.read_text())
        data.update(
            api_version="9.0.0", vendor_store_path="/alternate/custom-vendor.tar.xz"
        )
        self.vendor.write_text(json.dumps(data))
        self.run_action("remove")
        self.assertNotIn("node_modules/" + NAME, tarfile.open(alternate).getnames())
        self.assertFalse((self.nodes / NAME).exists())

    def test_missing_archive_created_from_live_dependencies(self):
        self.archive.unlink()
        self.config.chmod(0o640)
        result = self.run_action("install")
        self.assertIn("prepared", result.stderr)
        self.assertIn("activation not verified", result.stderr)
        with tarfile.open(self.archive) as tar:
            self.assertEqual(tar.extractfile("node_modules/other/data").read(), b"keep")
            self.assertEqual(
                tar.extractfile("node_modules/" + NAME + "/dist/index.js").read(),
                b"payload",
            )
        self.assertEqual(self.archive.stat().st_uid, self.config.stat().st_uid)
        self.assertEqual(self.archive.stat().st_gid, self.config.stat().st_gid)
        self.assertEqual(self.archive.stat().st_mode & 0o777, 0o640)

    def test_missing_archive_removed_without_creating_it(self):
        self.archive.unlink()
        self.run_action("remove")
        self.assertFalse(self.archive.exists())

    def test_exact_plugin_version_required(self):
        self.running.touch()
        self.cli.write_text(
            self.cli.read_text().replace(
                '"☑️ \\($name)@\\($version)"', '"☑️ \\($name)@0.2.01"'
            )
        )
        result = self.run_action("install", False)
        self.assertIn("registration/version mismatch", result.stderr)
        self.assertFalse((self.nodes / NAME).exists())
        log = (self.root / "cli.log").read_text().splitlines()
        self.assertIn("plugins list", log)
        self.assertNotIn("plugin list", log)

    def test_failed_candidate_stopped_before_prior_restart(self):
        self.running.touch()
        self.fail.touch()
        self.run_action("install", False)
        log = (self.root / "cli.log").read_text().splitlines()
        actions = [line for line in log if line in ("start", "stop")]
        self.assertEqual(actions, ["stop", "start", "stop", "start"])
        node_log = (self.root / "node.log").read_text().splitlines()
        self.assertEqual(
            [line for line in node_log if line.startswith(str(self.cli))],
            [str(self.cli) + " " + action for action in actions],
        )
        self.assertGreaterEqual((self.root / "pm2.log").read_text().count("jlist"), 2)
        self.assertTrue(self.running.exists())

    def test_wildcard_registration_reconciles_and_repeats_without_changes(self):
        self.running.touch()
        self.run_action("install")
        manifest = self.home / "package.json"
        obj = json.loads(manifest.read_text())
        obj["peerDependencies"][NAME] = "*"
        manifest.write_text(json.dumps(obj))
        listed = subprocess.check_output(
            [str(self.cli), "plugins", "list"], env=self.env, text=True
        )
        self.assertIn(NAME + "@*", listed)
        archive = self.archive.stat()
        target = (self.nodes / NAME).stat()
        self.run_action("install")
        self.assertEqual(
            json.loads(manifest.read_text())["peerDependencies"][NAME], "0.2.0"
        )
        self.assertIn(
            NAME + "@0.2.0",
            subprocess.check_output(
                [str(self.cli), "plugins", "list"], env=self.env, text=True
            ),
        )
        self.assertEqual(
            (archive.st_ino, archive.st_mtime_ns),
            (self.archive.stat().st_ino, self.archive.stat().st_mtime_ns),
        )
        self.assertEqual(
            (target.st_ino, target.st_mtime_ns),
            ((self.nodes / NAME).stat().st_ino, (self.nodes / NAME).stat().st_mtime_ns),
        )
        log = (self.root / "cli.log").read_text()
        self.run_action("install")
        self.assertEqual((self.root / "cli.log").read_text(), log)

    def test_wildcard_registration_restored_after_failed_activation(self):
        self.running.touch()
        self.run_action("install")
        manifest = self.home / "package.json"
        obj = json.loads(manifest.read_text())
        obj["peerDependencies"][NAME] = "*"
        manifest.write_text(json.dumps(obj))
        self.fail.touch()
        self.run_action("install", False)
        self.assertEqual(
            json.loads(manifest.read_text())["peerDependencies"][NAME], "*"
        )
        self.assertIn(
            NAME + "@*",
            subprocess.check_output(
                [str(self.cli), "plugins", "list"], env=self.env, text=True
            ),
        )
        self.assertTrue(self.running.exists())

    def test_manifest_only_failure_preserves_untouched_files(self):
        self.running.touch()
        self.run_action("install")
        manifest = self.home / "package.json"
        obj = json.loads(manifest.read_text())
        obj["peerDependencies"][NAME] = "wrong"
        manifest.write_text(json.dumps(obj))
        config_stat = self.config.stat()
        archive_stat = self.archive.stat()
        target_stat = (self.nodes / NAME).stat()
        self.fail.touch()
        self.run_action("install", False)
        for path, before in (
            (self.config, config_stat),
            (self.archive, archive_stat),
            (self.nodes / NAME, target_stat),
        ):
            self.assertEqual(
                (path.stat().st_ino, path.stat().st_mtime_ns),
                (before.st_ino, before.st_mtime_ns),
            )
        self.assertEqual(manifest.read_text(), json.dumps(obj))

    def test_candidate_payload_corruption_fails_before_changes(self):
        mockbin = self.root / "mockbin"
        mockbin.mkdir()
        tar = mockbin / "tar"
        tar.write_text(
            '#!/bin/bash\nif [ "$1" = -rf ]; then echo corrupted > "$4/node_modules/unraid-api-plugin-rotshield/dist/index.js"; fi\nexec /bin/tar "$@"\n'
        )
        tar.chmod(0o755)
        self.env["PATH"] = str(mockbin) + os.pathsep + self.env["PATH"]
        original = self.archive.read_bytes()
        self.run_action("install", False)
        self.assertEqual(self.archive.read_bytes(), original)
        self.assertFalse((self.nodes / NAME).exists())

    def test_invalid_archive_root_rejected(self):
        with tarfile.open(self.archive, "w:xz") as tar:
            tar.add(self.nodes / "other", arcname="other")
        original = self.archive.read_bytes()
        self.run_action("install", False)
        self.assertEqual(self.archive.read_bytes(), original)

    def test_json_and_archive_ownership_preserved(self):
        manifest = self.home / "package.json"
        before = {
            p: (p.stat().st_uid, p.stat().st_gid)
            for p in (manifest, self.config, self.archive)
        }
        self.run_action("install")
        for path, ownership in before.items():
            self.assertEqual((path.stat().st_uid, path.stat().st_gid), ownership)

    def test_new_archive_removed_on_failed_activation(self):
        self.archive.unlink()
        self.running.touch()
        self.fail.touch()
        self.run_action("install", False)
        self.assertFalse(self.archive.exists())
        self.assertTrue(self.running.exists())

    def test_prior_restart_verification_failure_is_reported(self):
        self.running.touch()
        self.fail.touch()
        self.cli.write_text(
            self.cli.read_text().replace(
                "stop) rm -f", 'stop) touch "$TEST_RESTARTED"; rm -f'
            )
        )
        self.env["TEST_RESTARTED"] = str(self.root / "restarted")
        result = self.run_action("install", False)
        self.assertIn("failed to verify restart of prior service", result.stderr)

    def test_pm2_stopped_and_absent_prepare_without_start(self):
        for state in (
            "[]",
            '[{"name":"other","pid":22,"pm2_env":{"status":"online"}}]',
            '[{"name":"unraid-api","pid":0,"pm2_env":{"status":"stopped"}}]',
        ):
            with self.subTest(state=state):
                # Force a runtime-affecting change each time.
                (self.home / "package.json").write_text('{"peerDependencies":{}}')
                (self.root / "pm2-sequence").write_text(state + "\n")
                result = self.run_action("install")
                self.assertIn("activation not verified", result.stderr)
                self.assertFalse(self.running.exists())

    def test_pm2_unknown_states_fail_closed_without_leaking_json(self):
        states = (
            "not json SECRET",
            "{}",
            '[{"name":"unraid-api","pid":0,"pm2_env":{"status":"online"}}]',
            '[{"name":"unraid-api","pid":123,"pm2_env":{"status":"errored"}}]',
            '[{"name":"unraid-api"},{"name":"unraid-api"}]',
        )
        for state in states:
            with self.subTest(state=state):
                (self.root / "pm2-sequence").write_text(state + "\n")
                result = self.run_action("install", False)
                self.assertNotIn("SECRET", result.stderr)
                self.assertFalse((self.nodes / NAME).exists())
        self.pm2.write_text("#!/bin/sh\necho SECRET >&2\nexit 1\n")
        result = self.run_action("install", False)
        self.assertNotIn("SECRET", result.stderr)

    def test_pid_changes_reset_activation_stabilization(self):
        self.running.touch()
        online = lambda pid: json.dumps(
            [{"name": "unraid-api", "pid": pid, "pm2_env": {"status": "online"}}]
        )
        (self.root / "pm2-sequence").write_text(
            "\n".join(map(online, (10, 20, 21))) + "\n"
        )
        result = self.run_action("install", False)
        self.assertIn("PID stabilization failure", result.stderr)
        self.assertFalse((self.nodes / NAME).exists())
        self.assertTrue(self.running.exists())

    def test_activation_service_state_failure_is_reported(self):
        self.running.touch()
        online = json.dumps(
            [{"name": "unraid-api", "pid": 10, "pm2_env": {"status": "online"}}]
        )
        (self.root / "pm2-sequence").write_text(
            online + "\ninvalid secret\ninvalid secret\n"
        )
        result = self.run_action("install", False)
        self.assertIn("service-state failure", result.stderr)
        self.assertNotIn("invalid secret", result.stderr)
        self.assertTrue(self.running.exists())

    def test_pid_changes_reset_rollback_stabilization(self):
        self.running.touch()
        self.fail.touch()
        online = lambda pid: json.dumps(
            [{"name": "unraid-api", "pid": pid, "pm2_env": {"status": "online"}}]
        )
        (self.root / "pm2-sequence").write_text(
            "\n".join(map(online, (10, 20, 21))) + "\n"
        )
        result = self.run_action("install", False)
        self.assertIn("failed to verify restart of prior service", result.stderr)
        self.assertFalse((self.nodes / NAME).exists())

    def test_unsafe_archive_path_is_rejected(self):
        data = json.loads(self.vendor.read_text())
        data["vendor_store_path"] = "/boot/../outside.tar.xz"
        self.vendor.write_text(json.dumps(data))
        self.run_action("install", False)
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
