"""Benchmarks: short runs of one step of a simulation under several settings of mdrun, on the machine it runs on.

What is fastest depends on the system and on the machine: which forces go to the GPU, how many CPU threads help, and
whether several simulations run side by side on one GPU yield more in total than one alone. A benchmark measures
it instead of guessing: each setting runs the same run file for the same time, and GROMACS reports its speed.

The job is a script of stages, like a build: the run file made endless, then one stage per setting. A setting the
machine or the system cannot take (no GPU for the update, too few atoms for several ranks) fails alone and is
reported as such: the benchmark goes on.
"""
from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Any

MIN_SECONDS, MAX_SECONDS, DEFAULT_SECONDS = 10, 600, 60
NOISE = 0.03                    # what two timed runs of one setting may differ by: a gain smaller than this is none
STARTUP_SECONDS = 45            # what a run takes before and after its timed part, counted in the time limit asked
# What a setting kept for a simulation may hold: options of mdrun with plain values. It is written into job scripts.
# (The flags of a lane are the administrator's, written as they are, here as in every job.)
FLAGS_RE = re.compile(r"-[a-z_]+(?: [a-z0-9]+)?(?: -[a-z_]+(?: [a-z0-9]+)?)*")
GPU_ALL = "-ntmpi 1 -nb gpu -pme gpu -bonded gpu -update gpu"
PERFORMANCE_RE = re.compile(r"^Performance:\s+([0-9.]+)", re.M)


