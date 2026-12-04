"""Download NIFTY option data and log files from the server to this PC.

Run it on your Windows PC (not on the server):

    venv\\Scripts\\python scripts\\sync_from_server.py              # data + logs
    venv\\Scripts\\python scripts\\sync_from_server.py --only logs  # logs only
    venv\\Scripts\\python scripts\\sync_from_server.py --days 7     # files changed in the last 7 days
    venv\\Scripts\\python scripts\\sync_from_server.py --dry-run    # list what would be copied

What it copies (server -> local, under this project folder):
    /root/ai_algo_ui/data/nifty_options  ->  data/nifty_options
    /root/ai_algo_ui/logs                ->  logs   (papertrade_* / livetrade_* from SYNC_LOGS_FROM on)

Rules:
  * Only new or changed files are downloaded (size or modified time differ).
  * Nothing is ever deleted, locally or on the server.
  * If the local copy of a file is NEWER than the server copy (for example a
    file edited on this PC), it is left alone and listed as "kept local".
  * From logs/ only the paper and live trade files are copied; everything else
    there (backtests, cron logs, strategy_*.txt, parity/ ...) is skipped.
  * Logs are copied only for trade dates on or after a start date, read from the
    date in the file name (papertrade_<ddmmyyyy>_...). The start date is
    --from 2026-12-01, else SYNC_LOGS_FROM in .env, else the 1st of this month.
    --all-months copies every date.
  * *.lock / *.pid files and errors_*.txt download error logs are skipped.

Connection settings come from the command line or from the local .env file:
    SYNC_HOST=<server IP>       (your server's IP or hostname)
    SYNC_USER=root
    SYNC_PORT=22
    SYNC_KEY_FILE=C:\\Users\\you\\.ssh\\id_ed25519   (optional; else password)
    SYNC_PASSWORD=...                               (optional; else you are asked)
    SYNC_LOGS_FROM=2026-12-01                       (first log date to copy)

The server's host key must already be in ~/.ssh/known_hosts (it is if you have
ever connected with ssh). Use --accept-new-host once if it is not.

Needs paramiko (pip install paramiko). Only this PC needs it, not the server.
"""
from __future__ import annotations

import argparse
import getpass
import os
import posixpath
import re
import stat
import sys
import time
from datetime import date
from pathlib import Path

try:
    import paramiko
except ImportError:  # pragma: no cover
    sys.exit("paramiko is not installed. Run: venv\\Scripts\\pip install paramiko")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
REMOTE_ROOT = "/root/ai_algo_ui"

# name: (remote folder relative to REMOTE_ROOT, local folder relative to PROJECT_ROOT,
#        file-name prefixes to copy, or None for every file)
TARGETS = {
    "data": ("data/nifty_options", "data/nifty_options", None),
    # Paper and live trade logs only: papertrade_<ddmmyyyy>_*, livetrade_<ddmmyyyy>_*
    "logs": ("logs", "logs", ("papertrade_", "livetrade_")),
}
SKIP_SUFFIXES = (".lock", ".pid")
# Download error logs in data/nifty_options/daily (errors_<expiry>_<date>.txt) are not copied.
SKIP_PREFIXES = ("errors_",)
# Trade date in a log name: papertrade_04122026_... -> (day, month, year)
NAME_DATE = re.compile(r"^[a-z]+_(\d{2})(\d{2})(\d{4})_")


