"""Music inventory and bounded readiness checks."""

import json, subprocess, time

MUSIC_READ = r"""const a=Application('Music'); if(!a.running())throw Error('Music not running');
const phase=PHASE;
let output;
if(phase==='tracks'){
  const lib=a.libraryPlaylists()[0];if(!lib)throw Error('No library');
  const ts=lib.fileTracks();if(ts.length!==lib.tracks().length || ts.length>100)throw Error('Nonlocal or excessive library');
  output={tracks:ts.map(t=>({id:t.persistentID(),title:t.name(),artist:t.artist(),location:String(t.location()),duration:t.duration()}))};
}else if(phase==='playlists'){
  const ps=a.userPlaylists().filter(p=>String(p.specialKind())==='none');
  if(ps.length>100)throw Error('Excessive playlists');
  output={playlists:ps.map(p=>({id:p.persistentID(),name:p.name(),members:p.tracks().map(t=>t.persistentID()),smart:p.smart()}))};
}else throw Error('Invalid Music phase');
JSON.stringify(output);"""


def automation_preflight(bundle):
    """Check the existing Apple Events grant without displaying a TCC prompt."""
    import ctypes

    class AEDesc(ctypes.Structure):
        _pack_ = 2
        _fields_ = [("descriptorType", ctypes.c_uint32), ("dataHandle", ctypes.c_void_p)]

    lib = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
    lib.AECreateDesc.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_long, ctypes.POINTER(AEDesc)]
    lib.AECreateDesc.restype = ctypes.c_int16
    lib.AEDisposeDesc.argtypes = [ctypes.POINTER(AEDesc)]
    lib.AEDeterminePermissionToAutomateTarget.argtypes = [
        ctypes.POINTER(AEDesc),
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_bool,
    ]
    lib.AEDeterminePermissionToAutomateTarget.restype = ctypes.c_int32
    desc = AEDesc()
    data = bundle.encode()
    buf = ctypes.create_string_buffer(data)
    status = lib.AECreateDesc(int.from_bytes(b"bund", "big"), buf, len(data), ctypes.byref(desc))
    if status:
        raise PermissionError("AE descriptor status=" + str(status))
    try:
        wildcard = int.from_bytes(b"****", "big")
        status = lib.AEDeterminePermissionToAutomateTarget(ctypes.byref(desc), wildcard, wildcard, False)
        if status:
            raise PermissionError(
                "Automation unavailable, status=" + str(status) + "; no permission requested"
            )
    finally:
        lib.AEDisposeDesc(ctypes.byref(desc))


MUSIC_DIAGNOSTICS = {}
MUSIC_AX_EXIT_GRACE = 1.0


