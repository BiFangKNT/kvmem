"""Trim intermediate files from explicitly selected, finished Fedora test builds."""

import argparse
import os
import stat
from pathlib import Path


def check_task(path):
    task = path.absolute()
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "kvmem"
    data = Path.home() / ".local/share/kvmem"
    validation = data / "validation"
    shared = Path(os.environ.get("CCACHE_DIR") or cache / "polystrata-ccache").resolve()
    if (
        task.resolve(strict=True) != task
        or not (cache in task.parents or validation in task.parents)
        or (task.is_relative_to(data) and validation not in task.parents)
        or task.is_relative_to(cache / "polystrata-ccache")
        or task.is_relative_to(shared)
        or shared.is_relative_to(task / "build")
    ):
        raise ValueError(f"Outside eligible test directories: {task}")
    return task / "build"


def check_idle(build, proc_root=Path("/proc")):
    # Ninja runs in the build directory. Also avoid trimming a running worker.
    for proc in proc_root.glob("[0-9]*"):
        if proc.name == str(os.getpid()):
            continue
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            name = (proc / "comm").read_text(errors="replace").strip()
            if name not in {"ninja", "ninja-build", "cmake", "strata-poly"}:
                continue
            for link in ("cwd", "exe"):
                if Path(os.readlink(proc / link)).is_relative_to(build):
                    raise ValueError(f"Busy build (PID {proc.name}): {build}")
        except (FileNotFoundError, ProcessLookupError):
            continue


def candidates(task):
    build = check_task(task)
    worker = build / "strata-poly"
    config = build / "CMakeCache.txt"
    log = build / ".ninja_log"
    for path in (worker, config, log):
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError(f"Expected a regular file: {path}")
    required = {
        "CMAKE_PROJECT_NAME:STATIC=strata",
        "STRATA_BUILD_POLY:BOOL=ON",
        f"CMAKE_CACHEFILE_DIR:INTERNAL={build}",
    }
    if not required.issubset(config.read_text().splitlines()):
        raise ValueError(f"Not a PolyStrata build: {build}")
    outputs = set()
    for line in log.read_text().splitlines():
        fields = line.split("\t")
        if len(fields) == 5:
            outputs.add(Path(fields[3]))
    if Path("strata-poly") not in outputs or not worker.stat().st_size:
        raise ValueError(f"No completed worker: {build}")
    check_idle(build)
    finished = worker.stat().st_mtime_ns
    for rel in sorted(outputs):
        if rel.is_absolute() or ".." in rel.parts:
            continue
        if not (
            (rel.suffix == ".o" and "CMakeFiles" in rel.parts)
            or (len(rel.parts) == 1 and rel.match("libstrata_*.a"))
            or rel.as_posix()
            in {
                "libpoly_cold_lut_cache.a",
                "kvmem-core/libkvmem.a",
                "xgrammar/libstrata_poly_xgrammar.a",
            }
        ):
            continue
        path = build / rel
        if not path.is_file() or path.resolve() != path:
            continue
        info = path.lstat()
        if (
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and info.st_mtime_ns <= finished
        ):
            yield path, info


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "tasks", nargs="+", type=Path, help="Test directory containing build/"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Delete listed intermediates (default: preview)",
    )
    args = parser.parse_args(argv)
    try:
        plan = {}
        for task in dict.fromkeys(args.tasks):
            entries = dict(candidates(task))
            total = sum(info.st_size for info in entries.values())
            print(f"{task}: {len(entries)} intermediates, {total / 2**20:.1f} MiB")
            plan.update(entries)
        if not args.apply:
            print("Preview only. Use --apply after the task finishes.")
            return
        for path, expected in plan.items():
            current = path.lstat()
            if (
                path.resolve(strict=True) != path
                or not os.path.samestat(current, expected)
                or current.st_ctime_ns != expected.st_ctime_ns
            ):
                raise ValueError(f"Changed during cleanup: {path}")
            path.unlink()
        print(f"Removed {len(plan)} intermediates.")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Cleanup stopped: {exc}\n")


if __name__ == "__main__":
    main()
