"""The job of a simulation: one bash script, the same on every lane.

Nothing of nanoflipper is installed on the compute machines: the server writes ``job.sh`` in the run folder (on the
storage the machines share) and the script reports by appending lines to ``events.tsv`` there — no database, no
network port, no Python on the node. A local lane runs the script with bash; a Slurm lane hands it to ``sbatch``
(its ``#SBATCH`` lines are plain comments for bash).

The script is resumable: a step whose final structure ``<step>.gro`` exists is skipped (GROMACS writes it only when
the step reached its last MD step), and ``gmx mdrun -cpi`` continues a step from its checkpoint. Queuing a stopped
simulation again therefore continues it.

Every value written into the script is checked here: file and step names hold no folder and no character the shell
reads, the run folder is quoted, and the lines of the lane (``setup``, registry, ``gmx``) come from the
administrator's configuration, never from a user or an AI agent.
"""
from __future__ import annotations

import re
import shlex
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nanoflipper.config import LaneConfig, time_to_seconds
from nanoflipper.gmxfiles import WATER_NAMES, mdp_value
from nanoflipper.viewdata import PROCESSED

SCRIPT, EVENTS, LOG = "job.sh", "events.tsv", "job.log"
PREVIEW_SECONDS = 60        # how often the job looks for a newer checkpoint to show
CHECKPOINT_MINUTES = 5      # mdrun -cpt
FILM_FRAMES = 300           # at most, in the film of a step for the 3D view
FILM_MIN_FRAMES = 25        # at least, however large the system
FILM_VALUES = 6_000_000     # positions at most (atoms × frames): about 72 MB in the memory of the browser
LIVE_FRAMES = 300           # in the live film of a running step: past this, one frame out of two is kept
MIN_SLICE_SECONDS = 60      # a step is not started in a job that has less than this left
GMX_REMEDY = ("GROMACS must be in the PATH of the jobs of this lane: start nanoflipper where it is, or give the lane a 'setup' "
              "line that makes it available, a 'registry' entry, or the full path of the command as 'gmx'")
EXIT_INCOMPLETE = 75  # a step stopped before its end (killed, time limit): the simulation can be continued
STEP_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
FILE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}")
SAFE_PATH_RE = re.compile(r"/[A-Za-z0-9_./+-]+")
MINIMIZERS = {"steep", "cg", "l-bfgs", "l_bfgs"}
MAX_STEPS = 64
JOB_STATES = ("running", "completed", "failed", "killed")


class SpecError(ValueError):
    pass


# ---------------------------------------------------------------- GROMACS inputs
UPDATE_GPU_RE = re.compile(r"\s-update\s+gpu(?=\s)")
# What a GROMACS built for OpenCL cannot run on the GPU (bonded forces, the integration), and every GPU task, for
# one built without GPU support (GROMACS 2026, src/gromacs/gpu_utils/capabilities.h): a run asked for them stops.
OPENCL_UNSUPPORTED_RE = re.compile(r"\s-(?:bonded|update)\s+gpu(?=\s)")
GPU_TASKS_RE = re.compile(r"\s-(?:nb|pme|pmefft|bonded|update)\s+gpu(?=\s)")
RANKS_RE = re.compile(r"(?:^|\s)-(?:ntmpi|nt)\s")
# The thermostats and barostats a step may have and still be integrated on the GPU (GROMACS 2026,
# src/gromacs/taskassignment/decidegpuusage.cpp): only the md integrator, no Nose-Hoover.
GPU_UPDATE_PCOUPL = {"no", "parrinello-rahman", "berendsen", "c-rescale"}
MAXWARN_RE = re.compile(r"^[ \t]*;[ \t]*nanoflipper:[ \t]*maxwarn[ \t]+(\d{1,2})[ \t]*$", re.M)


def read_mdp(text: str) -> dict[str, str]:
    """The options of a GROMACS .mdp file (names in lower case, ``-`` written ``_``)."""
    options: dict[str, str] = {}
    for line in text.splitlines():
        line = line.split(";", 1)[0].strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        options[key.strip().lower().replace("-", "_")] = value.strip()
    return options


def describe_step(name: str, mdp_name: str, mdp_text: str) -> dict[str, Any]:
    """What a step does, read from its .mdp: minimization or MD, number of steps, simulated time."""
    options = read_mdp(mdp_text)
    integrator = options.get("integrator", "md").lower()
    kind = "minimization" if integrator in MINIMIZERS else "md"
    try:
        nsteps = int(float(options.get("nsteps", "0")))
    except ValueError:
        nsteps = 0
    try:
        dt = float(options.get("dt", "0.001"))
    except ValueError:
        dt = 0.001
    step = {"name": name, "mdp": mdp_name, "kind": kind, "integrator": integrator, "nsteps": nsteps}
    if kind == "md":
        step["dt_ps"] = dt
        step["time_ps"] = round(nsteps * dt, 6) if nsteps > 0 else None
    # a step may say, in a comment of its .mdp, how many warnings of grompp it is known to raise and accepts:
    #   ; nanoflipper: maxwarn 1
    accepted = MAXWARN_RE.search(mdp_text)
    if accepted:
        step["maxwarn"] = min(int(accepted.group(1)), 20)
    return step


def natural_key(name: str) -> list[Any]:
    """Sorts step6.10 after step6.9."""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", name)]


