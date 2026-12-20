"""Command-line interface: ``nanoflipper init | start | check | lanes | fetch-viewer | rescue-password | mcp``."""
from __future__ import annotations

import argparse
import getpass
import io
import shutil
import sys
import tarfile
import urllib.request
from pathlib import Path

from nanoflipper import __version__
from nanoflipper.config import DEFAULT_CONFIG_PATH, EXAMPLE_CONFIG, MOLSTAR_VERSION, THREE_VERSION, ConfigError, load_config


def cmd_init(args: argparse.Namespace) -> None:
    path = Path(args.config).expanduser() if args.config else DEFAULT_CONFIG_PATH
    if path.exists() and not args.force:
        sys.exit(f"{path} already exists (use --force to overwrite)")
    path.parent.mkdir(parents=True, exist_ok=True)
    text = EXAMPLE_CONFIG
    from nanoflipper.config import LaneConfig
    from nanoflipper.lanes import LocalLane, read_gpus

    found = read_gpus(LocalLane(LaneConfig(name="local"))).get("gpus") or []
    if found:        # the cards of this machine, handed out by its lane one simulation at a time
        cards = ", ".join(str(gpu["index"]) for gpu in found)
        text = text.replace("gpus = []                           # GPU numbers handed to the jobs ([] = not managed)",
                            f"gpus = [{cards}]{' ' * max(1, 28 - len(cards))}# GPU numbers handed to the jobs ([] = not managed): "
                            f"{', '.join(gpu['name'] for gpu in found)}", 1)
    path.write_text(text)
    print(f"Wrote {path}" + (f" (the local lane hands out the GPU(s) {', '.join(str(g['index']) for g in found)} of this machine)" if found else "")
          + "\nEdit it (lanes, [auth]), then: nanoflipper check && nanoflipper start")


def cmd_start(args: argparse.Namespace) -> None:
    import uvicorn

    from nanoflipper.server.app import create_app

    config = load_config(args.config)
    if args.host:
        config.host = args.host
    if args.port:
        config.port = args.port
    app = create_app(config)
    print(f"nanoflipper {__version__}: http://{config.host}:{config.port}  (auth: {config.auth.mode}, "
          f"lanes: {', '.join(lane.name for lane in config.lanes)})")
    if not ((config.molstar_dir / "molstar.js").is_file() and (config.molstar_dir / "three" / "three.module.js").is_file()):
        # without them the 3D editor cannot open and Mol* comes from a CDN: they are fetched once, while the server runs
        import threading

        def fetch() -> None:
            try:
                fetch_viewer(config.molstar_dir)
                print(f"Mol* and three.js installed in {config.molstar_dir}: reload the page of the 3D editor.", flush=True)
            except Exception as exc:       # no internet: the editor says what to run
                print(f"Mol* and three.js could not be fetched ({exc}): run `nanoflipper fetch-viewer` where there is internet.", flush=True)

        print("Fetching Mol* and three.js (the 3D viewer and the scene editor) from the npm registry…", flush=True)
        threading.Thread(target=fetch, daemon=True).start()
    uvicorn.run(app, host=config.host, port=config.port, log_level="info")


