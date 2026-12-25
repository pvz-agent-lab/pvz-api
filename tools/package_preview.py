"""Assemble an offline development preview using the image named by its CLI."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def package(binary, kit, output):
    info = json.loads(subprocess.check_output([binary, "version"]))
    tag, version = info["worker_image"], info["version"]
    if not (re.fullmatch(r"pvz-worker-wine:[a-zA-Z0-9][a-zA-Z0-9_.-]*", tag)
            and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+-dev", version)):
        raise ValueError("expected development CLI and local Worker tag")
    image = json.loads(subprocess.check_output(["docker", "image", "inspect", tag]))[0]
    labels = image["Config"]["Labels"]
    with tarfile.open(kit) as archive:
        native = json.load(archive.extractfile("native-manifest.json"))
        for name, expected in native["sha256"].items():
            if hashlib.sha256(archive.extractfile(name).read()).hexdigest() != expected:
                raise ValueError("bad kit file " + name)
    sums = dict(reversed(line.strip().split(None, 1)) for line in labels["lab.pvz.checksums"].split(";") if line.strip())
    if (native["api_revision"] != labels["lab.pvz.api"] or
            native["avz_revision"] != labels["lab.pvz.avz"] or
            native["bridge"] != labels["lab.pvz.runtime"] or
            native["selfcheck"] != "passed" or
            any(native["sha256"].get(name) != value for name, value in sums.items()) or
            "pkg/libavz.dll" not in sums):
        raise ValueError("Worker and kit disagree")
    output.mkdir(mode=0o700, exist_ok=False)
    cli = output / "pvz-linux-amd64"
    shutil.copyfile(binary, cli)
    shutil.copyfile(kit, output / "worker-kit.tar.gz")
    image_file = output / "pvz-worker-wine-linux-amd64.tar.gz"
    with image_file.open("wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=1) as out:
        with subprocess.Popen(["docker", "save", tag], stdout=subprocess.PIPE) as proc:
            shutil.copyfileobj(proc.stdout, out, 1024 * 1024)
            if proc.wait():
                raise RuntimeError("docker save failed")
    if json.loads(subprocess.check_output(["docker", "image", "inspect", tag]))[0]["Id"] != image["Id"]:
        raise RuntimeError("image tag changed during export")
    template = (Path(__file__).resolve().parents[1] / "install.sh").read_text()
    values = dict(version=version, image=tag, image_id=image["Id"], binary=sha(cli))
    for key, value in values.items():
        template, n = re.subn("^  " + key + "=.*$", "  " + key + "=" + value, template, flags=re.M)
        if n != 1:
            raise ValueError("unrecognized installer variable " + key)
    prefix = "fetch " + image_file.name + " "
    template, n = re.subn(re.escape(prefix) + "[a-f0-9]{64}", prefix + sha(image_file), template)
    if n != 1:
        raise ValueError("unrecognized installer image digest")
    (output / "install.sh").write_text(template)
    manifest = dict(**values, published=False, native=native, game_included=False)
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    lines = [sha(p) + "  " + p.name + "\n" for p in sorted(output.iterdir())]
    (output / "SHA256SUMS").write_text("".join(lines))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("binary", "kit", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    package(args.binary.resolve(), args.kit, args.output)
