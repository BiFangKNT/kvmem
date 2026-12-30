"""Check fully mapped multi-slot quotes against the next block on an idle CUDA GPU."""

import argparse
import json
import re
import sys
from pathlib import Path

from verify_backend import add_backend_args, checked_backend

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/polystrata"))
from kvmem_invariants import COMMON, check, failures, field, run


def check_plan_cost(text, quote, slots):
    # The ledger reports one payload and the shared buffers in whole MiB.
    cost = (slots + 1) * quote["payload_bytes_per_token"]
    payload = cost * (quote["budget"] + quote["reserve"])
    padding = quote["kv_padding_bytes"]
    aux = quote["runtime_bytes"] - payload - padding
    check(
        f"budget accounts for primary + {slots} slots",
        "C1",
        cost > 0
        and quote["concurrency"] == slots
        and padding >= 0
        and (slots or padding == 0)
        and str(aux >> 20) == field(text, "KVMEM_LEDGER", "aux_mib")
        and str(payload // (slots + 1) >> 20)
        == field(text, "KVMEM_LEDGER", "payload_mib"),
        f"payload={payload} padding={padding} aux={aux}",
    )
    free = quote["available_bytes"] - quote["runtime_bytes"]
    envelope, arena = quote["available_bytes"], quote["arena_bytes"]
    safety = max(128 << 20, envelope // 20)
    expanded = envelope + arena
    yield_safety = max(128 << 20, expanded // 20)
    check(
        "safety scales with the expert arena",
        "C1",
        quote["safety_bytes"] == safety
        and quote["arena_yield_safety_bytes"] == yield_safety,
    )
    block = int(COMMON[COMMON.index("--kvmem-block-tokens") + 1])
    primary_room = envelope + min(arena, max(0, safety - free)) - safety
    for key, room in (
        ("maximum_budget", primary_room),
        ("maximum_budget_arena_yields", expanded - yield_safety),
    ):
        maximum = quote[key]
        check(
            f"{key} with {slots} batch slots",
            "C1",
            maximum % block == 0
            and maximum <= quote["context"] - quote["reserve"]
            and (maximum >= quote["budget"]) == (quote["runtime_bytes"] <= room),
            f"reported={maximum} room={room}",
        )
    return primary_room


def check_elastic_plan(args):
    # Planning must quote fully backed slots even with the serving opt-in set.
    slots = args.slots

    def load(budget):
        code, text = run(
            args.binary,
            args.model,
            [
                "--batch",
                str(slots),
                "--kvmem-history-reuse",
                "--kvmem-sessions",
                str(slots + 1),
                "--kvmem-budget",
                str(budget),
                "--kvmem-gen-reserve",
                "1024",
                "--kvmem-plan-budget",
            ],
            env={"STRATA_KVMEM_ELASTIC_SLOTS": "1", "STRATA_POLY_MIRROR": "0"},
            prompt=False,
        )
        plan = re.search(r"^KVMEM_BUDGET_PLAN (\{.*\})$", text, re.MULTILINE)
        return code, text, json.loads(plan.group(1)) if plan else {}

    code, text, quote = load(4096)
    check(
        "elastic batch budget planning",
        "C1",
        code == 0
        and quote.get("budget") == 4096
        and quote.get("concurrency") == slots
        and field(text, "KVMEM_LEDGER", "mapped_before_arena") == "1"
        and "KVMEM_ELASTIC_SLOTS startup" not in text
        and "READY" not in text,
        str(quote) if quote else text[-300:],
    )
    if not quote:
        return
    room = check_plan_cost(text, quote, slots)
    # Reload both sides of the boundary. Compare against the original room,
    # since reloading changes how much VRAM the expert arena can take.
    block = int(COMMON[COMMON.index("--kvmem-block-tokens") + 1])
    for extra in (0, block):
        budget = quote["maximum_budget"] + extra
        if (
            budget < quote["minimum_budget"]
            or budget + quote["reserve"] > quote["context"]
        ):
            raise RuntimeError(
                "test cannot bracket this budget, adjust the fixture context or free VRAM"
            )
        code, text, actual = load(budget)
        check(
            f"batch budget boundary +{extra}",
            "C1",
            code == 0
            and actual.get("budget") == budget
            and (actual["runtime_bytes"] <= room) == (extra == 0),
            f"budget={budget} runtime={actual.get('runtime_bytes')} room={room}",
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    add_backend_args(parser)
    parser.add_argument("--model", required=True)
    parser.add_argument("--slots", type=int, choices=(2, 3), default=3)
    args = parser.parse_args()
    args.binary = checked_backend(parser, args)["worker"]
    check_elastic_plan(args)
    sys.exit(bool(failures))
