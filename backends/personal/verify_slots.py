"""Native Qwen4 slot lifecycle checks. Run with exclusive use of a CUDA GPU."""

import argparse
import json
import os
import re
import sys
from contextlib import closing
from pathlib import Path

from verify_backend import add_backend_args, checked_backend

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/polystrata"))
from qualify import Worker


def tokens(n, tag):
    return [100 + tag] + [256 + tag] * (n - 2) + [32]


def batch(worker, requests, failure=None):
    pending = set(range(len(requests)))
    events = []
    for slot, (ids, count) in enumerate(requests):
        worker.process.stdin.write(
            f"BGEN {slot} {count} query_begin={len(ids) - 16} query_end={len(ids)} "
            f"temperature=0 {','.join(map(str, ids))}\n"
        )
    worker.process.stdin.flush()
    while pending:
        line = worker.take()
        events.append(line)
        fields = line.split()
        if line.startswith("ERR "):
            assert failure and line == failure and 1 in pending, line
            pending.remove(1)
        elif line.startswith("BADM "):
            assert fields[2] == "1", line
        elif line.startswith("BDONE "):
            slot = int(fields[1])
            assert fields[3] == "length" and int(fields[2]) == requests[slot][1], line
            pending.remove(slot)
    if failure:
        assert failure in events, events[-4:]
        assert "BADM 0 1" in events[: events.index(failure)]
        assert any(s.startswith("BT 0 ") for s in events[events.index(failure) + 1 :])
    else:
        first_done = next(
            i for i, line in enumerate(events) if line.startswith("BDONE ")
        )
        for slot in range(len(requests)):
            assert f"BADM {slot} 1" in events[:first_done], "batch did not overlap"


def releases(path):
    text = path.read_text(encoding="utf-8", errors="replace")
    assert "KVMEM_ELASTIC_SLOTS startup slots=3 mapped_bytes=0" in text
    rows = re.findall(
        r"^KVMEM_ELASTIC_SLOTS slot=(\d+) released_bytes=(\d+) mapped_bytes=(\d+)",
        text,
        re.MULTILINE,
    )
    print("slot, released, remaining:", rows, flush=True)
    assert rows and rows[-1][2] == "0" and all(int(row[1]) > 0 for row in rows)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_backend_args(parser)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--gpu", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--case", choices=["sessions", "admission", "direct"], default="sessions"
    )
    args = parser.parse_args()
    identity = checked_backend(parser, args)
    args.out.mkdir(parents=True, exist_ok=True)
    log = args.out / (args.case + ".log")
    log.with_suffix(".backend.json").write_text(
        json.dumps(identity, indent=2) + "\n", encoding="utf-8"
    )
    direct = args.case == "direct"
    os.environ.update(
        STRATA_POLY_MIRROR="0",
        STRATA_KVMEM_ELASTIC_SLOTS="1",
        KVMEM_POLY_DIRECT_SLOTS=str(int(direct)),
        KVMEM_ASYNC_CAPTURE="1",
        KVMEM_POLY_RETAIN_VIEW="1",
    )
    faults = {"direct": "prefill_kv_full", "admission": "slot_admission"}
    # Split GGUFs may be assembled as sibling symlinks to shared model shards.
    # The worker derives the next shard's name from the path of the first one.
    config = argparse.Namespace(
        worker=identity["worker"],
        model=args.model.absolute(),
        gpu=args.gpu,
        scenario="admission",
        context=262144,
        threads=8,
        batch=512,
        stage=512,
        swaps=64,
        whole=False,
        no_graphs=False,
        mode="kvmem",
        budget=53760,
        reserve=4096,
        host_mib=12288,
        sink=10240,
        recent=1024,
        aggregation="mean",
        verify=True,
        lrfu=False,
        history_reuse=True,
        sessions=8,
        session_metrics=True,
        fault=faults.get(args.case),
        profile=False,
        mtp_drafts=0 if direct else 2,
        cache_min_tokens=4096,
        vram_reserve_mib=256,
        kv_type="q8_0",
        batch_slots=3,
        ignore_eos=True,
    )
    with closing(Worker(config, log)) as worker:
        if args.case == "sessions":
            prompts = [tokens(n, i + 1) for i, n in enumerate((10611, 4601, 4901))]
            batch(worker, list(zip(prompts, (256, 128, 16))))
            for ids in prompts:
                edited = ids[:-16] + [47] * 16
                answer = worker.request(edited, (len(ids) - 16, len(ids)), 4)
                print("return:", len(ids), answer.get("resume"), flush=True)
                assert answer.get("resume") == len(ids) - 16, answer
            rows = releases(log)
            assert sorted(r[0] for r in rows) == ["1", "2", "3"]
            assert int(rows[0][2]) > 0 and int(rows[1][2]) > 0
        else:
            expected = "prefill KV exhaustion" if direct else "slot admission failure"
            batch(
                worker,
                [(tokens(256, 81), 512), (tokens(18432 if direct else 96, 82), 8)],
                "ERR injected KVMem " + expected,
            )
            rows = releases(log)
            if direct:
                assert [row[0] for row in rows] == ["2", "1"] and int(rows[0][2]) > 0
            batch(worker, [(tokens(128, 83), 16), (tokens(129, 84), 4)])
    print("PASS", args.case)


if __name__ == "__main__":
    main()
