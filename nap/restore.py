"""The steps of a restore that are the same for each kind of project.

The restore itself is in `swift/restore.py` and in `cargo/restore.py`.
"""
import contextlib
import os
import shutil
import tempfile


class RestoreError(Exception):
    pass


def remove(folder, log):
    """Remove FOLDER, which this restore made. If a part stays, warn and name the folder.

    The first call removes all that it can, and it ignores errors. If the folder is
    still there, a second call fails at the first error that is left, and we report
    that error. A build folder that stays makes the next restore stop with "exists already".
    """
    shutil.rmtree(folder, ignore_errors=True)
    if not os.path.lexists(folder):
        return
    try:
        shutil.rmtree(folder)
    except OSError as e:
        log("warning: could not remove %s: %s. Remove it before you try again." % (folder, e))


@contextlib.contextmanager
def private_folder(new, prefix, log):
    """Make a folder in NEW for a clone that is not ready. At the end, remove it and what is still in it."""
    folder = tempfile.mkdtemp(prefix=prefix, dir=new)
    try:
        # After a kill, this folder stays. git must not show it, or somebody commits a whole build.
        with open(os.path.join(folder, ".gitignore"), "w", encoding="utf-8") as f:
            f.write("*\n")
        yield folder
    finally:
        remove(folder, log)
