"""Prepare a private game installation before Wine starts. No command handling."""
from hashlib import sha256
import os
from pathlib import Path
from zipfile import BadZipFile, ZipFile


BINARIES = {
    "PlantsVsZombies.exe": "5d8a46a2ba095c8539693234dc88da4c2c2ef901a404020721a49c5beaac0eab",
    "bass.dll": "3627adef7e04dd7aa9b8e116d0afc11dcee40d0e09d573210a4f86bdc81a80b6",
}
ASSETS = ("main.pak", "properties/partner.xml", "properties/partner.xml.sig",
          "properties/partner_logo.jpg")


def prepare(source, destination, expected_input=None):
    with source.open("rb") as stream:
        # This is the digest of the user's actual file, not a product allowlist.
        if expected_input:
            digest = sha256()
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
            if digest.hexdigest() != expected_input:
                raise ValueError("archive changed during startup")
            stream.seek(0)
        with ZipFile(stream) as archive:
            names = {}
            for entry in archive.infolist():
                if not entry.is_dir():
                    key = entry.filename.replace("\\", "/").casefold()
                    names.setdefault(key, []).append(entry)
            exe = "plantsvszombies.exe"
            roots = [name[:-len(exe)] for name in names
                     if name == exe or name.endswith("/" + exe)]
            if len(roots) != 1:
                raise ValueError("expected one PlantsVsZombies.exe")
            # Only fixed relative destinations are ever written. Never extract
            # arbitrary ZIP entries, save files or additional DLLs.
            for name in (*BINARIES, *ASSETS):
                matches = names.get(roots[0] + name.casefold(), [])
                if len(matches) != 1:
                    raise ValueError(f"missing or ambiguous game file: {name}")
                target = destination / name
                target.parent.mkdir(parents=True, exist_ok=True)
                digest = sha256()
                with archive.open(matches[0]) as src, target.open("xb") as dst:
                    for block in iter(lambda: src.read(1024 * 1024), b""):
                        if name in BINARIES:
                            digest.update(block)
                        dst.write(block)
                if name in BINARIES and digest.hexdigest() != BINARIES[name]:
                    raise ValueError(f"unsupported EN 1051 binary: {name}")


if __name__ == "__main__":
    try:
        prepare(Path("/input.zip"), Path.cwd(), os.getenv("PVZ_INPUT_SHA256"))
    except (BadZipFile, OSError, RuntimeError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else "unreadable or invalid ZIP"
        Path("/out/archive-error").write_text(reason, encoding="utf-8")
        raise SystemExit(reason)
