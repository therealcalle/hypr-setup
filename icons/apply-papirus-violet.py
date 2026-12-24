import os
from pathlib import Path
import shutil

source = Path("/usr/share/icons/Papirus/64x64/places")
index = Path(__file__).parent / "Papirus-Dark-Violet/index.theme"
data = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share")))
destination = data / "icons/Papirus-Dark-Violet"
aliases = {}
for icon in sorted(source.glob("*.svg")):
    if not icon.is_symlink() or "-blue" in icon.stem:
        continue
    name = icon.resolve(strict=True).name
    if name.startswith(("folder-blue", "user-blue")):
        violet = source / name.replace("-blue", "-violet", 1)
        if violet.is_file():
            aliases[icon.name] = violet.resolve(strict=True)
if "folder.svg" not in aliases or "user-home.svg" not in aliases:
    raise SystemExit("Required Papirus violet folder icons are missing; install papirus-icon-theme first.")

places = destination / "scalable/places"
for name, target in aliases.items():
    link = places / name
    if (link.exists() or link.is_symlink()) and (
        not link.is_symlink() or link.resolve() != target
    ):
        raise SystemExit(f"Refusing to overwrite an existing icon: {link}")
installed_index = destination / "index.theme"
if installed_index.exists() and installed_index.read_bytes() != index.read_bytes():
    raise SystemExit(f"Refusing to overwrite an existing theme: {installed_index}")

places.mkdir(parents=True, exist_ok=True)
shutil.copyfile(index, installed_index)
for name, target in aliases.items():
    link = places / name
    if not link.is_symlink():
        link.symlink_to(target)
print(f"Installed {len(aliases)} violet folder aliases in {destination}")
