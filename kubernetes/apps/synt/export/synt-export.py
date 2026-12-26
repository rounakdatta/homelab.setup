#!/usr/bin/env python3
"""Send agentfest's Claude Code sessions to synt, picking up where it left off.

Every session transcript (<project>/<session>.jsonl under ~/.claude/projects)
that is new, or has changed since it was last sent, is uploaded to synt's
import API, one file at a time. With --subagents, so is every subagent's
(<project>/<session>/subagents/[workflows/<run>/]agent-<id>.jsonl), which a
synt that reads them archives as a conversation of its own; without it they
are left out, as older synt versions leave them out. synt updates a
conversation in place and leaves an unchanged one alone, so sending one twice
adds nothing.

What has been sent is kept in a state file (path -> size and mtime). A file
whose upload failed is not recorded, so the next run sends it again; losing the
state file only makes the next run send everything once more.

Gentle with the node it shares: waits until the 5-minute load is below
--max-load and --min-mem-pct of memory is available before it starts (and
pauses between files whenever that stops being true), sends one file at a time,
and stops starting new uploads after --deadline seconds. One run at a time: a
second one waits for the lock, then sends whatever is still left.

A synt with a login wants a key: SYNT_IMPORT_KEY (its password works too).

Logs counts and durations only, never paths, ids, titles or content.

Exit codes: 0 done; 1 some files failed; 3 out of time (the rest is sent next
run); 75 the node stayed busy, or another run kept the lock.
"""

import argparse
import errno
import fcntl
import http.client
import json
import os
import sys
import time
import urllib.parse
import uuid

MAX_UPLOAD = 1000 << 20  # synt refuses request bodies over 1 GiB
NOT_A_SESSION = "no Claude Code sessions found"
KEPT_OLDER = "Kept the archived"
INDEX_ERROR = ("Failed to index", "Failed to unindex")


def log(msg):
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} synt-export: {msg}", flush=True)


def session_files(root, subagents):
    """Relative paths of the transcripts synt imports, as its zip import picks them."""
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root)
        parts = [] if rel_dir == "." else rel_dir.split(os.sep)
        in_subagents = "subagents" in parts
        keep = []
        for d in dirnames:
            if d == "__MACOSX" or (d == "subagents" and not subagents):
                continue
            if d == "workflows" and not in_subagents:
                continue  # a workflow's scripts and state, not transcripts
            keep.append(d)
        dirnames[:] = keep
        for name in filenames:
            if not name.endswith(".jsonl") or name.startswith("._"):
                continue
            if in_subagents and not name.startswith("agent-"):
                continue  # a workflow's journal, not a transcript
            yield name if rel_dir == "." else os.path.join(rel_dir, name)


def node_state():
    with open("/proc/loadavg") as f:
        load5 = float(f.read().split()[1])
    mem = {}
    with open("/proc/meminfo") as f:
        for line in f:
            key, value = line.split(":", 1)
            mem[key] = int(value.split()[0])
    return load5, 100.0 * mem["MemAvailable"] / mem["MemTotal"]


def wait_calm(args, budget, quiet=False):
    """Wait until the node is calm; return the seconds waited, or None if it never was."""
    waited = 0.0
    while True:
        load5, mem_pct = node_state()
        if load5 < args.max_load and mem_pct >= args.min_mem_pct:
            return waited
        if waited >= budget:
            log(f"node still busy after {waited:.0f}s (load5 {load5:.2f}, mem available {mem_pct:.0f}%)")
            return None
        if not quiet and waited == 0:
            log(f"waiting for a calm node (load5 {load5:.2f}, mem available {mem_pct:.0f}%)")
        time.sleep(30)
        waited += 30


def load_state(path):
    try:
        with open(path) as f:
            state = json.load(f)
        if state.get("version") == 1 and isinstance(state.get("files"), dict):
            return state
        log("state file has an unknown shape: sending everything")
    except FileNotFoundError:
        log("no state file yet: sending everything")
    except (OSError, ValueError):
        log("state file unreadable: sending everything")
    return {"version": 1, "files": {}}


