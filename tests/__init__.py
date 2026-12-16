"""The fast tests start no Swift program: the README says "no Swift needed".

A fast test that starts `swift` or `swiftc` fails here, also on a machine that
has Swift. `tests/run_all.py` sets NAP_SLOW=1 for the tests that build real
packages, and then this check is off.
"""
import os
import subprocess

if os.environ.get("NAP_SLOW") != "1":
    _run = subprocess.run

    def _run_without_swift(args, *rest, **kwargs):
        if isinstance(args, (list, tuple)) and os.path.basename(str(args[0])) in ("swift", "swiftc"):
            raise AssertionError(
                "a fast test started `%s`. Pass hashing=False, or patch the call." % " ".join(map(str, args))
            )
        return _run(args, *rest, **kwargs)

    subprocess.run = _run_without_swift
