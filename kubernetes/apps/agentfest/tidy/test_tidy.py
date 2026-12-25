"""python3 -m unittest test_tidy   (from this folder)"""
import os, sys, tempfile, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tidy import Tidy

DAY = 86400
A, B = "a" * 64, "b" * 64


class TidyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        self.now = time.time()

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, path, days=0.0, size=10):
        p = os.path.join(self.home, path)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(b"x" * size)
        self.age(path, days)
        return p

    def age(self, path, days):
        """Date the path, and every folder above it that is inside the home."""
        p, t = os.path.join(self.home, path), self.now - days * DAY
        while p != self.home:
            os.utime(p, (t, t), follow_symlinks=False)
            p = os.path.dirname(p)

    def has(self, path):
        return os.path.lexists(os.path.join(self.home, path))

    def tidy(self, **kw):
        t = Tidy(self.home, now=self.now, busy_above=1e9, **kw)
        t._written = lambda st: st.st_mtime  # a test can set mtimes, but no program can set a ctime
        return t

    # -- go
    def test_go_removes_only_old_cache_files(self):
        self.put(f".cache/go-build/ab/{A}-d", 3)
        self.put(f".cache/go-build/ab/{B}-a", 1)
        self.put(".cache/go-build/ab/notes.txt", 90)
        self.put(".cache/go-build/README", 90)
        self.put(".cache/go-build/fuzz/pkg/corpus", 90)
        self.tidy().go()
        self.assertFalse(self.has(f".cache/go-build/ab/{A}-d"))
        for kept in (f"ab/{B}-a", "ab/notes.txt", "README", "fuzz/pkg/corpus"):
            self.assertTrue(self.has(".cache/go-build/" + kept), kept)

    def test_go_ignores_a_linked_cache(self):
        self.put(f"work/real/ab/{A}-d", 9)
        os.makedirs(os.path.join(self.home, ".cache"))
        os.symlink(os.path.join(self.home, "work/real"), os.path.join(self.home, ".cache/go-build"))
        self.tidy().go()
        self.assertTrue(self.has(f"work/real/ab/{A}-d"))

    # -- npm
    def test_npm_clears_the_cache_whole_and_nothing_else(self):
        self.put(".npm/_npx/abc/server.js", 40)
        self.put(".npm/_cacache/content-v2/sha512/aa/f", 5, size=9000)
        self.age(".npm/_cacache", 1)
        self.tidy().npm(max_bytes=100)
        self.assertFalse(self.has(".npm/_cacache"))
        self.assertEqual(os.listdir(os.path.join(self.home, ".npm")), ["_npx"])
        self.assertTrue(self.has(".npm/_npx/abc/server.js"))

    def test_npm_waits_while_npm_is_working(self):
        self.put(".npm/_cacache/content-v2/f", 5, size=9000)
        self.put(".npm/_cacache/tmp/download", 0)
        self.tidy().npm(max_bytes=100)
        self.assertTrue(self.has(".npm/_cacache/content-v2/f"))

    def test_npm_leaves_a_small_cache(self):
        self.put(".npm/_cacache/content-v2/f", 50)
        self.tidy().npm()
        self.assertTrue(self.has(".npm/_cacache/content-v2/f"))

    def test_npm_finishes_an_interrupted_run(self):
        self.put(".npm/_cacache.old-123/content-v2/f", 0)
        self.tidy().npm()
        self.assertFalse(self.has(".npm/_cacache.old-123"))

    # -- scratch
    def test_scratch_clears_idle_folders_and_files(self):
        self.put(".cache/scratch/old/deep/er/f", 8)
        self.put(".cache/scratch/loose.log", 8)
        self.put(".cache/scratch/fresh/f", 6)
        self.tidy().scratch()
        self.assertEqual(os.listdir(os.path.join(self.home, ".cache/scratch")), ["fresh"])

    def test_scratch_keeps_a_folder_with_one_recent_file_deep_inside(self):
        self.put(".cache/scratch/task/a/b/new", 1)
        for old in (".cache/scratch/task/a/b", ".cache/scratch/task/a", ".cache/scratch/task"):
            t = self.now - 60 * DAY
            os.utime(os.path.join(self.home, old), (t, t))
        self.put(".cache/scratch/task/old", 60)
        self.tidy().scratch()
        self.assertTrue(self.has(".cache/scratch/task/old"))
        self.assertTrue(self.has(".cache/scratch/task/a/b/new"))

    def test_scratch_gives_a_git_checkout_30_days(self):
        for name, days in (("clone20", 20), ("clone31", 31)):
            self.put(f".cache/scratch/{name}/repo/.git/HEAD", days)
        self.put(".cache/scratch/worktree20/.git", 20)
        self.tidy().scratch()
        self.assertEqual(sorted(os.listdir(os.path.join(self.home, ".cache/scratch"))), ["clone20", "worktree20"])

    def test_scratch_removes_a_link_but_not_its_target(self):
        self.put("work/precious/f", 90)
        self.put(".cache/scratch/task/f", 90)
        for link in (".cache/scratch/task/to-work", ".cache/scratch/to-work"):
            os.symlink(os.path.join(self.home, "work/precious"), os.path.join(self.home, link))
            self.age(link, 90)
        self.tidy().scratch()
        self.assertEqual(os.listdir(os.path.join(self.home, ".cache/scratch")), [])
        self.assertTrue(self.has("work/precious/f"))

    def test_other_cache_folders_are_never_cleared_for_being_old(self):
        self.put(".cache/claude-ptc/report.md", 400)
        self.put(".cache/uv/archive-v0/x/f", 400)
        t = self.tidy()
        t.go(), t.npm(), t.scratch()
        self.assertTrue(self.has(".cache/claude-ptc/report.md"))
        self.assertTrue(self.has(".cache/uv/archive-v0/x/f"))

    def test_a_file_that_vanishes_mid_run_does_not_stop_it(self):
        """Go trims its own cache too: between our listing and our look at the file, or just before our delete."""
        for moment in ("os.scandir", "os.unlink"):
            with self.subTest(moment):
                self.put(f".cache/go-build/ab/{A}-d", 3)
                self.put(f".cache/go-build/ab/{B}-d", 3)
                scandir, unlink, gone = os.scandir, os.unlink, os.path.join(self.home, f".cache/go-build/ab/{A}-d")

                def listing(path):
                    found = list(scandir(path))
                    if path.endswith("/ab"):
                        unlink(gone)
                    return found

                def deleting(path):
                    if path == gone:
                        unlink(gone)
                    unlink(path)

                with mock.patch(moment, listing if moment == "os.scandir" else deleting):
                    self.tidy().go()
                self.assertFalse(self.has(f".cache/go-build/ab/{B}-d"))

    def test_scratch_keeps_what_is_written_while_it_deletes(self):
        self.put(".cache/scratch/task/a/old", 8)
        self.put(".cache/scratch/task/b/old", 8)
        t, remove = self.tidy(), Tidy._remove_tree
        def racing(path, *a, **k):
            if path.endswith("/task"):  # an agent comes back to it at this moment
                self.put(".cache/scratch/task/b/new", 0)
            return remove(t, path, *a, **k)
        t._remove_tree = racing
        t.scratch()
        self.assertTrue(self.has(".cache/scratch/task/b/new"))

    def test_scratch_counts_from_when_a_folder_arrived(self):
        self.put("work/old-project/f", 90)
        os.makedirs(os.path.join(self.home, ".cache/scratch"))
        os.rename(os.path.join(self.home, "work/old-project"), os.path.join(self.home, ".cache/scratch/moved-in"))
        Tidy(self.home, now=self.now, busy_above=1e9).scratch()  # the real dates, ctime included
        self.assertTrue(self.has(".cache/scratch/moved-in/f"))
        Tidy(self.home, now=self.now + 8 * DAY, busy_above=1e9).scratch()
        self.assertFalse(self.has(".cache/scratch/moved-in"))

    # -- all
    def test_dry_run_counts_and_changes_nothing(self):
        self.put(f".cache/go-build/ab/{A}-d", 3, size=9000)
        self.put(".cache/scratch/old/f", 8, size=9000)
        self.put(".npm/_cacache/content-v2/f", 5, size=9000)
        t = self.tidy(dry_run=True)
        t.go(), t.npm(max_bytes=100), t.scratch()
        self.assertEqual(t.deleted, 3)
        self.assertGreater(t.freed, 20000)
        for kept in (f".cache/go-build/ab/{A}-d", ".cache/scratch/old/f", ".npm/_cacache/content-v2/f"):
            self.assertTrue(self.has(kept), kept)

    def test_nothing_there_is_fine(self):
        t = self.tidy()
        t.go(), t.npm(), t.scratch()
        self.assertEqual(t.deleted, 0)


if __name__ == "__main__":
    unittest.main()
