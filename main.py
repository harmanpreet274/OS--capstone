#!/usr/bin/env python3
"""OSim - Integrated OS Resource-Management Simulator (menu-driven).

    python3 main.py                 interactive menu
    python3 main.py --auto          run every module on the dataset, save traces
    python3 main.py --analysis      run the comparison study (tables + charts)
    python3 main.py --data FILE     use another JSON dataset

Exit codes: 0 ok, 2 bad dataset / input file.
"""
import argparse
import sys
from pathlib import Path

from osim import (analysis, bash_bridge, deadlock, logger, memory, reporting,
                  scheduler, storage, validators)
from osim.errors import BashError, OSimError, ValidationError

ROOT = Path(__file__).resolve().parent
DEFAULT_DATA = ROOT / "data" / "sample_input.json"
TRACES = ROOT / "outputs" / "traces"

MENU = """
==============================================
   OSim - OS Resource-Management Simulator
==============================================
  1. CPU scheduling (run one algorithm)
  2. CPU scheduling (compare all algorithms)
  3. Page replacement (FIFO / LRU / OPT / Clock)
  4. Memory partition allocation (first/best/worst fit)
  5. Deadlock avoidance - Banker's algorithm
  6. Deadlock detection
  7. Disk scheduling
  8. Run full analysis (tables + charts)
  9. Host system info (Bash)
 10. Activity log summary (Bash)
  0. Exit
"""


# ------------------------------------------------------------ input helpers
class InputClosed(Exception):
    """stdin reached end-of-file."""


def ask(prompt):
    try:
        text = input(prompt)
    except EOFError:
        raise InputClosed from None
    if not sys.stdin.isatty():          # echo piped input so saved sessions read naturally
        print(text)
    return text.strip()


def warn(message):
    print(f"  ! {message}")
    logger.warning("input", message)


def ask_int(prompt, lo, hi, default=None):
    """Re-prompt until the user enters a whole number in [lo, hi]."""
    while True:
        text = ask(prompt)
        if text == "" and default is not None:
            return default
        try:
            value = int(text)
        except ValueError:
            warn(f"'{text}' is not a whole number - try again")
            continue
        if not lo <= value <= hi:
            warn(f"value must be between {lo} and {hi} - try again")
            continue
        return value


def ask_validated(prompt, parse):
    """Re-prompt until parse(text) succeeds (parse raises ValidationError)."""
    while True:
        try:
            return parse(ask(prompt))
        except ValidationError as exc:
            warn(str(exc))


def choose(title, options):
    print(title)
    for i, opt in enumerate(options, 1):
        print(f"  {i}. {opt}")
    return ask_int(f"Choose [1-{len(options)}]: ", 1, len(options)) - 1


def use_dataset():
    return choose("Input source:", ["Use dataset file", "Enter manually"]) == 0


def need(data, key):
    if key not in data:
        raise ValidationError(f"dataset has no '{key}' section")
    return data[key]


# --------------------------------------------------------------- manual entry
def manual_processes():
    n = ask_int("How many processes (1-20)? ", 1, 20)
    procs = []
    for i in range(1, n + 1):
        while True:
            text = ask(f"P{i}: arrival, burst, priority (e.g. 0,5,2): ")
            try:
                vals = validators.parse_int_list(text, f"P{i}")
                if len(vals) != 3:
                    raise ValidationError(f"P{i}: enter exactly 3 numbers")
                candidate = procs + [{"pid": f"P{i}", "arrival": vals[0], "burst": vals[1], "priority": vals[2]}]
                validators.validate_processes(candidate)
                procs = candidate
                break
            except ValidationError as exc:
                warn(str(exc))
    return procs


# ------------------------------------------------------------------ actions
def do_scheduling(data):
    procs = manual_processes() if not use_dataset() else need(data, "processes")
    names = list(scheduler.ALGORITHMS)
    algo = names[choose("Algorithm:", names)]
    quantum = data.get("quantum", 4)
    if algo in ("RR", "MLFQ"):
        quantum = ask_int(f"Time quantum [1-1000, Enter = {quantum}]: ", 1, 1000, quantum)
    res = scheduler.run(algo, procs, quantum)
    logger.info("scheduler", f"{res['algorithm']} on {len(procs)} processes: avg wait {res['avg_waiting']}")
    return reporting.render_schedule(res)


def do_schedule_compare(data):
    quantum = ask_int(f"Time quantum [1-1000, Enter = {data.get('quantum', 4)}]: ", 1, 1000, data.get("quantum", 4))
    res = scheduler.compare(need(data, "processes"), quantum)
    logger.info("scheduler", f"compared {len(res)} algorithms, quantum {quantum}")
    return reporting.render_schedule_compare(res)


