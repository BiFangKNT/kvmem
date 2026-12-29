"""Check the personal PolyStrata stack against a local KVMem ref without checking it out."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backends/polystrata"
MANIFEST = "backends/versions.json"
BASE = "a0d40acad4e886d72f139e3abdce460b73176a16"
# Personal patch IDs and known upstream equivalents (including partial ports).
OVERLAPS = {
    "elastic-kv-slots": "lazy-batch-slots",
    "decode-kv-recovery": "kv-full-recovery",
    "prefill-kv-recovery": "kv-full-recovery",
    "batch-budget-planning": None,
}


def git(*args, env=None, data=b""):
    return subprocess.run(
        ["git", "-c", "core.autocrlf=false", "-c", "core.longpaths=true", *args],
        cwd=BACKEND if env is not None else ROOT, env=env, input=data,
        check=True, capture_output=True,
    )


def read(path, ref=None):
    if ref:
        return git("show", f"{ref}:{path}").stdout
    return (ROOT / path).read_bytes()


def replay(entry, env, ref=None):
    git("read-tree", entry["base_commit"], env=env)
    seen = set()
    tree = None
    for layer in entry["patches"]:
        key = layer["id"]
        if key in seen or not seen.issuperset(layer["requires"]):
            raise ValueError(f"{key}: duplicate ID or unmet dependencies")
        seen.add(key)
        data = read(layer["path"], ref)
        if hashlib.sha256(data).hexdigest() != layer["sha256"]:
            raise ValueError(f"{key}: wrong patch digest")
        apply(data, env)
        tree = git("write-tree", env=env).stdout.decode().strip()
        if tree != layer["after_tree"]:
            raise ValueError(f"{key}: unexpectedly produced {tree}")
    if not tree or tree != entry["patched_tree"]:
        raise ValueError("wrong final tree")
    print(f"{ref or 'working tree'}: {len(seen)} layers -> {tree}")


def apply(data, env):
    git("apply", "--cached", "--whitespace=nowarn", "-", env=env, data=data)


def check(ref, tmp):
    root = git("-C", str(BACKEND), "rev-parse", "--show-toplevel")
    if Path(root.stdout.decode().strip()).resolve() != BACKEND.resolve():
        raise ValueError("initialize the PolyStrata submodule first")
    objects = tmp / "objects"
    objects.mkdir()
    source = git("-C", str(BACKEND), "rev-parse", "--path-format=absolute", "--git-path", "objects")
    env = dict(os.environ, GIT_INDEX_FILE=str(tmp / "index"), GIT_OBJECT_DIRECTORY=str(objects),
               GIT_ALTERNATE_OBJECT_DIRECTORIES=source.stdout.decode().strip())
    local = json.loads(read(MANIFEST))["polystrata"]
    base = json.loads(read(MANIFEST, BASE))["polystrata"]
    n = len(base["patches"])
    layers = local["patches"][n:]
    if (local["base_commit"] != base["base_commit"] or local["patches"][:n] != base["patches"]
            or {p["id"] for p in layers} != OVERLAPS.keys()):
        raise ValueError("personal stack or pinned upstream prefix changed, review the boundary")
    replay(local, env)
    target = json.loads(read(MANIFEST, ref))["polystrata"]
    replay(target, env, ref)
    review = target != base
    if review:
        print("REVIEW: upstream manifest changed, requalify even if patches apply")
    watched = {"ui/monitor/launcher.js", "tools/polystrata/server.py", "scripts/prepare-backends.py"}
    paths = ["tools/polystrata", "docs/polystrata-integration.md", "ui/monitor/launcher.js",
             "scripts/prepare-backends.py"]
    local_files = git("diff", "--name-only", BASE, "--", *paths).stdout.decode().splitlines()
    changed = git("diff", "--name-only", BASE, ref, "--", *paths).stdout.decode().splitlines()
    for path in sorted((watched | set(local_files)).intersection(changed)):
        print("REVIEW: integration changed:", path)
        review = True

    upstream = {p["id"] for p in target["patches"]}
    for layer in layers:
        key = layer["id"]
        for alias in (key, OVERLAPS[key]):
            if alias in upstream:
                print(f"REVIEW: {key} overlaps upstream {alias}")
                review = True
        # Exercise each dependency closure independently so a slot conflict
        # cannot hide an unrelated budget planner conflict.
        needed = {key}
        for item in reversed(layers):
            if item["id"] in needed:
                needed.update(item["requires"])
        missing = needed - upstream - OVERLAPS.keys()
        if missing:
            print(f"REVIEW: {key} missing upstream dependencies {sorted(missing)}")
            review = True
            continue
        git("read-tree", target["patched_tree"], env=env)
        for item in layers:
            if item["id"] not in needed:
                continue
            try:
                apply(read(item["path"]), env)
            except subprocess.CalledProcessError as exc:
                print(f"REVIEW: {key} blocked at {item['id']}: {exc.stderr.decode().splitlines()[0]}")
                review = True
                break
        else:
            print(f"{key}: applies with declared dependencies")
    return int(review)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", default=BASE, help="local KVMem commit, branch or tag")
    args = parser.parse_args()
    try:
        ref = git("rev-parse", "--verify", "--end-of-options", args.upstream + "^{commit}").stdout.decode().strip()
        with tempfile.TemporaryDirectory(prefix="poly-stack-") as directory:
            return check(ref, Path(directory))
    except subprocess.CalledProcessError as exc:
        parser.error(exc.stderr.decode(errors="replace").strip())
    except (ValueError, KeyError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