def save_state(path, state):
    tmp = f"{path}.tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, separators=(",", ":"))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def record_run(state_dir, summary):
    """Keep each run's summary line (counts only) beside the state: runs.log."""
    path = os.path.join(state_dir, "runs.log")
    try:
        with open(path) as f:
            lines = f.readlines()[-199:]
    except FileNotFoundError:
        lines = []
    lines.append(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {summary}\n")
    with open(f"{path}.tmp", "w") as f:
        f.writelines(lines)
    os.replace(f"{path}.tmp", path)


def upload(url, path, timeout):
    """POST one transcript to /api/import, streamed. Returns (stat, http status, body)."""
    u = urllib.parse.urlsplit(url)
    boundary = uuid.uuid4().hex
    name = os.path.basename(path).replace('"', "_").replace("\r", "_").replace("\n", "_")
    head = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="provider"\r\n\r\n'
        "claude-code\r\n"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{name}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
    try:
        with open(path, "rb") as f:
            st = os.fstat(f.fileno())
            # Exactly the bytes there now: a session still being written is
            # sent as it stands (synt skips a torn last line) and sent again
            # next run, since its size and mtime will have moved on.
            size = st.st_size
            if size > MAX_UPLOAD:
                return st, 413, b""
            conn.putrequest("POST", u.path.rstrip("/") + "/api/import")
            conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
            conn.putheader("Content-Length", str(len(head) + size + len(tail)))
            if key := os.environ.get("SYNT_IMPORT_KEY"):
                conn.putheader("Authorization", f"Bearer {key}")
            conn.endheaders()
            conn.send(head)
            left = size
            while left > 0:
                chunk = f.read(min(1 << 20, left))
                if not chunk:
                    raise OSError("file shrank while it was being sent")
                conn.send(chunk)
                left -= len(chunk)
            conn.send(tail)
        resp = conn.getresponse()
        return st, resp.status, resp.read()
    finally:
        conn.close()


def acquire_lock(path, budget):
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    waited = 0
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError as e:
            if e.errno not in (errno.EAGAIN, errno.EACCES):
                raise
        if waited == 0:
            log("another export is running: waiting for it")
        if waited >= budget:
            os.close(fd)
            return None
        time.sleep(10)
        waited += 10


def main():
    home = os.path.expanduser("~")
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--root", default=os.path.join(home, ".claude/projects"))
    p.add_argument("--state", default=os.path.join(home, ".local/state/synt-export/state.json"))
    p.add_argument("--url", default=os.environ.get("SYNT_URL", "http://synt.apps.svc.cluster.local:8080"))
    p.add_argument("--full", action="store_true", help="send every session, whatever the state says")
    p.add_argument("--subagents", action="store_true",
                   help="send subagents' transcripts too (synt must read them: it archives them on its own)")
    p.add_argument("--dry-run", action="store_true", help="count what would be sent, send nothing")
    p.add_argument("--deadline", type=int, default=2400, help="seconds after which no new upload starts")
    p.add_argument("--max-load", type=float, default=4.0)
    p.add_argument("--min-mem-pct", type=float, default=25.0)
    p.add_argument("--calm-wait", type=int, default=1800, help="seconds to wait for a calm node at the start")
    p.add_argument("--lock-wait", type=int, default=1200)
    p.add_argument("--timeout", type=int, default=900, help="seconds one upload may take")
    args = p.parse_args()

    os.umask(0o077)
    started = time.monotonic()
    state_dir = os.path.dirname(args.state)
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    lock_fd = acquire_lock(os.path.join(state_dir, "lock"), args.lock_wait)
    if lock_fd is None:
        log(f"another export kept the lock for {args.lock_wait}s: giving up")
        return 75

    state = load_state(args.state)
    sent_before = state["files"]
    files = sorted(session_files(args.root, args.subagents))
    present = set(files)
    candidates = []
    for rel in files:
        try:
            st = os.stat(os.path.join(args.root, rel))
        except FileNotFoundError:
            continue
        if args.full or sent_before.get(rel) != [st.st_size, st.st_mtime_ns]:
            candidates.append((st.st_mtime_ns, rel, st.st_size))
    candidates.sort()  # oldest first
    total_bytes = sum(c[2] for c in candidates)
    log(f"{len(files)} sessions, {len(candidates)} to send ({total_bytes / 1e6:.0f} MB)")
    if args.dry_run or not candidates:
        summary = (f"dry run, nothing sent" if args.dry_run else "nothing to send") + \
            f"; took {time.monotonic() - started:.0f}s"
        if not args.dry_run:
            state["files"] = {k: v for k, v in sent_before.items() if k in present}
            state["last_complete"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            save_state(args.state, state)
            record_run(state_dir, summary)
        log(summary)
        return 0

    paused = wait_calm(args, args.calm_wait)
    if paused is None:
        return 75

    c = dict(sent=0, bytes=0, new=0, updated=0, unchanged=0, not_session=0, kept_older=0,
             index_warn=0, failed=0, msgs_in=0, msgs_out=0)
    files_state = {k: v for k, v in sent_before.items() if k in present}
    left = 0
    for i, (_, rel, _) in enumerate(candidates):
        if time.monotonic() - started > args.deadline:
            left = len(candidates) - i
            break
        load5, mem_pct = node_state()
        if load5 >= args.max_load or mem_pct < args.min_mem_pct:
            budget = args.deadline - (time.monotonic() - started)
            waited = wait_calm(args, max(budget, 0), quiet=True)
            if waited is None:
                left = len(candidates) - i
                break
            paused += waited
        path = os.path.join(args.root, rel)
        try:
            st, status, body = upload(args.url, path, args.timeout)
        except FileNotFoundError:
            continue  # deleted since the walk
        except (OSError, http.client.HTTPException) as e:
            c["failed"] += 1
            log(f"upload failed: {type(e).__name__}")
            continue
        c["sent"] += 1
        c["bytes"] += st.st_size
        if status == 200:
            try:
                res = json.loads(body)
            except ValueError:
                c["failed"] += 1
                log("upload failed: synt answered 200 with no JSON")
                continue
            c["new"] += res.get("conversations_imported", 0)
            c["updated"] += res.get("conversations_updated", 0)
            c["unchanged"] += res.get("conversations_unchanged", 0)
            c["msgs_in"] += res.get("messages_imported", 0)
            c["msgs_out"] += res.get("messages_removed", 0)
            hard = 0
            for err in res.get("errors") or []:
                # The texts carry conversation titles: classified, never printed.
                if err.startswith(KEPT_OLDER):
                    c["kept_older"] += 1
                elif err.startswith(INDEX_ERROR):
                    c["index_warn"] += 1  # saved; synt's 5-minute reindex retries it
                else:
                    hard += 1
            if hard:
                c["failed"] += 1
                log(f"upload failed: synt reported {hard} error(s)")
                continue
        elif status == 400 and NOT_A_SESSION.encode() in body:
            c["not_session"] += 1  # empty, or nothing Claude Code wrote
        else:
            c["failed"] += 1
            log(f"upload failed: HTTP {status}")
            continue
        files_state[rel] = [st.st_size, st.st_mtime_ns]
        if c["sent"] % 25 == 0:
            state["files"] = files_state
            save_state(args.state, state)
            log(f"progress: {c['sent']}/{len(candidates)} sent, {c['bytes'] / 1e6:.0f} MB, "
                f"{time.monotonic() - started:.0f}s")

    state["files"] = files_state
    if not left and not c["failed"]:
        state["last_complete"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    save_state(args.state, state)
    took = time.monotonic() - started
    summary = (f"sent {c['sent']} of {len(candidates)} ({c['bytes'] / 1e6:.0f} MB): "
               f"{c['new']} new, {c['updated']} updated, {c['unchanged']} unchanged, "
               f"{c['not_session']} not sessions, {c['kept_older']} older than synt's copy; "
               f"messages +{c['msgs_in']} -{c['msgs_out']}; "
               f"{c['index_warn']} index warnings, {c['failed']} failed, {left} left; "
               f"paused {paused:.0f}s, took {took:.0f}s")
    log(summary)
    record_run(state_dir, summary)
    if left:
        return 3
    return 1 if c["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
