#!/usr/bin/env python3
"""Clear what agents leave behind on agentfest, so it cannot fill kanmani's disk.

cronjob.yaml, beside this file, runs it every six hours. It is given two folders
of agentfest's home, ~/.cache and ~/.npm, and clears three things in them:

  go       Go build cache files unused for 2 days. Go renews a file's date when
           it uses it, so a running build keeps everything it needs.
  npm      npm's download cache, whole, once it passes 3 GB and npm has been
           quiet for 30 minutes. npm fetches again whatever it next needs.
  scratch  anything directly in ~/.cache/scratch that nothing has written to for
           7 days, or 30 if there is a git checkout in it. Agents put throwaway
           files there. Nothing else is ever cleared for being old.

Agents work while it runs. So a file's date is read just before that file would
go, never earlier, and a scratch folder is hidden and looked at again first: if
someone has come back to it, they get it back whole. Links are never followed.
etcd writes to this same disk, so it waits while the disk is busy. What it did is
in ~/.cache/agentfest-tidy.log. --dry-run only counts.
"""
import argparse, os, re, shutil, stat, sys, time
from contextlib import suppress

DAY = 86400
GO_FILE = re.compile(r"/[0-9a-f]{2}/[0-9a-f]{64}-[ad]")  # below ~/.cache/go-build
DELETING = ".deleting-"  # goes before the name of a scratch folder that is on its way out


