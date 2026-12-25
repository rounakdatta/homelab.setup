"""python3 -m unittest -b test_tidy   (from this folder)"""
import errno, os, shutil, sys, tempfile, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tidy
from tidy import Tidy

DAY = 86400
A, B = "a" * 64, "b" * 64
SCRATCH = ".cache/scratch"


class TidyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name
        self.now = time.time()

    def at(self, path):
        return os.path.join(self.home, path)

    def put(self, path, days=0.0, size=10):
        os.makedirs(os.path.dirname(self.at(path)), exist_ok=True)
        with open(self.at(path), "wb") as f:
            f.write(b"x" * size)
        self.age(path, days)

    def age(self, path, days, parents=True):
        """Date the path and, by default, every folder above it that is inside the home."""
        p, t = self.at(path), self.now - days * DAY
        while p != self.home:
            os.utime(p, (t, t), follow_symlinks=False)
            p = os.path.dirname(p) if parents else self.home

    def has(self, path):
        return os.path.lexists(self.at(path))

    def files(self, path):
        top = self.at(path)
        return sorted(os.path.relpath(os.path.join(d, f), top) for d, _, fs in os.walk(top) for f in fs)

    def tidy(self, **kw):
        t = Tidy(self.home, now=self.now, **{"busy_above": 1e9, **kw})
        t._written = lambda st, loose=False: st.st_mtime  # a test can set mtimes, but no program can set a ctime
        return t

    def scratch_by_real_dates(self, *around_hiding):
        """Most tests let a file's mtime stand for its ctime. This uses the real dates, where a week is a fifth of a
        second. What an agent does just before a folder is hidden, and just after, can be passed in."""
        time.sleep(0.25)
        acts, rename = list(around_hiding), os.rename

        def renaming(*a):
            acts and acts.pop(0)()
            rename(*a)
            acts and acts.pop(0)()

        with mock.patch("os.rename", renaming):
            Tidy(self.home, busy_above=1e9).scratch(days=0.2 / DAY, git_days=0.2 / DAY)

    def after_delete(self, nth, act):
        """act() runs just after the nth delete, as an agent at work would."""
        unlink, done = os.unlink, []

        def deleting(path):
            unlink(path)
            done.append(path)
            if len(done) == nth:
                act()

        return mock.patch("os.unlink", deleting)

    # -- go
    def test_go_removes_only_old_cache_files(self):
        self.put(f".cache/go-build/ab/{A}-d", 3)
        kept = [f"ab/{B}-a", "ab/notes.txt", "README", "fuzz/pkg/corpus", f"mine/{A}-d", f"mine/ab/{A}-d"]
        for path, days in zip(kept, (1, 90, 90, 90, 90, 90)):
            self.put(".cache/go-build/" + path, days)
        self.tidy().go()
        self.assertEqual(self.files(".cache/go-build"), sorted(kept))

    def test_go_ignores_a_linked_cache(self):
        self.put(f"work/real/ab/{A}-d", 9)
        os.makedirs(self.at(".cache"))
        os.symlink(self.at("work/real"), self.at(".cache/go-build"))
        self.tidy().go()
        self.assertTrue(self.has(f"work/real/ab/{A}-d"))

    # -- npm
    def test_npm_clears_the_cache_whole_and_nothing_else(self):
        self.put(".npm/_npx/abc/server.js", 40)
        self.put(".npm/_cacache/content-v2/sha512/aa/f", 5, size=9000)
        self.tidy().npm(max_bytes=100)
        self.assertEqual(os.listdir(self.at(".npm")), ["_npx"])
        self.assertEqual(self.files(".npm"), ["_npx/abc/server.js"])

    def test_npm_waits_while_npm_is_working(self):
        for busy in (".npm/_cacache", ".npm/_cacache/tmp"):
            with self.subTest(busy):
                self.put(".npm/_cacache/content-v2/f", 5)
                self.put(".npm/_cacache/tmp/download", 5)
                self.age(busy, 0, parents=False)
                self.tidy().npm(max_bytes=100)
                self.assertTrue(self.has(".npm/_cacache/content-v2/f"))

    def test_npm_waits_if_npm_starts_while_the_cache_is_measured(self):
        self.put(".npm/_cacache/content-v2/f", 5)
        t = self.tidy()

        def measuring(path, dirs=False):
            yield from Tidy._files(t, path, dirs)
            self.put(".npm/_cacache/tmp/download")

        t._files = measuring
        t.npm(max_bytes=100)
        self.assertTrue(self.has(".npm/_cacache/content-v2/f"))

    def test_npm_never_finds_half_a_cache(self):
        for name in "abc":
            self.put(f".npm/_cacache/content-v2/{name}", 5)
        seen = []
        with self.after_delete(1, lambda: seen.append(self.has(".npm/_cacache"))):
            self.tidy().npm(max_bytes=100)
        self.assertEqual(seen, [False])

    def test_npm_leaves_a_small_cache(self):
        self.put(".npm/_cacache/content-v2/f", 50)
        self.tidy().npm()
        self.assertTrue(self.has(".npm/_cacache/content-v2/f"))

    def test_npm_finishes_an_interrupted_run(self):
        self.put(".npm/_cacache.old-123/content-v2/f")
        self.tidy().npm()
        self.assertEqual(os.listdir(self.at(".npm")), [])

    # -- scratch
    def test_scratch_clears_what_is_idle(self):
        self.put(f"{SCRATCH}/old/deep/er/f", 8)
        self.put(f"{SCRATCH}/loose.log", 8)
        self.put(f"{SCRATCH}/{'x' * 255}/f", 8)
        self.put(SCRATCH + os.fsdecode(b"/not \xff utf-8\n/f"), 8)
        self.put(f"{SCRATCH}/fresh/f", 6)
        self.tidy().scratch()
        self.assertEqual(os.listdir(self.at(SCRATCH)), ["fresh"])

    def test_scratch_keeps_a_folder_whole_if_anything_in_it_is_recent(self):
        for recent in ("a/b/f", "a/b", "."):
            with self.subTest(recent):
                self.put(f"{SCRATCH}/task/a/b/f", 60)
                self.put(f"{SCRATCH}/task/old", 60)
                self.age(os.path.normpath(f"{SCRATCH}/task/{recent}"), 1, parents=False)
                self.tidy().scratch()
                self.assertEqual(self.files(SCRATCH), ["task/a/b/f", "task/old"])

    def test_scratch_gives_a_git_checkout_30_days(self):
        for name, days in (("clone20", 20), ("clone31", 31)):
            self.put(f"{SCRATCH}/{name}/repo/.git/HEAD", days)
        self.put(f"{SCRATCH}/worktree20/.git", 20)
        self.put(f"{SCRATCH}/.git/HEAD", 20)
        self.tidy().scratch()
        self.assertEqual(sorted(os.listdir(self.at(SCRATCH))), [".git", "clone20", "worktree20"])

    def test_scratch_removes_a_link_but_not_its_target(self):
        self.put("work/precious/f", 90)
        self.put(f"{SCRATCH}/task/f", 90)
        for link in (f"{SCRATCH}/task/to-work", f"{SCRATCH}/to-work"):
            os.symlink(self.at("work/precious"), self.at(link))
            self.age(link, 90)
        self.tidy().scratch()
        self.assertEqual(os.listdir(self.at(SCRATCH)), [])
        self.assertTrue(self.has("work/precious/f"))

    def test_a_file_that_also_lives_elsewhere_is_not_counted_as_space(self):
        self.put("work/f", 90, size=9000)
        os.makedirs(self.at(f"{SCRATCH}/task"))
        os.link(self.at("work/f"), self.at(f"{SCRATCH}/task/f"))
        self.age(f"{SCRATCH}/task", 90)
        t = self.tidy()
        t.scratch()
        self.assertEqual((t.deleted, t.freed), (1, 0))

    def test_scratch_counts_from_when_a_folder_arrived(self):
        self.put("work/old-project/f", 90)
        os.makedirs(self.at(SCRATCH))
        os.rename(self.at("work/old-project"), self.at(f"{SCRATCH}/moved-in"))
        Tidy(self.home, now=self.now, busy_above=1e9).scratch()  # by the real ctimes
        self.assertTrue(self.has(f"{SCRATCH}/moved-in/f"))
        Tidy(self.home, now=self.now + 8 * DAY, busy_above=1e9).scratch()
        self.assertEqual(os.listdir(self.at(SCRATCH)), [])

    def test_scratch_keeps_a_loose_file_that_has_just_arrived_under_a_second_name(self):
        """There is no folder around it to say that it is new, and its own mtime is old."""
        self.put("work/app")
        os.link(self.at("work/app"), self.at("work/app-too"))
        self.put(f"{SCRATCH}/idle/result")
        time.sleep(0.25)
        os.rename(self.at("work/app-too"), self.at(f"{SCRATCH}/app"))
        os.link(self.at(f"{SCRATCH}/idle/result"), self.at(f"{SCRATCH}/saved"))
        Tidy(self.home, busy_above=1e9).scratch(days=0.2 / DAY, git_days=0.2 / DAY)
        self.assertEqual(self.files(SCRATCH), ["app", "saved"])
        time.sleep(0.25)
        Tidy(self.home, busy_above=1e9).scratch(days=0.2 / DAY, git_days=0.2 / DAY)
        self.assertEqual(self.files(SCRATCH), [])

    def test_scratch_clears_read_only_folders(self):
        for name in ("a/mod/pkg@v1/file.go", "nix-copy/bin/tool", "z/f"):
            self.put(f"{SCRATCH}/{name}", 9)
        for name in ("a/mod/pkg@v1", "a/mod", "nix-copy/bin", "nix-copy"):
            os.chmod(self.at(f"{SCRATCH}/{name}"), 0o555)
        self.tidy().scratch()
        self.assertEqual(os.listdir(self.at(SCRATCH)), [])

    def test_scratch_finishes_a_folder_it_was_stopped_in(self):
        for i in range(6):
            self.put(f"{SCRATCH}/task/{i}", 9)
        with self.after_delete(3, mock.Mock(side_effect=SystemExit)), self.assertRaises(SystemExit):
            self.tidy().scratch()
        self.assertEqual(len(self.files(SCRATCH)), 3)
        self.tidy().scratch()
        self.assertEqual(os.listdir(self.at(SCRATCH)), [])

    def test_scratch_gives_a_folder_back_whole_if_someone_returns_to_it(self):
        """Its dates have been read and it is about to be hidden, when a file is written in it, or old things are moved in."""
        self.put("work/folder/f")
        self.put("work/file")
        write = lambda: self.put(f"{SCRATCH}/task/b/new")
        move = lambda what, to: lambda: os.replace(self.at(f"work/{what}"), self.at(f"{SCRATCH}/task/{to}"))
        start_afresh = lambda: os.mkdir(self.at(f"{SCRATCH}/task"))
        for what, acts, found in (("written", [write], ["task"]),
                                  ("folder moved in", [move("folder", "moved")], ["task"]),
                                  ("file moved in", [move("file", "a/moved")], ["task"]),
                                  ("name taken", [write, start_afresh], ["task", "task-old"])):
            with self.subTest(what):
                self.put(f"{SCRATCH}/task/a/old")
                self.put(f"{SCRATCH}/task/b/old")
                self.scratch_by_real_dates(*acts)
                self.assertEqual(sorted(os.listdir(self.at(SCRATCH))), found)
                self.assertEqual(len(self.files(f"{SCRATCH}/{found[-1]}")), 3)
                for name in found:
                    shutil.rmtree(self.at(f"{SCRATCH}/{name}"))

    def test_scratch_clears_files_that_have_several_names(self):
        """Adding or deleting one name of a file renews the ctime of all of them."""
        self.put("uv-cache/f")
        for folder in ("venv1", "venv2"):
            self.put(f"{SCRATCH}/{folder}/own")
            os.link(self.at("uv-cache/f"), self.at(f"{SCRATCH}/{folder}/f"))
        for i in range(20):
            os.link(self.at(f"{SCRATCH}/venv1/own"), self.at(f"{SCRATCH}/venv1/{i}"))
        self.put(f"{SCRATCH}/unpacked/dated-next-year", -365)
        self.put(f"{SCRATCH}/repo/pack")
        self.put(f"{SCRATCH}/clone/own")
        os.link(self.at(f"{SCRATCH}/repo/pack"), self.at(f"{SCRATCH}/clone/pack"))
        self.scratch_by_real_dates(lambda: os.link(self.at("uv-cache/f"), self.at("uv-cache/new-venv")))
        self.assertEqual(os.listdir(self.at(SCRATCH)), [])
        self.assertTrue(self.has("uv-cache/f"))

    def test_scratch_never_mixes_an_old_folder_into_a_new_one_of_that_name(self):
        for name in "ab":
            self.put(f"{SCRATCH}/task/{name}", 9)

        def start_afresh():
            os.mkdir(self.at(f"{SCRATCH}/task"))
            for name in self.files(f"{SCRATCH}/.deleting-task"):  # and a program still in the old one writes
                self.age(f"{SCRATCH}/.deleting-task/{name}", 0, parents=False)

        with self.after_delete(1, start_afresh):
            self.tidy().scratch()
        self.assertEqual(len(self.files(f"{SCRATCH}/task-old")), 1)
        self.assertEqual(os.listdir(self.at(f"{SCRATCH}/task")), [])
        self.now += 8 * DAY
        self.tidy().scratch()
        self.assertEqual(os.listdir(self.at(SCRATCH)), [])

    # -- all
    def test_other_cache_folders_are_never_cleared_for_being_old(self):
        self.put(".cache/claude-ptc/report.md", 400)
        self.put(".cache/uv/archive-v0/x/f", 400)
        t = self.tidy()
        t.go(), t.npm(), t.scratch()
        self.assertEqual(self.files(".cache"), ["claude-ptc/report.md", "uv/archive-v0/x/f"])

    def test_a_file_written_mid_run_is_judged_by_its_new_date(self):
        for rule, folder, names in (("go", ".cache/go-build/ab", [c * 64 + "-d" for c in "abcdef"]),
                                    ("scratch", SCRATCH, "abcdef"),
                                    ("scratch", f"{SCRATCH}/task", "abcdef")):
            with self.subTest(folder):
                for name in names:
                    self.put(f"{folder}/{name}", 9)
                fd = os.open(self.at(folder), os.O_RDONLY)  # a program in the folder, whatever it is called now
                self.addCleanup(os.close, fd)

                def write():
                    for name in os.listdir(fd):
                        os.utime(name, (self.now, self.now), dir_fd=fd)

                with self.after_delete(1, write):
                    getattr(self.tidy(), rule)()
                self.assertEqual(len(self.files(folder)), 5)
                shutil.rmtree(self.at(folder))

    def test_a_file_that_vanishes_mid_run_does_not_stop_it(self):
        """Go trims its own cache too: between our listing and our look at the file, or just before our delete."""
        gone, listdir, unlink = self.at(f".cache/go-build/ab/{A}-d"), os.listdir, os.unlink

        def listing(path):
            found = listdir(path)
            if path.endswith("/ab"):
                unlink(gone)
            return found

        def deleting(path):
            if path == gone:
                unlink(gone)
            unlink(path)

        for moment, act in (("os.listdir", listing), ("os.unlink", deleting)):
            with self.subTest(moment):
                self.put(f".cache/go-build/ab/{A}-d", 3)
                self.put(f".cache/go-build/ab/{B}-d", 3)
                t = self.tidy()
                with mock.patch(moment, act):
                    t.go()
                self.assertEqual(self.files(".cache/go-build"), [])
                self.assertEqual((t.deleted, t.failed), (1, 0))

    def test_what_cannot_be_deleted_is_counted_and_passed_over(self):
        self.put(f"{SCRATCH}/task/f", 9)
        t = self.tidy()
        with mock.patch("os.unlink", side_effect=PermissionError):
            t.scratch()
        self.assertEqual((t.failed, t.deleted, t.freed), (1, 0, 0))
        self.assertEqual(self.files(SCRATCH), ["task/f"])

    def put_450_files(self):
        self.put(f"{SCRATCH}/task/0", 9)
        for i in range(1, 450):
            os.link(self.at(f"{SCRATCH}/task/0"), self.at(f"{SCRATCH}/task/{i}"))
        self.age(f"{SCRATCH}/task", 9)

    def test_it_waits_while_the_disk_is_busy(self):
        self.put_450_files()
        with mock.patch("time.sleep") as sleep, mock.patch.object(Tidy, "_pressure", side_effect=[90, 90, 10, 10]):
            self.tidy(busy_above=25).scratch()
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [0.05, 5, 5, 0.05])
        self.assertEqual(self.files(SCRATCH), [])

    def test_it_stops_if_the_disk_stays_busy(self):
        self.put_450_files()
        with mock.patch("time.sleep") as sleep, mock.patch.object(Tidy, "_pressure", return_value=90):
            with self.assertRaises(SystemExit):
                self.tidy(busy_above=25).scratch()
        self.assertEqual(sum(c.args[0] for c in sleep.call_args_list), 900.05)
        self.assertEqual(len(self.files(SCRATCH)), 250)

    def test_a_full_disk_does_not_stop_it(self):
        self.put(f"{SCRATCH}/task/f", 9)
        with mock.patch("builtins.open", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            self.tidy().scratch()
        self.assertEqual(os.listdir(self.at(SCRATCH)), [])

    def test_every_run_is_logged_even_one_that_is_stopped(self):
        os.makedirs(self.at(".cache"))
        with mock.patch("sys.argv", ["tidy.py", "--home", self.home]):
            tidy.main()
            with mock.patch.object(Tidy, "npm", side_effect=SystemExit("busy")), self.assertRaises(SystemExit):
                tidy.main()
        with open(self.at(".cache/agentfest-tidy.log")) as f:
            done, stopped = f.read().splitlines()
        self.assertRegex(done, r"freed 0\.0 GB \(go 0\.0, npm 0\.0, scratch 0\.0\); \d+ GB free$")
        self.assertRegex(stopped, r"freed 0\.0 GB \(go 0\.0, stopped by SystemExit\('busy'\)\); \d+ GB free$")

    def test_dry_run_counts_and_changes_nothing(self):
        kept = [f".cache/go-build/ab/{A}-d", f"{SCRATCH}/old/f", f"{SCRATCH}/.deleting-x/f", ".npm/_cacache/content-v2/f"]
        for path in kept:
            self.put(path, 8, size=9000)
        os.chmod(self.at(f"{SCRATCH}/old"), 0o555)
        os.mkdir(self.at(f"{SCRATCH}/empty"))
        self.age(f"{SCRATCH}/empty", 8)
        t = self.tidy(dry_run=True)
        t.go(), t.npm(max_bytes=100), t.scratch()
        self.assertEqual(t.deleted, 4)
        self.assertGreater(t.freed, 30000)
        self.assertEqual(self.files("."), sorted(kept))
        self.assertEqual(os.stat(self.at(f"{SCRATCH}/old")).st_mode & 0o777, 0o555)
        self.assertTrue(self.has(f"{SCRATCH}/empty"))

    def test_nothing_there_is_fine(self):
        t = self.tidy()
        t.go(), t.npm(), t.scratch()
        self.assertEqual(t.deleted, 0)


if __name__ == "__main__":
    unittest.main()
