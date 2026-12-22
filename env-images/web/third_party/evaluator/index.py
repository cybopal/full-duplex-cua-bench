"""Write the notice index from inside the browser image."""
import csv
import hashlib
from importlib import metadata
import json
from pathlib import Path
import subprocess
import sys


def packages():
    fields = r"${db:Status-Abbrev}\t${Package}\t${Version}\t${source:Package}\t${source:Version}\n"
    for line in subprocess.check_output(["dpkg-query", "-W", "-f=" + fields], text=True).splitlines():
        state, name, version, source, sv = line.split("\t")
        if state.startswith("ii"):
            yield "deb", name, version, source, sv, [Path("/usr/share/doc") / name / "copyright"]
    for pkg in metadata.distributions():
        files = [pkg.locate_file(p) for p in pkg.files or []
                 if any(w in p.name.lower() for w in ("license", "licence", "notice", "copying"))]
        if pkg.metadata["Name"].lower() == "flatbuffers":
            files.append(Path("/opt/fdcua/flatbuffers-LICENSE"))
        yield "python", pkg.metadata["Name"], pkg.version, "", "", files
    yield "asset", "silero_vad.onnx", "6.2.3", "", "", [
        Path("/opt/fdcua/silero_vad-6.2.3.dist-info/licenses/LICENSE")]
    for p in Path("/usr/local/lib/node_modules").rglob("package.json"):
        if p.parents[1].name != "node_modules" and not (
                p.parents[1].name.startswith("@") and p.parents[2].name == "node_modules"):
            continue
        info = json.loads(p.read_bytes())
        files = [n for n in p.parent.iterdir() if n.is_file() and
                 n.name.lower().startswith(("license", "licence", "copying", "notice", "thirdpartynotices"))]
        yield "npm", info["name"], info["version"], "", "", files
    lib = Path(sys.base_prefix) / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}"
    yield "runtime", "CPython", sys.version.split()[0], "", "", [lib / "LICENSE.txt"]
    node = subprocess.check_output(["/usr/local/bin/node", "--version"], text=True).strip()
    yield "runtime", "Node.js", node, "", "", [Path("/usr/local/share/doc/node/LICENSE")]


def main():
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(("kind", "name", "version", "deb_source", "deb_source_version", "notice", "sha256"))
    for kind, name, version, source, sv, files in sorted(packages()):
        if not files:
            raise ValueError(f"missing notice for {name}")
        for path in sorted(files):
            data = path.read_bytes()
            if not data:
                raise ValueError(f"empty notice at {path}")
            writer.writerow((kind, name, version, source, sv, path.resolve(), hashlib.sha256(data).hexdigest()))


if __name__ == "__main__":
    main()
