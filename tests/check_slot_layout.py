"""Offline, read-only EN1051 reuse and restore assertions. No game bytes or addresses exported."""

import hashlib
import re
import struct
import sys
import zipfile
from pathlib import Path

import capstone as cs
import pefile

with zipfile.ZipFile(sys.argv[1]) as z:
    src = z.read(next(x for x in z.namelist() if x.lower().endswith("/plantsvszombies.exe")))
assert (
    hashlib.sha256(src).hexdigest() == "5d8a46a2ba095c8539693234dc88da4c2c2ef901a404020721a49c5beaac0eab"
)
pe = pefile.PE(data=src, fast_load=True)
im = pe.get_memory_mapped_image()
base = pe.OPTIONAL_HEADER.ImageBase
md = cs.Cs(cs.CS_ARCH_X86, cs.CS_MODE_32)


def ops(a, count=48):
    return list(md.disasm_lite(im[a - base : a - base + count * 15], a, count))


def called(a, i):
    o = ops(a, i + 1)[i]
    assert o[2] == "call"
    return int(o[3], 16)


lines = (Path(sys.argv[2]) / "src/avz_asm.cpp").read_text(encoding="utf8").splitlines()


def entry(n):
    return int(re.findall(r"0x[0-9a-f]+", lines[n - 1])[0], 16)


sync = entry(459)
ss = called(sync, 110)
sd = called(ss, 4)
se = called(ss, 32)
table = int(re.search(r"\[(0x[\da-f]+)\]", ops(sd)[22][3])[1], 16)

sec = next(s for s in pe.sections if s.Name.startswith(b".text"))
buf = sec.get_data()
start = base + sec.VirtualAddress


def allocs(size):
    tag = b"\x68" + struct.pack("<I", size) if size > 127 else b"\x6a" + bytes([size])
    for m in re.finditer(re.escape(tag), buf):
        addr = start + m.start()
        if ops(addr, 4)[1][2:] == ("push", "0") and ops(addr, 4)[3][2] == "call":
            prev = base + im.rindex(b"\xcc", 0, addr - base) + 1
            r = ops(prev, 80)
            k = next((i for i, x in enumerate(r) if x[0] == addr), None)
            if k and k < 38:
                yield prev, k


if not __debug__:
    raise RuntimeError("enable assertions")


def at(fn, n, m, fragment):
    row = ops(fn, n + 1)[n]
    assert row[2] == m and fragment in row[3], (n, m)


# The layout is tied to this executable and the exact AvZ call sites.
assert sync == entry(503)
assert table - entry(500) == 0x4C
assert int(re.search(r"\[(0x[\da-f]+)\]", ops(sd)[37][3])[1], 16) == table
at(sd, 20, "cmp", "0x69")
at(sd, 23, "lea", "eax*8")
at(ss, 26, "and", "0xffff")
at(ss, 27, "imul", "0xb0")
at(se, 14, "imul", "0x164")
at(se, 18, "mov", "[ebp], ecx")
at(se, 53, "and", "0xffff")
at(se, 58, "mov", "[edx + eax], ebp")
at(sync, 102, "test", "[edi + 0x28]")
assert int(ops(sync, 104)[103][3], 16) == ops(sync, 109)[108][0]
fix = entry(505)
for test, jump, owner, tag in ((20, 26, 27, 328), (42, 52, 54, 344)):
    at(fix, test, "test", hex(tag) + "]")
    at(fix, test + 1, "jne", "")
    assert int(ops(fix, test + 2)[test + 1][3], 16) == ops(fix, jump + 1)[jump][0]
    at(fix, owner, "mov", " + 4], edi")
for i, size in [(13, 348), (18, 332), (45, 44), (53, 176)]:
    fn = called(sync, i)
    at(fn, 72, "mov", "[ebp + 4]")
    at(fn, 74, "imul", hex(size))

# Tail-only free-list pop, followed by payload clear and generation store.
fills = set()
for size in (344, 328, 156):
    candidates = list(allocs(size))
    assert len(candidates) == (2 if size == 156 else 1)
    for fn, j in candidates:
        at(fn, j - 5, "mov", "[eax + ecx + " + hex(size) + "]")
        at(fn, j - 4, "mov", "[esi + 0xc], edx")
        at(fn, j + 2, "push", "edi")
        fills.add(called(fn, j + 3))
        at(fn, j + 7, "mov", "[edi + " + hex(size) + "], eax")
        if size != 156:
            ctor = called(fn, 34)
            at(ctor, 10, "mov", "[edx + 0x768]")
            at(ctor, 11, "mov", "[eax + 4], edx")


def matches(stride, fn):
    # Select a register-immediate multiply by the DataArray stride.
    val = bytes([stride]) if stride < 128 else struct.pack("<I", stride)
    for m in re.finditer(re.escape(val), buf):
        if buf[m.start() - 2] != (107 if stride < 128 else 105):
            continue
        addr = start + m.start() - 2
        r = ops(addr, 6)
        if r[0][2] == "imul" and fn(r):
            yield addr


(sys_pop,) = matches(44, lambda x: x[1][2:] == ("mov", "eax, dword ptr [eax + ecx + 0x28]"))
at(sys_pop, 2, "mov", "[edx + 0xc], eax")
at(sys_pop, 6, "xor", "ecx, ecx")
at(sys_pop, 8, "mov", "[eax + 4], ecx")
at(sys_pop, 21, "mov", "[eax + 0x28], edi")
(cross,) = matches(176, lambda x: x[3][2:] == ("cmp", "dword ptr [esi], eax") and x[4][2] == "je")
emit = called(cross, 5)
at(emit, 14, "mov", "[eax + ecx + 0xac]")
at(emit, 15, "mov", "[edi + 0xc], edx")
at(emit, 19, "push", "0xac")
at(emit, 20, "xor", "ebp, ebp")
at(emit, 21, "push", "ebp")
at(emit, 22, "push", "esi")
fills.add(called(emit, 23))
at(emit, 27, "mov", "[esi + 0xac], eax")
assert len(fills) == 1
print("EN1051 static checks passed: stock fixups, typed definition table, low-ID links, reuse")
