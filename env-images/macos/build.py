"""Build the self-contained guest application for installation in a cold image."""
import hashlib
from pathlib import Path
import sys
import zipfile


def build(target: Path, host: Path | None = None) -> str:
    root = Path(__file__).resolve().parent
    host = host or root.parents[1] / "duplexcua/envs/macos"
    files = {p.relative_to(root).as_posix(): p for p in (root / "guest").rglob("*.py")}
    files["guest/guard/deny.json"] = root / "guest/guard/deny.json"
    for source in (root / "support").rglob("*"):
        if source.suffix in (".js", ".py"):
            files[source.relative_to(root / "support").as_posix()] = source
    files["__main__.py"] = root / "main.py"
    # The guest budgets the exact text the host will render. Build both from the same source.
    for module in ("ax.py", "catalog.py"):
        files["guest/" + module] = host / module
    files["guest/text_tiers.py"] = host.parents[1] / "matching/text_tiers.py"
    with zipfile.ZipFile(target, "w") as archive:
        for name, source in sorted(files.items()):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            archive.writestr(info, source.read_bytes())
    return hashlib.sha256(target.read_bytes()).hexdigest()


if __name__ == "__main__":
    print(build(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else None))