def check_spec(spec: dict[str, Any]) -> None:
    """Refuse anything in the description of a simulation that the script could not write safely."""
    for key in ("structure", "topology"):
        if not FILE_RE.fullmatch(str(spec.get(key) or "")):
            raise SpecError(f"{key}: {spec.get(key)!r} is not a plain file name of the run folder")
    if spec.get("index") and not FILE_RE.fullmatch(str(spec["index"])):
        raise SpecError(f"index: {spec['index']!r} is not a plain file name of the run folder")
    maxwarn = spec.get("maxwarn", 0)
    if isinstance(maxwarn, bool) or not isinstance(maxwarn, int) or not 0 <= maxwarn <= 20:
        raise SpecError("maxwarn must be an integer between 0 and 20")
    steps = spec.get("steps")
    if not isinstance(steps, list) or not steps:
        raise SpecError("A simulation needs at least one step (one .mdp file)")
    if len(steps) > MAX_STEPS:
        raise SpecError(f"At most {MAX_STEPS} steps")
    seen: set[str] = set()
    structure_stem = str(spec["structure"]).rsplit(".", 1)[0]
    for step in steps:
        name = str(step.get("name") or "")
        if not STEP_RE.fullmatch(name):
            raise SpecError(f"Step name {name!r}: letters, digits, '.', '_' and '-' only")
        if not FILE_RE.fullmatch(str(step.get("mdp") or "")):
            raise SpecError(f"Step {name}: {step.get('mdp')!r} is not a plain file name of the run folder")
        if name in seen:
            raise SpecError(f"Two steps are named {name}")
        if name == structure_stem:
            raise SpecError(f"Step {name} would overwrite the starting structure {spec['structure']}: rename its .mdp")
        accepted = step.get("maxwarn", 0)
        if isinstance(accepted, bool) or not isinstance(accepted, int) or not 0 <= accepted <= 20:
            raise SpecError(f"Step {name}: the warnings it accepts must be an integer between 0 and 20")
        seen.add(name)
    tuning = spec.get("tuning")
    if tuning:
        # settings of mdrun kept from a benchmark: they are written into the script
        from nanoflipper.benchmark import FLAGS_RE

        threads = tuning.get("threads") if isinstance(tuning, dict) else None
        if not isinstance(tuning, dict) or not FLAGS_RE.fullmatch(str(tuning.get("flags") or "")) \
                or isinstance(threads, bool) or not isinstance(threads, int) or not 1 <= threads <= 1024:
            raise SpecError("tuning: the mdrun settings kept for this simulation are not ones a benchmark gives")


# ---------------------------------------------------------------- the script
def slurm_header(lane: LaneConfig, job_name: str, run_dir: Path, resources: dict[str, Any], comment: str) -> list[str]:
    lines = [f"#SBATCH --job-name={job_name}",
             f"#SBATCH --output={run_dir}/{LOG}",
             "#SBATCH --open-mode=append",
             f"#SBATCH --cpus-per-task={int(resources['num_cpus'])}",
             f"#SBATCH --comment={comment}"]
    for flag, value in (("partition", resources.get("partition") or lane.partition), ("account", lane.account),
                        ("qos", lane.qos), ("time", resources.get("time") or lane.time_limit),
                        ("mem", resources.get("mem") or lane.mem)):
        if value:
            lines.append(f"#SBATCH --{flag}={value}")
    if int(resources["num_gpus"]) > 0 and lane.gres:
        # "gpu": one for each GPU asked. "mps:50", "shard:2": that many of a shared resource for each GPU asked, on
        # machines whose Slurm lets jobs share a GPU.
        name, _, each = lane.gres.rpartition(":") if lane.gres.rpartition(":")[2].isdigit() else (lane.gres, "", "1")
        lines.append(f"#SBATCH --gres={name}:{int(each) * int(resources['num_gpus'])}")
    lines += [f"#SBATCH {option}" for option in lane.extra_sbatch]
    return lines


def time_limit(lane: LaneConfig, resources: dict[str, Any]) -> tuple[int, int]:
    """The seconds a job may last (0: no limit) and the margin kept at its end: mdrun is told to stop that long
    before the limit, so that it writes its checkpoint itself instead of being killed by Slurm."""
    text = resources.get("time") or (lane.time_limit if lane.type == "slurm" else "")
    limit = time_to_seconds(text) if text else 0
    margin = int(min(max(120, 0.02 * limit), 900, 0.3 * limit))
    return limit, margin


def job_name(sim: dict[str, Any]) -> str:
    """nf-<person>-P1S3: whose job it is, readable in squeue (the service account submits for everybody)."""
    user = re.sub(r"[^A-Za-z0-9_-]", "_", sim.get("created_by") or "")[:24] or "local"
    return f"nf-{user}-{sim['project_uid']}{sim['uid']}"


