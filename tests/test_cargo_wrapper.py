"""`nap-rustc`: which calls it changes, and how. A small script plays rustc, so no Rust is needed."""
import os
import shutil
import subprocess
import tempfile
import unittest

from nap.cargo import project

from .util import put

# It prints RUSTC_BOOTSTRAP and all its arguments, and then it fails with the code 7.
RUSTC = r"""#!/bin/bash
if [[ $1 == --version ]]; then echo "$FAKE_VERSION"; exit; fi
printf '%s\0' "$RUSTC_BOOTSTRAP" "${0##*/}" "$@"
exit 7
"""
STABLE = "rustc 1.100.1 (0123456789 2026-12-01)"
UNSTABLE = ["-Zremap-cwd-prefix=.", "-Zallow-features="]
OUT = "target/debug/build/app/1/out"


class Wrapper(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="odd [name]* "))  # these characters mean something in bash
        self.addCleanup(shutil.rmtree, self.root, True)
        self.out = os.path.join(self.root, OUT)
        self.incremental = ["-C", "incremental=" + os.path.join(self.root, "target", "debug", "incremental")]
        for name in ("rustc", "clippy-driver"):
            os.chmod(put(os.path.join(self.root, "bin", name), RUSTC), 0o755)

    def run_wrapper(self, *args, cwd=None, programs=("rustc",), version=STABLE, bootstrap=None):
        """Run the wrapper like cargo. ARGS start with an option. Return RUSTC_BOOTSTRAP and what rustc got."""
        env = {name: value for name, value in os.environ.items() if name != "RUSTC_BOOTSTRAP"}
        env["FAKE_VERSION"] = version
        env["PWD"] = cwd or self.root  # a shell sets this, and cargo does not change it
        if bootstrap is not None:
            env["RUSTC_BOOTSTRAP"] = bootstrap
        command = [project.WRAPPER] + [os.path.join(self.root, "bin", name) for name in programs] + list(args)
        r = subprocess.run(command, cwd=cwd or self.root, env=env, capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stderr), (7, ""))
        bootstrap, name, *rest = r.stdout.split("\0")[:-1]
        self.assertEqual(name, programs[0])
        return bootstrap, rest

    def test_a_crate_of_the_worktree_gets_relative_paths(self):
        before = ["--crate-name", "app", "src/lib.rs", "-C", "debuginfo=2", "--out-dir"]
        after = ["-L", "dependency=" + self.out, "--extern", "dep=" + self.out]
        for incremental in (self.incremental, []):  # a release build has none
            with self.subTest(incremental):
                bootstrap, args = self.run_wrapper(*before, self.out, *incremental, *after)
                self.assertEqual(args, before + [OUT] + incremental + after + UNSTABLE)
                self.assertEqual(bootstrap, "1")

    def test_a_symlink_to_the_worktree(self):
        link = os.path.join(self.root, "link")
        os.symlink(self.root, link)
        _, args = self.run_wrapper("--out-dir", self.out, cwd=link)  # cargo gives the real path
        self.assertEqual(args, ["--out-dir", OUT] + UNSTABLE)

    def test_a_dependency_gets_its_own_arguments(self):
        # cargo starts rustc for it in the folder of the package.
        args = ["--crate-name", "dep", "src/lib.rs", "-C", "debuginfo=2", "--out-dir", self.out]
        package = os.path.join(self.root, "registry", "dep-1.0.0")
        os.makedirs(package)
        self.assertEqual(self.run_wrapper(*args, cwd=package), ("", args))

    def test_a_question_of_cargo_stays_as_it_is(self):
        args = ["-", "--crate-name", "___", "--print=file-names"]
        self.assertEqual(self.run_wrapper(*args), ("", args))

    def test_odd_arguments_arrive_as_they_are(self):
        odd = ["--cfg", 'feature="a b"', "--cfg", 'incremental="x"', "--check-cfg", "cfg(docsrs,test)", "", "*", "$HOME",
               "a\nb", "é"]
        test_program = ["--crate-name", "run", "tests/run.rs", "--test", "--emit=dep-info,link"]
        _, args = self.run_wrapper(*test_program, *odd, "--out-dir", self.out, *self.incremental, *odd)
        self.assertEqual(args, test_program + odd + ["--out-dir", OUT] + odd + UNSTABLE)

    def test_clippy_starts_with_two_programs(self):
        _, args = self.run_wrapper("--out-dir", self.out, programs=("clippy-driver", "rustc"))
        self.assertEqual(args, [os.path.join(self.root, "bin", "rustc"), "--out-dir", OUT] + UNSTABLE)

    def test_unstable_language_features_stay_as_they_were(self):
        for version, given, bootstrap, unstable in (
            (STABLE, None, "1", UNSTABLE),  # stable Rust: our option is allowed, but no feature is
            ("rustc 1.102.0-nightly (0 2026-12-01)", None, "", UNSTABLE[:1]),
            ("rustc 1.102.0-dev", None, "", UNSTABLE[:1]),
            (STABLE, "1", "1", UNSTABLE[:1]),  # the project itself uses features on stable Rust
        ):
            with self.subTest(version=version, given=given):
                got, args = self.run_wrapper("--out-dir", self.out, version=version, bootstrap=given)
                self.assertEqual((got, args[2:]), (bootstrap, unstable))

    def test_features_for_some_crates_only_turn_the_wrapper_off(self):
        args = ["-C", "debuginfo=2", "--out-dir", self.out]
        self.assertEqual(self.run_wrapper(*args, bootstrap="app"), ("app", args))

    def test_only_the_program_of_an_integration_test_gets_no_incremental_data(self):
        build, check = "--emit=dep-info,link", "--emit=dep-info,metadata"
        for args, kept in (
            (["tests/run.rs", "--test", build], False),
            (["helper/tests/run/main.rs", "--test", build], False),
            (["tests/run.rs", "--test", check], True),  # clippy
            (["src/lib.rs", "--test", build], True),  # unit tests
            (["tests/run.rs", build], True),  # not a test
        ):
            with self.subTest(args):
                before = ["--crate-name", "x"] + args + ["--out-dir"]
                _, got = self.run_wrapper(*before, self.out, *self.incremental, "-L", "x")
                self.assertEqual(got, before + [OUT] + (self.incremental if kept else []) + ["-L", "x"] + UNSTABLE)
                _, got = self.run_wrapper(*before, self.out, "-L", "x")  # `cargo test --release` has none
                self.assertEqual(got, before + [OUT, "-L", "x"] + UNSTABLE)


if __name__ == "__main__":
    unittest.main()
