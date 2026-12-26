"""Check that our arguments hash matches the one of your swift-driver.

For every Swift module in a finished build, compute the hash of its command
line and look for it in the module's build record. If all modules match, this
tool understands your toolchain. If not, `restore` would leave the build
records alone (safe, but no speed-up). The usual cause is a swift-driver that
is newer than the options table (see `nap gen-options`).
"""
from . import compiled, flags as flags_mod
from .options import Table

# The status of a module, next to NO_RECORD and UNKNOWN_OPTION of `compiled`.
MATCH = "match"
NO_MATCH = "no match"


def doctor(root, table=None):
    """Return a list of (module, status).

    Status is MATCH, NO_MATCH, `compiled.NO_RECORD` or `compiled.UNKNOWN_OPTION`.
    """
    table = table or Table()

    def compare(module):
        return MATCH if module.record_has(module.hash(table)) else NO_MATCH

    return compiled.compare_each(compiled.load(root, flags_mod.saved_configuration(root)), compare)
