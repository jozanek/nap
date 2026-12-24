"""Replace the root path inside a cloned `.build` folder.

Build outputs contain the absolute path of the root folder. We replace it in
every file. The two paths must have the same length in bytes, so no offset in
any file moves.

Two kinds of text need care:
- Normal bytes (text files, JSON, SQLite, object files): a plain byte replace.
- Clang module files (`.pcm`): LLVM bitstreams store strings as one number per
  byte, 6 bits at a time ("VBR6"), not byte aligned. A byte search does
  not find them. We search the first 256 KiB of each `.pcm` file as a bit string.
  The patterns of the two paths must have the same length in bits too.
  See `vbr6_bits()` for why this is not the same as the same length in bytes.

We replace the root only where its path ends: before `/`, a quote, a control
byte (such as `\\0` or a newline), or the end of the data. Any other byte can
go on with a longer name in the same folder: `/wt/a` is not the root in
`/wt/a b`, `/wt/a+1` or `/wt/aé`. In a module file, the same rule applies to
the character after the bit pattern.

A file is patched in place and only the 4 KiB blocks that change are written.
On APFS a cloned file keeps sharing all other blocks with the original.
The file time is kept.

SwiftPM makes the files of a git checkout read-only, and some of them hold the
root: `.git/config`, `.git/objects/info/alternates` and the files in
`.git/logs`. With the old root in `alternates`, git in the new worktree would
read its objects from the donor. So we patch them too. A read-only file is made
writable for its owner while we patch it. Then it gets its mode back, because
the clone must equal the donor, except for the root.
"""
import contextlib
import os
import re
import stat

BLOCK = 4096
PCM_HEADER = 256 * 1024
# The bytes before which a path can end. In the builds that we measured, "/", "\0" and '"' follow
# the root. One case is different: the `-working-directory` argument in a `.swiftmodule` file has no
# "\0" after it when the root length is a multiple of 4. Such a root stays. See docs/design.md.
_PATH_END = b"/\"'\x7f" + bytes(range(32))
_AT_PATH_END = rb"(?=[" + re.escape(_PATH_END) + rb"]|\Z)"


def vbr6_bits(path):
    """The bits of a path in a module file, one VBR6 number per byte, low bit first.

    Clang stores a `char` as a signed number. So a byte of 0x80 or more (part of
    a non-ASCII character) becomes a 64-bit number: 13 chunks, 78 bits. An ASCII
    byte takes 2 chunks, 12 bits. We saw this in a real `.pcm` file: the byte
    0xC3 of "é" is stored as 0xffffffffffffffc3.
    """
    bits = []
    for byte in os.fsencode(path):
        v = byte if byte < 128 else byte + (1 << 64) - 256
        while True:
            chunk = v & 31
            v >>= 5
            if v:
                chunk |= 32
            bits.extend((chunk >> k) & 1 for k in range(6))
            if not v:
                break
    return bits


def _bit_string(bits):
    return "".join("1" if b else "0" for b in bits)


def find_bits(data, pattern, limit):
    """Bit offsets where `pattern` (list of bits) occurs in the first `limit` bytes of `data`."""
    region = data[:limit]
    text = bin(int.from_bytes(region, "little"))[2:].zfill(8 * len(region))[::-1]
    needle = _bit_string(pattern)
    found = []
    start = 0
    while True:
        i = text.find(needle, start)
        if i < 0:
            return found
        found.append(i)
        start = i + 1


def set_bits(buf, offset, bits):
    for k, b in enumerate(bits):
        byte, bit = divmod(offset + k, 8)
        if b:
            buf[byte] |= 1 << bit
        else:
            buf[byte] &= ~(1 << bit) & 0xFF


def vbr6_char(data, offset):
    """Read the VBR6 number at bit OFFSET as a character, the opposite of `vbr6_bits()`.

    Return the byte. Return None if the data ends first, or if the number is not
    a character (the string has ended and other data follows).
    """
    value = 0
    for k in range(13):  # a byte takes at most 13 chunks
        if offset + 6 > 8 * len(data):
            return None
        chunk = 0
        for i in range(6):
            byte, bit = divmod(offset + i, 8)
            chunk |= ((data[byte] >> bit) & 1) << i
        offset += 6
        value |= (chunk & 31) << (5 * k)
        if not chunk & 32:
            break
    else:
        return None
    if value < 128:
        return value
    if (1 << 64) - 128 <= value < 1 << 64:
        return value & 0xFF
    return None


