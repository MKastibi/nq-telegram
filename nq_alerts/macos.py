"""Install and control a per-user launchd agent for NQ Telegram."""

import argparse
import fcntl
import json
import os
import plistlib
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from .__main__ import load_settings, main as news_main

LABEL = "local.nq-telegram"
TOKEN = "NQ_TELEGRAM_BOT_TOKEN"
CHAT = "NQ_TELEGRAM_CHAT_ID"


def paths(home):
    support = home / "Library/Application Support/NQ Telegram"
    return support, home / "Library/LaunchAgents" / f"{LABEL}.plist"


def agent_settings(python, support):
    return {
        "Label": LABEL,
        "ProgramArguments": [str(python), "-B", "-m", "nq_alerts.macos", "serve"],
        "WorkingDirectory": str(support / "app"),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "StandardOutPath": str(support / "service.log"),
        "StandardErrorPath": str(support / "service.log"),
        "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
    }


def write_owner_only(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(content)
            handle.flush()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def read_credentials(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd) as file:
        info = os.fstat(file.fileno())
        if (info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode)
                or info.st_mode & (stat.S_IRWXG | stat.S_IRWXO)):
            raise ValueError("Het lokale Telegram-bestand moet alleen toegankelijk zijn voor je eigen account.")
        stored = json.load(file)
    return {TOKEN: stored[TOKEN], CHAT: stored[CHAT]}


def install_credentials(path):
    credentials = read_credentials(path) if path.exists() else {}
    credentials.update({key: os.environ[key].strip() for key in (TOKEN, CHAT) if os.environ.get(key)})
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", credentials.get(TOKEN, "")):
        raise ValueError("Voer install uit in de terminal waarin je het BotFather-token hebt ingesteld.")
    if not re.fullmatch(r"[1-9][0-9]*", credentials.get(CHAT, "")):
        raise ValueError("Stel NQ_TELEGRAM_CHAT_ID in op het ID van je Telegram-privéchat.")
    return credentials


def launchctl(*arguments, check=True, quiet=False):
    return subprocess.run(
        ["/bin/launchctl", *arguments], check=check, text=True,
        capture_output=quiet,
    )


def is_loaded(target):
    return launchctl("print", target, check=False, quiet=True).returncode == 0


def copy_existing_state(source, destination):
    if not source.exists() or destination.exists():
        return
    with closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as original:
        fd, temporary_name = tempfile.mkstemp(dir=destination.parent)
        os.close(fd)
        temporary = Path(temporary_name)
        try:
            with closing(sqlite3.connect(temporary)) as new:
                original.backup(new)
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)


def install(support, plist, domain, target, settings_path):
    project = Path(__file__).resolve().parents[1]
    if settings_path:
        load_settings(settings_path)
    secret_file = support / "telegram.json"
    credentials = install_credentials(secret_file)
    app = support / "app"
    state = support / "state"
    support.mkdir(mode=0o700, parents=True, exist_ok=True)
    state.mkdir(mode=0o700, exist_ok=True)
    old_state = project / ".nq-data"
    old_state.mkdir(mode=0o700, exist_ok=True)
    with (old_state / "live.lock").open("a") as foreground_lock:
        try:
            fcntl.flock(foreground_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Stop eerst de voorgrondservice met Ctrl+C in de terminal waarin die draait.") from None
        if is_loaded(target):
            launchctl("bootout", target)
        shutil.copytree(project / "nq_alerts", app / "nq_alerts", dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        copy_existing_state(old_state / "live.sqlite", state / "live.sqlite")
        write_owner_only(secret_file, json.dumps(credentials).encode())
        if settings_path:
            write_owner_only(support / "config.json", settings_path.read_bytes())
        plist.parent.mkdir(parents=True, exist_ok=True)
        data = plistlib.dumps(agent_settings(Path(sys.executable), support))
        write_owner_only(plist, data)
        launchctl("enable", target)
        launchctl("bootstrap", domain, str(plist))
    print(f"NQ-achtergrondservice geladen. Logbestand: {support / 'service.log'}")


def serve(support):
    os.environ.update(read_credentials(support / "telegram.json"))
    command = ["--state-dir", str(support / "state")]
    settings_path = support / "config.json"
    if settings_path.is_file():
        command.extend(["--config", str(settings_path)])
    return news_main([*command, "run"])


def main(argv=None):
    parser = argparse.ArgumentParser(description="Beheer automatische NQ Telegram-meldingen op macOS.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("install", help="installeer en start de service bij aanmelden").add_argument("--config", type=Path)
    commands.add_parser("status", help="controleer of de service draait")
    commands.add_parser("stop", help="stop de service en schakel automatisch starten uit")
    commands.add_parser("serve", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if sys.platform != "darwin":
        parser.error("Deze achtergrondservice gebruikt macOS launchd.")
    support, plist = paths(Path.home())
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{LABEL}"
    try:
        if args.command == "install":
            install(support, plist, domain, target, args.config)
        elif args.command == "status":
            result = launchctl("print", target, check=False, quiet=True)
            if result.returncode:
                print("De NQ-achtergrondservice is niet geladen.")
                return 1
            match = re.search(r"^\s*state\s*=\s*(.+)$", result.stdout, re.M)
            print(f"NQ-achtergrondservice: {match[1].strip() if match else 'geladen'}")
            print(f"Logbestand: {support / 'service.log'}")
        elif args.command == "stop":
            launchctl("disable", target)
            if is_loaded(target):
                launchctl("bootout", target)
            print("De NQ-achtergrondservice is gestopt.")
        else:
            return serve(support)
    except (OSError, ValueError, TypeError, KeyError, subprocess.CalledProcessError, sqlite3.Error) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
