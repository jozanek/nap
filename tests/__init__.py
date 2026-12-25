"""The fast tests start no Swift and no Rust program: the README says that they need none.

A fast test that starts one of them fails here, also on a machine that has it.
`tests/run_all.py` sets NAP_SLOW=1 for the tests that build real packages, and
then this check is off.
"""
import os
import subprocess

if os.environ.get("NAP_SLOW") != "1":
    _run = subprocess.run

    def _run_without_compilers(args, *rest, **kwargs):
        if isinstance(args, (list, tuple)) and os.path.basename(args[0]) in ("swift", "swiftc", "cargo", "rustc"):
            raise AssertionError(
                "a fast test started `%s`. Give nap a `FakeToolchain`, or patch the call." % " ".join(map(str, args))
            )
        return _run(args, *rest, **kwargs)

    subprocess.run = _run_without_compilers
