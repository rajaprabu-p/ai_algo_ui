"""Upload changed code files from this PC to the server (replaces the FileZilla step).

Run it on your Windows PC (not on the server), after committing and running
make_manifest.py:

    venv\\Scripts\\python scripts\\make_manifest.py
    venv\\Scripts\\python scripts\\upload_to_server.py --dry-run         # show what would change
    venv\\Scripts\\python scripts\\upload_to_server.py                   # upload (asks first)
    venv\\Scripts\\python scripts\\upload_to_server.py --restart-flask   # ... then restart the dashboard

What it uploads:
  * only files listed in MANIFEST.json (strategy files + dashboard files), plus
    MANIFEST.json itself, and only those whose content differs from the server.
    It compares fingerprints (sha256, line endings ignored), the same way the
    startup [DEPLOY CHECK] does.
  * never .env, editable_config.json, logs/, data/, tests/ or anything else.

Safety:
  * refuses to run if MANIFEST.json does not match the files here (run
    make_manifest.py first), or if git has uncommitted changes to deployed files
    (--allow-dirty to override).
  * refuses on weekdays 09:00-15:35 IST (market hours) unless --force.
  * warns if a strategy process is running on the server.
  * backs up every file it replaces to <remote root>/backup/deploy_<time>/ first.
  * writes each file to a temporary name and renames it into place, so a
    dropped connection never leaves a half-written file.
  * uploads with Linux (LF) line endings, like FileZilla's ASCII mode.
  * re-reads the fingerprints afterwards and reports any file that does not match.

Flask restart: needed when app.py or templates/ change. --restart-flask runs
`systemctl restart <service>`; the service is SYNC_FLASK_SERVICE in .env, or
found from the running app.py process (you confirm it). Strategy sessions run in
their own systemd scopes, so a restart does not stop them -- but still restart
outside market hours.

Connection settings: the same SYNC_HOST / SYNC_USER / SYNC_PORT / SYNC_KEY_FILE /
SYNC_PASSWORD (.env or command line) as sync_from_server.py.

Needs paramiko (pip install paramiko). Only this PC needs it, not the server.
"""
from __future__ import annotations

import argparse
import json
import posixpath
import shlex
import subprocess
import sys
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent
sys.path.insert(0, str(SCRIPTS_DIR))

from strategy import deploy_check  # noqa: E402

REMOTE_ROOT = "/root/ai_algo_ui"
IST = timezone(timedelta(hours=5, minutes=30))
MARKET_START = dtime(9, 0)
MARKET_END = dtime(15, 35)
# Never uploaded, whatever the manifest says.
NEVER_UPLOAD = {".env", "scripts/editable_config.json"}

# Runs on the server (stdin): prints {path: fingerprint or null} for the paths given in argv[1] (JSON).
REMOTE_FINGERPRINT_SCRIPT = r"""
import hashlib, json, os, sys
root, paths = sys.argv[1], json.loads(sys.argv[2])
out = {}
for rel in paths:
    p = os.path.join(root, rel)
    try:
        with open(p, "rb") as fh:
            out[rel] = hashlib.sha256(fh.read().replace(b"\r\n", b"\n")).hexdigest()
    except OSError:
        out[rel] = None
print(json.dumps(out))
"""


def in_market_hours(now: datetime) -> bool:
    """Weekday 09:00-15:35 IST (holidays are not checked)."""
    local = now.astimezone(IST)
    return local.weekday() < 5 and MARKET_START <= local.time() < MARKET_END


def deployed_files(manifest: dict) -> dict[str, str]:
    """{project-relative path: fingerprint} for every file the manifest covers."""
    files = {f"scripts/{rel}": fp for rel, fp in (manifest.get("files") or {}).items()}
    files.update(manifest.get("app_files") or {})
    return {rel: fp for rel, fp in files.items() if rel not in NEVER_UPLOAD}


def plan_uploads(local: dict[str, str], remote: dict[str, str | None]) -> tuple[list[str], list[str]]:
    """(new files, changed files): local paths missing on the server or with another fingerprint."""
    new = sorted(rel for rel in local if remote.get(rel) is None)
    changed = sorted(rel for rel in local if remote.get(rel) is not None and remote[rel] != local[rel])
    return new, changed


def restart_needed(paths: list[str]) -> bool:
    """Dashboard (Flask) restart needed: app.py or a template changed."""
    return any(rel == "app.py" or rel.startswith("templates/") for rel in paths)


def lf_bytes(path: Path) -> bytes:
    return path.read_bytes().replace(b"\r\n", b"\n")