def cmd_check(args: argparse.Namespace) -> None:
    """Read the configuration and test every lane: Slurm reachable, partition known, GROMACS starts."""
    from nanoflipper.lanes import make_lane

    config = load_config(args.config)
    print(f"Configuration: {config.config_path or 'defaults (no file)'}")
    print(f"Projects: {config.projects_root}   Database: {config.db_path}   Auth: {config.auth.mode}")
    failed = False
    for cfg in config.lanes:
        result = make_lane(cfg).test()
        failed = failed or not result["ok"]
        print(f"\n[{'ok' if result['ok'] else 'FAILED'}] lane {cfg.name} ({cfg.type})")
        for line in result["output"].splitlines():
            print(f"    {line}")
    molstar = config.molstar_dir / "molstar.js"
    print(f"\nMol* viewer: {'installed in ' + str(config.molstar_dir) if molstar.is_file() else 'not installed (nanoflipper fetch-viewer); the CDN is used'}")
    three = config.molstar_dir / "three" / "three.module.js"
    print(f"three.js (the 3D editor of scenes): {'installed' if three.is_file() else 'not installed (nanoflipper fetch-viewer): the editor cannot open'}")
    from nanoflipper.builder import BUILDERS

    print("Builders:")
    from nanoflipper.lanes import Registry
    from nanoflipper.manager import tools_status

    registry = Registry(config.registry_command, config.registry_cache_seconds)
    for maker in BUILDERS.values():
        ok, reason = maker.available(config.builder)
        print(f"    {maker.title}: {'available' if ok else reason}")
        if not ok:
            continue
        for cfg in config.lanes:       # the programs it runs, on the machine of each lane
            tools = tools_status(maker, config.builder, make_lane(cfg), registry)
            if not tools["checked"]:
                print(f"        on {cfg.name}: not checked ({tools['message']})")
            elif tools["missing"]:
                failed = True
                print(f"        on {cfg.name}: NOT FOUND: {', '.join(tools['missing'])}")
                for remedy in dict.fromkeys(entry["remedy"] for entry in tools["tools"] if entry["found"] is False):
                    print(f"            {remedy}")
            else:
                print(f"        on {cfg.name}: its tools are there ({', '.join(entry['command'] for entry in tools['tools'])})")
    from urllib.parse import urlsplit

    told = config.notify
    print("Notifications: " + (f"a webhook at {urlsplit(told.webhook_url).hostname} is told of jobs {', '.join(told.events)} "
                               "(`nanoflipper notify-test` sends it a message)" if told.webhook_url
                               else "none ([notify] webhook_url is not set)"))
    sys.exit(1 if failed else 0)


def cmd_notify_test(args: argparse.Namespace) -> None:
    """Send one message to the webhook of [notify], to see it arrive where the lab reads it."""
    from urllib.parse import urlsplit

    from nanoflipper import notify

    config = load_config(args.config)
    url = config.notify.webhook_url
    if not url:
        sys.exit("[notify] webhook_url is not set in the configuration")
    host = urlsplit(url).hostname
    body = {"text": "nanoflipper: this is a test of the notifications. Jobs that end will be told here."
                    + (f"\n{config.public_url}" if config.public_url else ""), "event": "test"}
    try:
        status = notify.post(url, body, config.notify.timeout)
    except (OSError, ValueError) as exc:
        sys.exit(f"The message could not be sent to {host}: {getattr(exc, 'reason', exc)}")
    if status >= 300:
        sys.exit(f"{host} refused the message (HTTP {status})")
    print(f"Message sent to {host} (HTTP {status}).")


def cmd_lanes(args: argparse.Namespace) -> None:
    for i, lane in enumerate(load_config(args.config).lanes):
        where = lane.ssh or "the server"
        print(f"{lane.name}{' (default)' if i == 0 else ''}: {lane.type} on {where}, {lane.max_jobs} job(s) at once"
              + (f", partition {lane.partition}" if lane.partition else "") + (f", registry {', '.join(lane.registry)}" if lane.registry else ""))


def _npm_tarball(package: str, version: str, local: str | None) -> bytes:
    if local:
        return Path(local).read_bytes()
    url = f"https://registry.npmjs.org/{package}/-/{package}-{version}.tgz"
    print(f"Downloading {url}")
    with urllib.request.urlopen(url, timeout=300) as resp:
        return resp.read()


def _extract(data: bytes, wanted: dict[str, str], dest: Path, what: str) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    found = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            for member in tar.getmembers():
                if member.name in wanted and member.isfile():
                    fh = tar.extractfile(member)
                    if fh is None:
                        continue
                    with open(dest / wanted[member.name], "wb") as out:
                        shutil.copyfileobj(fh, out)
                    found += 1
    except (tarfile.TarError, EOFError, OSError) as exc:
        sys.exit(f"{what}: this file is not an archive of the package, a .tgz as npm gives it ({exc})")
    if found != len(wanted):
        sys.exit(f"{what}: files missing in the archive")


def cmd_fetch_viewer(args: argparse.Namespace) -> None:
    """Mol* (to look at structures) and three.js (the 3D editor of the scene builder), served by nanoflipper itself."""
    dest = Path(args.dest).expanduser() if args.dest else load_config(args.config).molstar_dir
    fetch_viewer(dest, args.version, args.tgz, args.three_version, args.three_tgz)