@contextlib.contextmanager
def _writable(path):
    """Let the owner write PATH inside the block. The mode is the same again after it, also after an error."""
    mode = stat.S_IMODE(os.stat(path).st_mode)
    if mode & stat.S_IWUSR:
        yield
        return
    os.chmod(path, mode | stat.S_IWUSR)
    try:
        yield
    finally:
        os.chmod(path, mode)


def patch_file(path, old, new, old_bits, new_bits, bit_limit):
    """Patch one file in place. Return (byte replacements, bit replacements).

    The old and the new pattern must have the same length, so no offset moves.
    """
    if len(old) != len(new):
        raise ValueError("the patterns differ in length (%d and %d bytes)" % (len(old), len(new)))
    if len(old_bits) != len(new_bits):
        raise ValueError("the bit patterns differ in length (%d and %d bits)" % (len(old_bits), len(new_bits)))
    with open(path, "rb") as f:
        data = f.read()
    patched, raw = re.subn(re.escape(old) + _AT_PATH_END, lambda m: new, data)
    buf = bytearray(patched)
    bit = 0
    if bit_limit:
        for offset in find_bits(patched, old_bits, bit_limit):
            char = vbr6_char(buf, offset + len(old_bits))
            if char is None or char in _PATH_END:
                set_bits(buf, offset, new_bits)
                bit += 1
    if buf == data:
        return 0, 0
    with _writable(path), open(path, "r+b") as f:
        for start in range(0, len(data), BLOCK):
            if buf[start:start + BLOCK] != data[start:start + BLOCK]:
                f.seek(start)
                f.write(bytes(buf[start:start + BLOCK]))
    return raw, bit


def root_problem(old_root, new_root):
    """Say why NEW_ROOT can not take the place of OLD_ROOT in a build folder, or return None."""
    old, new = os.fsencode(old_root), os.fsencode(new_root)
    if len(old) != len(new):
        return (
            "the root paths differ in length (%d and %d bytes). NEW must have a path of the same length as OLD. "
            "`nap new` makes such a worktree." % (len(old), len(new))
        )
    if len(vbr6_bits(old)) != len(vbr6_bits(new)):
        return (
            "the root paths differ in non-ASCII characters. A module file stores a non-ASCII byte in more bits "
            "than an ASCII byte, so the bit patterns of the two paths have different sizes. "
            "Use ASCII only in the part where the two paths differ."
        )
    return None


_LINK_ADVICE = {
    "OLD": "Use a real folder.",
    "NEW": "Remove the link, not the folder behind it. If a branch tracks the link, remove it from the branch.",
}


def build_problem(build, role):
    """Say why the build folder BUILD can not be cloned or patched, or return None.

    ROLE is "OLD" (the donor) or "NEW" (the worktree that gets the clone). It
    changes the advice: the donor needs a real folder, and NEW needs no `.build`.

    A symlink is the problem. `cp` copies a symlink as a symlink. Then the new
    worktree would share the build folder of the donor, and we would patch the donor.
    """
    # With a trailing slash, `islink` follows the link and says False.
    if os.path.islink(build.rstrip(os.sep)):
        return "%s is a symlink. %s" % (build, _LINK_ADVICE[role])
    return None


def relocate(build, old_root, new_root):
    """Patch every file under `build` (the clone in NEW). Return a dict of counts."""
    problem = root_problem(old_root, new_root) or build_problem(build, "NEW")
    if problem:
        raise ValueError(problem)
    old, new = os.fsencode(old_root), os.fsencode(new_root)
    old_bits, new_bits = vbr6_bits(old_root), vbr6_bits(new_root)
    stats = {"files": 0, "patched": 0, "byte replacements": 0, "bit replacements": 0}
    for dirpath, _dirs, names in os.walk(build, followlinks=False):
        for name in names:
            path = os.path.join(dirpath, name)
            if os.path.islink(path):
                continue
            stats["files"] += 1
            limit = PCM_HEADER if name.endswith(".pcm") else 0
            st = os.stat(path)
            raw, bit = patch_file(path, old, new, old_bits, new_bits, limit)
            if raw or bit:
                stats["patched"] += 1
                stats["byte replacements"] += raw
                stats["bit replacements"] += bit
                os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    return stats