BODY = r"""
set -eo pipefail
NF_RUN_DIR=%(run_dir)s
cd "$NF_RUN_DIR"
# No command substitution in what a signal can interrupt or start: bash can lose its place when a trap that
# holds one arrives while it reads another. The time comes from printf itself, the processes are kept by number.
nf_event() { printf '%%(%%s)T\t%%s\t%%s\t%%s\n' -1 "$1" "$2" "${3:-}" >> "$NF_RUN_DIR/%(events)s"; }
# nf_fail MESSAGE [CODE]: the job ends here on a problem told in words for a person: it is kept with the events of
# the job and shown on its page, in place of a bare exit code.
nf_fail() { echo "!! $1"; nf_event problem said "$1"; exit "${2:-1}"; }
# nf_warn MESSAGE: something a person should know of a job that goes on: kept with its events, shown on its page.
nf_warn() { echo "** $1"; nf_event warning said "$1"; }
# nf_need COMMAND NAME REMEDY: a tool the job cannot do without. Found missing before anything is run, not in the
# middle of the work.
nf_need() { if ! command -v "$1" > /dev/null 2>&1; then nf_fail "$2 ($1) was not found on $HOSTNAME: $3" 127; fi; }
NF_MDRUN=
NF_HELPER=
# Only the script itself reports and stops the job. bash copies its traps into every subshell (a command
# substitution, the helper of the 3D preview, a command being started): there, they must do nothing.
nf_end() {
  code=$?
  trap - EXIT TERM INT
  if [ "$BASHPID" != "$$" ]; then exit "$code"; fi
  if [ -n "${NF_KILLED:-}" ]; then nf_event job killed
  elif [ "$code" -eq 0 ]; then nf_event job completed
  else nf_event job failed "$code"
  fi
  exit "$code"
}
# nf_over PID: true once a process is over: gone, or ended and not yet collected. Read in /proc, where there is one.
nf_over() {
  local stat=
  [ -r "/proc/$1/stat" ] || return 0
  read -r stat < "/proc/$1/stat" 2>/dev/null || return 0
  case "$stat" in *") Z "*) return 0;; esac
  return 1
}
# A signal (stop asked in nanoflipper, scancel, time limit) is passed on to mdrun, which stops at its next
# step and writes a checkpoint; the end is reported only once mdrun has really stopped.
nf_stop() {
  if [ "$BASHPID" != "$$" ]; then trap - EXIT TERM INT; exit 143; fi
  NF_KILLED=1
  trap '' TERM INT
  # each process once: mdrun stops with a checkpoint at a first or second signal, without one at a third
  local last=${!:-} pid= turns=0
  for pid in $NF_MDRUN $NF_HELPER; do kill -TERM "$pid" 2>/dev/null || true; done
  if [ -n "$last" ] && [ "$last" != "$NF_MDRUN" ] && [ "$last" != "$NF_HELPER" ]; then kill -TERM "$last" 2>/dev/null || true; else last=; fi
  # Each process is waited for by its number. A plain "wait" was seen to turn for ever, printing "pid … is not a
  # child of this shell": bash then holds a job it believes running whose process it no longer knows.
  for pid in $NF_MDRUN $NF_HELPER $last; do wait "$pid" 2>/dev/null || true; done
  # and should bash have lost track of mdrun, the script still ends after it (within two minutes)
  while [ -n "$NF_MDRUN" ] && ! nf_over "$NF_MDRUN" && [ "$turns" -lt 240 ]; do sleep 0.5; (( ++turns )); done
  exit 143
}
trap nf_end EXIT
trap nf_stop TERM INT
nf_event job running "$HOSTNAME"
printf '== nanoflipper %(tag)s on %%s, %%(%%Y-%%m-%%d %%H:%%M:%%S)T\n' "$HOSTNAME" -1

# ---- environment of the lane '%(lane)s' (registry lines, then its setup)
%(environment)s
set -u
nf_gmx() { %(gmx)s "$@"; }
NF_MDRUN_FLAGS=(%(mdrun_flags)s)
NF_CPU_UPDATE_FLAGS=(%(cpu_update_flags)s)
NF_RANKS=()
%(adapt)s
NF_THREADS=%(threads)d
NF_REF=%(structure)s
NF_TOP=%(topology)s
NF_NDX=%(index)s
NF_MAXWARN=%(maxwarn)d
NF_LIMIT=%(limit)d     # seconds this job may last (0: no limit), and what is kept at the end to finish cleanly
NF_MARGIN=%(margin)d

# While mdrun runs, its newest checkpoint is turned into NAME.preview.gro for the 3D view: one frame, read in a
# moment, molecules made whole. Nothing here can stop the step: every failure is ignored.
nf_preview() {
  local name=$1 nap=
  trap - EXIT INT
  trap 'kill "$nap" 2>/dev/null; wait "$nap" 2>/dev/null; exit 0' TERM
  while :; do
    sleep %(preview_seconds)d &
    nap=$!
    wait "$nap" || true
    if [ -f "$name.cpt" ] && [ "$name.cpt" -nt "$name.preview.gro" ]; then
      rm -f "$name.preview.tmp.gro"
      if echo 0 | %(gmx)s trjconv -f "$name.cpt" -s "$name.tpr" -o "$name.preview.tmp.gro" -pbc mol -ur compact -novel >/dev/null 2>&1; then
        mv -f "$name.preview.tmp.gro" "$name.preview.gro" || true
      fi
      nf_live "$name" || true
    fi
  done
}

# The films of the 3D view show the system without its water ("View"), molecules whole, one group in the middle of
# the box ("Centre": the phosphates of the lipids, so that a bilayer stays whole across the box, else the protein,
# else all of View). The groups are chosen from the run file of the step, once per step. Nothing here can stop
# the job.
nf_view_group() {
  rm -f view.one.ndx
  %(gmx)s select -s "$1.tpr" -on view.one.ndx -select "$2" > /dev/null 2>&1 || return 1
  cat view.one.ndx >> view.tmp.ndx && rm -f view.one.ndx
}
nf_view_index() {
  if [ -s view.ndx ] && [ view.ndx -nt "$1.tpr" ]; then return 0; fi
  rm -f view.tmp.ndx
  nf_view_group "$1" %(view_select)s || return 1
  nf_view_group "$1" %(centre_lipids)s || nf_view_group "$1" %(centre_protein)s || nf_view_group "$1" %(centre_all)s || return 1
  mv -f view.tmp.ndx view.ndx
}
# The live film of a running step: each new checkpoint adds a frame to NAME.live.xtc; past %(live_frames)d
# frames, one out of two is kept.
nf_live() {
  local name=$1 count=0
  [ -s view.ndx ] || return 0
  rm -f "$name.live.frame.xtc" "$name.live.tmp.xtc"
  printf 'Centre\nView\n' | %(gmx)s trjconv -f "$name.cpt" -s "$name.tpr" -n view.ndx -o "$name.live.frame.xtc" -pbc mol -ur compact -center > /dev/null 2>&1 || return 0
  if [ -f "$name.live.xtc" ]; then
    %(gmx)s trjcat -f "$name.live.xtc" "$name.live.frame.xtc" -o "$name.live.tmp.xtc" -cat > /dev/null 2>&1 || return 0
    mv -f "$name.live.tmp.xtc" "$name.live.xtc" || return 0
    rm -f "$name.live.frame.xtc"
  else
    mv -f "$name.live.frame.xtc" "$name.live.xtc" || return 0
  fi
  if [ -f "$name.live.count" ]; then read -r count < "$name.live.count" || count=0; fi
  count=$(( count + 1 ))
  if [ "$count" -ge %(live_frames)d ] && %(gmx)s trjconv -f "$name.live.xtc" -o "$name.live.tmp.xtc" -skip 2 < /dev/null > /dev/null 2>&1; then
    mv -f "$name.live.tmp.xtc" "$name.live.xtc" || return 0
    count=$(( (count + 1) / 2 ))
  fi
  echo "$count" > "$name.live.count"
}
# nf_film NAME FRAMES: the film of a finished step, from its trajectory of FRAMES frames: one frame out of
# several, for the film to hold at most %(film_frames)d frames and %(film_values)d positions (what a browser keeps in
# memory), and %(film_min)d frames at least. Once made, the live film of the step goes.
nf_film() {
  local name=$1 frames=${2:-0} atoms=0 wanted=%(film_frames)d skip=1
  if [ ! -f "$name.xtc" ] || [ -f "$name.film.xtc" ]; then return 0; fi
  if ! nf_view_index "$name"; then
    nf_warn "No film of $name for the 3D view: the atoms to show could not be chosen (gmx select)"
    return 0
  fi
  awk '/^\[/ { on = ($2 == "View"); next } on { n += NF } END { print n + 0 }' view.ndx > view.atoms || return 0
  read -r atoms < view.atoms || atoms=0
  rm -f view.atoms
  if [ "$atoms" -gt 0 ] && [ $(( %(film_values)d / atoms )) -lt "$wanted" ]; then wanted=$(( %(film_values)d / atoms )); fi
  if [ "$wanted" -lt %(film_min)d ]; then wanted=%(film_min)d; fi
  if [ "$frames" -gt "$wanted" ]; then skip=$(( (frames + wanted - 1) / wanted )); fi
  rm -f "$name.film.tmp.xtc"
  if printf 'Centre\nView\n' | nf_gmx trjconv -s "$name.tpr" -f "$name.xtc" -n view.ndx -o "$name.film.tmp.xtc" -pbc mol -ur compact -center -skip "$skip" > "$name.film.log" 2>&1 \
      && mv -f "$name.film.tmp.xtc" "$name.film.xtc"; then
    rm -f "$name.live.xtc" "$name.live.count" "$name.film.log"
    echo "== film of $name for the 3D view: one frame out of $skip of its trajectory"
  else
    rm -f "$name.film.tmp.xtc"
    nf_warn "No film of $name for the 3D view: gmx trjconv failed (its messages are in $name.film.log)"
  fi
}

# nf_step NAME MDP STRUCTURE [CHECKPOINT]: grompp then mdrun, skipped when NAME.gro exists, continued from NAME.cpt
nf_step() {
  local name=$1 mdp=$2 conf=$3 cpt=${4:-}
  if [ -f "$name.extend" ] && [ -f "$name.tpr" ]; then
    # the step was asked to run longer: its end is moved, its final structure set aside, and mdrun continues
    local until=
    read -r until < "$name.extend" || true
    echo "== step $name is extended to $until ps"
    nf_gmx convert-tpr -s "$name.tpr" -until "$until" -o "$name.tpr"
    if [ -f "$name.gro" ]; then mv -f "$name.gro" "$name.before-extension.gro"; fi
    rm -f "$name.extend"
  fi
  if [ -f "$name.gro" ]; then
    nf_event step skipped "$name"
    nf_film "$name" "${NF_FILM_FRAMES:-0}"     # a step done before the films were made has its film now
    return 0
  fi
  nf_event step running "$name"
  echo "== step $name"
  if [ ! -f "$name.tpr" ]; then
    local args=(-f "$mdp" -c "$conf" -r "$NF_REF" -p "$NF_TOP" -o "$name.tpr" -po "$name.mdout.mdp" -maxwarn "$NF_MAXWARN")
    if [ -n "$NF_NDX" ]; then args+=(-n "$NF_NDX"); fi
    if [ -n "$cpt" ] && [ -f "$cpt" ]; then args+=(-t "$cpt"); fi
    # the topology as grompp reads it, every include in place: what the 3D view draws bonds and charges from
    if [ "$NF_TOP" -nt %(processed)s ]; then args+=(-pp %(processed)s); fi
    nf_gmx grompp "${args[@]}"
  fi
  nf_view_index "$name" || true
  local maxh=()
  if [ "$NF_LIMIT" -gt 0 ]; then
    # mdrun stops by itself before the time limit of the job, with a checkpoint: the simulation continues in a new job
    local left=$(( NF_LIMIT - NF_MARGIN - SECONDS ))
    if [ "$left" -lt %(min_slice)d ]; then
      nf_event step incomplete "$name"
      echo "== no time left in this job for step $name: it continues in the next one"
      exit %(incomplete)d
    fi
    # hours, with five decimals: mdrun stops at 99 %% of -maxh, that is after the seconds left
    local hours=$(( left * 100000 / 3564 ))
    printf -v hours '%%d.%%05d' $(( hours / 100000 )) $(( hours %% 100000 ))
    maxh=(-maxh "$hours")
  fi
  nf_preview "$name" &
  NF_HELPER=$!
  # in the background and waited for, so that bash handles a signal at once instead of after the end of mdrun
  if [ -n "${NF_CPU_UPDATE:-}" ]; then
    %(gmx)s mdrun -deffnm "$name" -cpi "$name.cpt" -ntomp "$NF_THREADS" ${NF_RANKS[@]+"${NF_RANKS[@]}"} ${maxh[@]+"${maxh[@]}"} ${NF_CPU_UPDATE_FLAGS[@]+"${NF_CPU_UPDATE_FLAGS[@]}"} &
  else
    %(gmx)s mdrun -deffnm "$name" -cpi "$name.cpt" -ntomp "$NF_THREADS" ${NF_RANKS[@]+"${NF_RANKS[@]}"} ${maxh[@]+"${maxh[@]}"} ${NF_MDRUN_FLAGS[@]+"${NF_MDRUN_FLAGS[@]}"} &
  fi
  NF_MDRUN=$!
  local code=0
  wait "$NF_MDRUN" || code=$?
  kill "$NF_HELPER" 2>/dev/null || true
  wait "$NF_HELPER" 2>/dev/null || true
  NF_MDRUN=
  NF_HELPER=
  rm -f "$name.preview.tmp.gro"
  if [ "$code" -ne 0 ]; then exit "$code"; fi
  # a minimization that ends on an infinite force has not moved: two atoms are on top of each other
  if grep -q "^Maximum force *= *[-+]*\(inf\|nan\)" "$name.log" 2> /dev/null; then
    grep "^Maximum force" "$name.log"
    nf_fail "The minimization $name could not start: GROMACS finds an infinite force, which means atoms on top of each other in the starting structure. A system from the scene builder is built again with more packing effort (standard or thorough)"
  fi
  if [ -f "$name.gro" ]; then
    rm -f "$name.preview.gro"
    nf_event step completed "$name"
    nf_film "$name" "${NF_FILM_FRAMES:-0}"
  else
    nf_event step incomplete "$name"
    echo "== step $name stopped before its end: it continues from $name.cpt in the next job"
    exit %(incomplete)d
  fi
}

%(needs)s
%(steps)s
printf '== all steps completed, %%(%%Y-%%m-%%d %%H:%%M:%%S)T\n' -1
"""