def read_env(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.exists():
        return env
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        env[key.strip()] = value.strip().strip('"').strip("'")
    return env


def connect(host: str, port: int, user: str, key_file: str | None, password: str | None,
            accept_new_host: bool) -> paramiko.SSHClient:
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    known = Path.home() / ".ssh" / "known_hosts"
    if known.exists():
        client.load_host_keys(str(known))
    client.set_missing_host_key_policy(
        paramiko.AutoAddPolicy() if accept_new_host else paramiko.RejectPolicy())

    kwargs = dict(hostname=host, port=port, username=user, timeout=20,
                  allow_agent=True, look_for_keys=key_file is None and password is None)
    if key_file:
        kwargs["key_filename"] = key_file
    if password:
        kwargs["password"] = password
    try:
        try:
            client.connect(**kwargs)
        except paramiko.SSHException as exc:
            # No key found / no key accepted and no password given: ask for one.
            # (paramiko raises AuthenticationException when keys are refused, and a
            # plain SSHException "No authentication methods available" when none exist.)
            no_auth = isinstance(exc, paramiko.AuthenticationException) or \
                "No authentication methods" in str(exc)
            if not no_auth or key_file or password:
                raise
            kwargs["password"] = getpass.getpass(f"Password for {user}@{host}: ")
            kwargs["look_for_keys"] = False
            kwargs["allow_agent"] = False
            client.connect(**kwargs)
    except paramiko.AuthenticationException:
        sys.exit(f"Login failed for {user}@{host} (wrong password or key).")
    except paramiko.SSHException as exc:
        if "not found in known_hosts" in str(exc):
            sys.exit(f"{exc}\nHost key for {host} is not known. Check it is your server, "
                     "then run once with --accept-new-host.")
        raise
    if accept_new_host and known.parent.exists():
        client.save_host_keys(str(known))
    return client


def walk_remote(sftp: paramiko.SFTPClient, root: str):
    """Yield (remote_path, relative_path, attrs) for every file under root."""
    stack = [root]
    while stack:
        folder = stack.pop()
        for entry in sftp.listdir_attr(folder):
            path = posixpath.join(folder, entry.filename)
            if stat.S_ISDIR(entry.st_mode or 0):
                stack.append(path)
            elif stat.S_ISREG(entry.st_mode or 0):
                yield path, posixpath.relpath(path, root), entry


def on_or_after(base: str, start: date | None) -> bool:
    """True if the ddmmyyyy date in the file name is on or after start."""
    if start is None:
        return True
    m = NAME_DATE.match(base)
    if not m:
        return False
    try:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1))) >= start
    except ValueError:
        return False


def sync_target(sftp, name: str, remote_dir: str, local_dir: Path, include: tuple | None,
                start: date | None, since: float | None, dry_run: bool) -> dict[str, int]:
    counts = dict(new=0, updated=0, same=0, kept_local=0, skipped=0, bytes=0)
    try:
        sftp.stat(remote_dir)
    except FileNotFoundError:
        print(f"[{name}] server folder not found: {remote_dir}")
        return counts

    print(f"[{name}] {remote_dir}  ->  {local_dir}")
    for remote_path, rel, attrs in sorted(walk_remote(sftp, remote_dir), key=lambda t: t[1]):
        base = posixpath.basename(rel)
        if (base.endswith(SKIP_SUFFIXES) or base.startswith(SKIP_PREFIXES) or (include and not base.startswith(include))
                or (include and not on_or_after(base, start))
                or (since and (attrs.st_mtime or 0) < since)):
            counts["skipped"] += 1
            continue
        local_path = local_dir / Path(*rel.split("/"))
        r_size, r_mtime = attrs.st_size or 0, int(attrs.st_mtime or 0)

        if local_path.exists():
            st = local_path.stat()
            l_mtime = int(st.st_mtime)
            if st.st_size == r_size and l_mtime == r_mtime:
                counts["same"] += 1
                continue
            if l_mtime > r_mtime:
                counts["kept_local"] += 1
                continue
            action = "updated"
        else:
            action = "new"

        print(f"  {action:7s} {rel}  ({r_size / 1024:,.0f} KB)")
        counts[action] += 1
        counts["bytes"] += r_size
        if dry_run:
            continue
        local_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = local_path.with_name(local_path.name + ".part")
        sftp.get(remote_path, str(tmp))
        os.replace(tmp, local_path)
        os.utime(local_path, (attrs.st_atime or r_mtime, r_mtime))  # keep server time for next compare
    return counts


