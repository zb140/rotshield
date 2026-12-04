#!/usr/bin/env python3
"""Exercise the core and opt-in API package allowlists in a disposable tree."""

import json
import pathlib
import shutil
import subprocess
import tarfile
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
RUNTIME = pathlib.Path("usr/local/emhttp/plugins/rotshield")


class PackagingTest(unittest.TestCase):
    def test_core_and_optional_api(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            shutil.copytree(
                ROOT / "plugins/source/rotshield",
                root / "plugins/source/rotshield",
                ignore=shutil.ignore_patterns("bin", "build-info.json"),
            )
            shutil.copy(ROOT / "plugins/rotshield.plg", root / "plugins/rotshield.plg")
            shutil.copytree(
                ROOT / "unraid-plugin/api",
                root / "unraid-plugin/api",
                ignore=shutil.ignore_patterns("node_modules", "dist", "*.tgz"),
            )
            source = root / "plugins/source/rotshield"
            runtime = source / RUNTIME
            (runtime / "bin").mkdir(exist_ok=True)
            (runtime / "bin/scrub-rs").write_text("test binary")
            (runtime / "build-info.json").write_text("{}")
            (runtime / "untracked-harness.py").write_text("must not ship")
            api = root / "unraid-plugin/api"
            (api / "dist").mkdir()
            (api / "dist/index.js").write_text("stale output")

            def package(*args):
                subprocess.run(
                    ["bash", str(source / "pkg_build.sh"), *args], check=True
                )
                (archive,) = (root / "plugins/archive").glob("*.txz")
                with tarfile.open(archive) as bundle:
                    return {
                        member.name.removeprefix("./"): bundle.extractfile(
                            member
                        ).read()
                        for member in bundle.getmembers()
                        if member.isfile()
                    }

            core = package()
            self.assertFalse(
                any(name.startswith(str(RUNTIME / "api") + "/") for name in core)
            )
            self.assertNotIn(str(RUNTIME / "untracked-harness.py"), core)
            enabled = package("--with-api")
            api_files = {
                name for name in enabled if name.startswith(str(RUNTIME / "api") + "/")
            }
            self.assertEqual(
                api_files,
                {
                    str(RUNTIME / "api/package.json"),
                    str(RUNTIME / "api/dist/index.js"),
                    str(RUNTIME / "api/dist/index.d.ts"),
                },
            )
            self.assertEqual(
                json.loads(enabled[str(RUNTIME / "api/package.json")])["version"],
                "0.2.0",
            )
            self.assertNotEqual(
                enabled[str(RUNTIME / "api/dist/index.js")], b"stale output"
            )
            self.assertEqual(
                set(enabled) - api_files,
                set(core) | {str(RUNTIME / "scripts/api-lifecycle.sh")},
            )
            self.assertFalse(
                any(
                    "node_modules" in name or "craft-corrupt" in name
                    for name in enabled
                )
            )


if __name__ == "__main__":
    unittest.main()