BUILD_BODY = r"""NF_THREADS=%(threads)d
# ---- the tools this job needs: looked for before anything is run
%(needs)s
mkdir -p work %(output)s
cd work

# nf_stage NAME: runs the function stage_NAME once; a stage that is done is not run again when the build continues
nf_stage() {
  local name=$1
  if [ -f "../.stage.$name.done" ]; then
    nf_event step skipped "$name"
    return 0
  fi
  nf_event step running "$name"
  echo "== stage $name"
  "stage_$name"
  touch "../.stage.$name.done"
  nf_event step completed "$name"
}

%(functions)s
%(calls)s
printf '== %(done)s in %%s/%(output)s, %%(%%Y-%%m-%%d %%H:%%M:%%S)T\n' "$NF_RUN_DIR" -1
"""


def need_lines(tools: list[tuple[str, str, str]]) -> str:
    """The lines that check the tools of a job before it starts: (command, what it is, what to do when it is missing).
    A command that is more than a plain word (a variable, a wrapper with its options) is left to fail by itself."""
    lines = []
    for command, what, remedy in tools:
        first = command.strip().split()[0] if command.strip() else ""
        if first and re.fullmatch(r"[A-Za-z0-9_./+-]+", first) and len(command.split()) == 1:
            lines.append(f"nf_need {shlex.quote(first)} {shlex.quote(what)} {shlex.quote(remedy)}")
    return "\n".join(lines)


