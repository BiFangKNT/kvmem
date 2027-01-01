"""Exercise the Fedora cleanup policy on temporary builds only."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backends.personal import cleanup


class CleanupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.cache = self.home / ".cache/kvmem"
        self.task = self.cache / "run 1"
        self.build = self.task / "build"
        self.build.mkdir(parents=True)
        self.obj = self.build / "CMakeFiles/core.dir/core.cpp.o"
        self.obj.parent.mkdir(parents=True)
        self.lib = self.build / "libstrata_core.a"
        self.worker = self.build / "strata-poly"
        self.config = self.build / "CMakeCache.txt"
        self.log = self.build / ".ninja_log"
        self.config.write_text(
            "CMAKE_PROJECT_NAME:STATIC=strata\nSTRATA_BUILD_POLY:BOOL=ON\n"
            f"CMAKE_CACHEFILE_DIR:INTERNAL={self.build}\n"
        )
        for path in (self.obj, self.lib, self.worker):
            path.write_text("data")
        self.record(self.obj.relative_to(self.build), self.lib.name, self.worker.name)
        for mock in (
            patch.object(Path, "home", return_value=self.home),
            patch.dict(os.environ, XDG_CACHE_HOME="", CCACHE_DIR=""),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def record(self, *paths):
        with self.log.open("a") as log:
            for path in paths:
                print(f"1\t2\t3\t{path}\thash", file=log)

    def test_preview_apply_and_repeat(self):
        keep = [
            self.build / "libunknown.a",
            self.task / "results.json",
            self.task / "model.gguf",
        ]
        for file in keep:
            file.write_text("keep")
        cleanup.main([str(self.task)])
        self.assertEqual(set(dict(cleanup.candidates(self.task))), {self.obj, self.lib})
        cleanup.main(["--apply", str(self.task)])
        cleanup.main(["--apply", str(self.task)])
        self.assertFalse(self.obj.exists())
        self.assertFalse(self.lib.exists())
        for path in keep + [self.worker, self.config, self.log]:
            self.assertTrue(path.is_file())

    def test_scope_and_preflight(self):
        for bad in (
            self.home / ".local/share/kvmem/poly-12345678",
            self.cache / "polystrata-ccache",
            self.home / "other",
        ):
            bad.mkdir(parents=True)
            with self.assertRaises(ValueError):
                cleanup.check_task(bad)
        with self.assertRaises(SystemExit):
            cleanup.main(["--apply", str(self.task), str(self.cache / "missing")])
        self.assertTrue(self.obj.exists())
        self.config.write_text("CMAKE_PROJECT_NAME:STATIC=other\n")
        with self.assertRaises(ValueError):
            list(cleanup.candidates(self.task))

    def test_unsafe_or_newer_outputs_are_skipped(self):
        outside = self.task / "liboutside.a"
        outside.write_text("keep")
        self.record("../liboutside.a", outside)
        os.link(self.lib, self.build / "link")
        os.utime(self.obj, (self.worker.stat().st_mtime + 10,) * 2)
        self.assertFalse(list(cleanup.candidates(self.task)))

    @unittest.skipUnless(os.name == "posix", "requires POSIX symlinks")
    def test_busy_build(self):
        root = self.home / "proc"
        proc = root / "0"
        proc.mkdir(parents=True)
        (proc / "comm").write_text("ninja\n")
        (proc / "cwd").symlink_to(self.build)
        with self.assertRaisesRegex(ValueError, "Busy build"):
            cleanup.check_idle(self.build, root)

    @unittest.skipUnless(os.name == "posix", "requires POSIX symlinks")
    def test_link_outside_build(self):
        other = self.home / "outside"
        other.mkdir()
        (other / "libstrata_core.a").write_text("keep")
        (self.build / "link").symlink_to(other)
        self.record("link/libstrata_core.a")
        self.assertEqual(set(dict(cleanup.candidates(self.task))), {self.obj, self.lib})
        (self.cache / "alias").symlink_to(self.task)
        with self.assertRaises(ValueError):
            list(cleanup.candidates(self.cache / "alias"))


if __name__ == "__main__":
    unittest.main()