def fetch_viewer(dest: Path, version: str = MOLSTAR_VERSION, tgz: str | None = None, three_version: str = THREE_VERSION,
                 three_tgz: str | None = None) -> None:
    _extract(_npm_tarball("molstar", version, tgz),
             {"package/build/viewer/molstar.js": "molstar.js", "package/build/viewer/molstar.css": "molstar.css"}, dest, "molstar")
    print(f"Mol* viewer installed in {dest} (served locally, no internet needed).")
    three = dest / "three"
    _extract(_npm_tarball("three", three_version, three_tgz),
             {"package/build/three.module.js": "three.module.js", "package/build/three.core.js": "three.core.js",
              "package/examples/jsm/controls/OrbitControls.js": "OrbitControls.js",
              "package/examples/jsm/controls/TransformControls.js": "TransformControls.js", "package/LICENSE": "LICENSE"}, three, "three")
    for name in ("OrbitControls.js", "TransformControls.js"):
        # the controls import the library by its package name: here it is the file beside them
        text = (three / name).read_text(encoding="utf-8")
        (three / name).write_text(text.replace("from 'three'", "from './three.module.js'"), encoding="utf-8")
    print(f"three.js installed in {three}.")


def cmd_rescue_password(args: argparse.Namespace) -> None:
    from nanoflipper.server.auth import hash_password

    password = getpass.getpass("Password of the rescue administrator: ")
    if len(password) < 10:
        sys.exit("At least 10 characters")
    if getpass.getpass("Again: ") != password:
        sys.exit("The two passwords differ")
    print("\nPut this in the configuration file:\n\n[auth.rescue]\nusername = \"admin\"\n"
          f"password_hash = \"{hash_password(password)}\"")


def cmd_mcp(args: argparse.Namespace) -> None:
    from nanoflipper.agent.mcp import stdio_main

    stdio_main(args.url, args.token, args.token_file)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="nanoflipper", description="Molecular dynamics in the browser, on the lab's Slurm machines.")
    parser.add_argument("--version", action="version", version=f"nanoflipper {__version__}")
    parser.add_argument("-c", "--config", help=f"configuration file (default: {DEFAULT_CONFIG_PATH}, or $NANOFLIPPER_CONFIG)")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("init", help="Write an example configuration file")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_init)
    p = sub.add_parser("start", help="Start the web server and the scheduler")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.set_defaults(func=cmd_start)
    sub.add_parser("check", help="Check the configuration and test every lane").set_defaults(func=cmd_check)
    sub.add_parser("lanes", help="List the lanes").set_defaults(func=cmd_lanes)
    sub.add_parser("notify-test", help="Send a test message to the webhook of [notify]").set_defaults(func=cmd_notify_test)
    p = sub.add_parser("fetch-viewer", help="Download the Mol* viewer and the three.js library, to serve them locally")
    p.add_argument("--version", default=MOLSTAR_VERSION)
    p.add_argument("--tgz", help="Use a local molstar-X.Y.Z.tgz (npm pack molstar) instead of downloading")
    p.add_argument("--dest", help="Folder to install it in (default: [server] viewer_dir, or data_dir/viewer)")
    p.add_argument("--three-version", default=THREE_VERSION)
    p.add_argument("--three-tgz", help="Use a local three-X.Y.Z.tgz (npm pack three) instead of downloading")
    p.set_defaults(func=cmd_fetch_viewer)
    sub.add_parser("rescue-password", help="Hash a password for the [auth.rescue] account").set_defaults(func=cmd_rescue_password)
    p = sub.add_parser("mcp", help="MCP server for AI agents, on stdin/stdout (started by the AI client)")
    p.add_argument("--url", help="Address of the nanoflipper server (default: $NANOFLIPPER_URL or http://127.0.0.1:39600)")
    p.add_argument("--token", help="CryoPlug API token (better: --token-file, or $NANOFLIPPER_TOKEN)")
    p.add_argument("--token-file", help="File holding the CryoPlug API token")
    p.set_defaults(func=cmd_mcp)
    args = parser.parse_args(argv)
    try:
        args.func(args)
    except ConfigError as exc:
        sys.exit(f"Configuration error: {exc}")
