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

Links are never followed. etcd writes to this same disk, so it deletes in small
batches and waits while the disk is busy. Each run adds a line to
~/.cache/agentfest-tidy.log. --dry-run only counts.
"""
import argparse, os, re, shutil, stat, sys, time

DAY = 86400
GO_FILE = re.compile(r"[0-9a-f]{64}-[ad]")
GO_DIR = re.compile(r"[0-9a-f]{2}")


class Tidy:
    def __init__(self, home, dry_run=False, now=None, busy_above=25):
        self.home, self.dry_run, self.now = home, dry_run, now or time.time()
        self.busy_above = busy_above
        self.freed = self.deleted = 0

    # -- deleting ---------------------------------------------------------------
    def _wait_for_disk(self):
        waited = 0
        while self._pressure() > self.busy_above:
            if waited >= 900:
                raise SystemExit("stopped: the disk stayed busy for 15 minutes")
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
        self.deleted += 1
        if st.st_nlink == 1:
            self.freed += st.st_blocks * 512
        if not self.dry_run and self.deleted % 200 == 0:
            time.sleep(0.05)
            self._wait_for_disk()

    def _remove_tree(self, path, before=None):
        """Delete a folder. With `before`, files written since then stay, and so
        do the folders that hold them: someone came back to it."""
        for e, st in self._entries(path):
            if stat.S_ISDIR(st.st_mode):
                self._remove_tree(e.path, before)
            elif before is None or self._written(st) < before:
                self._remove(e.path, st)
        if not self.dry_run:
            try:
                os.rmdir(path)
            except OSError:
                pass  # not empty: something in it is new, or was only just written

    @staticmethod
    def _entries(path):
        """What is in a folder now, each with its own lstat. Agents and Go delete
        files here too, so anything that vanishes meanwhile is left out."""
        found = []
        try:
            for e in os.scandir(path):
                try:
                    found.append((e, e.stat(follow_symlinks=False)))
                except FileNotFoundError:
                    pass
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            pass
        return found

    @staticmethod
    def _written(st):
        """When it was last written, or put here: a folder moved or unpacked into
        place keeps its old mtimes, but its ctime is the moment it arrived."""
        return max(st.st_mtime, st.st_ctime)

    def _real_dir(self, *parts):
        """The folder, or None if it is missing or is itself a link."""
        p = os.path.join(self.home, *parts)
        return p if os.path.isdir(p) and not os.path.islink(p) else None

    # -- the three rules ----------------------------------------------------------
    def go(self, days=2):
        root = self._real_dir(".cache", "go-build")
        for d, dst in self._entries(root) if root else []:
            if not (GO_DIR.fullmatch(d.name) and stat.S_ISDIR(dst.st_mode)):
                continue
            for f, st in self._entries(d.path):
                if stat.S_ISREG(st.st_mode) and GO_FILE.fullmatch(f.name) and st.st_mtime < self.now - days * DAY:
                    self._remove(f.path, st)

    def npm(self, max_bytes=3e9, quiet=1800):
        npm = self._real_dir(".npm")
        if not npm:
            return
        for e, st in self._entries(npm):  # left by a run that was cut short
            if e.name.startswith("_cacache.old-") and stat.S_ISDIR(st.st_mode):
                self._remove_tree(e.path)
        root = self._real_dir(".npm", "_cacache")
        if not root:
            return
        busy = [os.lstat(p).st_mtime for p in (root, root + "/tmp") if os.path.isdir(p)]
        size = sum(st.st_blocks * 512 for _, st in self._files(root))
        if size <= max_bytes or max(busy) > self.now - quiet:
            return
        old = f"{npm}/_cacache.old-{int(self.now)}"
        if self.dry_run:
            old = root
        else:
            os.rename(root, old)  # npm finds an empty cache, never half of one
        self._remove_tree(old)

    def scratch(self, days=7, git_days=30):
        root = self._real_dir(".cache", "scratch")
        for e, st in self._entries(root) if root else []:
            newest, git = self._written(st), e.name == ".git"
            if stat.S_ISDIR(st.st_mode):
                for path, s in self._files(e.path, dirs=True):
                    newest = max(newest, self._written(s))
                    git = git or os.path.basename(path) == ".git"
            cutoff = self.now - (git_days if git else days) * DAY
            if newest >= cutoff:
                continue
            print(f"scratch: {e.name}, last written {time.strftime('%d %b', time.localtime(newest))}", flush=True)
            if stat.S_ISDIR(st.st_mode):
                self._remove_tree(e.path, before=cutoff)
            else:
                self._remove(e.path, st)

    def _files(self, path, dirs=False):
        for e, st in self._entries(path):
            if stat.S_ISDIR(st.st_mode):
                if dirs:
                    yield e.path, st
                yield from self._files(e.path, dirs)
            else:
                yield e.path, st


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    cache = os.path.join(a.home, ".cache")
    if not os.path.isdir(cache):
        sys.exit(f"no {cache}: is the volume mounted?")
    t, parts = Tidy(a.home, a.dry_run), []
    for rule in (t.go, t.npm, t.scratch):
        before = t.freed
        rule()
        parts.append(f"{rule.__name__} {(t.freed - before) / 1e9:.1f}")
    disk = shutil.disk_usage(cache)
    line = (f"{time.strftime('%Y-%m-%d %H:%M')} {'would free' if a.dry_run else 'freed'} {t.freed / 1e9:.1f} GB "
            f"({', '.join(parts)}); {disk.free / 1e9:.0f} GB free")
    print(line)
    if not a.dry_run:
        with open(os.path.join(cache, "agentfest-tidy.log"), "a") as f:
            f.write(line + "\n")


if __name__ == "__main__":
    main()
