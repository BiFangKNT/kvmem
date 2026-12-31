"""Exercise personal layers in disposable Git repositories, without the submodule."""

import importlib.util
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch


def script(name, directory="scripts"):
    path = Path(__file__).resolve().parents[1] / directory / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


stack = script("personal-stack")
official = script("prepare-backends")
backend = script("verify_backend", "backends/personal")


def edit(name, before, after):
    return (
        f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n"
        f"@@ -1 +1 @@\n-{before}\n+{after}\n"
    ).encode()


def commit(repo, *files):
    stack.git(repo, "update-index", "--add", "--", *files)
    stack.git(
        repo,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "fixture",
    )
    return stack.resolve(repo, "HEAD")


class PersonalStackTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / stack.BACKEND
        self.folder = self.root / stack.PERSONAL
        self.manifest = self.folder / "manifest.json"
        for repo in (self.root, self.repo):
            repo.mkdir(parents=True, exist_ok=True)
            stack.git(repo, "init", "-q", "-b", "master")
        self.folder.mkdir()
        (self.repo / "a").write_bytes(b"base\n")
        (self.repo / "b").write_bytes(b"base\n")
        base = commit(self.repo, "a", "b")
        path = "backends/patches/test-official.patch"
        data = edit("a", "base", "official")
        (self.root / path).parent.mkdir()
        (self.root / path).write_bytes(data)
        with stack.scratch(self.repo) as run:
            run("read-tree", base)
            tree = stack.apply(run, "official", data)
        entry = {
            "path": stack.BACKEND,
            "upstream": "fixture",
            "base_commit": base,
            "patched_tree": tree,
            "track_a_tree": tree,
            "patches": [
                {
                    "id": "official",
                    "path": path,
                    "requires": [],
                    "track": "A",
                    "sha256": stack.sha(data),
                    "after_tree": tree,
                }
            ],
        }
        entry["patches"][0]["source"] = "upstream’s fixture"
        (self.root / stack.VERSIONS).write_bytes(
            stack.encode({"polystrata": entry}, ensure_ascii=True)
        )
        self.pin = commit(self.root, stack.VERSIONS, path)
        self.layers = []
        for key, patch_data in [
            ("other", edit("b", "base", "other")),
            ("first", edit("a", "official", "first")),
            ("second", edit("a", "first", "second")),
        ]:
            (self.folder / f"{key}.patch").write_bytes(patch_data)
            self.layers.append(
                {"id": key, "source": "test", "sha256": stack.sha(patch_data)}
            )
        self.layers[1]["upstream_requires"] = ["official"]
        self.layers[2]["requires"] = ["first"]
        self.save()

    def save(self):
        self.manifest.write_bytes(
            stack.encode(
                {"backend": "polystrata", "upstream": self.pin, "patches": self.layers}
            )
        )

    def invoke(self, *args, error=None):
        stderr = StringIO()
        with redirect_stdout(StringIO()), redirect_stderr(stderr):
            if error is None:
                stack.main(list(map(str, args)), self.root)
            else:
                with self.assertRaises(SystemExit) as exc:
                    stack.main(list(map(str, args)), self.root)
                self.assertEqual(exc.exception.code, 1)
                self.assertIn(error, stderr.getvalue())

    def build_fixture(self, *selection):
        directory = self.root / "daily"
        self.invoke("prepare", *selection, "--out", directory)
        worker = directory / "build/strata-poly"
        worker.parent.mkdir()
        worker.write_bytes(b"built worker")
        files = {
            "build/strata-poly": worker,
            "polystrata.json": directory / "polystrata.json",
            stack.VERSIONS: self.root / stack.VERSIONS,
            stack.PERSONAL + "/manifest.json": self.manifest,
        }
        receipt = directory / "BUILD.sha256"
        receipt.write_bytes(
            "".join(
                f"{stack.sha(path.read_bytes())}  {name}\n"
                for name, path in files.items()
            ).encode()
        )
        pin = directory / "target.json"
        return (
            worker,
            pin,
            receipt,
            ("baseline", "--prepared", directory, "--checksums", receipt, "--out", pin),
        )

    def test_worker_pin_checks_executable_and_metadata(self):
        worker, pin, receipt, command = self.build_fixture()
        self.invoke(*command)
        identity = backend.verify(worker, pin, self.root)
        self.assertEqual(identity["worker_sha256"], stack.sha(b"built worker"))
        self.assertEqual(identity["upstream"], self.pin)
        self.assertEqual(identity["personal_layers"], ["other", "first", "second"])
        self.assertNotEqual(identity["patched_tree"], identity["official_tree"])
        for path in (
            worker,
            self.manifest,
            self.root / stack.VERSIONS,
            receipt,
            pin.parent / "polystrata.json",
        ):
            with self.subTest(path=path):
                original = path.read_bytes()
                path.write_bytes(original + b" ")
                with self.assertRaisesRegex(ValueError, "expected .*sha256"):
                    backend.verify(worker, pin, self.root)
                path.write_bytes(original)
        self.invoke(*command, error="output already exists")

    def test_worker_pin_requires_explicit_official_selection(self):
        worker, pin, _receipt, command = self.build_fixture("--official")
        self.invoke(*command, error="prepared tree differs")
        self.assertFalse(pin.exists())
        self.invoke(*command, "--official")
        self.assertEqual(backend.verify(worker, pin, self.root)["personal_layers"], [])

    def test_worker_pin_rejects_invalid_receipt_and_stale_source(self):
        _worker, pin, receipt, command = self.build_fixture("--only", "first")
        self.invoke(*command, error="prepared tree differs")
        command += ("--only", "first")
        original = receipt.read_bytes()
        for data, reason in [
            (original + original, "duplicate build checksum"),
            (original.split(b"\n", 1)[1], "exactly one"),
            (
                original.replace(b"polystrata.json", b"other.json"),
                "mismatched build checksum",
            ),
        ]:
            receipt.write_bytes(data)
            self.invoke(*command, error=reason)
            self.assertFalse(pin.exists())
        receipt.write_bytes(original)
        (pin.parent / "polystrata/a").write_bytes(b"stale\n")
        self.invoke(*command, error="prepared files differ")
        self.assertFalse(pin.exists())

    def test_export_minimal_closure_and_verify_with_official_tool(self):
        out = self.root / "export.diff"
        self.invoke("export", "--only", "second", "--out", out)
        stack.git(self.root, "apply", "--check", str(out))
        stack.git(self.root, "apply", str(out))
        self.assertIn(
            b"upstream\\u2019s fixture", (self.root / stack.VERSIONS).read_bytes()
        )
        self.addCleanup(setattr, official, "ROOT", official.ROOT)
        official.ROOT = self.root
        entry = json.loads((self.root / stack.VERSIONS).read_bytes())["polystrata"]
        patches = official.patch_series("polystrata", entry)
        self.assertEqual(
            [item["id"] for item in patches], ["official", "first", "second"]
        )
        self.assertEqual(patches[-1]["requires"], ["first"])
        self.assertEqual(entry["track_a_tree"], patches[0]["after_tree"])
        official.verify_patch_series(self.repo, entry, patches)
        self.invoke("export", "--only", "second", "--out", out, error="already exists")

    def test_capture_from_subset_preserves_checkout_and_excludes_unlisted_files(self):
        (self.repo / "a").write_bytes(b"staged\n")
        stack.git(self.repo, "update-index", "--", "a")
        (self.repo / "a").write_bytes(b"unstaged\n")
        index = stack.git(self.repo, "ls-files", "-s")
        out = self.root / "prepared"
        self.invoke("prepare", "--only", "first", "--out", out)
        self.invoke("prepare", "--out", out, error="already exists")
        src = out / "polystrata"
        self.assertEqual((src / "a").read_bytes(), b"first\n")
        self.assertEqual((src / "b").read_bytes(), b"base\n")
        (src / "a").write_bytes(b"updated\n")
        (src / "b").write_bytes(b"unrelated\n")
        (src / "c").write_bytes(b"\x00binary\n")
        patch = self.folder / "new.patch"
        self.invoke("capture", "--from", out, "--files", "a", "c", "--out", patch)
        self.assertNotIn(b"unrelated", patch.read_bytes())
        self.layers[2] = {"id": "new", "source": "test", "requires": ["first"]}
        (self.folder / "second.patch").unlink()
        self.save()
        self.invoke("refresh")
        self.assertEqual(
            json.loads(self.manifest.read_bytes())["patches"][-1]["sha256"],
            stack.sha(patch.read_bytes()),
        )
        built = self.root / "built"
        self.invoke("prepare", "--out", built)
        self.assertEqual((built / "polystrata/c").read_bytes(), b"\x00binary\n")
        self.assertEqual((built / "polystrata/a").read_bytes(), b"updated\n")
        self.assertEqual(stack.git(self.repo, "ls-files", "-s"), index)
        self.assertEqual((self.repo / "a").read_bytes(), b"unstaged\n")

    def test_reject_implicit_dependency_even_when_full_stack_applies(self):
        self.layers[2]["requires"] = []
        self.save()
        before = self.manifest.read_bytes()
        self.invoke("refresh", error="second: patch conflict")
        self.assertEqual(self.manifest.read_bytes(), before)
        self.invoke("check", "--only", "first")

    def test_digest_and_overlap(self):
        self.layers[0]["overlaps"] = ["official"]
        self.layers[1]["upstream_requires"] = ["missing"]
        self.save()
        self.invoke("refresh", error="overlaps upstream")
        self.invoke("check", "--only", "first", error="missing upstream dependencies")
        (self.folder / "other.patch").write_bytes(b"broken")
        self.invoke("check", error="personal patch digest mismatch")
        self.invoke("check", "--official")
        (self.root / "backends/patches/test-official.patch").write_bytes(b"broken")
        self.invoke("check", "--official", error="official patch digest mismatch")

    def test_unknown_patch_and_reverse_apply_are_reported(self):
        extra = self.folder / "extra.patch"
        extra.write_bytes(edit("a", "base", "official"))
        self.invoke("check", error="unlisted personal patches")
        self.invoke(
            "prepare", "--out", self.root / "daily", error="unlisted personal patches"
        )
        self.assertFalse((self.root / "daily").exists())
        self.layers.append({"id": "extra", "source": "already upstream"})
        self.save()
        self.invoke("refresh", error="reverse applies")

    @unittest.skipUnless(os.name == "nt", "Windows DACL inheritance")
    def test_published_files_inherit_windows_permissions(self):
        import ctypes

        def protected(path):
            security = ctypes.windll.advapi32
            size = ctypes.c_ulong()
            dacl = 0x04  # DACL_SECURITY_INFORMATION
            security.GetFileSecurityW(str(path), dacl, None, 0, ctypes.byref(size))
            descriptor = ctypes.create_string_buffer(size.value)
            self.assertTrue(
                security.GetFileSecurityW(
                    str(path), dacl, descriptor, size.value, ctypes.byref(size)
                )
            )
            control, revision = ctypes.c_ushort(), ctypes.c_ulong()
            self.assertTrue(
                security.GetSecurityDescriptorControl(
                    descriptor, ctypes.byref(control), ctypes.byref(revision)
                )
            )
            return bool(control.value & 0x1000)  # SE_DACL_PROTECTED

        out = self.root / "prepared"
        self.invoke("refresh")
        self.invoke("prepare", "--out", out)
        for path in (self.manifest, out, out / "polystrata.json", out / "polystrata/a"):
            self.assertFalse(protected(path), path)

    def test_refresh_replace_failure_keeps_manifest_and_cleans_temp(self):
        before = self.manifest.read_bytes()
        contents = set(self.folder.iterdir())

        def fail_replace(temp, target):
            self.assertEqual(target, self.manifest)
            self.assertEqual(temp.parent, target.parent)
            self.assertEqual(temp.read_bytes(), b"new")
            self.assertEqual(target.read_bytes(), before)
            raise PermissionError("in use")

        with (
            patch.object(Path, "replace", fail_replace),
            self.assertRaisesRegex(PermissionError, "in use"),
        ):
            stack.replace_manifest(self.manifest, b"new")
        self.assertEqual(self.manifest.read_bytes(), before)
        self.assertEqual(set(self.folder.iterdir()), contents)

    def test_prepare_reports_deletions_before_publishing(self):
        out = self.root / "prepared"
        git = stack.git

        def remove_after_checkout(repo, *args, **kwargs):
            result = git(repo, *args, **kwargs)
            if args[0] == "checkout-index":
                source = Path(args[-1].removeprefix("--prefix="))
                (source / "a").unlink()
                (source / "b").unlink()
            return result

        with patch.object(stack, "git", remove_after_checkout):
            self.invoke("prepare", "--out", out, error="polystrata/a\npolystrata/b")
        self.assertFalse(out.exists())
        self.assertEqual(list(out.parent.glob(".personal-*")), [])

    def test_prepare_rejects_same_size_edit_before_publishing(self):
        out = self.root / "prepared"
        git = stack.git

        def alter_after_checkout(repo, *args, **kwargs):
            result = git(repo, *args, **kwargs)
            if args[0] == "checkout-index":
                source = Path(args[-1].removeprefix("--prefix="))
                (source / "a").write_bytes(b"OFFICIAL\n")
            return result

        with patch.object(stack, "git", alter_after_checkout):
            self.invoke("prepare", "--official", "--out", out, error="polystrata/a")
        self.assertFalse(out.exists())

    def test_strict_recheck_compares_sources_and_generated_files(self):
        out = self.root / "prepared"
        self.invoke("prepare", "--only", "first", "--out", out)
        strict = ("check", "--prepared", out, "--strict")
        self.invoke(*strict)
        (out / "polystrata/a").write_bytes(b"FIRST\n")
        (out / "polystrata/extra").write_bytes(b"new\n")
        self.invoke("check", "--prepared", out)
        self.invoke(*strict, error="polystrata/a\npolystrata/extra")
        self.assertEqual((out / "polystrata/a").read_bytes(), b"FIRST\n")
        (out / "polystrata/a").write_bytes(b"first\n")
        (out / "polystrata/extra").unlink()
        (out / "backends/patches/test-first.patch").write_bytes(b"changed")
        with (out / "polystrata.json").open("ab") as stream:
            stream.write(b" ")
        self.invoke(*strict, error="polystrata.json\nbackends/patches/test-first.patch")

    def test_recheck_prepared_subset_detects_late_deletions(self):
        out = self.root / "prepared"
        self.invoke("prepare", "--only", "first", "--out", out)
        (out / "polystrata/a").write_bytes(b"local edit\n")
        self.invoke("check", "--prepared", out)
        (out / "polystrata/b").unlink()
        (out / "backends/patches/test-first.patch").unlink()
        self.invoke(
            "check",
            "--prepared",
            out,
            error="polystrata/b\nbackends/patches/test-first.patch",
        )
        self.assertEqual((out / "polystrata/a").read_bytes(), b"local edit\n")

    def test_capture_reports_missing_files_and_only_records_named_deletions(self):
        out = self.root / "prepared"
        self.invoke("prepare", "--official", "--out", out)
        (out / "polystrata/a").unlink()
        (out / "polystrata/b").unlink()
        target = self.root / "delete.patch"
        stderr = StringIO()
        with redirect_stderr(stderr), redirect_stdout(StringIO()):
            stack.main(
                ["capture", "--from", str(out), "--files", "b", "--out", str(target)],
                self.root,
            )
        self.assertIn("polystrata/a\npolystrata/b", stderr.getvalue())
        self.assertIn(b"diff --git a/b b/b", target.read_bytes())
        self.assertNotIn(b"diff --git a/a b/a", target.read_bytes())

    def test_capture_rejects_stale_output_and_paths_outside_source(self):
        out = self.root / "prepared"
        self.invoke("prepare", "--official", "--out", out)
        patch = self.root / "candidate.patch"
        self.invoke(
            "capture",
            "--from",
            out,
            "--files",
            "../polystrata.json",
            "--out",
            patch,
            error="relative source file",
        )
        metadata = out / "polystrata.json"
        entry = json.loads(metadata.read_bytes())
        entry["patched_tree"] = "0" * 40
        metadata.write_bytes(stack.encode(entry))
        self.invoke(
            "capture",
            "--from",
            out,
            "--files",
            "a",
            "--out",
            patch,
            error="prepared tree differs",
        )
        self.assertFalse(patch.exists())

    def test_reviewed_launcher_only_accepts_the_pinned_pair(self):
        launcher = self.root / stack.LAUNCHER
        launcher.parent.mkdir(parents=True)
        launcher.write_bytes(b"official\n")
        self.pin = commit(self.root, stack.LAUNCHER)
        self.save()
        launcher.write_bytes(b"personal\n")
        self.invoke("check", error=stack.LAUNCHER)
        manifest = json.loads(self.manifest.read_bytes())
        manifest["launcher"] = {
            "upstream_blob": stack.git(self.root, "rev-parse", f"HEAD:{stack.LAUNCHER}")
            .decode()
            .strip(),
            "personal_blob": stack.git(self.root, "hash-object", stack.LAUNCHER)
            .decode()
            .strip(),
        }
        self.manifest.write_bytes(stack.encode(manifest))
        self.invoke("refresh", "--upstream", "master")
        self.invoke("check")
        before = self.manifest.read_bytes()
        for data in (b"official\n", b"unreviewed\n"):
            launcher.write_bytes(data)
            self.invoke("refresh", error=stack.LAUNCHER)
            self.assertEqual(self.manifest.read_bytes(), before)

        launcher.write_bytes(b"new official\n")
        commit(self.root, stack.LAUNCHER)
        launcher.write_bytes(b"personal\n")
        self.invoke("check", "--upstream", "master", error=stack.LAUNCHER)
        self.invoke("refresh", "--upstream", "master", error=stack.LAUNCHER)
        self.assertEqual(self.manifest.read_bytes(), before)

    def test_drift_requires_explicit_review(self):
        (self.root / "kvmem").mkdir()
        (self.root / "kvmem/api.h").write_bytes(b"changed\n")
        pin = commit(self.root, "kvmem/api.h")
        self.invoke("check", "--upstream", "master", error="kvmem/api.h")
        self.invoke("refresh", "--upstream", "master")
        self.assertEqual(json.loads(self.manifest.read_bytes())["upstream"], pin)
        self.invoke("check")

    def test_refresh_does_not_accept_an_unsynced_integration(self):
        (self.root / "kvmem").mkdir()
        header = self.root / "kvmem/api.h"
        header.write_bytes(b"upstream\n")
        commit(self.root, "kvmem/api.h")
        header.write_bytes(b"local\n")
        before = self.manifest.read_bytes()
        self.invoke("refresh", "--upstream", "master", error="kvmem/api.h")
        self.assertEqual(self.manifest.read_bytes(), before)

    def test_explicit_and_implicit_dependencies_produce_the_same_order(self):
        first, other, second = self.layers[1], self.layers[0], self.layers[2]
        layers = {item["id"]: item for item in (first, other, second)}
        implicit = stack.select(layers, ["other", "second"])
        self.assertEqual(implicit, [first, other, second])
        self.assertEqual(
            stack.select(layers, [item["id"] for item in implicit]), implicit
        )

    def test_selection_order_and_errors(self):
        layers = stack.layers_by_id({"backend": "polystrata", "patches": self.layers})
        self.assertEqual(stack.select(layers, ["second", "other"]), self.layers)
        with self.assertRaisesRegex(ValueError, "unknown"):
            stack.select(layers, ["bad"])
        layers["first"]["requires"] = ["second"]
        with self.assertRaisesRegex(ValueError, "cyclic"):
            stack.select(layers, ["second"])


if __name__ == "__main__":
    unittest.main()