def do_paging(data):
    if use_dataset():
        refs = need(data, "page_references")
    else:
        refs = ask_validated("Page reference string (comma separated): ",
                             lambda t: validators.validate_reference_string(validators.parse_int_list(t, "reference string")))
    frames = ask_int(f"Number of frames [1-{validators.MAX_FRAMES}, Enter = {data.get('frames', 3)}]: ",
                     1, validators.MAX_FRAMES, data.get("frames", 3))
    names = list(memory.PAGE_ALGORITHMS) + ["Compare all"]
    pick = choose("Algorithm:", names)
    if pick == len(memory.PAGE_ALGORITHMS):
        res = memory.compare_paging(refs, frames)
        logger.info("memory", f"paging comparison, {frames} frames")
        return reporting.render_paging_compare(res)
    res = memory.page_replace(refs, frames, names[pick])
    logger.info("memory", f"{res['algorithm']} paging, {frames} frames: {res['faults']} faults")
    return reporting.render_paging(res)


def do_partitions(data):
    if use_dataset():
        parts, reqs = need(data, "partitions"), need(data, "memory_requests")
    else:
        parts = ask_validated("Partition sizes (comma separated): ",
                              lambda t: validators.validate_size_list(validators.parse_int_list(t, "partitions"), "partition"))
        reqs = ask_validated("Process sizes (comma separated): ",
                             lambda t: validators.validate_size_list(validators.parse_int_list(t, "processes"), "process"))
    pick = choose("Strategy:", ["first-fit", "best-fit", "worst-fit", "Compare all"])
    if pick == 3:
        logger.info("memory", "partition allocation comparison")
        return reporting.render_allocation_compare(memory.compare_allocation(parts, reqs))
    res = memory.allocate(parts, reqs, memory.FIT_STRATEGIES[pick])
    logger.info("memory", f"{res['strategy']}-fit allocation: {len(res['unplaced'])} unplaced")
    return reporting.render_allocation(res)


def do_banker(data):
    b = need(data, "banker")
    res = deadlock.is_safe(b["available"], b["max"], b["allocation"])
    logger.info("deadlock", f"safety check: {'SAFE' if res['safe'] else 'UNSAFE'}")
    out = [reporting.render_safety(res)]
    if ask("Try a resource request? (y/n): ").lower().startswith("y"):
        n, m = len(b["max"]), len(b["available"])
        idx = ask_int(f"Process number [0-{n - 1}]: ", 0, n - 1)
        vec = ask_validated(f"Request vector ({m} numbers): ",
                            lambda t: validators.validate_request(idx, validators.parse_int_list(t, "request"), n, m))
        req = deadlock.request_resources(b["available"], b["max"], b["allocation"], idx, vec)
        logger.info("deadlock", f"P{idx} request {vec}: {'granted' if req['granted'] else 'denied'}")
        out.append(reporting.render_request(req))
    return "\n\n".join(out)


def do_detection(data):
    d = need(data, "detection")
    res = deadlock.detect(d["available"], d["allocation"], d["request"])
    logger.info("deadlock", f"detection: {'deadlock ' + ','.join(res['deadlocked']) if res['has_deadlock'] else 'none'}")
    return reporting.render_detection(res)


def do_disk(data):
    if use_dataset():
        d = need(data, "disk")
        queue, head, cyl, direction = d["queue"], d["head"], d["cylinders"], d.get("direction", "up")
    else:
        cyl = ask_int("Number of cylinders [2-100000]: ", 2, validators.MAX_CYLINDERS)
        head = ask_int(f"Head position [0-{cyl - 1}]: ", 0, cyl - 1)
        queue = ask_validated("Request queue (comma separated): ",
                              lambda t: validators.validate_disk(validators.parse_int_list(t, "queue"), head, cyl)[0])
        direction = ["up", "down"][choose("Initial direction:", ["up (towards higher cylinders)", "down"])]
    names = list(storage.DISK_ALGORITHMS) + ["Compare all"]
    pick = choose("Algorithm:", names)
    if pick == len(storage.DISK_ALGORITHMS):
        logger.info("storage", "disk comparison")
        return reporting.render_disk_compare(storage.compare(queue, head, cyl, direction))
    res = storage.schedule(names[pick], queue, head, cyl, direction)
    logger.info("storage", f"{res['algorithm']}: movement {res['movement']}")
    return reporting.render_disk(res)


def do_analysis(data):
    logger.info("analysis", "menu: full analysis requested")
    return analysis.run_all() + "\n\nCharts saved to outputs/charts/, tables to outputs/tables/."


def do_sysinfo(data):
    info = bash_bridge.system_info()
    logger.info("bash", "sysinfo.sh executed")
    return bash_bridge.render_system_info(info)


def do_logsummary(data):
    logger.info("bash", "log_summary.sh executed")
    return bash_bridge.log_summary()


ACTIONS = {"1": do_scheduling, "2": do_schedule_compare, "3": do_paging, "4": do_partitions,
           "5": do_banker, "6": do_detection, "7": do_disk, "8": do_analysis,
           "9": do_sysinfo, "10": do_logsummary}


