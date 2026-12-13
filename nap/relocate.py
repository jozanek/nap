"""Replace the root path inside a cloned `.build` folder.

Build outputs contain the absolute path of the root folder. We replace it in
every file. The two paths must have the same length, so no offset in any file
moves.

Two kinds of text need care:
- Normal bytes (text files, JSON, SQLite, object files): a plain byte replace.
- Clang module files (`.pcm`): LLVM bitstreams store strings as one number per
  character, 6 bits at a time ("VBR6"), not byte aligned. A byte search does
  not find them. We search the first 256 KiB of each `.pcm` file as a bit string.

A file is patched in place and only the 4 KiB blocks that change are written.
On APFS a cloned file keeps sharing all other blocks with the original.
The file time is kept.
"""
import os
import re

BLOCK = 4096
PCM_HEADER = 256 * 1024
# Do not match a longer name that starts with the root (`/wt/a` in `/wt/ab`).
_NAME_CHAR = rb"(?![A-Za-z0-9_.\-])"


def vbr6_bits(text):
    """The bits of `text`, one VBR6 number per character, low bit first."""
    bits = []
    for ch in text:
        v = ord(ch)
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


def patch_file(path, old, new, old_bits, new_bits, bit_limit):
    """Patch one file in place. Return (byte replacements, bit replacements)."""
    with open(path, "rb") as f:
        data = f.read()
    pattern = re.compile(re.escape(old) + _NAME_CHAR)
    raw = len(pattern.findall(data))
    buf = bytearray(pattern.sub(lambda m: new, data)) if raw else bytearray(data)
    bit = 0
    if bit_limit:
        for offset in find_bits(bytes(buf), old_bits, bit_limit):
            set_bits(buf, offset, new_bits)
            bit += 1
    if buf == data:
        return 0, 0
    with open(path, "r+b") as f:
        for start in range(0, len(data), BLOCK):
            if buf[start:start + BLOCK] != data[start:start + BLOCK]:
                f.seek(start)
                f.write(bytes(buf[start:start + BLOCK]))
    return raw, bit


def relocate(build, old_root, new_root):
    """Patch every file under `build`. Return a dict of counts."""
    if len(old_root) != len(new_root):
        raise ValueError("the two root paths must have the same length")
    old, new = old_root.encode(), new_root.encode()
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
