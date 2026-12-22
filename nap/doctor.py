"""Check that our arguments hash matches the one of your swift-driver.

For every Swift module in a finished build, compute the hash of its command
line and look for it in the module's build record. If all modules match, this
tool understands your toolchain. If not, `restore` would leave the build
records alone (safe, but no speed-up). The usual cause is a swift-driver that
is newer than the options table (see `nap gen-options`).
"""
import os

from . import argshash, flags as flags_mod, manifest
from .options import Table


class DoctorError(Exception):
    pass


def doctor(root, table=None):
    """Return a list of (module, status). Status is "match", "no match", "no build record" or "unknown option"."""
    configuration = flags_mod.saved_configuration(root)
    if configuration == "release":
        raise DoctorError(flags_mod.release_problem(root))
    table = table or Table()
    out = []
    for argv in manifest.compile_commands(manifest.manifest_path(root, configuration)):
        swiftc, args = argv[0], argv[1:]
        module = manifest.module_name(args)
        priors = manifest.priors_path(args)
        if priors is None or not os.path.exists(priors):
            out.append((module, "no build record"))
            continue
        try:
            h = argshash.compute_hash(table, args, argshash.swift_driver_path(swiftc))
        except argshash.ParseError:
            out.append((module, "unknown option"))
            continue
        with open(priors, "rb") as f:
            out.append((module, "match" if f.read().count(h.encode()) == 1 else "no match"))
    return out
