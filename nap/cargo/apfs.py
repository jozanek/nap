"""What the cargo part needs from macOS and APFS, beside `cp -c`."""
import ctypes
import os
import stat
import struct
import subprocess
from typing import NamedTuple

_libc = ctypes.CDLL(None, use_errno=True)
_COPYFILE_XATTR = 1 << 2


class _AttrList(ctypes.Structure):
    """`struct attrlist` of getattrlist(2)."""

    _fields_ = [("bitmapcount", ctypes.c_ushort), ("reserved", ctypes.c_uint16)] + [
        (name, ctypes.c_uint32) for name in ("commonattr", "volattr", "dirattr", "fileattr", "forkattr")
    ]


class Sharing(NamedTuple):
    private: int  # the bytes that no other file shares
    clone_id: int  # the same for all clones with equal data
    clones: int  # how many files on the volume have this id


def sharing(path):
    """What the file PATH shares with its clones. For a compressed file, APFS does not tell this."""
    # ATTR_BIT_MAP_COUNT; ATTR_CMNEXT_PRIVATESIZE, ATTR_CMNEXT_CLONEID and ATTR_CMNEXT_CLONE_REFCNT
    question = _AttrList(5, 0, 0, 0, 0, 0, 0x8 | 0x100 | 0x1000)
    answer = ctypes.create_string_buffer(24)  # its own length (4 bytes) and the three numbers
    options = 0x1 | 0x20  # FSOPT_NOFOLLOW, FSOPT_ATTR_CMN_EXTENDED
    if _libc.getattrlist(os.fsencode(path), ctypes.byref(question), answer, len(answer), options) != 0:
        raise _error(path)
    return Sharing(*struct.unpack_from("=qQI", answer.raw, 4))


def is_compressed(st):
    return bool(st.st_flags & stat.UF_COMPRESSED)


def compress(path, target):
    """Write a compressed copy of PATH to TARGET. Programs read it like the original: the kernel unpacks it."""
    r = subprocess.run(["ditto", "--hfsCompression", path, target], capture_output=True, text=True)
    if r.returncode != 0:
        raise OSError("could not compress %s: %s" % (path, r.stderr.strip()))


def clone(path, target):
    if _libc.clonefile(os.fsencode(path), os.fsencode(target), 0) != 0:
        raise _error(target)


def copy_marks(source, target):
    """Copy the extended attributes of the folder SOURCE to the folder TARGET.

    cargo marks a `target` folder when it creates it: no backup and no sync to the
    cloud. It does not mark a folder that exists already.
    """
    if _libc.copyfile(os.fsencode(source), os.fsencode(target), None, _COPYFILE_XATTR) != 0:
        raise _error(target)


def _error(path):
    code = ctypes.get_errno()
    return OSError(code, os.strerror(code), path)