class Tidy:
    def __init__(self, home, dry_run=False, now=None, busy_above=25):
        self.home, self.dry_run, self.now = home, dry_run, now or time.time()
        self.busy_above = busy_above
        self.freed = self.deleted = self.failed = 0

    def say(self, line):
        line = f"{time.strftime('%Y-%m-%d %H:%M')} {line}"
        print(line, flush=True)
        if not self.dry_run:
            with suppress(OSError):  # a full disk must not stop it from making room
                with open(f"{self.home}/.cache/agentfest-tidy.log", "a") as f:
                    f.write(line + "\n")

    # -- deleting ---------------------------------------------------------------
    def _wait_for_disk(self):
        waited = 0
        while self._pressure() > self.busy_above:
            if waited >= 900:
                raise SystemExit("the disk stayed busy for 15 minutes")
            time.sleep(5)
            waited += 5

    @staticmethod
    def _pressure():
        try:
            with open("/proc/pressure/io") as f:
                return float(f.readline().split("avg10=")[1].split()[0])
        except OSError:
            return 0.0

    def _remove(self, path, st):
        """Delete one file or link (never what a link points to)."""
        if not self.dry_run:
            try:
                os.unlink(path)
            except FileNotFoundError:
                return
            except OSError:
                self.failed += 1
                return
        self.deleted += 1
        if st.st_nlink == 1:
            self.freed += st.st_blocks * 512
        if not self.dry_run and self.deleted % 200 == 0:
            time.sleep(0.05)
            self._wait_for_disk()

    def _remove_tree(self, path, before=None):
        """Delete a folder. With `before`, files written since then stay, and so
        do the folders that hold them: a program was still at work in it."""
        if not self.dry_run and not os.access(path, os.R_OK | os.W_OK | os.X_OK):
            with suppress(OSError):
                os.chmod(path, 0o700)  # Go modules and copies from /nix/store are read-only
        for p, st in self._entries(path):
            if stat.S_ISDIR(st.st_mode):
                self._remove_tree(p, before)
            elif before is None or min(st.st_mtime, st.st_ctime) < before:  # our own deleting renews ctimes
                self._remove(p, st)
        if not self.dry_run:
            with suppress(OSError):  # not empty: something in it stays
                os.rmdir(path)

    def _rename(self, path, to):
        """Rename a folder unless that name is taken. Returns the name it now has."""
        if not self.dry_run and not os.path.lexists(to):
            with suppress(OSError):
                os.rename(path, to)
                return to
        return path

    @staticmethod
    def _entries(path):
        """The paths in a folder, each with its lstat. That is read only when its
        turn comes: by then an agent may have written to it, or deleted it."""
        names = []
        with suppress(OSError):
            names = os.listdir(path)
        for name in names:
            p = os.path.join(path, name)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            yield p, st

    def _files(self, path, dirs=False):
        for p, st in self._entries(path):
            folder = stat.S_ISDIR(st.st_mode)
            if dirs or not folder:
                yield p, st
            if folder:
                yield from self._files(p, dirs)

    @staticmethod
    def _written(st, loose=False):
        """When it was last written, or put here. Not its mtime: what is moved or
        unpacked into place keeps an old one, but nothing can backdate a ctime.
        Except that a file with several names (uv, pnpm and git clones make them)
        gets a new ctime whenever one of those names is added or deleted. In a
        folder its mtime will do, as the folder's own ctime says when it arrived.
        A loose file has no such folder, so its ctime counts all the same."""
        several = st.st_nlink > 1 and not stat.S_ISDIR(st.st_mode) and not loose
        return min(st.st_mtime, st.st_ctime) if several else st.st_ctime

    def _real_dir(self, *parts):
        """The folder, or None if it is missing or is itself a link."""
        p = os.path.join(self.home, *parts)
        return p if os.path.isdir(p) and not os.path.islink(p) else None

    # -- the three rules ----------------------------------------------------------
    def go(self, days=2):
        root = self._real_dir(".cache", "go-build")
        for p, st in self._files(root) if root else []:
            if GO_FILE.fullmatch(p, len(root)) and st.st_mtime < self.now - days * DAY:
                self._remove(p, st)

    def npm(self, max_bytes=3e9, quiet=1800):
        npm = self._real_dir(".npm")
        if not npm:
            return
        for p, st in self._entries(npm):  # left by a run that was cut short
            if os.path.basename(p).startswith("_cacache.old-") and stat.S_ISDIR(st.st_mode):
                self._remove_tree(p)
        root = self._real_dir(".npm", "_cacache")
        if not root:
            return
        size = sum(st.st_blocks * 512 for _, st in self._files(root))
        busy = [os.lstat(p).st_mtime for p in (root, root + "/tmp") if os.path.isdir(p)]
        if size <= max_bytes or max(busy) > self.now - quiet:
            return
        # Renamed first, so that npm finds an empty cache, never half of one.
        self._remove_tree(self._rename(root, f"{npm}/_cacache.old-{int(self.now)}"))

    def scratch(self, days=7, git_days=30):
        root, before = self._real_dir(".cache", "scratch"), self.now - days * DAY
        if not root:
            return
        # Hide what is idle: under another name, nobody can come back to it. Then
        # look again, as someone may have done so while we were looking.
        for p, st in self._entries(root):
            name = os.path.basename(p)
            if not stat.S_ISDIR(st.st_mode) or name.startswith(DELETING):
                continue
            last = self._idle_since(p, self._written(st), days, git_days)
            if not last:
                continue
            hidden = self._rename(p, f"{root}/{DELETING}{name}")
            if not self._idle_since(hidden, last, days, days):
                self._give_back(hidden, p)
                continue
            self.say(f"scratch: {name!r}, last written {time.strftime('%d %b', time.localtime(last))}")
            if hidden == p:  # a dry run, or that name is taken or too long
                self._remove_tree(p, before)
        # Delete loose files, and what is hidden: just now, or by a run that was
        # stopped. If a program in there still writes, what it wrote is given back.
        for p, st in self._entries(root):
            name = os.path.basename(p)
            if not stat.S_ISDIR(st.st_mode):
                if self._written(st, loose=True) < before:
                    self._remove(p, st)
            elif name.startswith(DELETING):
                self._remove_tree(p, before)
                self._give_back(p, f"{root}/{name.removeprefix(DELETING)}")

    def _give_back(self, hidden, name):
        """Its own name again, or with -old if someone has started a new one."""
        if self._rename(hidden, name) != name:
            self._rename(hidden, f"{name}-old")

    def _idle_since(self, path, last, days, git_days):
        """When a folder was last written to, or None if that is within `days`
        (`git_days` if there is a git checkout in it). `last`: its own date."""
        git = path.endswith("/.git")
        for p, st in self._files(path, dirs=True):
            last = max(last, self._written(st))
            if last >= self.now - days * DAY:
                return None  # in use, so no need to read the rest
            git = git or p.endswith("/.git")
        return last if last < self.now - (git_days if git else days) * DAY else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    cache = os.path.join(a.home, ".cache")
    if not os.path.isdir(cache):
        sys.exit(f"no {cache}: is the volume mounted?")
    t, parts = Tidy(a.home, a.dry_run), []
    try:
        for rule in (t.go, t.npm, t.scratch):
            before = t.freed
            rule()
            parts.append(f"{rule.__name__} {(t.freed - before) / 1e9:.1f}")
    except BaseException as why:
        parts.append(f"stopped by {why!r}")
        raise
    finally:
        if t.failed:
            parts.append(f"{t.failed} could not be deleted")
        t.say(f"{'would free' if a.dry_run else 'freed'} {t.freed / 1e9:.1f} GB ({', '.join(parts)}); "
              f"{shutil.disk_usage(cache).free / 1e9:.0f} GB free")


if __name__ == "__main__":
    main()