def diagnose(log: str) -> str:
    """What a failed job said of its failure, in the words of the tool that stopped it: the lines of the log to read
    first. Empty when nothing of the kind is found."""
    tail = log[-30000:]
    told = re.findall(r"^!! (.+)$", tail, re.M)
    if told:
        return told[-1][:700]
    found = re.findall(r"(?:Fatal error|Error in user input|Inconsistency in user input|Invalid command-line options):[ \t]*\n(.+?)"
                       r"(?:\n[ \t]*\nFor more information|\nFor more information|\n-{20,})", tail, re.S)
    if found:
        message = " ".join(found[-1].split())
        if message.startswith("Too many warnings"):
            # grompp stops on its warnings: the warning is what there is to read, not the count
            warned = re.findall(r"^WARNING \d+ \[[^\]]*\]:[ \t]*\n(.+?)(?:\n[ \t]*\n)", tail[:tail.rfind("Too many warnings")], re.S | re.M)
            if warned:
                return ("GROMACS (grompp) warns: " + " ".join(warned[-1].split()) + " — and stops on its warnings; if this one is "
                        "expected, create the simulation again with a higher -maxwarn")[:900]
        return "GROMACS: " + message[:700]
    refused = re.findall(r"^([A-Za-z0-9_.+-]+): error: (unrecognized arguments: .+|argument .+)$", tail, re.M)
    if refused:
        tool, what = refused[-1]
        return (f"{tool} refused the options it was given ({what.strip()[:300]}): the version installed on the machine "
                "does not know them. Tell the administrator which version it is (the first lines of the log)")
    missing = re.findall(r"(?:line \d+: )?([A-Za-z0-9_.+-]+): command not found", tail)
    if missing:
        return f"{missing[-1]} was not found on the machine that ran the job: it is not in the PATH of the jobs of this lane"
    fatal = re.findall(r"^FATAL:[ \t]*(.+)$", tail, re.M)
    if fatal:
        return "tleap: " + fatal[0].strip()[:500]
    stopped = re.findall(r"^[^\n]*\b[te]*[Ll]eap: Fatal Error!\n(.+)$", tail, re.M)
    if stopped:
        return "tleap: " + stopped[-1].strip()[:500]
    for pattern, who in ((r"^(?:Fatal Error!|/[^\n]*antechamber[^\n]*Fatal Error!)\n?(.+)$", "antechamber"), (r"^[ \t]*ERROR:?[ \t]*(.+)$", "")):
        found = re.findall(pattern, tail, re.M)
        if found:
            return (f"{who}: " if who else "") + found[-1].strip()[:500]
    python = re.findall(r"^((?:[A-Za-z_][\w.]*)?(?:Error|Exception)): (.+)$", tail, re.M)
    if python:
        return f"{python[-1][0]}: {python[-1][1].strip()[:500]}"
    slurm = re.findall(r"^slurmstepd: error: (.+)$", tail, re.M)
    if slurm:
        return "Slurm: " + slurm[-1].strip()[:500]
    return ""


