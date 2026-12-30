"""Check a worker against an independently pinned personal-stack build before launch."""

import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def verify(worker, baseline, root=ROOT):
    """Return the exact executable and build identity to use in the test report."""
    worker = Path(worker).resolve(strict=True)
    baseline = Path(baseline)
    pin = json.loads(baseline.read_bytes())

    def check(path, key):
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        actual = digest.hexdigest()
        if actual != pin[key]:
            raise ValueError(f"{path}: expected {key}={pin[key]}, got {actual}")
        return actual

    check(baseline.parent / "BUILD.sha256", "checksums_sha256")
    check(root / "backends/versions.json", "versions_sha256")
    manifest = root / "backends/personal/manifest.json"
    check(manifest, "personal_sha256")
    prepared = baseline.parent / "polystrata.json"
    check(prepared, "prepared_sha256")
    entry = json.loads(prepared.read_bytes())
    official = json.loads((root / "backends/versions.json").read_bytes())["polystrata"]
    layers = entry["patches"][len(official["patches"]) :]
    return {
        "worker": str(worker),
        "worker_sha256": check(worker, "worker_sha256"),
        "upstream": json.loads(manifest.read_bytes())["upstream"],
        "polystrata": entry["upstream"],
        "poly_base": entry["base_commit"],
        "official_tree": official["patched_tree"],
        "patched_tree": entry["patched_tree"],
        "personal_layers": [layer["id"] for layer in layers],
        "checksums_sha256": pin["checksums_sha256"],
    }


def add_backend_args(parser):
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument(
        "--baseline",
        type=Path,
        required=True,
        help="pin from personal-stack.py baseline, beside BUILD.sha256 and polystrata.json",
    )


def checked_backend(parser, args):
    try:
        identity = verify(args.worker, args.baseline)
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.error(f"backend verification failed: {error}")
    print(json.dumps(identity, sort_keys=True), flush=True)
    return identity


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    add_backend_args(cli)
    checked_backend(cli, cli.parse_args())