def music_prepare_ui(diag, *, deadline):
    """Reject late results and allow a short cleanup grace for Escape key-up."""
    import sys

    if time.monotonic() >= deadline:
        raise TimeoutError("Music AX preflight budget exhausted")
    worker = subprocess.Popen(
        [sys.executable, "-I", "-B", sys.argv[0], "--worker", "guest.inspection.music_ax", str(deadline)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        out, err = worker.communicate(timeout=max(0, deadline - time.monotonic()))
    except BaseException as exc:
        # Give an in-flight Escape time to release, but reap even a stuck
        # native dispatch before returning control to the collector.
        worker.terminate()
        try:
            worker.wait(timeout=MUSIC_AX_EXIT_GRACE)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait()
        finally:
            worker.stdout.close()
            worker.stderr.close()
        if not isinstance(exc, subprocess.TimeoutExpired):
            raise
        raise TimeoutError("Music AX preflight budget exhausted") from None
    if time.monotonic() >= deadline:
        raise TimeoutError("Music AX preflight budget exhausted")
    if worker.returncode:
        raise RuntimeError(
            f"Music AX worker exited {worker.returncode}: " + err.decode(errors="replace")[-2000:]
        )
    result = json.loads(out)
    diag.update(result["diagnostics"])
    # Keep the original driver message intact for the collection classifier.
    if "error" in result:
        raise RuntimeError(result["error"])


def music_read():
    global MUSIC_DIAGNOSTICS
    MUSIC_DIAGNOSTICS = {"phases": []}
    # Batch 3 has a 120s guest timeout. Batches 5/7 read twice in 240s.
    deadline = time.monotonic() + 90
    automation_preflight("com.apple.Music")
    first_limit, retry_limit, backoff, ax_limit = 20, 40, 1, 12

    def prepare(diag, reserve):
        now = time.monotonic()
        stop = min(now + ax_limit, deadline - reserve)
        if stop <= now:
            raise TimeoutError("Music AX preflight budget exhausted")
        music_prepare_ui(diag, deadline=stop)
        if time.monotonic() >= stop:
            raise TimeoutError("Music AX preflight budget exhausted")

    # Leave room for one complete timeout, backoff, second inventory and retry.
    prepare(MUSIC_DIAGNOSTICS, first_limit + backoff + ax_limit + retry_limit)
    parts = {}
    for phase in ("tracks", "playlists"):
        script = MUSIC_READ.replace("PHASE", json.dumps(phase))
        for attempt, limit in enumerate((first_limit, retry_limit)):
            if attempt:
                if deadline - time.monotonic() <= backoff + first_limit:
                    raise RuntimeError("Music Apple Events " + phase + " timed out without retry budget")
                time.sleep(backoff)
                preflight = {}
                MUSIC_DIAGNOSTICS["phases"][-1]["retry_preflight"] = preflight
                # A late playlist retry may have less than 40s. Keep at least 20.
                try:
                    prepare(preflight, first_limit)
                except Exception as exc:
                    # Keep the unresolved timeout visible to the pure-AX classifier.
                    raise RuntimeError(
                        "Music Apple Events " + phase + " timed out and retry preflight failed"
                    ) from exc
            started = time.monotonic()
            timeout = min(limit, deadline - started)
            if timeout <= 0:
                raise RuntimeError("Music Apple Events read budget exhausted: " + phase)
            try:
                r = subprocess.run(
                    ["/usr/bin/osascript", "-l", "JavaScript", "-e", script],
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                )
            except subprocess.TimeoutExpired:
                MUSIC_DIAGNOSTICS["phases"].append(
                    {
                        "phase": phase,
                        "attempt": attempt + 1,
                        "elapsed_s": round(time.monotonic() - started, 3),
                        "outcome": "timeout",
                    }
                )
                if attempt == 0:
                    continue
                raise RuntimeError("Music Apple Events " + phase + " timed out twice (20s then up to 40s)")
            MUSIC_DIAGNOSTICS["phases"].append(
                {
                    "phase": phase,
                    "attempt": attempt + 1,
                    "elapsed_s": round(time.monotonic() - started, 3),
                    "outcome": "ok" if r.returncode == 0 else "error",
                }
            )
            if r.returncode:
                raise RuntimeError("Music Apple Events " + phase + ": " + r.stderr.strip())
            parts.update(json.loads(r.stdout))
            if time.monotonic() >= deadline:
                raise RuntimeError("Music Apple Events read budget exhausted: " + phase)
            break
    tracks = parts["tracks"]
    playlists = parts["playlists"]
    if len({t["id"] for t in tracks}) != len(tracks):
        raise ValueError("Duplicate Music track IDs")
    if len({p["id"] for p in playlists}) != len(playlists):
        raise ValueError("Duplicate Music playlist IDs")
    known = {t["id"] for t in tracks}
    if any(tid not in known for p in playlists for tid in p["members"]):
        raise ValueError("Music playlist member outside library")
    return dict(complete=True, tracks=tracks, playlists=playlists, collection_diagnostics=MUSIC_DIAGNOSTICS)


def music_setup_run(script):
    """Setup only. Retry readiness, never replay an uncertain library mutation.

    A launched process need not have a usable library/browser yet. Readiness is
    a guarded phase before all writes, with short Apple Event deadlines. Retry
    only its explicit transient error, never an ambiguous process timeout.
    Five attempts span up to 20s of retry scheduling even for fast errors.
    All attempts share the original 90s process budget; writes are never replayed.
    """
    import re

    probe = """try
with timeout of 2 seconds
tell application "Music"
activate
if (count of library playlists) < 1 then error "Library not ready" number -1712
get name of library playlist 1
if (count of browser windows) < 1 then error "Browser not ready" number -1712
end tell
end timeout
on error readinessMessage number readinessNumber
error ("MUSIC_READINESS: " & readinessMessage) number readinessNumber
end try
log "Music: ready"
"""
    bounded = probe + "with timeout of 15 seconds\n" + script + "\nend timeout"
    started = time.monotonic()
    for attempt in range(5):
        # Preserve the full first-call budget; later calls consume only the
        # remainder, including time already spent probing and sleeping.
        remaining = 90 if attempt == 0 else 90 - (time.monotonic() - started)
        if remaining <= 0:
            raise RuntimeError("Music readiness exhausted (90s total budget)")
        try:
            r = subprocess.run(
                ["/usr/bin/osascript", "-e", bounded], capture_output=True, text=True, timeout=remaining
            )
        except subprocess.TimeoutExpired as exc:
            receipt = exc.stderr or ""
            if isinstance(receipt, bytes):
                receipt = receipt.decode("utf-8", errors="replace")
            raise RuntimeError("Music setup timed out; mutation not retried; last phase: " + receipt) from exc
        if not r.returncode:
            return
        error = r.stderr.strip()
        # Only the pre-write handler emits this marker. Even an event timeout
        # during add/create/duplicate must fail, because it may have committed.
        if (
            "MUSIC_READINESS:" not in error
            or "Music: ready" in error
            or not re.search(r"\(-(1712|600|609)\)", error)
        ):
            raise RuntimeError("Music setup failed; mutation not retried: " + error)
        readiness_remaining = 20 - (time.monotonic() - started)
        if attempt == 4 or readiness_remaining <= 0:
            raise RuntimeError("Music readiness exhausted (5 attempts / 20s retry window): " + error)
        time.sleep(min(5, readiness_remaining))


def playlists(workspace, step):
    """Seed ordered playlists once. Never retry a mutation after an uncertain result."""
    from .setup import child

    def literal(value):
        if not isinstance(value, str) or not value or not value.isprintable() or "/" in value:
            raise ValueError("invalid fixture name")
        return json.dumps(value, ensure_ascii=False)

    automation_preflight("com.apple.Music")
    lines = ['tell application "Music"', "activate"]
    first = {}
    for name, titles in step["lists"].items():
        playlist = literal(name)
        if step.get("keep_prior"):
            prior = literal("Bench11 prior " + name)
            lines.extend(
                [
                    f"if exists user playlist {playlist} then",
                    f'if exists user playlist {prior} then error "Prior playlist collision"',
                    f"set name of user playlist {playlist} to {prior}",
                    "end if",
                ]
            )
        else:
            lines.append(f'if exists user playlist {playlist} then error "Fixture playlist collision"')
        lines.append("set p to make new user playlist with properties {name:" + playlist + "}")
        for title in titles:
            label = literal(title)
            if title in first:
                lines.append(f"duplicate track {label} of user playlist {first[title]} to p")
                continue
            first[title] = playlist
            source = child(workspace / (title + ".wav"), [workspace])
            if not source.is_file():
                raise ValueError("missing track fixture")
            lines.extend(
                [
                    "set prevCount to count of tracks of p",
                    "set ts to (add (POSIX file " + json.dumps(str(source)) + ")) as list",
                    'if (count of ts) is not 1 then error "Music import count mismatch"',
                    "duplicate item 1 of ts to p",
                    "repeat 20 times",
                    "delay 0.6",
                    "if (count of tracks of p) > prevCount then exit repeat",
                    "end repeat",
                    'if (count of tracks of p) is not (prevCount + 1) then error "Music import count mismatch"',
                    "set importedTrack to last track of p",
                    f'if name of importedTrack is not {label} then error "Music import identity mismatch"',
                ]
            )
            if title in step.get("artists", {}):
                artist = literal(step["artists"][title])
                lines.extend(
                    [
                        "repeat 5 times",
                        "try",
                        f"set artist of importedTrack to {artist}",
                        f"if artist of importedTrack is {artist} then exit repeat",
                        "end try",
                        "delay 0.8",
                        "end repeat",
                        f'if artist of importedTrack is not {artist} then error "Music artist update failed"',
                    ]
                )
    lines.extend(
        [
            "set view of front browser window to user playlist " + literal(next(iter(step["lists"]))),
            "end tell",
        ]
    )
    music_setup_run("\n".join(lines))
