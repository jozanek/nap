"""What each command prints, for a Swift package and for a cargo project. No Swift and no cargo is needed.

`tests/output/` holds the saved text. The skill, scripts and people read these lines, so a change
there must be on purpose. After such a change, save the new text and look at the diff:

    python3 -m tests.test_output
"""
import contextlib
import io
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from nap import cli
from nap.cargo import project

from . import cargo_fake
from .fake_toolchain import FakeToolchain
from .util import git, hide_cargo_settings, put, write

SAVED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")
DX = ["--", "-Xswiftc", "-DX"]
TEXT = "a compiler writes the same words many times. " * 5000  # 0.2 MiB, and almost nothing when compressed
OPTIONS = 'public static let a: Option = Option("-a", .flag, attributes: [.frontend], helpText: "A")\n'


class Output(unittest.TestCase):
    """Each test runs commands in an empty folder with a donor, a git repository."""

    maxDiff = None

    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base, True)
        hide_cargo_settings(self, os.path.join(self.base, "home"), LC_ALL="C")  # git can speak other languages
        self.lines = []
        self.origin, self.donor = self.path("origin.git"), self.path("wt-donor")
        git(self.base, "init", "-q", "--bare", "-b", "main", self.origin)
        git(self.base, "init", "-q", "-b", "main", self.donor)
        git(self.donor, "remote", "add", "origin", self.origin)

    def path(self, *names):
        return os.path.join(self.base, *names)

    def commit(self, message):
        """Commit all files of the donor and push them."""
        git(self.donor, "add", "-A")
        git(self.donor, "commit", "-q", "-m", message)
        git(self.donor, "push", "-q", "origin", "HEAD:main")

    def title(self, text):
        self.lines += ["", "## " + text]

    def nap(self, *argv, hashing=True, fail=None):
        """Run `nap ARGV` and add its output to the text. HASHING and FAIL are for the fake toolchain."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv), FakeToolchain(hashing=hashing, fail=fail))
        self.lines += ["", "$ nap " + " ".join(argv)]
        if fail:
            self.lines.append("(the toolchain fails: %s)" % fail)
        if not hashing:
            self.lines.append("(the toolchain has no file hashing)")
        for name, stream in (("out", out), ("err", err)):
            self.lines += ["%s: %s" % (name, line) for line in stream.getvalue().splitlines()]
        self.lines.append("exit code %d" % code)

    def text(self):
        """All output. The parts that are different in each run have a fixed name."""
        text = "\n".join(self.lines[1:]) + "\n"
        for path, name in ((project.WRAPPER, "/nap/cargo/nap-rustc"), (self.base, "/base")):
            text = text.replace(path, name)
        text = re.sub(r"\(\d+ and \d+ bytes\)", "(N and N bytes)", text)
        return re.sub(r"(donor is at|new branch \S+ at) [0-9a-f]+", r"\1 COMMIT", text)

    def compare(self, name):
        with open(os.path.join(SAVED, name), encoding="utf-8") as f:
            self.assertEqual(self.text(), f.read(), "If you want this change, run `python3 -m tests.test_output`.")

    def test_swift(self):
        self.run_swift()
        self.compare("swift.txt")

    def test_cargo(self):
        self.run_cargo()
        self.compare("cargo.txt")

    # The commands for a Swift package.

    def add_a_program(self, configuration="debug"):
        """Add a link command to the manifest of the donor, and the program that it writes."""
        program = put(os.path.join(self.donor, ".build", configuration, "tiny"), "x" * 3 * 2**20)
        write(os.path.join(self.donor, ".build", configuration + ".yaml"),
              '  "C.link":\n    outputs: ["%s"]\n    description: "Linking tiny"\n' % program, "a")

    def run_swift(self):
        donor, other = self.donor, self.path("wt-other")
        put(os.path.join(donor, ".gitignore"), "/.build\n")
        put(os.path.join(donor, "Package.swift"))
        self.commit("first")
        git(donor, "worktree", "add", "-q", "-b", "other", other)

        self.title("without a build")
        for command in ("test", "doctor", "trim", "trim-idle"):
            self.nap(command, donor)
        self.nap("trim", donor, "--configuration", "release")
        self.nap("status", donor, other)
        self.nap("restore", donor, other)
        self.nap("new", donor, "feature/login")

        self.title("build and test")
        self.nap("build", donor, *DX, fail="build")
        self.nap("build", donor, *DX)
        self.nap("build", donor, "--no-tests")
        self.nap("test", donor, "--", "--filter", "X")
        self.nap("test", donor, fail="test")
        self.nap("doctor", donor)

        self.title("restore")
        self.nap("status", donor, other)
        self.nap("restore", donor, other, fail="clone")
        self.nap("restore", donor, other, fail="plan")
        self.nap("restore", donor, other)
        self.nap("status", donor, other)
        self.nap("restore", donor, other)
        self.nap("restore", donor, donor)
        self.nap("restore", donor, self.path("wt-longer-name"))
        shutil.rmtree(os.path.join(other, ".build"))
        self.nap("restore", donor, other, *DX, "-Xswiftc", "-DOTHER")
        shutil.rmtree(os.path.join(other, ".build"))
        self.nap("restore", donor, other, hashing=False)
        shutil.rmtree(os.path.join(other, ".build"))
        os.remove(os.path.join(donor, ".build", "nap.json"))
        self.nap("restore", donor, other)
        self.nap("restore", donor, other, *DX)

        self.title("new and refresh")
        self.nap("new", donor, "feature/login", fail="plan")
        self.nap("new", donor, "feature/login")
        self.nap("new", donor, "feature/login")
        self.nap("new", donor, "feature/login", "--parent", self.path("more"))
        git(donor, "branch", "existing")
        self.nap("new", donor, "existing")
        put(os.path.join(other, "new.swift"), "let x = 1\n")
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "second")
        put(os.path.join(other, "new.swift"), "let x = 2\n")
        self.nap("status", donor, other)
        self.nap("refresh", donor)
        self.nap("refresh", donor, fail="build")
        put(os.path.join(donor, "Package.swift"), "// a change\n")
        self.nap("refresh", donor)

        self.title("trim")
        self.add_a_program()
        self.nap("trim", donor, "--dry-run")
        self.nap("trim", donor)
        self.nap("trim", donor)
        self.nap("trim", donor, "--keep-incremental")

        self.title("a bad donor")
        shutil.rmtree(os.path.join(other, ".build"))
        self.nap("build", donor, hashing=False)
        self.nap("status", donor, other)
        self.nap("restore", donor, other)
        self.nap("restore", donor, other, "--force", fail="clone")
        os.remove(os.path.join(donor, ".build", "debug.yaml"))
        self.nap("status", donor, other)
        self.nap("doctor", donor)
        os.rename(os.path.join(donor, ".build"), self.path("elsewhere"))
        os.symlink(self.path("elsewhere"), os.path.join(donor, ".build"))
        self.nap("status", donor, other)

        self.title("the options table")
        self.nap("gen-options", put(self.path("Options.swift"), OPTIONS), self.path("table.json"))

    # The commands for a cargo project.

    def cargo(self, code=0):
        """Inside the block, `cargo` writes a build folder and ends with CODE. Every other program is the real one."""
        real_run = subprocess.run

        def run(args, *rest, **kwargs):
            if args[0] != "cargo":
                return real_run(args, *rest, **kwargs)
            if code == 0:
                self.make_build(kwargs["cwd"])
            return subprocess.CompletedProcess(args, code)
        return mock.patch.object(subprocess, "run", side_effect=run)

    def make_build(self, root):
        """What a build does. The library can be compressed, and the incremental data can be deleted."""
        cargo_fake.make_build(root)
        for name in ("build/app/%s/out/libapp.rlib" % cargo_fake.HASH, "incremental/app-1/s-1/dep-graph.bin"):
            put(os.path.join(root, "target", "debug", name), TEXT)

    def trim_idle(self, minutes, *argv, free=2**40):
        """Run `nap trim-idle` this many MINUTES later, with FREE bytes on the disk."""
        with mock.patch.object(time, "time", return_value=time.time() + minutes * 60), \
                mock.patch.object(shutil, "disk_usage", return_value=mock.Mock(free=free)), \
                mock.patch.object(os, "nice"):  # it would slow down the other tests
            self.nap("trim-idle", self.donor, *argv)

    def run_cargo(self):
        donor, other = self.donor, self.path("other")
        put(os.path.join(donor, ".gitignore"), "/target\n")
        cargo_fake.make_project(donor)
        self.commit("first")
        git(donor, "worktree", "add", "-q", "-b", "other", other)

        self.title("without a build")
        self.nap("build", donor)
        self.nap("trim", donor)
        self.nap("status", donor, other)
        self.nap("restore", donor, other)
        self.nap("new", donor, "feature/login")

        self.title("build")
        self.nap("build", donor, "--", "publish")
        with self.cargo(code=101):
            self.nap("build", donor, "--", "test", "--no-run")
        with self.cargo():
            self.nap("build", donor, "--", "test", "--no-run")
            self.nap("build", donor, "--", "clippy", "--features", "a b")
            self.nap("build", donor)

        self.title("restore")
        self.nap("status", donor, other)
        self.nap("restore", donor, other)
        self.nap("status", donor, other)
        self.nap("restore", donor, other)
        self.nap("restore", donor, donor)
        self.nap("restore", donor, self.path("missing"))
        shutil.rmtree(os.path.join(other, "target"))
        put(self.path(".cargo", "config.toml"), '[build]\nrustc-wrapper = "%s"\n' % project.WRAPPER)
        self.nap("status", donor, other)
        with self.cargo():
            self.nap("build", donor)
        self.nap("status", donor, other)

        self.title("new and refresh")
        self.nap("new", donor, "feature/login")
        self.nap("new", donor, "feature/login")
        put(os.path.join(other, "new.rs"), "fn new() {}\n")
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "second")
        put(os.path.join(other, "new.rs"), "fn newer() {}\n")
        self.nap("status", donor, other)
        with self.cargo():
            self.nap("refresh", donor)
        with self.cargo(code=101):
            self.nap("refresh", donor)
        put(os.path.join(donor, "Cargo.toml"), "# a change\n")
        self.nap("refresh", donor)

        self.title("trim")
        self.make_build(other)
        self.nap("trim", other, "--dry-run")
        self.nap("trim", other, "--keep-incremental")
        self.nap("trim", other)
        self.make_build(other)
        self.trim_idle(10.5)
        self.trim_idle(31, "--dry-run")
        self.trim_idle(31)
        self.trim_idle(31)
        self.trim_idle(25 * 60)

        self.title("a bad donor")
        shutil.rmtree(os.path.join(other, "target"))
        put(os.path.join(donor, ".cargo", "config.toml"), '[source.v]\ndirectory = "vendor"\n')
        self.nap("status", donor, other)
        os.remove(os.path.join(donor, ".cargo", "config.toml"))
        os.rename(os.path.join(donor, "target"), self.path("elsewhere"))
        os.symlink(self.path("elsewhere"), os.path.join(donor, "target"))
        self.nap("status", donor, other)

        self.title("only for Swift")
        self.nap("build", donor, "--no-tests")
        self.nap("test", donor)
        self.nap("restore", donor, other, "--no-tests")
        self.nap("restore", donor, other, *DX)
        self.nap("trim", donor, "--configuration", "debug")
        self.nap("doctor", donor)


if __name__ == "__main__":
    class Save(Output):
        def compare(self, name):
            write(put(os.path.join(SAVED, name)), self.text(), "w")

    unittest.main(defaultTest="Save")
