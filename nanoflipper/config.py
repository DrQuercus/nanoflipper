"""Configuration (TOML): server, access control, quotas, the lab's software registry and the compute lanes.

Everything a shell later reads (lane names, partitions, ssh targets...) is checked here, once, so that the job
scripts and the commands sent to the machines are built from known-safe values only.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib  # type: ignore[no-redef]

DEFAULT_CONFIG_PATH = Path(os.environ.get("NANOFLIPPER_CONFIG", "~/.nanoflipper/config.toml")).expanduser()
MOLSTAR_VERSION = "5.13.0"
THREE_VERSION = "0.187.0"     # three.js, for the 3D editor of the scene builder  # the version CryoPlug serves
AUTH_MODES = ("none", "local", "cryoplug")
LANE_TYPES = ("local", "slurm")

NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}")
WORD_RE = re.compile(r"[A-Za-z0-9_.,:=/+-]*")          # partitions, accounts, QOS, GRES: one shell word
SSH_RE = re.compile(r"(?:[A-Za-z0-9_][A-Za-z0-9_.-]*@)?[A-Za-z0-9][A-Za-z0-9_.-]*")
TIME_RE = re.compile(r"(?:\d+-)?\d+(?::\d+){0,2}")
MEM_RE = re.compile(r"\d+[KMGT]?")
COOKIE_RE = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")


class ConfigError(ValueError):
    pass


def _one_line(value: Any, what: str) -> str:
    text = str(value if value is not None else "").strip()
    if "\n" in text or "\r" in text or "\0" in text:
        raise ConfigError(f"{what} must be a single line")
    return text


def _match(pattern: re.Pattern[str], value: Any, what: str) -> str:
    text = _one_line(value, what)
    if not pattern.fullmatch(text):
        raise ConfigError(f"{what}: {text!r} is not accepted")
    return text


def _int(value: Any, what: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ConfigError(f"{what} must be an integer between {low} and {high}")
    return value


@dataclass
class LaneConfig:
    name: str
    type: str = "local"
    max_jobs: int = 1
    gpus: list[int] = field(default_factory=list)   # local lanes: the GPUs handed to the jobs ([] = not managed)
    gpu_share: int = 1            # local lanes: jobs that may run on one GPU at once (1: a GPU is for one job)
    ssh: str = ""                 # slurm lanes: "user@machine" ("" = the commands run on the server itself)
    ssh_options: list[str] = field(default_factory=list)
    slurm_bin: str = ""           # folder of sbatch / squeue / scancel when they are not in the PATH of the machine
    partition: str = ""
    account: str = ""
    qos: str = ""
    gres: str = "gpu"             # GPU jobs ask --gres=<gres>:<n> ("" = no --gres); "mps:50" asks 50 of it for each GPU
    time_limit: str = "24:00:00"
    mem: str = ""
    cpus: int = 8                 # CPU threads per job, unless the simulation says otherwise
    extra_sbatch: list[str] = field(default_factory=list)   # more "#SBATCH" options, one per entry ("--constraint=a40")
    setup: str = ""               # shell lines run on the node before GROMACS (module load..., or the registry's lines)
    registry: list[str] = field(default_factory=list)       # tools read from the lab's registry at each launch
    machine: str = ""             # the name of the machine for the registry (default: the lane's name)
    gmx: str = "gmx"              # the GROMACS command once the lines above have run
    mdrun_flags: str = ""         # added to every "gmx mdrun"
    poll_seconds: float = 15.0    # how often the scheduler of the machine is asked about the jobs

    @property
    def registry_machine(self) -> str:
        return self.machine or self.name

    def summary(self) -> dict[str, Any]:
        """What every user may know about the lane."""
        return {"name": self.name, "type": self.type, "max_jobs": self.max_jobs, "gpus": list(self.gpus),
                "machine": self.ssh.rpartition("@")[2] if self.ssh else "", "partition": self.partition,
                "time_limit": self.time_limit, "mem": self.mem, "cpus": self.cpus, "gres": self.gres, "gpu_share": self.gpu_share}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LaneConfig":
        known = set(cls.__dataclass_fields__)
        unknown = set(data) - known
        if unknown:
            raise ConfigError(f"[[lanes]]: unknown key(s) {', '.join(sorted(unknown))}")
        name = _match(NAME_RE, data.get("name", ""), "[[lanes]] name")
        what = f"lane '{name}'"
        kind = str(data.get("type", "local"))
        if kind not in LANE_TYPES:
            raise ConfigError(f"{what}: type must be one of {', '.join(LANE_TYPES)}")
        gpus = data.get("gpus", [])
        if not isinstance(gpus, list) or any(isinstance(g, bool) or not isinstance(g, int) or g < 0 for g in gpus):
            raise ConfigError(f"{what}: gpus must be a list of GPU numbers")
        lists = {}
        for key in ("ssh_options", "extra_sbatch", "registry"):
            value = data.get(key, [])
            if isinstance(value, str):
                value = [value] if value.strip() else []
            if not isinstance(value, list):
                raise ConfigError(f"{what}: {key} must be a list")
            lists[key] = [_one_line(v, f"{what} {key}") for v in value]
        for option in lists["extra_sbatch"]:
            if not option.startswith("-"):
                raise ConfigError(f"{what}: extra_sbatch entries are sbatch options, e.g. \"--constraint=a40\"")
        for tool in lists["registry"]:
            _match(NAME_RE, tool, f"{what} registry")
        ssh = _one_line(data.get("ssh", ""), f"{what} ssh")
        if ssh and not SSH_RE.fullmatch(ssh):
            raise ConfigError(f"{what}: ssh must look like \"user@machine\"")
        if ssh and kind != "slurm":
            raise ConfigError(f"{what}: ssh is for slurm lanes")
        setup = str(data.get("setup", "")).replace("\r\n", "\n").strip("\n")
        if "\0" in setup:
            raise ConfigError(f"{what}: setup holds a NUL character")
        time_limit = _one_line(data.get("time_limit", "24:00:00"), f"{what} time_limit")
        if time_limit and not TIME_RE.fullmatch(time_limit):
            raise ConfigError(f"{what}: time_limit must look like 24:00:00 or 2-00:00:00")
        mem = _one_line(data.get("mem", ""), f"{what} mem")
        if mem and not MEM_RE.fullmatch(mem):
            raise ConfigError(f"{what}: mem must look like 32G")
        poll = data.get("poll_seconds", 15.0)
        if isinstance(poll, bool) or not isinstance(poll, (int, float)) or not 0 <= poll <= 3600:
            raise ConfigError(f"{what}: poll_seconds must be between 0 and 3600")
        gmx = _one_line(data.get("gmx", "gmx"), f"{what} gmx")
        if not gmx:
            raise ConfigError(f"{what}: gmx is the GROMACS command (e.g. \"gmx\" or \"$GROMACS\")")
        return cls(
            name=name, type=kind,
            max_jobs=_int(data.get("max_jobs", 1), f"{what} max_jobs", 1, 10_000),
            gpus=list(dict.fromkeys(gpus)), gpu_share=_int(data.get("gpu_share", 1), f"{what} gpu_share", 1, 16),
            ssh=ssh, ssh_options=lists["ssh_options"],
            slurm_bin=_one_line(data.get("slurm_bin", ""), f"{what} slurm_bin").rstrip("/"),
            partition=_match(WORD_RE, data.get("partition", ""), f"{what} partition"),
            account=_match(WORD_RE, data.get("account", ""), f"{what} account"),
            qos=_match(WORD_RE, data.get("qos", ""), f"{what} qos"),
            gres=_match(WORD_RE, data.get("gres", "gpu"), f"{what} gres"),
            time_limit=time_limit, mem=mem,
            # a lane on the server itself takes its cores when it says nothing: 8 threads on a 4-core machine run slower
            cpus=_int(data.get("cpus", (os.cpu_count() or 8) if data.get("type", "local") == "local" else 8), f"{what} cpus", 1, 4096),
            extra_sbatch=lists["extra_sbatch"], setup=setup, registry=lists["registry"],
            machine=_match(NAME_RE, data["machine"], f"{what} machine") if data.get("machine") else "",
            gmx=gmx, mdrun_flags=_one_line(data.get("mdrun_flags", ""), f"{what} mdrun_flags"),
            poll_seconds=float(poll))


@dataclass
class AuthConfig:
    mode: str = "none"            # none (localhost only) | local (the rescue account) | cryoplug (CryoPlug's accounts)
    admins: list[str] = field(default_factory=list)   # CryoPlug accounts that administer nanoflipper too
    cryoplug_url: str = ""        # where the nanoflipper server reaches CryoPlug, e.g. http://localhost:39500
    cryoplug_cookie: str = ""     # CryoPlug's session cookie (default: cryoplug_session_<port of cryoplug_url>)
    cryoplug_login_url: str = ""  # CryoPlug's address for people, proposed by the login page
    cache_seconds: float = 60.0
    timeout: float = 5.0
    rescue_username: str = ""     # the local administrator, when CryoPlug is down (or without it)
    rescue_password_hash: str = ""
    session_days: int = 30

    @property
    def me_url(self) -> str:
        return self.cryoplug_url.rstrip("/") + "/api/me"

    @property
    def cookie_name(self) -> str:
        if self.cryoplug_cookie:
            return self.cryoplug_cookie
        parts = urlsplit(self.cryoplug_url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
        return f"cryoplug_session_{port}"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AuthConfig":
        data = dict(data)
        cryoplug = data.pop("cryoplug", {}) or {}
        rescue = data.pop("rescue", {}) or {}
        for table, keys, what in ((data, {"mode", "admins", "session_days"}, "[auth]"),
                                  (cryoplug, {"url", "cookie", "login_url", "cache_seconds", "timeout"}, "[auth.cryoplug]"),
                                  (rescue, {"username", "password_hash"}, "[auth.rescue]")):
            if not isinstance(table, dict):
                raise ConfigError(f"{what} must be a table")
            unknown = set(table) - keys
            if unknown:
                raise ConfigError(f"{what}: unknown key(s) {', '.join(sorted(unknown))}")
        mode = str(data.get("mode", "none"))
        if mode not in AUTH_MODES:
            raise ConfigError(f"[auth] mode must be one of {', '.join(AUTH_MODES)}")
        admins = data.get("admins", [])
        if not isinstance(admins, list) or not all(isinstance(a, str) for a in admins):
            raise ConfigError("[auth] admins must be a list of user names")
        url = _one_line(cryoplug.get("url", ""), "[auth.cryoplug] url").rstrip("/")
        if mode == "cryoplug" and not re.fullmatch(r"https?://[^/\s?#]+", url):
            raise ConfigError("[auth.cryoplug] url: the address the nanoflipper server reaches CryoPlug at, "
                              "e.g. http://localhost:39500")
        cookie = _one_line(cryoplug.get("cookie", ""), "[auth.cryoplug] cookie")
        if cookie and not COOKIE_RE.fullmatch(cookie):
            raise ConfigError(f"[auth.cryoplug] cookie: not a cookie name: {cookie!r}")
        login_url = _one_line(cryoplug.get("login_url", ""), "[auth.cryoplug] login_url")
        if login_url and not re.match(r"https?://", login_url):
            raise ConfigError("[auth.cryoplug] login_url must start with http:// or https://")
        out = cls(mode=mode, admins=[a.strip().lower() for a in admins if a.strip()], cryoplug_url=url,
                  cryoplug_cookie=cookie, cryoplug_login_url=login_url,
                  cache_seconds=float(cryoplug.get("cache_seconds", 60.0)), timeout=float(cryoplug.get("timeout", 5.0)),
                  rescue_username=_one_line(rescue.get("username", ""), "[auth.rescue] username").lower(),
                  rescue_password_hash=_one_line(rescue.get("password_hash", ""), "[auth.rescue] password_hash"),
                  session_days=_int(data.get("session_days", 30), "[auth] session_days", 1, 3650))
        if not 0 <= out.cache_seconds <= 3600 or not 0.5 <= out.timeout <= 60:
            raise ConfigError("[auth.cryoplug]: cache_seconds is 0–3600 and timeout 0.5–60")
        if bool(out.rescue_username) != bool(out.rescue_password_hash):
            raise ConfigError("[auth.rescue] needs both username and password_hash (`nanoflipper rescue-password`)")
        if mode == "local" and not out.rescue_username:
            raise ConfigError("[auth] mode = \"local\" needs the [auth.rescue] account (`nanoflipper rescue-password`)")
        return out


NOTIFY_EVENTS = ("completed", "failed", "stopped")


@dataclass
class NotifyConfig:
    """The [notify] section: a webhook told when a job ends."""
    webhook_url: str = ""                 # receives a JSON body with a "text" field (Mattermost, Slack, Rocket.Chat…)
    events: tuple[str, ...] = NOTIFY_EVENTS
    min_minutes: float = 0.0              # completed jobs that ran less than this are not told (failures always are)
    timeout: float = 10.0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "NotifyConfig":
        unknown = set(data) - {"webhook_url", "events", "min_minutes"}
        if unknown:
            raise ConfigError(f"[notify]: unknown key(s) {', '.join(sorted(unknown))}")
        url = _one_line(data.get("webhook_url", ""), "[notify] webhook_url")
        if url and (urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).hostname):
            raise ConfigError("[notify] webhook_url is an http(s) address")
        events = data.get("events", list(NOTIFY_EVENTS))
        if not isinstance(events, list) or not events or set(events) - set(NOTIFY_EVENTS) or len(set(events)) != len(events):
            raise ConfigError(f"[notify] events is a list among {', '.join(NOTIFY_EVENTS)}")
        minutes = data.get("min_minutes", 0)
        if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not 0 <= minutes <= 100_000:
            raise ConfigError("[notify] min_minutes is a number of minutes, 0 or more")
        return cls(webhook_url=url, events=tuple(events), min_minutes=float(minutes))


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 39600
    data_dir: Path = Path("~/.nanoflipper").expanduser()
    projects_root: Path = Path("~/nanoflipper_projects").expanduser()
    import_roots: list[Path] = field(default_factory=list)   # folders whose GROMACS inputs people may import
    public_url: str = ""
    viewer_dir: Path | None = None        # where `nanoflipper fetch-viewer` puts Mol* (default: data_dir/viewer)
    max_import_bytes: int = 2 * 1024**3
    auth: AuthConfig = field(default_factory=AuthConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    max_running_per_user: int = 0         # simulations one person runs at once on all the lanes (0 = no limit)
    max_launches: int = 200               # jobs one simulation may take to reach its end (0: never continued by itself)
    registry_command: str = ""            # prints the shell lines that activate tools: {machine} and {tools} are filled in
    registry_cache_seconds: float = 600.0
    scheduler_interval: float = 2.0
    lanes: list[LaneConfig] = field(default_factory=lambda: [LaneConfig(name="local")])
    builder: Any = None                   # nanoflipper.builder.BuilderSettings, the [builder] section
    config_path: Path | None = None

    def __post_init__(self) -> None:
        if self.builder is None:
            from nanoflipper.builder import BuilderSettings

            self.builder = BuilderSettings()

    @property
    def db_path(self) -> Path:
        return self.data_dir / "nanoflipper.sqlite"

    @property
    def molstar_dir(self) -> Path:
        return self.viewer_dir or self.data_dir / "viewer"

    @property
    def default_lane(self) -> LaneConfig:
        return self.lanes[0]

    def lane(self, name: str | None) -> LaneConfig:
        if not name:
            return self.default_lane
        for lane in self.lanes:
            if lane.name == name:
                return lane
        raise KeyError(name)


def time_to_seconds(text: str) -> int:
    """A Slurm duration (minutes, minutes:seconds, hours:minutes:seconds, days-hours[:minutes[:seconds]]) in seconds."""
    days, _, rest = text.rpartition("-")
    parts = [int(part) for part in rest.split(":")]
    if days:
        hours, minutes, seconds = (parts + [0, 0])[:3]
        return int(days) * 86400 + hours * 3600 + minutes * 60 + seconds
    if len(parts) == 1:
        return parts[0] * 60
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


def _path(value: Any, what: str) -> Path:
    text = _one_line(value, what)
    if not text:
        raise ConfigError(f"{what} is empty")
    return Path(text).expanduser()


def parse_config(data: dict[str, Any], config_path: Path | None = None) -> Config:
    unknown = set(data) - {"server", "auth", "quotas", "registry", "lanes", "builder", "notify"}
    if unknown:
        raise ConfigError(f"Unknown section(s): {', '.join(sorted(unknown))}")
    server = data.get("server", {}) or {}
    unknown = set(server) - {"host", "port", "data_dir", "projects_root", "import_roots", "public_url", "viewer_dir",
                             "max_import_gb", "scheduler_interval"}
    if unknown:
        raise ConfigError(f"[server]: unknown key(s) {', '.join(sorted(unknown))}")
    cfg = Config(config_path=config_path)
    cfg.host = _one_line(server.get("host", cfg.host), "[server] host")
    cfg.port = _int(server.get("port", cfg.port), "[server] port", 1, 65535)
    if "data_dir" in server:
        cfg.data_dir = _path(server["data_dir"], "[server] data_dir")
    if "projects_root" in server:
        cfg.projects_root = _path(server["projects_root"], "[server] projects_root")
    roots = server.get("import_roots", [])
    if not isinstance(roots, list):
        raise ConfigError("[server] import_roots must be a list of folders")
    cfg.import_roots = [_path(r, "[server] import_roots") for r in roots]
    cfg.public_url = _one_line(server.get("public_url", ""), "[server] public_url").rstrip("/")
    if server.get("viewer_dir"):
        cfg.viewer_dir = _path(server["viewer_dir"], "[server] viewer_dir")
    gb = server.get("max_import_gb", 2)
    if isinstance(gb, bool) or not isinstance(gb, (int, float)) or gb <= 0:
        raise ConfigError("[server] max_import_gb must be a positive number")
    cfg.max_import_bytes = int(gb * 1024**3)
    cfg.scheduler_interval = float(server.get("scheduler_interval", 2.0))
    cfg.auth = AuthConfig.from_dict(data.get("auth", {}) or {})
    cfg.notify = NotifyConfig.from_dict(data.get("notify", {}) or {})
    quotas = data.get("quotas", {}) or {}
    if set(quotas) - {"max_running_per_user", "max_launches"}:
        raise ConfigError("[quotas]: the keys are max_running_per_user and max_launches")
    cfg.max_running_per_user = _int(quotas.get("max_running_per_user", 0), "[quotas] max_running_per_user", 0, 10_000)
    cfg.max_launches = _int(quotas.get("max_launches", 200), "[quotas] max_launches", 0, 100_000)
    registry = data.get("registry", {}) or {}
    if set(registry) - {"command", "cache_seconds"}:
        raise ConfigError("[registry]: the keys are command and cache_seconds")
    cfg.registry_command = _one_line(registry.get("command", ""), "[registry] command")
    cfg.registry_cache_seconds = float(registry.get("cache_seconds", 600.0))
    cfg.builder = _builder_settings(data.get("builder", {}) or {})
    lanes = data.get("lanes")
    if lanes is not None:
        if not isinstance(lanes, list) or not lanes:
            raise ConfigError("[[lanes]]: at least one lane is needed")
        cfg.lanes = [LaneConfig.from_dict(lane) for lane in lanes]
    names = [lane.name for lane in cfg.lanes]
    if len(set(names)) != len(names):
        raise ConfigError("[[lanes]]: two lanes have the same name")
    for lane in cfg.lanes:
        if lane.registry and not cfg.registry_command:
            raise ConfigError(f"lane '{lane.name}' reads the registry ({', '.join(lane.registry)}): set [registry] command")
    return cfg


def _builder_settings(section: dict[str, Any]) -> Any:
    from nanoflipper.builder import BuilderSettings

    settings = BuilderSettings()
    unknown = set(section) - set(BuilderSettings.__dataclass_fields__)
    if unknown:
        raise ConfigError(f"[builder]: unknown key(s) {', '.join(sorted(unknown))}")
    for key in ("force_fields", "registry", "amber_registry", "amber_lipids"):
        if key in section:
            values = section[key]
            if not isinstance(values, list) or not values or not all(isinstance(v, str) and WORD_RE.fullmatch(v) for v in values):
                raise ConfigError(f"[builder] {key} is a list of names (letters, digits, . _ + -)")
            setattr(settings, key, list(values))
    if "martini_dir" in section:
        text = _one_line(section["martini_dir"], "[builder] martini_dir")
        if text and not re.fullmatch(r"/[A-Za-z0-9._+/-]*", text):
            raise ConfigError("[builder] martini_dir is an absolute path of letters, digits and . _ + - /")
        settings.martini_dir = text
    for key in ("insane", "martinize2", "martinize2_options", "packmol_memgen", "packmol_memgen_options", "packmol", "tleap", "amber_python",
                "antechamber", "parmchk2"):
        if key in section:
            setattr(settings, key, _one_line(section[key], f"[builder] {key}"))
    for key in ("setup", "amber_setup"):
        if key in section:
            if not isinstance(section[key], str):
                raise ConfigError(f"[builder] {key} is text (shell lines)")
            setattr(settings, key, section[key].strip())
    for key in ("ambertools", "fetch", "amber_lipid_ext"):
        if key in section:
            if not isinstance(section[key], bool):
                raise ConfigError(f"[builder] {key} is true or false")
            setattr(settings, key, section[key])
    return settings


def load_config(path: str | Path | None = None) -> Config:
    """The configuration file (defaults when the default file does not exist yet)."""
    target = Path(path).expanduser() if path else DEFAULT_CONFIG_PATH
    if not target.exists():
        if path:
            raise ConfigError(f"Configuration file not found: {target}")
        return Config()
    try:
        data = tomllib.loads(target.read_text())
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{target}: {exc}") from exc
    return parse_config(data, target)


EXAMPLE_CONFIG = '''\
# nanoflipper configuration. Lines starting with # are comments.

[server]
host = "127.0.0.1"                  # "0.0.0.0" to open it on the lab network (needs [auth] mode local or cryoplug)
port = 39600
data_dir = "~/.nanoflipper"          # the database and the secrets of the server (a local disk)
projects_root = "~/nanoflipper_projects"   # the simulations: on the storage the compute machines share, same path
import_roots = []                   # other folders whose GROMACS inputs people may import
# public_url = "https://nrrf-hpc:39600"

[auth]
mode = "none"                       # none: localhost only, no login | local: the rescue account | cryoplug
admins = []                         # CryoPlug accounts that administer nanoflipper (CryoPlug administrators always do)

# [auth.cryoplug]                   # people are who CryoPlug says they are: its session cookie, or a CryoPlug API token
# url = "http://localhost:39500"    # CryoPlug as the nanoflipper server reaches it
# login_url = "http://nrrf-hpc:39500/"   # CryoPlug as people open it: same host name as nanoflipper

# [auth.rescue]                     # a local administrator, to get in when CryoPlug is down
# username = "admin"
# password_hash = ""                # printed by `nanoflipper rescue-password`

[quotas]
max_running_per_user = 0            # simulations one person runs at once (0 = no limit)
max_launches = 200                  # jobs a simulation may chain to reach its end, each under the time limit (0 = none)

# [notify]                          # a chat channel told when a job ends (Mattermost, Slack, Rocket.Chat…)
# webhook_url = ""                  # the address of an incoming webhook (a secret); try it with `nanoflipper notify-test`
# events = ["completed", "failed", "stopped"]    # stopped: by its lane, not by its owner
# min_minutes = 0                   # completed jobs shorter than this are not told (failures always are)

# [registry]                        # the lab's software registry: prints the shell lines that activate tools
# command = "ssh nanoflipper@nrrf-hpc /srv/data/Elsa_AI/infra/claude-science/registre-labo env {machine} {tools}"

[[lanes]]                           # the first lane is the default one
name = "local"
type = "local"
max_jobs = 1
gpus = []                           # GPU numbers handed to the jobs ([] = not managed)
# gpu_share = 1                     # jobs that may run on one GPU at once (replicas of small systems: 2 to 4)
gmx = "gmx"

# [builder]                         # the builder of systems (protein in water needs GROMACS only)
# ambertools = true                 # AmberTools is there: enables the all-atom scene editor (packmol-memgen, tleap, antechamber)
# amber_registry = ["ambertools"]   # its name in the registry (or amber_setup: shell lines that put it in the PATH)
# martini_dir = "/srv/data/logiciels/martini/3.0.0"   # the Martini 3 .itp files: enables the Martini membrane builder
# registry = ["insane", "vermouth"] # tools asked to the registry for a build, besides the ones of the lane
# setup = ""                        # shell lines run before the commands of a build

# [[lanes]]
# name = "rfhpc6"
# type = "slurm"
# ssh = "nanoflipper@rfhpc6"        # "" when sbatch runs on the server itself
# max_jobs = 4
# partition = "gpu"
# gres = "gpu"
# time_limit = "24:00:00"           # always a duration: the partitions have no limit
# mem = "32G"
# cpus = 8
# registry = ["gromacs"]            # lines of `registre-labo env rfhpc6 gromacs`, read at each launch
# gmx = "gmx"                       # the GROMACS command once those lines have run
# mdrun_flags = "-ntmpi 1"
'''