def variants(num_cpus: int, num_gpus: int, current: str, current_threads: int | None = None) -> list[dict[str, Any]]:
    """The settings tried, for a job with this many CPU threads and GPUs. ``current`` is what the simulation runs
    with today (the flags of its lane, or the ones a benchmark gave it): the reference of the others."""
    cpus = max(1, int(num_cpus))
    out = [{"name": "current", "title": "As it runs now", "flags": current.strip(), "threads": min(cpus, current_threads or cpus), "copies": 1}]
    if num_gpus > 0:
        out += [
            {"name": "gpu_all", "title": "Everything on the GPU", "flags": GPU_ALL, "threads": cpus, "copies": 1},
            {"name": "update_cpu", "title": "Integration and constraints on the CPU", "flags": "-ntmpi 1 -nb gpu -pme gpu -bonded gpu -update cpu",
             "threads": cpus, "copies": 1},
            {"name": "bonded_cpu", "title": "Bonded forces on the CPU", "flags": "-ntmpi 1 -nb gpu -pme gpu -bonded cpu -update gpu",
             "threads": cpus, "copies": 1},
            {"name": "pme_cpu", "title": "Only the short-range forces on the GPU", "flags": "-ntmpi 1 -nb gpu -pme cpu -bonded cpu -update cpu",
             "threads": cpus, "copies": 1},
        ]
        if cpus >= 4:
            out.append({"name": "few_threads", "title": "Everything on the GPU, a quarter of the CPU threads", "flags": GPU_ALL,
                        "threads": max(1, cpus // 4), "copies": 1})
        side = f"{GPU_ALL} -pin off"
    else:
        out.append({"name": "one_rank", "title": "One rank, all the threads", "flags": "-ntmpi 1", "threads": cpus, "copies": 1})
        for ranks, name in ((2, "two_ranks"), (4, "four_ranks")):
            if cpus >= 2 * ranks:
                out.append({"name": name, "title": f"{ranks} ranks of {cpus // ranks} threads", "flags": f"-ntmpi {ranks}",
                            "threads": cpus // ranks, "copies": 1})
        side = "-ntmpi 1 -pin off"
    # several simulations at once in the same allocation: what replicas sharing a GPU (or a node) yield together
    for copies, name in ((2, "two_at_once"), (4, "four_at_once")):
        if cpus >= copies:
            out.append({"name": name, "title": f"{copies} simulations side by side" + (" on the GPU" if num_gpus > 0 else ""),
                        "flags": side, "threads": cpus // copies, "copies": copies})
    return out


# What each setting is for, for the person who chooses one by hand when a simulation is created.
SETTING_HELP = {
    "gpu_all": "Short-range, PME and bonded forces and the integration all run on the GPU; the CPU only drives it. Usually the "
               "fastest on a recent card, and it needs few CPU threads. GROMACS stops with a message for the few systems it "
               "cannot integrate on a GPU.",
    "update_cpu": "The forces on the GPU, the integration and the constraints on the CPU: what GROMACS does when nothing is "
                  "asked. It needs more CPU threads for each GPU.",
    "bonded_cpu": "Bonded forces on the CPU, the rest on the GPU: can be faster when the CPU threads are many and the card is "
                  "busy with a large system.",
    "pme_cpu": "Only the short-range forces on the GPU, the long-range electrostatics (PME) on the CPU: for an old or a small "
               "card with many CPU threads.",
    "few_threads": "Everything on the GPU with a quarter of the CPU threads: when several simulations share the cores of a "
                   "machine.",
    "one_rank": "One process with all its threads: usually the fastest on the CPU of one machine for a system of this size.",
    "two_ranks": "Two processes that share the threads: can help large systems on many cores.",
    "four_ranks": "Four processes that share the threads: for very large systems on many cores.",
}


def settings(num_cpus: int, num_gpus: int, lane_flags: str) -> list[dict[str, Any]]:
    """The settings of mdrun a person may choose for a simulation with these resources, each with what it is for. The
    first, with no name, leaves the flags of the lane. Which one is fastest for a system is what a benchmark measures."""
    out = [{"name": "", "title": "As the lane is set", "flags": lane_flags.strip(), "threads": max(1, int(num_cpus)),
            "help": ("mdrun " + lane_flags.strip() if lane_flags.strip() else "No option: GROMACS decides what runs on the GPU and how "
                     "the threads are shared.") + " The choice of the administrator for this lane."}]
    for one in variants(num_cpus, num_gpus, lane_flags):
        if one["name"] != "current" and one["copies"] == 1:
            out.append({"name": one["name"], "title": one["title"], "flags": one["flags"], "threads": one["threads"],
                        "help": SETTING_HELP[one["name"]]})
    return out


def stages(tried: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [{"name": "prepare", "kind": "benchmark", "title": "Run file of the step, made endless"},
            *[{"name": one["name"], "kind": "benchmark", "title": one["title"]} for one in tried]]


def seconds_needed(tried: list[dict[str, Any]], seconds: int) -> int:
    """How long the whole benchmark lasts at most, for the time limit of its job."""
    return 120 + len(tried) * (seconds + STARTUP_SECONDS)


def script(spec: dict[str, Any], gmx: str) -> str:
    """The bash functions stage_<name> of a benchmark, run in the folder work/ of its run folder. Each setting has
    its folder in ../results/, with the log of each of its runs."""
    q = shlex.quote
    hours = f"{spec['seconds'] / 0.99 / 3600:.5f}"      # mdrun stops at 99 % of -maxh
    lines = [f"NF_TPR={q(spec['parent_dir'] + '/' + spec['step'] + '.tpr')}",
             "# with a GPU, GROMACS refuses a number of OpenMP threads without a number of ranks: one rank, for a thread-MPI",
             "# GROMACS, when a setting gives none",
             "NF_BENCH_RANKS=()",
             "nf_gmx --version > gmx-version.txt 2>&1 || true",
             'if grep -q "^MPI library: *thread_mpi" gmx-version.txt; then NF_BENCH_RANKS=(-ntmpi 1); fi',
             "# what its GPU backend cannot run is not tried: OpenCL runs neither bonded forces nor the integration on the",
             "# GPU (GROMACS 2026, gpu_utils/capabilities.h), a build without GPU support runs no GPU task",
             "NF_BENCH_BACKEND=",
             'if grep -q "^GPU support: *OpenCL" gmx-version.txt; then NF_BENCH_BACKEND=opencl; fi',
             'if grep -q "^GPU support: *disabled" gmx-version.txt; then NF_BENCH_BACKEND=none; fi',
             "# nf_bench NAME THREADS COPIES FLAGS…: COPIES runs of the same run file side by side, for the same time. A run",
             "# that fails is the answer for its setting, not the end of the benchmark.",
             "nf_bench() {",
             "  local name=$1 threads=$2 copies=$3 i= pid= pids=() failed=0 word= ranks=(${NF_BENCH_RANKS[@]+\"${NF_BENCH_RANKS[@]}\"})",
             "  shift 3",
             '  for word in "$@"; do case $word in -ntmpi|-nt) ranks=();; esac; done',
             "  local refused=",
             '  case " $* " in *" -bonded gpu "*|*" -update gpu "*) if [ "$NF_BENCH_BACKEND" = opencl ]; then '
             'refused="this GROMACS uses its GPU through OpenCL, which runs neither bonded forces nor the integration on the GPU"; fi;; esac',
             '  case " $* " in *" gpu "*) if [ "$NF_BENCH_BACKEND" = none ]; then refused="this GROMACS was built without GPU support"; fi;; esac',
             '  mkdir -p "../results/$name"',
             '  if [ -n "$refused" ]; then',
             '    printf "Fatal error:\\n%s\\n" "$refused" > "../results/$name/run1.out"',
             '    echo "this setting cannot run here: $refused"',
             "    return 0",
             "  fi",
             "  for (( i = 1; i <= copies; i++ )); do",
             f'    ( cd "../results/$name" && exec {gmx} mdrun -s ../../work/bench.tpr -deffnm "run$i" -maxh {hours} -resethway -noconfout '
             '-ntomp "$threads" ${ranks[@]+"${ranks[@]}"} "$@" ) > "../results/$name/run$i.out" 2>&1 &',
             "    pids+=($!)",
             "  done",
             '  NF_HELPER="${pids[*]}"          # a stop of the job reaches every one of them',
             '  for pid in "${pids[@]}"; do wait "$pid" || failed=1; done',
             "  NF_HELPER=",
             "  for (( i = 1; i <= copies; i++ )); do",
             '    rm -f "../results/$name/run$i.xtc" "../results/$name/run$i.trr" "../results/$name/run$i.edr" "../results/$name/run$i.cpt" '
             '"../results/$name/run${i}_prev.cpt"',
             "  done",
             '  if [ "$failed" -ne 0 ]; then echo "this setting did not run: see results/$name/run1.out"; else echo "done"; fi',
             "}",
             "stage_prepare() {",
             '  if [ ! -f "$NF_TPR" ]; then echo "the run file of the step is not there: $NF_TPR"; exit 1; fi',
             '  nf_gmx convert-tpr -s "$NF_TPR" -nsteps -1 -o bench.tpr',
             "}"]
    for one in spec["variants"]:
        if one["name"] != "current" and not FLAGS_RE.fullmatch(one["flags"]):
            raise ValueError(f"mdrun flags {one['flags']!r} cannot be written in a benchmark")
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,30}", one["name"]):
            raise ValueError(f"setting name {one['name']!r} is not accepted")
        lines.append(f"stage_{one['name']}() {{ nf_bench {one['name']} {int(one['threads'])} {int(one['copies'])} {one['flags']}; }}")
    return "\n".join(lines) + "\n"


def _reason(folder: Path) -> str:
    """Why a run did not give a speed: what GROMACS said of it."""
    for name in ("run1.out", "run1.log"):
        try:
            text = (folder / name).read_text(errors="replace")
        except OSError:
            continue
        # the message of GROMACS runs to its "For more information" line, blank lines included
        found = re.search(r"(?:Fatal error|Error in user input|Inconsistency in user input|Feature not implemented|Invalid command-line options)"
                          r":?\s*\n?(.+?)(?:\nFor more information|\n-{20,}|\Z)", text, re.S)
        if found:
            return " ".join(found.group(1).split())[:400]
        tail = [line.strip() for line in text.splitlines() if line.strip()]
        if tail:
            return tail[-1][:400]
    return ""


# the options of the benchmark itself, left out of the command shown for a setting
_OWN_OPTIONS = {"-s": 1, "-deffnm": 1, "-maxh": 1, "-resethway": 0, "-noconfout": 0}


def command_ran(log: str) -> str:
    """The options mdrun really ran with, read in its log ("Command line:"): what the job added to a setting (one
    thread-MPI rank, an option its GPU backend cannot run left out) shows there, the benchmark's own options do not."""
    found = re.search(r"Command line:\s*\n\s*(\S.*)", log)
    if not found:
        return ""
    words, kept, i = found.group(1).split(), [], 0
    while i < len(words) and not words[i].startswith("-"):
        i += 1                         # the executable and "mdrun"
    while i < len(words):
        if words[i] in _OWN_OPTIONS:
            i += 1 + _OWN_OPTIONS[words[i]]
            continue
        kept.append(words[i])
        i += 1
    return "mdrun " + " ".join(kept)


def results(run_dir: Path, spec: dict[str, Any], states: dict[str, str]) -> dict[str, Any]:
    """What each setting gave: nanoseconds per day (of all its runs together), and how it compares with the setting
    the simulation runs with now. ``states`` are the states of the stages of the job."""
    out = []
    for one in spec["variants"]:
        folder = run_dir / "results" / one["name"]
        speeds: list[float] = []
        ran = ""
        for index in range(1, int(one["copies"]) + 1):
            try:
                text = (folder / f"run{index}.log").read_text(errors="replace")
            except OSError:
                text = ""
            found = PERFORMANCE_RE.findall(text)
            ran = ran or command_ran(text)
            if found:
                speeds.append(float(found[-1]))
        state = states.get(one["name"], "pending")
        entry = {**one, "state": state, "ns_per_day": None, "each": speeds, "reason": "", "ran": ran}
        if state == "completed":
            if len(speeds) == int(one["copies"]):
                entry["ns_per_day"] = round(sum(speeds), 3)
            else:
                entry.update(state="failed", reason=_reason(folder) or "mdrun gave no speed")
        out.append(entry)
    reference = next((one["ns_per_day"] for one in out if one["name"] == "current"), None)
    for one in out:
        one["relative"] = round(one["ns_per_day"] / reference, 3) if one["ns_per_day"] and reference else None
    alone = [one for one in out if one["ns_per_day"] and one["copies"] == 1]
    together = [one for one in out if one["ns_per_day"] and one["copies"] > 1]
    best = max(alone, key=lambda one: one["ns_per_day"]) if alone else None
    # two runs of the same setting differ by a per cent or two: a setting is better than the current one only beyond that
    if best and reference and best["name"] != "current" and best["ns_per_day"] < (1 + NOISE) * reference:
        best = next(one for one in out if one["name"] == "current")
    # and several simulations at once yield more in total only beyond it too
    most = max(together, key=lambda one: one["ns_per_day"]) if together else None
    if not most or not best or most["ns_per_day"] < (1 + NOISE) * best["ns_per_day"]:
        most = best
    return {"variants": out, "reference": reference, "best": best["name"] if best else None,
            "best_together": most["name"] if most else None}