# --------------------------------------------------------------------- loops
def menu_loop(data):
    logger.info("menu", "session started")
    while True:
        print(MENU)
        try:
            choice = ask("Enter choice [0-10]: ")
        except InputClosed:
            print("\nInput closed - exiting.")
            logger.info("menu", "stdin closed, session ended")
            return 0
        if choice == "0":
            print("Goodbye.")
            logger.info("menu", "session ended by user")
            return 0
        action = ACTIONS.get(choice)
        if action is None:
            warn(f"'{choice}' is not a menu option - enter a number from 0 to 10")
            continue
        try:
            print()
            print(action(data))
        except InputClosed:
            print("\nInput closed - exiting.")
            logger.info("menu", "stdin closed during an action")
            return 0
        except ValidationError as exc:
            print(f"  ! Invalid input: {exc}")
            logger.warning("menu", f"validation error: {exc}")
        except BashError as exc:
            print(f"  ! Bash helper problem: {exc}")
            logger.error("bash", str(exc))
        except KeyboardInterrupt:
            print("\n  (action cancelled)")
        except Exception as exc:                       # last-resort guard: keep the menu alive
            print(f"  ! Unexpected error: {type(exc).__name__}: {exc}")
            logger.error("menu", f"unexpected {type(exc).__name__}: {exc}")


def auto_run(data):
    """Non-interactive demo: run every module on the dataset and save the traces."""
    logger.info("auto", "automatic run started")
    q = data.get("quantum", 4)
    sections = {}

    procs = need(data, "processes")
    sections["scheduling_trace.txt"] = "\n\n".join(
        [reporting.render_schedule(scheduler.run(a, procs, q)) for a in ("FCFS", "SRTF", "RR")]
        + [reporting.render_schedule_compare(scheduler.compare(procs, q))])
    refs, frames = need(data, "page_references"), data.get("frames", 3)
    sections["paging_trace.txt"] = "\n\n".join(
        [reporting.render_paging(memory.page_replace(refs, frames, a)) for a in ("FIFO", "LRU", "OPT")]
        + [reporting.render_paging_compare(memory.compare_paging(refs, frames))])
    parts, reqs = need(data, "partitions"), need(data, "memory_requests")
    sections["partition_trace.txt"] = "\n\n".join(
        [reporting.render_allocation(memory.allocate(parts, reqs, s)) for s in memory.FIT_STRATEGIES]
        + [reporting.render_allocation_compare(memory.compare_allocation(parts, reqs))])
    b = need(data, "banker")
    banker = [reporting.render_safety(deadlock.is_safe(b["available"], b["max"], b["allocation"]))]
    avail, alloc = b["available"], b["allocation"]       # requests are applied one after another
    for key in ("request_ok", "request_wait", "request_unsafe"):
        if key in b:
            r = b[key]
            res = deadlock.request_resources(avail, b["max"], alloc, r["process"], r["vector"])
            banker.append(reporting.render_request(res))
            if res["granted"]:
                avail, alloc = res["new_available"], res["new_allocation"]
    d = need(data, "detection")
    banker.append(reporting.render_detection(deadlock.detect(d["available"], d["allocation"], d["request"])))
    sections["deadlock_trace.txt"] = "\n\n".join(banker)
    disk = need(data, "disk")
    args = (disk["queue"], disk["head"], disk["cylinders"], disk.get("direction", "up"))
    sections["disk_trace.txt"] = "\n\n".join(
        [reporting.render_disk(storage.schedule(a, *args)) for a in ("FCFS", "SSTF", "SCAN", "LOOK")]
        + [reporting.render_disk_compare(storage.compare(*args))])
    try:
        sections["sysinfo.txt"] = bash_bridge.render_system_info(bash_bridge.system_info())
    except BashError as exc:
        logger.error("bash", str(exc))
        print(f"  ! Bash info skipped: {exc}")

    for name, text in sections.items():
        reporting.write_text(TRACES / name, text)
        logger.info("auto", f"wrote outputs/traces/{name}")
        print(text, end="\n\n")
    print(f"Done: {len(sections)} trace files written to outputs/traces/")
    logger.info("auto", "automatic run finished")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="OSim - OS Resource-Management Simulator")
    ap.add_argument("--data", default=str(DEFAULT_DATA), help="JSON dataset (default: data/sample_input.json)")
    ap.add_argument("--auto", action="store_true", help="run all modules non-interactively and save traces")
    ap.add_argument("--analysis", action="store_true", help="run comparison study and write tables/charts")
    args = ap.parse_args(argv)

    try:
        data = validators.load_dataset(args.data)
    except ValidationError as exc:
        print(f"Dataset error: {exc}", file=sys.stderr)
        logger.error("main", f"dataset rejected: {exc}")
        return 2
    try:
        if args.analysis:
            print(analysis.run_all())
            return 0
        if args.auto:
            return auto_run(data)
        return menu_loop(data)
    except ValidationError as exc:
        print(f"Input error: {exc}", file=sys.stderr)
        logger.error("main", str(exc))
        return 2
    except OSimError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        logger.error("main", str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