def render_build(sim: dict[str, Any], run_dir: Path, lane: LaneConfig, resources: dict[str, Any], functions: str,
                 registry_lines: str = "", setup: str = "", output: str = "system", done: str = "system built",
                 gpus: bool = False, tools: list[tuple[str, str, str]] | None = None) -> str:
    """The bash script of a job made of stages (a build, an analysis, a benchmark): the stages of ``sim`` in order,
    each a function of ``functions``, run in the folder work/; ``output`` is the folder of what the job is for.
    Such a job asks for no GPU, unless ``gpus`` (a benchmark measures the GPU its simulation will have)."""
    spec = sim["spec"]
    if not SAFE_PATH_RE.fullmatch(str(run_dir)):
        raise SpecError(f"The run folder {run_dir} holds characters that a job script cannot carry safely")
    for step in spec["steps"]:
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,30}", str(step.get("name") or "")):
            raise SpecError(f"Stage name {step.get('name')!r} is not accepted")
    tag = f"{sim['project_uid']}/{sim['uid']}"
    environment = "\n".join(part for part in (registry_lines.strip("\n"), lane.setup, setup) if part.strip()) or ":"
    lines = ["#!/bin/bash"]
    if lane.type == "slurm":
        name = job_name(sim)
        lines += slurm_header(lane, name, run_dir, resources if gpus else {**resources, "num_gpus": 0},
                              f"nanoflipper:{tag}:{name.split('-', 2)[1]}")
    lines.append(f"# nanoflipper {tag} ({spec.get('kind') or 'build'}): written by the server at each launch, do not edit")
    values = {"run_dir": shlex.quote(str(run_dir)), "events": EVENTS, "tag": tag, "lane": lane.name, "environment": environment,
              "gmx": lane.gmx, "threads": int(resources["num_cpus"])}
    prologue = BODY.split("NF_MDRUN_FLAGS=", 1)[0] % values
    body = BUILD_BODY % {**values, "output": output, "done": done, "functions": functions.rstrip("\n"),
                         "needs": need_lines(tools or []) or ":",
                         "calls": "\n".join(f"nf_stage {step['name']}" for step in spec["steps"])}
    return "\n".join(lines) + "\n" + prologue.lstrip("\n") + body


def _without(pattern: re.Pattern, flags: str) -> str:
    return " ".join(pattern.sub(" ", f" {flags} ").split())


def gpu_can_integrate(step: dict[str, Any], run_dir: Path) -> bool:
    """Whether GROMACS would integrate this step on the GPU if asked (-update gpu): only the md integrator, without
    Nose-Hoover, with no barostat or one of those it supports. Read in the .mdp of the step in the run folder."""
    if step.get("kind") == "minimization":
        return False
    try:
        options = read_mdp((run_dir / step["mdp"]).read_text(errors="replace"))
    except OSError:
        return step.get("kind") == "md"
    return (options.get("integrator", "md").lower() == "md" and options.get("tcoupl", "no").lower().replace("_", "-") != "nose-hoover"
            and options.get("pcoupl", "no").lower().replace("_", "-") in GPU_UPDATE_PCOUPL)


