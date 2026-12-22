"""A mail server whose processes are run by supervisord, with its seed kept as one tar archive.

The service runs next to the mail processes (started by supervisord, without a command of its own). A reset
stops the mail processes, replaces the data directories by the archive's and starts them again.

Settings: DUPLEXCUA_SERVICE_SEED_ARCHIVE (the tar archive), DUPLEXCUA_SERVICE_SEED_STAGE (a directory with one
symbolic link per archive member to its data directory), DUPLEXCUA_SERVICE_SEED_DIRS (member=/path, as for
every image), DUPLEXCUA_SERVICE_MAIL_PROGRAMS (supervisord programs, default "postfix,dovecot"),
DUPLEXCUA_SERVICE_MAIL_FIRST_START (member=/file: restore that member when the file is missing at start, for a
directory that is a shared volume).
"""
import hashlib
import os
import shutil
import socket
import subprocess
import time

from hooks.http_ready import listening

ARCHIVE = os.environ.get("DUPLEXCUA_SERVICE_SEED_ARCHIVE", "/opt/duplexcua/seed.tar")
STAGE = os.environ.get("DUPLEXCUA_SERVICE_SEED_STAGE", "/opt/duplexcua/stage")
PROGRAMS = [p for p in os.environ.get("DUPLEXCUA_SERVICE_MAIL_PROGRAMS", "postfix,dovecot").split(",") if p]
FIRST_START = os.environ.get("DUPLEXCUA_SERVICE_MAIL_FIRST_START", "")
SMTP_PORT, IMAP_PORT, SIEVE_PORT = 25, 143, 4190
READY_TIMEOUT = 90
_seed = []


def ready(service):
    """SMTP and ManageSieve listen and IMAP greets."""
    if not (listening(SMTP_PORT) and listening(SIEVE_PORT)):
        return False
    try:
        with socket.create_connection(("127.0.0.1", IMAP_PORT), timeout=3) as s:
            return s.recv(64).startswith(b"* OK")
    except OSError:
        return False


def restore(service, names):
    for name in names:
        path = service.dirs[name]
        os.makedirs(path, exist_ok=True)
        for entry in os.listdir(path):
            full = os.path.join(path, entry)
            shutil.rmtree(full) if os.path.isdir(full) and not os.path.islink(full) else os.unlink(full)
    subprocess.run(["tar", "--warning=no-timestamp", "--keep-directory-symlink", "-xpf", ARCHIVE, "-C", STAGE,
                    *names], check=True)


def reset(service, params):
    began = time.monotonic()
    subprocess.run(["supervisorctl", "stop", *PROGRAMS], check=True, stdout=subprocess.DEVNULL)
    restore(service, list(service.dirs))
    subprocess.run(["supervisorctl", "start", *PROGRAMS], check=True, stdout=subprocess.DEVNULL)
    while not ready(service):
        if time.monotonic() - began > READY_TIMEOUT:
            raise TimeoutError("mail services not ready after %d s" % READY_TIMEOUT)
        time.sleep(0.2)


def boot(service):
    if FIRST_START:
        name, marker = FIRST_START.split("=", 1)
        if not os.path.exists(marker):
            restore(service, [name])


def seed(service):
    if not _seed:
        digest = hashlib.sha256()
        with open(ARCHIVE, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                digest.update(block)
        _seed.append(digest.hexdigest())
    return _seed[0]
