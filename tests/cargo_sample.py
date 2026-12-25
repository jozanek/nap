"""A small cargo workspace in git, for the tests that run a real cargo. It needs no network.

`app` and `helper` are the repository's own packages. `dep` is a git dependency from
a second repository, so cargo keeps its source in CARGO_HOME, like that of a crate
from crates.io. The program `app` prints one line for each thing that can go wrong
in a cloned build folder: an old text, and a path of the donor.
"""
import json
import os
import subprocess

from nap.cargo import project

from .util import git, put

DEP = {
    "Cargo.toml": """
[package]
name = "dep"
version = "0.1.0"
edition = "2021"
""",
    "build.rs": r"""
fn main() {
    let out = std::env::var("OUT_DIR").unwrap();
    std::fs::write(format!("{out}/made.rs"), "pub const MADE: &str = \"made\";").unwrap();
    println!("cargo:rerun-if-changed=build.rs");
}
""",
    "src/lib.rs": r"""
include!(concat!(env!("OUT_DIR"), "/made.rs"));
""",
}

APP = {
    ".gitignore": "/target\n",
    "Cargo.toml": """
[workspace]
members = ["helper"]

[package]
name = "app"
version = "0.1.0"
edition = "2021"

[dependencies]
dep = { git = "file://%(dep)s" }
helper = { path = "helper" }
""",
    "build.rs": r"""
fn main() {
    let here = std::env::var("CARGO_MANIFEST_DIR").unwrap();
    println!("cargo:rustc-env=BUILD_SCRIPT={here}");
    println!("cargo:rerun-if-changed=build.rs");
}
""",
    "src/lib.rs": r"""
pub fn text() -> String {
    format!("text one, {}", dep::MADE)
}
""",
    "src/main.rs": r"""
fn main() {
    println!("text: {}", app::text());
    println!("manifest: {}", env!("CARGO_MANIFEST_DIR"));
    println!("build script: {}", env!("BUILD_SCRIPT"));
    println!("helper: {}", helper::FOLDER);
}
""",
    "tests/run.rs": r"""
#[test]
fn starts_the_program_of_this_worktree() {
    let here = std::env::current_dir().unwrap();
    let program = std::path::Path::new(env!("CARGO_BIN_EXE_app"));
    assert!(program.starts_with(&here), "{program:?} is not in {here:?}");
    let output = std::process::Command::new(program).output().unwrap();
    assert!(String::from_utf8(output.stdout).unwrap().contains(here.to_str().unwrap()));
}
""",
    "helper/Cargo.toml": """
[package]
name = "helper"
version = "0.1.0"
edition = "2021"
""",
    "helper/src/lib.rs": r"""
pub const FOLDER: &str = env!("CARGO_MANIFEST_DIR");
""",
}


def _repository(root, files, **values):
    for name, text in files.items():
        put(os.path.join(root, name), text % values if values and name == "Cargo.toml" else text)
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "one")


def make(base):
    """Make the two repositories in the folder BASE. Return the path of the workspace."""
    _repository(os.path.join(base, "dep"), DEP)
    root = os.path.join(base, "worktrees", "donor")
    _repository(root, APP, dep=os.path.join(base, "dep"))
    cargo(root, "generate-lockfile")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "lock")
    return root


def use_wrapper(base):
    """Let cargo use nap's rustc wrapper in all worktrees."""
    put(os.path.join(base, "worktrees", ".cargo", "config.toml"), '[build]\nrustc-wrapper = "%s"\n' % project.WRAPPER)


def cargo(root, *args):
    r = subprocess.run(["cargo"] + list(args), cwd=root, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout


def compiled(root, *args):
    """Run `cargo ARGS` in ROOT. Return the names of the packages that it compiled."""
    names = set()
    for line in cargo(root, *args, "--message-format=json").splitlines():
        message = json.loads(line) if line.startswith("{") else {}
        if message.get("reason") == "compiler-artifact" and not message["fresh"]:
            # `path+file:///folder/app#0.1.0`, or `path+file:///folder/new#app@0.1.0` if the folder has another name
            url, _, version = message["package_id"].partition("#")
            names.add(version.split("@")[0] if "@" in version else os.path.basename(url))
    return names


def run(root):
    """Start the finished program of ROOT. Return its lines as a dict."""
    r = subprocess.run([os.path.join(root, "target", "debug", "app")], check=True, capture_output=True, text=True)
    return dict(line.split(": ", 1) for line in r.stdout.splitlines())
