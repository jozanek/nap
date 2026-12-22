"""Delete the build outputs that are large and cheap to make again.

A linked binary is written in full by the linker. Its layout shifts when only
a few objects change, so it shares no disk block with the binary of another
worktree. But the link step is fast. In a test with a 700-file app, linking the
test binary and the app took 2.2 s, and the two files were 199 MiB.

`trim` deletes the output files of all link commands. The next `swift build`
or `swift test` links them again. Nothing else changes.
"""
import os

from . import flags as flags_mod, manifest


def trim(root, dry_run=False, configuration=None):
    """Delete the link outputs of ROOT. Return a list of (path, size).

    `configuration`: `debug` or `release`. None uses the one in the saved flags.
    """
    configuration = configuration or flags_mod.saved_configuration(root)
    build = os.path.realpath(os.path.join(root, ".build")) + os.sep
    removed = []
    for path in manifest.link_outputs(manifest.manifest_path(root, configuration)):
        if not os.path.realpath(path).startswith(build) or not os.path.isfile(path):
            continue
        removed.append((path, os.path.getsize(path)))
        if not dry_run:
            os.remove(path)
    return removed
