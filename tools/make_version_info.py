"""Write file_version_info.txt for PyInstaller (--version-file) from LAUNCHER_VERSION in launcher.py."""
import re
from pathlib import Path

root = Path(__file__).resolve().parent.parent
ver = re.search(r'LAUNCHER_VERSION = "([^"]+)"', (root / "launcher.py").read_text(encoding="utf-8")).group(1)
parts = [int(x) for x in re.findall(r"\d+", ver)][:4]
parts += [0] * (4 - len(parts))
t = tuple(parts)
(root / "file_version_info.txt").write_text(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={t}, prodvers={t}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'Blixifyyy'),
      StringStruct('FileDescription', 'Cobbleverse Launcher'),
      StringStruct('FileVersion', '{ver}'),
      StringStruct('InternalName', 'CobbleverseLauncher'),
      StringStruct('LegalCopyright', 'Open source - github.com/Blixifyyy/cobbleverse-launcher'),
      StringStruct('OriginalFilename', 'CobbleverseLauncher.exe'),
      StringStruct('ProductName', 'Cobbleverse Launcher'),
      StringStruct('ProductVersion', '{ver}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""", encoding="utf-8")
print("file_version_info.txt for", ver)
