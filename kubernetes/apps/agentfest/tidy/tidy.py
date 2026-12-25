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

Agents work while it runs, so a file's date is read just before that file would
go, never earlier. Links are never followed. etcd writes to this same disk, so it
waits while the disk is busy. What it did is in ~/.cache/agentfest-tidy.log.
--dry-run only counts.
"""
import argparse, os, re, shutil, stat, sys, time
from contextlib import suppress

DAY = 86400
GO_FILE = re.compile(r"/[0-9a-f]{2}/[0-9a-f]{64}-[ad]")  # below ~/.cache/go-build
DELETING = ".deleting-"  # goes before a scratch folder's name while it is deleted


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
        do the folders that hold them: someone came back to it."""
        if not self.dry_run and not os.access(path, os.R_OK | os.W_OK | os.X_OK):
            with suppress(OSError):
                os.chmod(path, 0o700)  # Go modules and copies from /nix/store are read-only
        for p, st in self._entries(path):
            if stat.S_ISDIR(st.st_mode):
                self._remove_tree(p, before)
            elif before is None or self._written(st) < before:
                self._remove(p, st)
        if not self.dry_run:
            with suppress(OSError):  # not empty: something in it stays
                os.rmdir(path)

    @staticmethod
    def _rename(path, to):
        """Rename a folder unless that name is taken. Returns the name it now has."""
        if not os.path.lexists(to):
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
    def _written(st):
        """When it was last written, or put here. Not its mtime: what is moved or
        unpacked into place keeps an old one, but nothing can backdate a ctime."""
        return st.st_ctime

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
        if not self.dry_run:  # npm finds an empty cache, never half of one
            root = self._rename(root, f"{npm}/_cacache.old-{int(self.now)}")
        self._remove_tree(root)

    def scratch(self, days=7, git_days=30):
        root = self._real_dir(".cache", "scratch")
        for p, st in self._entries(root) if root else []:
            name, folder, before = os.path.basename(p), stat.S_ISDIR(st.st_mode), self.now - days * DAY
            if not (folder and name.startswith(DELETING)):
                newest, git = self._written(st), name == ".git"
                for inside, s in self._files(p, dirs=True) if folder else []:
                    newest = max(newest, self._written(s))
                    git = git or os.path.basename(inside) == ".git"
                    if newest >= before:
                        break  # in use, so no need to read the rest
                if git:
                    before = self.now - git_days * DAY
                if newest >= before:
                    continue
                self.say(f"scratch: {name!r}, last written {time.strftime('%d %b', time.localtime(newest))}")
            if folder:
                self._clear(p, before)
            else:
                self._remove(p, st)

    def _clear(self, path, before):
        """Delete a scratch folder. It is renamed first, so that if this run is
        stopped partway the next one knows to finish it. If something in it was
        written meanwhile, that stays and the folder gets its name back."""
        root, name = os.path.split(path)
        name = name.removeprefix(DELETING)
        if not self.dry_run:
            path = self._rename(path, f"{root}/{DELETING}{name}")
        self._remove_tree(path, before)
        if not self.dry_run:
            self._rename(path, f"{root}/{name}")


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
