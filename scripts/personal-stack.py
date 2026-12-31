#!/usr/bin/env python3
"""Compose personal PolyStrata layers and export selected changes for upstream."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSIONS = "backends/versions.json"
PERSONAL = "backends/personal"
BACKEND = "backends/polystrata"
LAUNCHER = "tools/polystrata/server.py"
WATCH = (
    "scripts/prepare-backends.py",
    LAUNCHER,
    "ui/monitor/launcher.js",
    "kvmem",
)
ID = re.compile(r"[a-z0-9][a-z0-9_-]*")


def encode(obj, *, ensure_ascii=False):
    return (json.dumps(obj, ensure_ascii=ensure_ascii, indent=2) + "\n").encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def git(repo, *args, data=b"", env=None):
    result = subprocess.run(
        ["git", "-c", "core.autocrlf=false", "-c", "core.longpaths=true", *args],
        cwd=repo,
        env=env,
        input=data,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise ValueError(
            result.stderr.decode(errors="replace").strip() or f"git {args[0]} failed"
        )
    return result.stdout


def resolve(root, ref):
    return (
        git(root, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
        .decode()
        .strip()
    )


@contextmanager
def scratch(repo):
    """Keep all reconstructed trees, blobs and index entries out of the checkout."""
    if not (repo / ".git").exists():
        raise ValueError(f"initialize the Git checkout at {repo}")
    objects = (
        git(repo, "rev-parse", "--path-format=absolute", "--git-path", "objects")
        .decode()
        .strip()
    )
    with tempfile.TemporaryDirectory(prefix="personal-stack-") as temp:
        store = Path(temp) / "objects"
        store.mkdir()
        env = dict(
            os.environ,
            GIT_INDEX_FILE=str(Path(temp) / "index"),
            GIT_OBJECT_DIRECTORY=str(store),
            GIT_ALTERNATE_OBJECT_DIRECTORIES=objects,
        )

        def run(*args, data=b""):
            return git(repo, *args, data=data, env=env)

        yield run


def apply(run, name, data):
    try:
        run("apply", "--cached", "--whitespace=nowarn", "-", data=data)
    except ValueError as error:
        try:
            run("apply", "--cached", "--reverse", "--check", "-", data=data)
        except ValueError:
            raise ValueError(f"{name}: patch conflict\n{error}") from error
        raise ValueError(
            f"{name}: reverse applies, check for an upstream implementation"
        ) from error
    return run("write-tree").decode().strip()


def official(run, entry, read):
    if entry["path"] != BACKEND or not entry["patches"]:
        raise ValueError("expected a pinned PolyStrata patch series")
    run("read-tree", entry["base_commit"])
    seen = set()
    for layer in entry["patches"]:
        name, path = layer["id"], layer["path"]
        if name in seen or not seen.issuperset(layer.get("requires", [])):
            raise ValueError(f"invalid official layer order at {name}")
        if not re.fullmatch(r"backends/patches/[\w.-]+\.patch", path):
            raise ValueError(f"invalid official patch path: {path}")
        data = read(path)
        if sha(data) != layer["sha256"]:
            raise ValueError(f"{name}: official patch digest mismatch")
        tree = apply(run, name, data)
        if tree != layer["after_tree"]:
            raise ValueError(f"{name}: expected {layer['after_tree']}, got {tree}")
        seen.add(name)
    if tree != entry["patched_tree"]:
        raise ValueError("official patched_tree mismatch")
    print(f"official: {len(seen)} layers -> {tree}")
    return seen


def ids(layer, key):
    names = layer.get(key, [])
    if not isinstance(names, list) or any(
        not isinstance(s, str) or not ID.fullmatch(s) for s in names
    ):
        raise ValueError(f"invalid {key} for {layer['id']}")
    if len(set(names)) != len(names):
        raise ValueError(f"duplicate {key} for {layer['id']}")
    return names


def layers_by_id(manifest):
    if manifest["backend"] != "polystrata" or not isinstance(manifest["patches"], list):
        raise ValueError("invalid personal manifest")
    result = {}
    for layer in manifest["patches"]:
        key = layer["id"]
        if not ID.fullmatch(key) or key in result:
            raise ValueError(f"invalid or duplicate personal id: {key}")
        if not isinstance(layer["source"], str) or not layer["source"].strip():
            raise ValueError(f"{key}: missing source description")
        for field in ("requires", "upstream_requires", "overlaps"):
            ids(layer, field)
        result[key] = layer
    return result


def select(layers, requested):
    """Topologically order just the requested closure, including transitive dependencies."""
    # Resolve the closure before ordering. capture reselects all IDs from the
    # prepared manifest, including dependencies originally selected implicitly.
    pending = set()
    queue = list(requested)
    while queue:
        key = queue.pop()
        if key not in layers:
            raise ValueError(f"unknown personal layer: {key}")
        if key not in pending:
            pending.add(key)
            queue.extend(layers[key].get("requires", []))

    ordered = []
    while pending:
        for key, layer in layers.items():
            if key in pending and pending.isdisjoint(layer.get("requires", [])):
                ordered.append(layer)
                pending.remove(key)
                break
        else:
            raise ValueError(f"cyclic personal dependencies among {sorted(pending)}")
    return ordered


def load_layers(directory, selected, upstream_ids, refresh):
    data = {}
    errors = []
    for layer in selected:
        key = layer["id"]
        overlap = upstream_ids.intersection([key, *layer.get("overlaps", [])])
        missing = set(layer.get("upstream_requires", [])) - upstream_ids
        if overlap:
            errors.append(f"{key}: overlaps upstream {sorted(overlap)}")
        if missing:
            errors.append(f"{key}: missing upstream dependencies {sorted(missing)}")
        path = directory / f"{key}.patch"
        if path.is_symlink() or not path.is_file():
            errors.append(f"{key}: expected a regular file at {path}")
            continue
        data[key] = path.read_bytes()
        digest = sha(data[key])
        if refresh:
            layer["sha256"] = digest
        elif digest != layer.get("sha256"):
            errors.append(f"{key}: personal patch digest mismatch")
            del data[key]
    return data, errors


def compose(run, base, selected, data):
    run("read-tree", base)
    trees = []
    for layer in selected:
        name = layer["id"]
        tree = apply(run, name, data[name])
        if tree == base:
            raise ValueError(f"{name}: patch has no effect")
        trees.append(tree)
        base = tree
    return trees


def diff(run, before, after):
    return run(
        "diff",
        "--binary",
        "--full-index",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        before,
        after,
        "--",
    )


def generate(run, versions, selected, trees):
    """Re-diff each step against its actual predecessor, including subset exports."""
    entry = versions["polystrata"]
    previous = entry["patched_tree"]
    count = len(entry["patches"])
    first = entry["patches"][0]
    prefix = first["path"].removesuffix(first["id"] + ".patch")
    if prefix == first["path"]:
        raise ValueError("cannot determine upstream patch naming convention")
    files = {}
    run("read-tree", previous)
    for layer, tree in zip(selected, trees, strict=True):
        key = layer["id"]
        path = prefix + key + ".patch"
        patch = diff(run, previous, tree)
        if apply(run, key, patch) != tree:
            raise ValueError(f"{key}: generated patch failed round trip")
        files[path] = patch
        entry["patches"].append(
            {
                "id": key,
                "path": path,
                "sha256": sha(patch),
                "requires": layer.get("upstream_requires", [])
                + layer.get("requires", []),
                "after_tree": tree,
                "source": layer["source"],
                "track": "B",
            }
        )
        previous = tree
    entry["patched_tree"] = previous
    if "local_changes" in entry:
        entry["local_changes"] = entry["local_changes"].replace(
            f"{count}-patch", f"{len(entry['patches'])}-patch", 1
        )
    return files


def export(root, ref, files, out):
    with scratch(root) as run:
        run("read-tree", ref)
        for path in files:
            if path != VERSIONS and run("ls-files", "--", path):
                raise ValueError(f"export would overwrite {path} in {ref}")
        for path, data in files.items():
            blob = run("hash-object", "-w", "--stdin", data=data).decode().strip()
            run("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}")
        tree = run("write-tree").decode().strip()
        patch = diff(run, ref, tree)
        run("read-tree", ref)
        if apply(run, "PR export", patch) != tree:
            raise ValueError("PR export failed round trip")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("xb") as stream:
        stream.write(patch)
    print(f"PR patch for {ref}: {out}")


def deleted_sources(run, source):
    # Read names from the scratch index without hashing or rejecting normal edits.
    deleted = run(f"--work-tree={source}", "ls-files", "--deleted", "-z")
    return ["polystrata/" + os.fsdecode(name) for name in deleted.split(b"\0") if name]


def capture(run, source, paths, base, out):
    """Diff only named files in a prepared source tree, using the scratch index."""
    if not source.is_dir():
        raise ValueError(f"missing prepared source: {source}")
    missing = deleted_sources(run, source)
    if missing:
        print(
            "warning: missing sources (selected paths will be captured as deletions):\n"
            + "\n".join(missing),
            file=sys.stderr,
        )
    files = []
    for name in paths:
        path = Path(name)
        if path.anchor or ".." in path.parts or not path.parts or ":" in name:
            raise ValueError(f"expected a relative source file: {name}")
        target = source / path
        if target.resolve() != target or (target.exists() and not target.is_file()):
            raise ValueError(f"expected a regular source file: {name}")
        if not target.exists() and not run(
            "--literal-pathspecs", "ls-files", "--", path.as_posix()
        ):
            raise ValueError(f"no such file in prepared source or baseline: {name}")
        files.append(path.as_posix())
    run(f"--work-tree={source}", "update-index", "--add", "--remove", "--", *files)
    tree = run("write-tree").decode().strip()
    if tree == base:
        raise ValueError("no changes in selected files")
    patch = diff(run, base, tree)
    run("read-tree", base)
    if apply(run, "capture", patch) != tree:
        raise ValueError("capture failed round trip")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("xb") as stream:
        stream.write(patch)
    print(f"personal patch: {out}")


def check_files(run, directory, entry, files, *, strict):
    source = directory / "polystrata"
    generated = {"polystrata.json": encode(entry), **files}
    missing = deleted_sources(run, source)
    missing.extend(name for name in generated if not (directory / name).is_file())
    if missing:
        raise ValueError("missing prepared files:\n" + "\n".join(missing))
    if not strict:
        return

    # The freshly composed scratch index has no checkout stat cache. Read the
    # tracked files through Git's checkout rules, preserving modes on Windows.
    # Report extras separately so local build products aren't copied into Git.
    work = f"--work-tree={source}"
    expected = entry["patched_tree"]
    tracked = run("ls-files", "--cached", "-z")
    run(work, "update-index", "--remove", "-z", "--stdin", data=tracked)
    actual = run("write-tree").decode().strip()
    paths = run(work, "ls-files", "--others", "-z")
    if actual != expected:
        paths += run(
            "diff",
            "--name-only",
            "--no-renames",
            "--no-ext-diff",
            "-z",
            expected,
            actual,
            "--",
        )
    changed = sorted("polystrata/" + os.fsdecode(p) for p in paths.split(b"\0") if p)
    changed.extend(
        name
        for name, data in generated.items()
        if (directory / name).read_bytes() != data
    )
    if changed or actual != expected:
        raise ValueError(
            "prepared files differ from the generated stack:\n" + "\n".join(changed)
        )
    print(f"verified checkout: {actual}")


def replace_manifest(path, data):
    # A file moved out of a private temp directory can retain its restrictive
    # Windows ACL. Create it next to the destination so it inherits normally.
    temp = path.with_name(f".manifest-{uuid.uuid4().hex}.tmp")
    stream = temp.open("xb")
    try:
        with stream:
            stream.write(data)
        temp.replace(path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def pin_backend(root, entry, checksums, out):
    """Bind a reviewed, strictly replayed stack to a build-time SHA-256 receipt."""
    receipt = checksums.read_bytes()
    digests = {}
    for line in receipt.decode("utf-8").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64}) [ *](.+)", line)
        if not match or match[2] in digests:
            raise ValueError(f"malformed or duplicate build checksum: {line}")
        digests[match[2]] = match[1]
    for name, data in (
        ("polystrata.json", encode(entry)),
        (VERSIONS, (root / VERSIONS).read_bytes()),
        (PERSONAL + "/manifest.json", (root / PERSONAL / "manifest.json").read_bytes()),
    ):
        if digests.get(name) != sha(data):
            raise ValueError(f"missing or mismatched build checksum: {name}")
    workers = [
        key for key in ("build/strata-poly", "build/strata-poly.exe") if key in digests
    ]
    if len(workers) != 1:
        raise ValueError("expected exactly one build/strata-poly worker checksum")
    pin = {
        "checksums_sha256": sha(receipt),
        "worker_sha256": digests[workers[0]],
        "prepared_sha256": digests["polystrata.json"],
        "versions_sha256": digests[VERSIONS],
        "personal_sha256": digests[PERSONAL + "/manifest.json"],
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("xb") as stream:
        stream.write(encode(pin))
    print(f"pinned worker {pin['worker_sha256']} -> {out}")


def prepare(run, out, entry, files):
    # Publish only complete builds. Never reset or clean a user's prepared sources.
    out.parent.mkdir(parents=True, exist_ok=True)
    # As with the manifest, inherit the output parent's ACL before publishing.
    stage = out.with_name(f".personal-{uuid.uuid4().hex}")
    stage.mkdir()
    try:
        source = stage / "polystrata"
        source.mkdir()
        run("checkout-index", "--all", f"--prefix={source.as_posix()}/")
        (stage / "polystrata.json").write_bytes(encode(entry))
        for name, data in files.items():
            path = stage / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        check_files(run, stage, entry, files, strict=True)
        stage.rename(out)
    except BaseException:
        shutil.rmtree(stage)
        raise
    print(f"source: {out / 'polystrata'}")


def integration_changes(root, manifest, base, target=None):
    # A comparison between two upstream commits must always report launcher drift.
    refs = [base, target] if target else [base]
    changed = (
        git(root, "diff", "--name-only", *refs, "--", *WATCH).decode().splitlines()
    )
    if target or "launcher" not in manifest:
        return changed

    # Only accept the reviewed pair. Never learn new launcher contents on refresh.
    path = root / LAUNCHER
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"expected a regular file at {LAUNCHER}")
    actual = {
        "upstream_blob": git(root, "rev-parse", f"{base}:{LAUNCHER}").decode().strip(),
        "personal_blob": git(root, "hash-object", LAUNCHER).decode().strip(),
    }
    if manifest["launcher"] != actual or git(
        root, "diff", "--summary", base, "--", LAUNCHER
    ):
        raise ValueError(f"review integration changes: {LAUNCHER}")
    return [name for name in changed if name != LAUNCHER]


def execute(args, root):
    folder = root / PERSONAL
    manifest_path = folder / "manifest.json"
    capturing = args.command == "capture"
    pinning = args.command == "baseline"
    refresh = args.command == "refresh"
    ref = resolve(root, args.upstream) if args.upstream else None

    def read(path):
        if ref:
            return git(root, "show", f"{ref}:{path}")
        return (root / path).read_bytes()

    if args.out:
        out = args.out.resolve()
        new_layer = (
            capturing
            and out.parent == folder
            and out.suffix == ".patch"
            and ID.fullmatch(out.stem)
        )
        if not new_layer and (
            out.is_relative_to(root / "backends") or out.is_relative_to(root / ".git")
        ):
            raise ValueError("use a separate output path outside backends/ and .git/")
        if out.exists():
            raise ValueError(f"output already exists: {out}")
    raw = read(VERSIONS)
    versions = json.loads(raw)
    entry = versions["polystrata"]
    base = entry["patched_tree"]
    issues = []
    selected = []
    if args.directory is not None:
        prepared = json.loads((args.directory / "polystrata.json").read_bytes())
    if not args.official or pinning:
        manifest = json.loads(manifest_path.read_bytes())
        layers = layers_by_id(manifest)
        names = [] if args.official else args.only or list(layers)
        if not args.official and not args.only and (args.directory is None or pinning):
            unused = {p.stem for p in folder.glob("*.patch")} - layers.keys()
            if unused:
                issues.append(f"unlisted personal patches: {sorted(unused)}")
        # Baselines require an explicit opt-in for anything but the full personal stack.
        if args.directory is not None and not pinning:
            names = [p["id"] for p in prepared["patches"][len(entry["patches"]) :]]
        selected = select(layers, names)
        pinned = manifest["upstream"]
        if not re.fullmatch("[0-9a-f]{40}", pinned):
            raise ValueError("upstream must be a full KVMem commit ID")
        if refresh and ref:
            if json.loads((root / VERSIONS).read_bytes())["polystrata"] != entry:
                raise ValueError(
                    "sync the official PolyStrata stack locally before accepting a new pin"
                )
            changed = integration_changes(root, manifest, ref)
            if changed:
                raise ValueError(
                    "sync integration files before accepting a new pin:\n"
                    + "\n".join(changed)
                )
            manifest["upstream"] = ref
            # Verify local patch bytes as well as the manifest before accepting.
            ref = None
        else:
            original = json.loads(git(root, "show", f"{pinned}:{VERSIONS}"))[
                "polystrata"
            ]
            if original != entry:
                issues.append(
                    f"official PolyStrata manifest changed since {pinned[:12]}"
                )
            changed = integration_changes(root, manifest, pinned, ref)
            if changed:
                issues.append("review integration changes:\n" + "\n".join(changed))

    with scratch(root / BACKEND) as run:
        upstream_ids = official(run, entry, read)
        data, problems = load_layers(folder, selected, upstream_ids, refresh)
        issues.extend(problems)
        if selected:
            # Check every module independently. An earlier unrelated patch must
            # never accidentally supply context for a missing dependency.
            for layer in selected:
                key = layer["id"]
                closure = select(layers, [key])
                if any(item["id"] not in data for item in closure):
                    continue
                try:
                    tree = compose(run, base, closure, data)[-1]
                    print(f"{key} with dependencies -> {tree}")
                except ValueError as exc:
                    issues.append(f"checking {key} with dependencies: {exc}")
        if issues:
            raise ValueError("\n".join(issues))
        trees = compose(run, base, selected, data)
        print(
            "selected:", ", ".join(item["id"] for item in selected) or "(official only)"
        )
        final = trees[-1] if trees else base
        print("tree:", final)
        if args.directory is not None:
            if prepared["patched_tree"] != final:
                raise ValueError(
                    "prepared tree differs from current stack, prepare a fresh copy"
                )
            directory = args.directory.resolve()
            if capturing:
                capture(run, directory / "polystrata", args.files, final, out)
            else:
                files = generate(run, versions, selected, trees)
                check_files(run, directory, entry, files, strict=args.strict)
                print(f"all expected files present: {directory}")
                if pinning:
                    pin_backend(root, entry, args.checksums, out)
        elif refresh:
            replace_manifest(manifest_path, encode(manifest))
        elif args.command == "export":
            # Preserve the upstream spelling of non-ASCII characters.
            escaped = encode(versions, ensure_ascii=True) == raw
            if not escaped and encode(versions) != raw:
                raise ValueError(
                    "upstream versions.json formatting changed, refusing unrelated edits"
                )
            files = generate(run, versions, selected, trees)
            files[VERSIONS] = encode(versions, ensure_ascii=escaped)
            export(root, ref, files, out)
        elif args.command == "prepare":
            files = generate(run, versions, selected, trees)
            prepare(run, out, entry, files)


def main(argv=None, root=ROOT):
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("check", "prepare", "export", "refresh"):
        cmd = commands.add_parser(name)
        cmd.set_defaults(
            out=None, only=None, official=False, upstream=None, directory=None
        )
        if name != "refresh":
            group = cmd.add_mutually_exclusive_group(required=name == "export")
            group.add_argument("--only", nargs="+", metavar="ID")
            if name != "export":
                group.add_argument("--official", action="store_true")
            if name == "check":
                group.add_argument(
                    "--prepared",
                    dest="directory",
                    type=Path,
                    metavar="DIR",
                    help="check for missing files in a previous prepare output",
                )
                cmd.add_argument(
                    "--strict",
                    action="store_true",
                    help="also verify contents and reject extra source files with --prepared",
                )
        if name != "prepare":
            cmd.add_argument(
                "--upstream",
                metavar="REF",
                default="master" if name == "export" else None,
            )
        if name in ("prepare", "export"):
            cmd.add_argument("--out", type=Path, required=True)
    cmd = commands.add_parser(
        "baseline", help="pin a test worker after strict source verification"
    )
    cmd.set_defaults(directory=None, upstream=None, strict=True)
    group = cmd.add_mutually_exclusive_group()
    group.add_argument("--only", nargs="+", metavar="ID")
    group.add_argument("--official", action="store_true")
    cmd.add_argument("--prepared", dest="directory", type=Path, required=True)
    cmd.add_argument(
        "--checksums",
        type=Path,
        required=True,
        help="SHA-256 receipt saved at build time",
    )
    cmd.add_argument("--out", type=Path, required=True)
    cmd = commands.add_parser(
        "capture", help="record named edits from a prepared directory"
    )
    cmd.set_defaults(only=None, official=False, upstream=None)
    cmd.add_argument("--from", dest="directory", type=Path, required=True)
    cmd.add_argument("--files", nargs="+", required=True)
    cmd.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    if args.command == "check" and args.strict and args.directory is None:
        cli.error("--strict requires --prepared DIR")
    try:
        execute(args, root)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        cli.exit(1, f"personal-stack: {exc}\n")


if __name__ == "__main__":
    main()