def main() -> int:
    env = read_env(PROJECT_ROOT / ".env")
    p = argparse.ArgumentParser(description="Download NIFTY data and logs from the server.")
    p.add_argument("--host", default=env.get("SYNC_HOST"))
    p.add_argument("--port", type=int, default=int(env.get("SYNC_PORT") or 22))
    p.add_argument("--user", default=env.get("SYNC_USER") or "root")
    p.add_argument("--key-file", default=env.get("SYNC_KEY_FILE") or None)
    p.add_argument("--remote-root", default=env.get("SYNC_REMOTE_ROOT") or REMOTE_ROOT)
    p.add_argument("--only", choices=sorted(TARGETS), help="copy just one of data / logs")
    p.add_argument("--days", type=float, help="only files changed on the server in the last N days")
    p.add_argument("--from", dest="logs_from", default=env.get("SYNC_LOGS_FROM") or None,
                   help="first log date to copy, YYYY-MM-DD (default: 1st of this month)")
    p.add_argument("--all-months", action="store_true", help="logs for every date")
    p.add_argument("--dest", type=Path, default=PROJECT_ROOT,
                   help="local base folder (default: this project folder)")
    p.add_argument("--dry-run", action="store_true", help="list what would be copied, copy nothing")
    p.add_argument("--accept-new-host", action="store_true",
                   help="trust and save the server's host key if it is not in known_hosts")
    args = p.parse_args()

    host = args.host or input("Server host/IP: ").strip()
    if not host:
        sys.exit("No server host given (use --host or SYNC_HOST in .env).")
    since = time.time() - args.days * 86400 if args.days else None
    if args.all_months:
        start = None
    elif args.logs_from:
        try:
            start = date.fromisoformat(args.logs_from)
        except ValueError:
            sys.exit("--from / SYNC_LOGS_FROM must look like 2026-12-01")
    else:
        start = date.today().replace(day=1)
    print("Logs from: " + (start.isoformat() if start else "all dates"))

    client = connect(host, args.port, args.user, args.key_file, env.get("SYNC_PASSWORD") or None,
                     args.accept_new_host)
    t0 = time.time()
    verb = "would copy" if args.dry_run else "copied"
    labels = {"data": "NIFTY history", "logs": "Paper/live logs"}
    per_target: dict[str, dict[str, int]] = {}
    try:
        sftp = client.open_sftp()
        for name in ([args.only] if args.only else list(TARGETS)):
            remote_rel, local_rel, include = TARGETS[name]
            remote_dir = posixpath.join(args.remote_root, remote_rel)
            counts = sync_target(sftp, name, remote_dir, args.dest / local_rel, include,
                                 start, since, args.dry_run)
            per_target[name] = counts
            print(f"[{name}] {summary(counts, verb)}\n")
        sftp.close()
    finally:
        client.close()

    totals: dict[str, int] = {}
    for counts in per_target.values():
        for k, v in counts.items():
            totals[k] = totals.get(k, 0) + v
    print(f"Summary ({time.time() - t0:.0f}s):")
    width = max(len(labels.get(n, n)) for n in per_target) if per_target else 0
    for name, counts in per_target.items():
        print(f"  {labels.get(name, name):<{width}} : {summary(counts, verb)}")
    if len(per_target) > 1:
        print(f"  {'Total':<{width}} : {summary(totals, verb)}")
    return 0


def summary(counts: dict[str, int], verb: str) -> str:
    return (f"{verb} {counts.get('new', 0)} new + {counts.get('updated', 0)} updated "
            f"({counts.get('bytes', 0) / 1048576:,.1f} MB); {counts.get('same', 0)} up to date; "
            f"{counts.get('kept_local', 0)} kept local; {counts.get('skipped', 0)} skipped")


if __name__ == "__main__":
    sys.exit(main())