def adapt_lines(mdrun_flags: str, cpu_update_flags: str) -> str:
    """Shell lines that fit the options of mdrun to the GROMACS that runs them, as it describes itself at each launch:
    one rank when it is built with thread-MPI and the options do not say how many (with a GPU, GROMACS refuses a
    number of OpenMP threads alone); without the GPU tasks its GPU backend cannot run (OpenCL) or that it has none."""
    lines = ["# what this GROMACS is built for decides what mdrun may be asked: it says so itself, at each launch",
             "nf_gmx --version > .gmx-version 2>&1 || true"]
    for label, pattern, why in (("OpenCL", OPENCL_UNSUPPORTED_RE, "its GPU backend, OpenCL, runs neither bonded forces nor the integration on the GPU"),
                                ("disabled", GPU_TASKS_RE, "it was built without GPU support")):
        main, update = _without(pattern, mdrun_flags), _without(pattern, cpu_update_flags)
        if main != mdrun_flags or update != cpu_update_flags:
            removed = " ".join(f"-{m.group(0).split()[0].lstrip('-')} gpu" for m in pattern.finditer(f" {mdrun_flags} "))
            lines += [f'if grep -q "^GPU support: *{label}" .gmx-version; then',
                      f"  NF_MDRUN_FLAGS=({main})",
                      f"  NF_CPU_UPDATE_FLAGS=({update})",
                      f"  echo {shlex.quote(f'== mdrun runs without {removed}: {why}')}",
                      "fi"]
    if not RANKS_RE.search(f" {mdrun_flags} "):
        lines.append('if grep -q "^MPI library: *thread_mpi" .gmx-version; then NF_RANKS=(-ntmpi 1); fi    # one rank, as the options give none')
    return "\n".join(lines)


def film_frames(step: dict[str, Any], run_dir: Path) -> int:
    """How many frames the trajectory of a step will hold (nsteps / nstxout-compressed, and the first one): 0 when it
    writes none."""
    try:
        every = int(float(mdp_value((run_dir / step["mdp"]).read_text(errors="replace"), ("nstxout-compressed", "nstxtcout")) or 0))
    except (OSError, ValueError, KeyError):
        return 0
    nsteps = int(step.get("nsteps") or 0)
    return nsteps // every + 1 if every > 0 and nsteps > 0 else 0


def view_selections() -> dict[str, str]:
    """The selections of gmx select that make the groups of the films (quoted for the shell)."""
    from nanoflipper.analysis import AMINO_ACIDS, PHOSPHATES

    water = " ".join(sorted(WATER_NAMES))
    return {"view_select": shlex.quote(f'"View" not resname {water}'), "centre_protein": shlex.quote(f'"Centre" resname {AMINO_ACIDS}'),
            "centre_lipids": shlex.quote(f'"Centre" name {PHOSPHATES} and not resname {AMINO_ACIDS}'),
            "centre_all": shlex.quote(f'"Centre" not resname {water}')}


def render(sim: dict[str, Any], run_dir: Path, lane: LaneConfig, resources: dict[str, Any], registry_lines: str = "") -> str:
    """The bash script that runs the steps of ``sim`` in ``run_dir`` on ``lane``."""
    spec = sim["spec"]
    check_spec(spec)
    if not SAFE_PATH_RE.fullmatch(str(run_dir)):
        raise SpecError(f"The run folder {run_dir} holds characters that a job script cannot carry safely")
    tag = f"{sim['project_uid']}/{sim['uid']}"
    q = shlex.quote
    calls, previous, previous_cpt = [], spec["structure"], ""
    for step in spec["steps"]:
        call = f"nf_step {q(step['name'])} {q(step['mdp'])} {q(previous)}"
        if previous_cpt:
            call += f" {q(previous_cpt)}"
        if int(step.get("maxwarn") or 0) > int(spec.get("maxwarn", 0)):
            call = f"NF_MAXWARN={int(step['maxwarn'])} {call}"      # the warnings this step is known to raise, for it alone
        if not gpu_can_integrate(step, run_dir):
            call = f"NF_CPU_UPDATE=1 {call}"        # GROMACS would refuse -update gpu for this step: it runs without it
        frames = film_frames(step, run_dir)
        if frames:
            call = f"NF_FILM_FRAMES={frames} {call}"  # how many frames its trajectory will hold, for its film to keep some
        calls.append(call)
        previous = f"{step['name']}.gro"
        previous_cpt = f"{step['name']}.cpt" if step.get("kind") == "md" else ""
    environment = "\n".join(part for part in (registry_lines.strip("\n"), lane.setup) if part.strip()) or ":"
    limit, margin = time_limit(lane, resources)
    # the settings of mdrun: the ones of the lane, or the ones a benchmark found best for this simulation
    tuning = spec.get("tuning") or {}
    flags = str(tuning["flags"]) if tuning else lane.mdrun_flags
    threads = min(int(tuning.get("threads") or resources["num_cpus"]), int(resources["num_cpus"])) if tuning else int(resources["num_cpus"])
    # a checkpoint every few minutes: less is lost when a job dies, and the 3D preview follows the run
    mdrun_flags = flags if "-cpt" in flags.split() else f"-cpt {CHECKPOINT_MINUTES} {flags}".strip()
    # GROMACS refuses to integrate a minimization (or a step with Nose-Hoover) on the GPU: that option is left out there
    cpu_update_flags = _without(UPDATE_GPU_RE, mdrun_flags)
    lines = ["#!/bin/bash"]
    if lane.type == "slurm":
        name = job_name(sim)
        lines += slurm_header(lane, name, run_dir, resources, f"nanoflipper:{tag}:{name.split('-', 2)[1]}")
    lines.append(f"# nanoflipper {tag}: written by the server at each launch, do not edit")
    body = BODY % {
        "run_dir": q(str(run_dir)), "events": EVENTS, "tag": tag, "lane": lane.name, "environment": environment,
        "gmx": lane.gmx, "mdrun_flags": mdrun_flags, "cpu_update_flags": cpu_update_flags, "threads": threads,
        "adapt": adapt_lines(mdrun_flags, cpu_update_flags),
        "preview_seconds": PREVIEW_SECONDS, "limit": limit, "margin": margin, "min_slice": MIN_SLICE_SECONDS,
        "processed": PROCESSED, "live_frames": LIVE_FRAMES, "film_frames": FILM_FRAMES, "film_values": FILM_VALUES,
        "film_min": FILM_MIN_FRAMES, **view_selections(),
        "structure": q(spec["structure"]), "topology": q(spec["topology"]), "index": q(spec.get("index") or ""),
        "maxwarn": int(spec.get("maxwarn", 0)), "incomplete": EXIT_INCOMPLETE, "steps": "\n".join(calls),
        "needs": need_lines([(lane.gmx, "GROMACS", GMX_REMEDY)]) or ":",
    }
    return "\n".join(lines) + "\n" + body.lstrip("\n")