def git_dirty_deployed(files: list[str]) -> list[str]:
    """Deployed files with uncommitted changes here ([] if git is unavailable)."""
    try:
        out = subprocess.run(["git", "status", "--porcelain", "--", *files], cwd=PROJECT_ROOT,
                             capture_output=True, text=True, timeout=30, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [line[3:].strip() for line in out.splitlines() if line.strip()]


def run_remote(client, command: str, stdin_text: str | None = None, timeout: int = 60) -> tuple[int, str, str]:
    stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
    if stdin_text is not None:
        stdin.write(stdin_text)
    stdin.channel.shutdown_write()
    out = stdout.read().decode("utf-8", errors="replace")
    err = stderr.read().decode("utf-8", errors="replace")
    return stdout.channel.recv_exit_status(), out, err


def remote_python(client, remote_root: str) -> str:
    venv_python = posixpath.join(remote_root, "venv", "bin", "python")
    code, _, _ = run_remote(client, f"test -x {shlex.quote(venv_python)}")
    return venv_python if code == 0 else "python3"


def remote_fingerprints(client, python: str, remote_root: str, paths: list[str]) -> dict[str, str | None]:
    cmd = f"{shlex.quote(python)} - {shlex.quote(remote_root)} {shlex.quote(json.dumps(paths))}"
    code, out, err = run_remote(client, cmd, REMOTE_FINGERPRINT_SCRIPT)
    if code != 0:
        sys.exit(f"Could not read file fingerprints on the server:\n{err or out}")
    return json.loads(out.strip().splitlines()[-1])


def running_strategies(client) -> list[str]:
    # "[_]" so the pattern does not match the shell running this very command.
    _, out, _ = run_remote(client, "pgrep -af '[_]strategy_main[.]py' || true")
    return [line for line in out.splitlines() if line.strip()]


def find_flask_service(client) -> str:
    """systemd unit of the process running app.py on the server ('' if not found)."""
    _, out, _ = run_remote(
        client,
        "for p in $(pgrep -f '[a]pp[.]py'); do ps -o unit= -p $p; done | grep '[.]service$' | head -1",
    )
    unit = out.strip()
    return unit if unit.endswith(".service") else ""


def sftp_makedirs(sftp, folder: str) -> None:
    parts = []
    while folder not in ("", "/"):
        try:
            sftp.stat(folder)
            break
        except FileNotFoundError:
            parts.append(folder)
            folder = posixpath.dirname(folder)
    for path in reversed(parts):
        sftp.mkdir(path)


def upload_file(sftp, local_path: Path, remote_path: str) -> None:
    """Write LF content to a temp name, keep the old file's permissions, rename into place."""
    sftp_makedirs(sftp, posixpath.dirname(remote_path))
    try:
        mode = sftp.stat(remote_path).st_mode & 0o7777
    except FileNotFoundError:
        mode = 0o644
    tmp = remote_path + ".uploading"
    with sftp.open(tmp, "wb") as fh:
        fh.write(lf_bytes(local_path))
    sftp.chmod(tmp, mode)
    sftp.posix_rename(tmp, remote_path)


def confirm(question: str) -> bool:
    try:
        return input(f"{question} [y/N] ").strip().lower() in {"y", "yes"}
    except EOFError:
        return False


def main() -> int:
    from sync_from_server import connect, read_env  # needs paramiko

    env = read_env(PROJECT_ROOT / ".env")
    p = argparse.ArgumentParser(description="Upload changed code files to the server.")
    p.add_argument("--host", default=env.get("SYNC_HOST"))
    p.add_argument("--port", type=int, default=int(env.get("SYNC_PORT") or 22))
    p.add_argument("--user", default=env.get("SYNC_USER") or "root")
    p.add_argument("--key-file", default=env.get("SYNC_KEY_FILE") or None)
    p.add_argument("--remote-root", default=env.get("SYNC_REMOTE_ROOT") or REMOTE_ROOT)
    p.add_argument("--dry-run", action="store_true", help="show what would be uploaded, change nothing")
    p.add_argument("--yes", action="store_true", help="do not ask before uploading")
    p.add_argument("--force", action="store_true", help="allow uploading during market hours")
    p.add_argument("--allow-dirty", action="store_true", help="allow uncommitted changes to deployed files")
    p.add_argument("--restart-flask", action="store_true", help="restart the dashboard service after uploading")
    p.add_argument("--flask-service", default=env.get("SYNC_FLASK_SERVICE") or "",
                   help="systemd service running app.py (default: SYNC_FLASK_SERVICE, else detected)")
    p.add_argument("--accept-new-host", action="store_true",
                   help="trust and save the server's host key if it is not in known_hosts")
    args = p.parse_args()

    # 1. The manifest must describe the files on this PC.
    manifest_path = deploy_check.manifest_write_path()
    if not manifest_path.exists():
        sys.exit("MANIFEST.json not found. Run: venv\\Scripts\\python scripts\\make_manifest.py")
    result, app = deploy_check.check(), deploy_check.check_app()
    if not (result.ok and app.ok):
        print("MANIFEST.json does not match the files on this PC:")
        for line in result.problems() + app.problems():
            print(f"  - {line}")
        sys.exit("Run make_manifest.py again, then retry.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    version = str(manifest.get("version") or "")
    local = deployed_files(manifest)
    local["MANIFEST.json"] = deploy_check.fingerprint(manifest_path)
    print(f"Local version: {version}  ({len(local) - 1} deployed files)")

    dirty = git_dirty_deployed(sorted(set(local) - {"MANIFEST.json"}))
    if dirty and not args.allow_dirty:
        print("Uncommitted changes to deployed files:")
        for rel in dirty:
            print(f"  {rel}")
        sys.exit("Commit them (then run make_manifest.py), or pass --allow-dirty.")

    now = datetime.now(IST)
    if in_market_hours(now) and not args.dry_run and not args.force:
        sys.exit(f"It is {now:%a %H:%M} IST (market hours). Upload after 15:35, or pass --force.")

    # 2. Compare with the server.
    host = args.host or input("Server host/IP: ").strip()
    if not host:
        sys.exit("No server host given (use --host or SYNC_HOST in .env).")
    client = connect(host, args.port, args.user, args.key_file, env.get("SYNC_PASSWORD") or None,
                     args.accept_new_host)
    try:
        python = remote_python(client, args.remote_root)
        remote = remote_fingerprints(client, python, args.remote_root, sorted(local))
        new, changed = plan_uploads(local, remote)
        content = [rel for rel in new + changed if rel != "MANIFEST.json"]
        print(f"Server: {host}:{args.remote_root}")
        if not content and "MANIFEST.json" not in new + changed:
            print("Server already matches this version. Nothing to upload.")
            return 0
        for rel in new:
            print(f"  new     {rel}")
        for rel in changed:
            print(f"  changed {rel}")

        strategies = running_strategies(client)
        if strategies:
            print("\nWARNING: strategy processes are running on the server (they keep the code they started with):")
            for line in strategies:
                print(f"  {line[:150]}")
        flask_restart = restart_needed(content)
        if flask_restart:
            print("\nDashboard files changed: Flask needs a restart"
                  + (" (--restart-flask will do it)." if args.restart_flask else " (add --restart-flask, or restart it yourself)."))

        if args.dry_run:
            print("\nDry run: nothing uploaded.")
            return 0
        if not args.yes and not confirm(f"\nUpload {len(new) + len(changed)} file(s)?"):
            print("Cancelled. Nothing uploaded.")
            return 1

        # 3. Back up the files being replaced, then upload (manifest last).
        stamp = now.strftime("%Y%m%d_%H%M%S")
        backup_dir = posixpath.join(args.remote_root, "backup", f"deploy_{stamp}")
        if changed:
            cmds = [f"mkdir -p {shlex.quote(backup_dir)}"]
            for rel in changed:
                target = posixpath.join(backup_dir, rel)
                cmds.append(f"mkdir -p {shlex.quote(posixpath.dirname(target))} && "
                            f"cp -p {shlex.quote(posixpath.join(args.remote_root, rel))} {shlex.quote(target)}")
            code, out, err = run_remote(client, " && ".join(cmds))
            if code != 0:
                sys.exit(f"Backup failed, nothing uploaded:\n{err or out}")
            print(f"Backed up {len(changed)} file(s) to {backup_dir}")

        sftp = client.open_sftp()
        try:
            ordered = [rel for rel in new + changed if rel != "MANIFEST.json"]
            ordered += [rel for rel in new + changed if rel == "MANIFEST.json"]
            for rel in ordered:
                upload_file(sftp, PROJECT_ROOT / Path(*rel.split("/")), posixpath.join(args.remote_root, rel))
                print(f"  uploaded {rel}")
        finally:
            sftp.close()

        # 4. Verify.
        after = remote_fingerprints(client, python, args.remote_root, sorted(local))
        bad = [rel for rel in sorted(local) if after.get(rel) != local[rel]]
        if bad:
            print("\nPROBLEM: these files do not match after upload:")
            for rel in bad:
                print(f"  {rel}")
            return 2
        print(f"\nVerified: the server matches {version} ({len(local)} files).")

        # 5. Flask restart.
        if flask_restart and args.restart_flask:
            service = args.flask_service or find_flask_service(client)
            if not service:
                print("Could not find the dashboard service. Restart it yourself, or set SYNC_FLASK_SERVICE in .env.")
                return 0
            if in_market_hours(datetime.now(IST)) and not args.force:
                print(f"Market hours: not restarting {service}. Restart it after 15:35.")
                return 0
            if not args.yes and not args.flask_service and not confirm(f"Restart service '{service}'?"):
                print(f"Not restarted. Run on the server: systemctl restart {service}")
                return 0
            code, out, err = run_remote(client, f"systemctl restart {shlex.quote(service)} && sleep 2 && "
                                                f"systemctl is-active {shlex.quote(service)}")
            state = (out or err).strip().splitlines()[-1] if (out or err).strip() else "unknown"
            print(f"Restarted {service}: {state}")
            if code != 0 or state != "active":
                print(f"Check it on the server: systemctl status {service}")
                return 2
        elif flask_restart:
            print("Remember to restart Flask (outside market hours).")
        if any(rel.startswith("scripts/") and rel != "scripts/editable_config.json" for rel in content):
            print("Strategy files changed: sessions started from now on use the new code.")
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