# ---------------------------------------------------------------- what the job reports
@dataclass
class Event:
    at: float
    kind: str    # "launch" (written by the server), "job" or "step"
    state: str
    detail: str


def mark_launch(run_dir: Path, number: int, lane: str) -> None:
    """Written by the server before each submission: the job states that follow belong to this launch."""
    with open(run_dir / EVENTS, "a") as fh:
        fh.write(f"{int(time.time())}\tlaunch\t{number}\t{lane}\n")


def mark_extended(run_dir: Path, step: str) -> None:
    """Written by the server when a finished step is asked to run longer."""
    with open(run_dir / EVENTS, "a") as fh:
        fh.write(f"{int(time.time())}\tstep\textended\t{step}\n")


def read_events(run_dir: Path) -> list[Event]:
    try:
        text = (run_dir / EVENTS).read_text(errors="replace")
    except (FileNotFoundError, OSError):
        return []
    events = []
    for line in text.split("\n"):
        fields = line.split("\t")
        if len(fields) != 4:
            continue  # a line still being written
        try:
            events.append(Event(float(fields[0]), fields[1], fields[2], fields[3]))
        except ValueError:
            continue
    return events


def summarize(events: list[Event], steps: list[dict[str, Any]]) -> dict[str, Any]:
    """The state of the current launch and of each step, from the events of the run folder."""
    last_launch = max((i for i, e in enumerate(events) if e.kind == "launch"), default=-1)
    job: dict[str, Any] = {"state": None, "host": "", "exit_code": None, "started_at": None, "ended_at": None, "problem": "",
                           "warnings": []}
    states = {step["name"]: "pending" for step in steps}
    times: dict[str, dict[str, float]] = {}
    advanced = 0  # steps finished by the current launch
    for i, event in enumerate(events):
        if event.kind == "launch":
            advanced = 0
        if event.kind == "step" and event.detail in states:
            if event.state in ("skipped", "completed"):
                states[event.detail] = "completed"
                advanced += event.state == "completed"
            elif event.state in ("running", "incomplete"):
                states[event.detail] = event.state
            elif event.state == "extended":   # written by the server: the step has more to run
                states[event.detail] = "pending"
                times.pop(event.detail, None)
            if event.state == "running":
                times.setdefault(event.detail, {}).setdefault("started_at", event.at)
            elif event.state == "completed":
                times.setdefault(event.detail, {})["ended_at"] = event.at
        elif event.kind == "problem" and i > last_launch:
            job["problem"] = event.detail          # what the job said of its failure, in words (nf_fail)
        elif event.kind == "warning":
            # what the job wanted a person to know (nf_warn): of every launch, since a stage that is done is not run again
            if event.detail and event.detail not in job["warnings"]:
                job["warnings"].append(event.detail)
        elif event.kind == "job" and i > last_launch and event.state in JOB_STATES:
            job["state"] = event.state
            if event.state == "running":
                job["host"], job["started_at"] = event.detail, event.at
            else:
                job["ended_at"] = event.at
                if event.state == "failed" and event.detail.lstrip("-").isdigit():
                    job["exit_code"] = int(event.detail)
    if job["state"] in ("failed", "killed"):  # the step that was running did not finish
        for name, state in states.items():
            if state == "running":
                states[name] = "incomplete" if job["state"] == "killed" else "failed"
    out_steps = [{**step, "state": states[step["name"]], **times.get(step["name"], {})} for step in steps]
    done = sum(1 for s in out_steps if s["state"] == "completed")
    return {"job": job, "steps": out_steps, "progress": done / len(out_steps) if out_steps else 0.0, "advanced": advanced,
            "current": next((s["name"] for s in out_steps if s["state"] == "running"), None),
            "stopped_at": next((s["name"] for s in out_steps if s["state"] in ("incomplete", "failed")), None)}
