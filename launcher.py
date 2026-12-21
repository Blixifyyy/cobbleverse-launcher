"""
Cobbleverse Launcher - a private launcher for one Minecraft server.

* Looks: an HTML/CSS interface (ui/) in a native window (pywebview + Edge WebView2).
* Sign-in: handled by a hidden, portable copy of Prism Launcher, which already has
  Microsoft's approval to sign players in. No Azure app needed.
* Modpack: Cobbleverse is installed from Modrinth into a Prism instance. PLAY never
  updates it; updates happen only from the Updates window.
* Join: Prism is started with --launch <instance> --server <address>.

Settings: config.json (next to the .exe wins over the bundled one).
Data: %APPDATA%\\CobbleverseLauncher
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

LAUNCHER_VERSION = "2.4.1"
USER_AGENT = f"CobbleverseLauncher/{LAUNCHER_VERSION} (private launcher)"
MODRINTH_API = "https://api.modrinth.com/v2"
PRISM_REPO = "PrismLauncher/PrismLauncher"
INSTANCE_ID = "cobbleverse"

# Files the player owns; the modpack never overwrites them once they exist.
USER_OWNED_FILES = {"options.txt", "servers.dat", "optionsof.txt", "optionsshaders.txt"}


# --------------------------------------------------------------------------- paths / config

def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).parent


def bundled_dir() -> Path:
    return Path(getattr(sys, "_MEIPASS", app_dir()))


def load_config() -> dict:
    for p in (app_dir() / "config.json", bundled_dir() / "config.json"):
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
    raise FileNotFoundError("config.json not found")


CONFIG = load_config()
DATA = Path(os.environ.get("APPDATA", Path.home())) / "CobbleverseLauncher"
PRISM_DIR = DATA / "prism"
INSTANCE_DIR = PRISM_DIR / "instances" / INSTANCE_ID
GAME_DIR = INSTANCE_DIR / "minecraft"
CACHE = DATA / "cache"
SETTINGS_FILE = DATA / "settings.json"
INSTALLED_FILE = DATA / "installed.json"
PRISM_FILE = DATA / "prism.json"
for d in (GAME_DIR, CACHE):
    d.mkdir(parents=True, exist_ok=True)


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)


def split_address(addr: str) -> tuple[str, int]:
    host, _, port = addr.strip().rpartition(":")
    if not host or not port.isdigit():
        return addr.strip(), 25565
    return host, int(port)


def total_ram_gb() -> int:
    try:
        if os.name == "nt":
            import ctypes

            class MEMSTAT(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = MEMSTAT()
            m.dwLength = ctypes.sizeof(MEMSTAT)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return max(4, round(m.ullTotalPhys / 1024 ** 3))
        return max(4, round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024 ** 3))
    except Exception:  # noqa: BLE001
        return 16


# --------------------------------------------------------------------------- downloads

session = requests.Session()
session.headers["User-Agent"] = USER_AGENT


def sha1_of(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(urls: list[str], dest: Path, sha1: str | None = None, on_bytes=None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    last_err: Exception | None = None
    for url in urls:
        for _attempt in range(3):
            try:
                tmp = dest.with_name(dest.name + ".part")
                with session.get(url, stream=True, timeout=60) as r:
                    r.raise_for_status()
                    total = int(r.headers.get("Content-Length") or 0)
                    done = 0
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_content(1 << 16):
                            f.write(chunk)
                            done += len(chunk)
                            if on_bytes and total:
                                on_bytes(done, total)
                if sha1 and sha1_of(tmp) != sha1:
                    raise IOError(f"checksum mismatch for {dest.name}")
                tmp.replace(dest)
                return
            except Exception as e:  # noqa: BLE001
                last_err = e
    raise RuntimeError(f"Could not download {dest.name}: {last_err}")


def safe_join(root: Path, rel: str) -> Path:
    p = (root / rel).resolve()
    if root.resolve() not in p.parents and p != root.resolve():
        raise RuntimeError(f"Tried to write outside its folder: {rel}")
    return p


# --------------------------------------------------------------------------- INI helper (Prism .cfg files)

def ini_set(path: Path, values: dict) -> None:
    """Set keys in a Prism-style INI file, keeping everything else Prism wrote."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    if not any(l.strip() == "[General]" for l in lines):
        lines.insert(0, "[General]")
    pending = dict(values)
    for i, line in enumerate(lines):
        key = line.split("=", 1)[0].strip()
        if "=" in line and key in pending:
            lines[i] = f"{key}={pending.pop(key)}"
    gen = next(i for i, l in enumerate(lines) if l.strip() == "[General]")
    for k, v in pending.items():
        lines.insert(gen + 1, f"{k}={v}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------- Prism Launcher (does Microsoft sign-in + launching)

def prism_exe() -> Path | None:
    name = "prismlauncher.exe" if os.name == "nt" else "prismlauncher"
    for p in [PRISM_DIR / name, *PRISM_DIR.glob(f"*/{name}")]:
        if p.exists():
            return p
    return None


def latest_prism_release() -> dict:
    r = session.get(f"https://api.github.com/repos/{PRISM_REPO}/releases/latest", timeout=30)
    r.raise_for_status()
    rel = r.json()
    asset = next((a for a in rel["assets"]
                  if a["name"].startswith("PrismLauncher-Windows-MSVC-Portable-") and a["name"].endswith(".zip")),
                 None)
    if asset is None:
        raise RuntimeError("Couldn't find the Windows portable download of Prism Launcher.")
    return {"version": rel["tag_name"], "url": asset["browser_download_url"], "name": asset["name"]}


def install_prism(ui: "Api", release: dict | None = None) -> None:
    release = release or latest_prism_release()
    ui.emit(status=f"Downloading game engine (Prism Launcher {release['version']})...", progress=0)
    zpath = CACHE / release["name"]
    download([release["url"]], zpath, on_bytes=lambda d, t: ui.emit(progress=d / t))
    ui.emit(status="Unpacking game engine...", progress=None)
    with zipfile.ZipFile(zpath) as zf:
        for m in zf.infolist():
            dest = safe_join(PRISM_DIR, m.filename)
            if m.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(m) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
    zpath.unlink(missing_ok=True)
    exe = prism_exe()
    ((exe.parent if exe else PRISM_DIR) / "portable.txt").touch()
    write_json(PRISM_FILE, {"version": release["version"]})


def configure_prism(ram_gb: int) -> None:
    exe = prism_exe()
    root = exe.parent if exe else PRISM_DIR
    # Answer Prism's setup questions in advance; only the Microsoft sign-in is left for first PLAY.
    ini_set(root / "prismlauncher.cfg", {
        "Language": "en_US",
        "ApplicationTheme": "dark",
        "IconTheme": "pe_colored",
        "AutomaticJavaDownload": "true",
        "AutomaticJavaSwitch": "true",
        "UserAskedAboutAutomaticJavaDownload": "true",
        "ShowConsole": "false",
        "AutoCloseConsole": "true",
        "ShowConsoleOnError": "true",
        "InstanceDir": "instances",
    })
    jvm = " ".join(CONFIG.get("extra_jvm_args", []))
    ini_set(INSTANCE_DIR / "instance.cfg", {
        "InstanceType": "OneSix",
        "name": CONFIG.get("server_name", "Cobbleverse"),
        "OverrideMemory": "true",
        "MaxMemAlloc": str(ram_gb * 1024),
        "MinMemAlloc": str(min(ram_gb, 2) * 1024),
        "OverrideJavaArgs": "true" if jvm else "false",
        "JvmArgs": jvm,
        "AutomaticJava": "true",
    })


def write_pack_profile(deps: dict) -> None:
    uid = {"fabric-loader": "net.fabricmc.fabric-loader", "quilt-loader": "org.quiltmc.quilt-loader",
           "neoforge": "net.neoforged", "forge": "net.minecraftforge"}
    components = [{"uid": "net.minecraft", "version": deps["minecraft"], "important": True}]
    for k, u in uid.items():
        if k in deps:
            components.append({"uid": u, "version": deps[k]})
    # Prism adds intermediary mappings etc. itself when it resolves the pack.
    write_json(INSTANCE_DIR / "mmc-pack.json", {"formatVersion": 1, "components": components})


# --------------------------------------------------------------------------- modpack

def list_modpack_versions() -> list[dict]:
    slug = CONFIG["modrinth_project"]
    r = session.get(f"{MODRINTH_API}/project/{slug}/version", timeout=30)
    r.raise_for_status()
    versions = r.json()
    if not versions:
        raise RuntimeError(f"No versions found for Modrinth project '{slug}'")
    return versions


def find_version(versions: list[dict], wanted: str) -> dict:
    wanted = wanted.strip()
    if wanted.lower() == "latest":
        releases = [v for v in versions if v.get("version_type") == "release"]
        return (releases or versions)[0]
    for v in versions:
        if wanted in (v["version_number"], v["id"], v["name"]):
            return v
    raise RuntimeError(f"Modpack version '{wanted}' not found. Available: "
                       + ", ".join(v["version_number"] for v in versions[:10]))


def install_modpack(ui: "Api", version: dict, seed: Path | None = None) -> None:
    """Install a version. `seed` = another install whose identical mod files are copied instead of downloaded."""
    installed = read_json(INSTALLED_FILE, {})
    num = version["version_number"]
    pack_file = next((f for f in version["files"] if f.get("primary")), version["files"][0])
    mrpack = CACHE / pack_file["filename"]
    if not mrpack.exists() or sha1_of(mrpack) != pack_file["hashes"]["sha1"]:
        ui.emit(status=f"Downloading Cobbleverse {num}...", progress=0)
        download([pack_file["url"]], mrpack, pack_file["hashes"]["sha1"],
                 on_bytes=lambda d, t: ui.emit(progress=d / t))

    with zipfile.ZipFile(mrpack) as zf:
        index = json.loads(zf.read("modrinth.index.json"))

        files = [f for f in index["files"] if f.get("env", {}).get("client", "required") == "required"]
        new_hashes: dict[str, str] = {}
        todo = []
        ui.emit(status="Checking mod files...", progress=None)
        reuse = seed_index(seed, {f.get("fileSize") for f in files}) if seed else {}
        reused = 0
        for f in files:
            rel = f["path"].replace("\\", "/")
            dest = safe_join(GAME_DIR, rel)
            sha = f["hashes"]["sha1"]
            new_hashes[rel] = sha
            if dest.exists() and sha1_of(dest) == sha:
                continue
            if sha in reuse:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(reuse[sha], dest)
                reused += 1
                continue
            todo.append((f["downloads"], dest, sha))
        if reused:
            ui.emit(status=f"Reused {reused} mod files from your other install")

        if todo:
            ui.emit(status=f"Downloading {len(todo)} mods...", progress=0)
            with ThreadPoolExecutor(max_workers=8) as pool:
                futures = [pool.submit(download, *t) for t in todo]
                for n, fut in enumerate(as_completed(futures), 1):
                    fut.result()
                    ui.emit(status=f"Downloading mods  {n}/{len(todo)}", progress=n / len(todo))

        ui.emit(status="Applying modpack configs...", progress=None)
        for prefix in ("overrides/", "client-overrides/"):
            for name in zf.namelist():
                if not name.startswith(prefix) or name.endswith("/"):
                    continue
                rel = name[len(prefix):]
                dest = safe_join(GAME_DIR, rel)
                if rel in USER_OWNED_FILES and dest.exists():
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(name) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
                if rel not in USER_OWNED_FILES:
                    new_hashes.setdefault(rel, "override")

    for rel in set(installed.get("hashes", {})) - set(new_hashes):
        p = GAME_DIR / rel
        if p.is_file():
            p.unlink()

    write_pack_profile(index["dependencies"])
    write_json(INSTALLED_FILE, {"modrinth_version_id": version["id"], "version_number": num,
                                "minecraft": index["dependencies"].get("minecraft"), "hashes": new_hashes})
    ensure_server_in_list()
    ui.emit(status=f"Cobbleverse {num} installed", progress=1)


def prepare_game(ui: "Api") -> None:
    """PLAY never updates. First run installs the config version; later runs only repair."""
    migrate_v1()
    if prism_exe() is None:
        install_prism(ui)
    installed = read_json(INSTALLED_FILE, {})
    if installed.get("modrinth_version_id") and (INSTANCE_DIR / "mmc-pack.json").exists():
        missing = [p for p in installed.get("hashes", {}) if not (GAME_DIR / p).exists()]
        if not missing:
            return
        ui.emit(status=f"Repairing {len(missing)} missing files...")
        r = session.get(f"{MODRINTH_API}/version/{installed['modrinth_version_id']}", timeout=30)
        r.raise_for_status()
        install_modpack(ui, r.json())
        return
    ui.emit(status="First run - fetching Cobbleverse...", progress=None)
    seed = read_json(SETTINGS_FILE, {}).get("import_from")
    install_modpack(ui, find_version(list_modpack_versions(), str(CONFIG.get("modpack_version", "latest"))),
                    seed=Path(seed) if seed and Path(seed).is_dir() else None)


def migrate_v1() -> None:
    """v1 kept the game in DATA/instance. Move worlds/settings over once."""
    old = DATA / "instance"
    if old.is_dir() and not (DATA / ".migrated").exists():
        for name in ("saves", "options.txt", "servers.dat", "screenshots", "resourcepacks", "shaderpacks"):
            src = old / name
            if src.exists() and not (GAME_DIR / name).exists():
                shutil.move(str(src), str(GAME_DIR / name))
        (DATA / ".migrated").touch()
        INSTALLED_FILE.unlink(missing_ok=True)  # old file list pointed at the old folder


# --------------------------------------------------------------------------- servers.dat (minimal NBT)

def _nbt_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack(">H", len(b)) + b


def ensure_server_in_list() -> None:
    path = GAME_DIR / "servers.dat"
    if path.exists():
        return
    entry = (b"\x08" + _nbt_str("name") + _nbt_str(CONFIG["server_name"])
             + b"\x08" + _nbt_str("ip") + _nbt_str(CONFIG["server_address"])
             + b"\x01" + _nbt_str("acceptTextures") + b"\x01" + b"\x00")
    path.write_bytes(b"\x0a" + _nbt_str("") + b"\x09" + _nbt_str("servers") + b"\x0a"
                     + struct.pack(">i", 1) + entry + b"\x00")


# --------------------------------------------------------------------------- server status (Minecraft server list ping)

def _varint(n: int) -> bytes:
    out = b""
    n &= 0xFFFFFFFF
    while True:
        b = n & 0x7F
        n >>= 7
        out += bytes([b | (0x80 if n else 0)])
        if not n:
            return out


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise IOError("connection closed")
        buf += chunk
    return buf


def _read_varint(sock: socket.socket) -> int:
    n = shift = 0
    while True:
        b = _recv_exact(sock, 1)[0]
        n |= (b & 0x7F) << shift
        if not b & 0x80:
            return n
        shift += 7
        if shift > 35:
            raise IOError("bad varint")


def _flatten_motd(d) -> str:
    if isinstance(d, str):
        return d
    if isinstance(d, list):
        return "".join(_flatten_motd(x) for x in d)
    if isinstance(d, dict):
        return d.get("text", "") + "".join(_flatten_motd(x) for x in d.get("extra", []))
    return ""


def knock_server(address: str, timeout: float = 5.0) -> None:
    """Wake a sleeping AMP server by starting a player login on the game port (what blixi.xyz does too).
    AMP's sleep mode boots the real server when someone tries to join."""
    host, port = split_address(address)
    with socket.create_connection((host, port), timeout=timeout) as s:
        s.settimeout(timeout)
        h, name = host.encode(), b"WakeUp"
        hs = b"\x00" + _varint(767) + _varint(len(h)) + h + struct.pack(">H", port) + _varint(2)
        login = b"\x00" + _varint(len(name)) + name + os.urandom(16)
        s.sendall(_varint(len(hs)) + hs + _varint(len(login)) + login)
        try:
            s.recv(256)  # AMP answers with a "server is starting" disconnect
        except OSError:
            pass


def site_status() -> dict | None:
    """Status from blixi.xyz, which also knows when AMP has the server asleep or starting."""
    url = CONFIG.get("status_api", "").strip()
    if not url:
        return None
    r = session.get(url, timeout=8)
    r.raise_for_status()
    d = r.json()
    return d if isinstance(d, dict) and "online" in d else None


def server_status() -> dict:
    """Best view of the server: blixi.xyz for sleeping/starting, a direct ping for latency and names."""
    site = None
    try:
        site = site_status()
    except Exception:  # noqa: BLE001 - site down: fall back to pinging the server ourselves
        site = None
    if site and (site.get("sleeping") or site.get("starting")):
        return {"online": False, "sleeping": bool(site.get("sleeping")), "starting": bool(site.get("starting")),
                "players": 0, "max": 0, "source": "blixi.xyz"}
    try:
        d = ping_server(CONFIG["server_address"])
        d["source"] = "ping"
        return d
    except Exception as e:  # noqa: BLE001
        if site and site.get("online"):  # site can see it even if this PC's ping failed
            return {"online": True, "players": site.get("players", 0), "max": site.get("max", 0),
                    "motd": site.get("motd") or "", "version": site.get("version") or "", "names": [],
                    "ping": None, "source": "blixi.xyz"}
        return {"online": False, "error": str(e), "source": "blixi.xyz" if site else "ping"}


def wake_and_wait(ui: "Api", limit_s: int = 240) -> bool:
    """Knock until the server is up. Returns True once it answers."""
    start = time.time()
    last_knock = 0.0
    while time.time() - start < limit_s:
        st = server_status()
        if st.get("online"):
            return True
        if not st.get("starting") and time.time() - last_knock > 45:
            try:
                knock_server(CONFIG["server_address"])
            except OSError:
                pass
            last_knock = time.time()
        waited = int(time.time() - start)
        ui.emit(status=f"Waking up the server...  {waited // 60}:{waited % 60:02d}", progress=None,
                server={**st, "starting": True})
        time.sleep(5)
    return False


def ping_server(address: str, timeout: float = 4.0) -> dict:
    host, port = split_address(address)
    start = time.perf_counter()
    with socket.create_connection((host, port), timeout=timeout) as s:
        s.settimeout(timeout)
        h = host.encode()
        hs = b"\x00" + _varint(767) + _varint(len(h)) + h + struct.pack(">H", port) + _varint(1)
        s.sendall(_varint(len(hs)) + hs + b"\x01\x00")
        _read_varint(s)  # packet length
        if _read_varint(s) != 0:
            raise IOError("unexpected packet")
        data = json.loads(_recv_exact(s, _read_varint(s)).decode("utf-8", "replace"))
    players = data.get("players", {})
    return {"online": True, "players": players.get("online", 0), "max": players.get("max", 0),
            "names": [p.get("name") for p in players.get("sample", []) or []][:8],
            "version": data.get("version", {}).get("name", ""),
            "motd": re.sub(r"§.", "", _flatten_motd(data.get("description", ""))).strip(),
            "ping": round((time.perf_counter() - start) * 1000)}


# --------------------------------------------------------------------------- existing installs (other launchers)

# What gets copied from another install. Mods are NOT copied as-is: identical files are reused by hash,
# so you always end up with exactly the server's modpack version.
IMPORT_ITEMS = ["saves", "options.txt", "optionsof.txt", "optionsshaders.txt", "servers.dat",
                "screenshots", "resourcepacks", "shaderpacks", "schematics",
                "journeymap", "XaeroWorldMap", "XaeroWaypoints", "config/jei"]


def _game_dir(inst: Path) -> Path | None:
    for d in (inst, inst / "minecraft", inst / ".minecraft", inst / "instance"):
        if (d / "mods").is_dir() or (d / "saves").is_dir() or (d / "options.txt").exists():
            return d
    return None


def _ini_get(path: Path) -> dict:
    out = {}
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line and not line.startswith("["):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def _modrinth_app_links(app_dir: Path) -> dict:
    """{profile folder: (name, project_id, version_id)} from the Modrinth App database (old and new layout)."""
    db = app_dir / "app.db"
    if not db.exists():
        return {}
    out: dict = {}
    try:
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=2)
        try:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if {"instances", "instance_links"} <= tables:
                q = ("SELECT i.path, i.name, l.modrinth_project_id, l.modrinth_version_id "
                     "FROM instances i LEFT JOIN instance_links l ON l.instance_id = i.id")
            elif "profiles" in tables:
                q = "SELECT path, name, linked_project_id, linked_version_id FROM profiles"
            else:
                return {}
            for path, name, proj, ver in con.execute(q):
                out[path] = (name, proj, ver)
        finally:
            con.close()
    except sqlite3.Error:
        return {}
    return out


def find_existing_installs(project_id: str | None = None, versions: list[dict] | None = None) -> list[dict]:
    """Look for Cobbleverse in other launchers on this PC."""
    appdata = Path(os.environ.get("APPDATA", Path.home()))
    home = Path.home()
    by_id = {v["id"]: v["version_number"] for v in (versions or [])}
    found: list[dict] = []

    def matches(*names) -> bool:
        return any(n and "cobbleverse" in str(n).lower() for n in names)

    def add(launcher: str, name: str, inst: Path, version: str | None = None) -> None:
        gd = _game_dir(inst)
        if gd is None:
            return
        try:
            if DATA.resolve() in gd.resolve().parents:
                return  # that's us
        except OSError:
            return
        saves = gd / "saves"
        mods = gd / "mods"
        found.append({
            "launcher": launcher, "name": name, "path": str(gd), "version": version,
            "worlds": sum(1 for p in saves.iterdir() if p.is_dir()) if saves.is_dir() else 0,
            "mods": sum(1 for p in mods.iterdir() if p.suffix == ".jar") if mods.is_dir() else 0,
            "modified": max((gd / f).stat().st_mtime for f in ("options.txt", "mods", ".") if (gd / f).exists()),
        })

    # Modrinth App (current and old folder name)
    for app in (appdata / "ModrinthApp", appdata / "com.modrinth.theseus"):
        links = _modrinth_app_links(app)
        prof_root = app / "profiles"
        if not prof_root.is_dir():
            continue
        for inst in prof_root.iterdir():
            name, proj, ver = links.get(inst.name, (inst.name, None, None))
            if matches(inst.name, name) or (project_id and proj == project_id):
                add("Modrinth App", name, inst, by_id.get(ver or ""))

    # Prism / PolyMC / MultiMC-style launchers
    for launcher, root in (("Prism Launcher", appdata / "PrismLauncher"), ("PolyMC", appdata / "PolyMC")):
        inst_root = root / "instances"
        if not inst_root.is_dir():
            continue
        for inst in inst_root.iterdir():
            cfg = _ini_get(inst / "instance.cfg")
            if matches(inst.name, cfg.get("name"), cfg.get("ManagedPackName")) or \
                    (project_id and cfg.get("ManagedPackID") == project_id):
                add(launcher, cfg.get("name", inst.name), inst,
                    by_id.get(cfg.get("ManagedPackVersionID", "")) or cfg.get("ManagedPackVersionName"))

    # CurseForge (default folder, plus moved folders on other drives)
    for cf in curseforge_roots():
        for inst in cf.iterdir():
            meta = read_json(inst / "minecraftinstance.json", {})
            pack = meta.get("installedModpack") or {}
            pfile = pack.get("installedFile") or {}
            if matches(inst.name, meta.get("name"), pack.get("name"), pfile.get("displayName"), pfile.get("fileName")):
                add("CurseForge", meta.get("name", inst.name), inst, curseforge_pack_version(meta))

    # GDLauncher, ATLauncher
    for launcher, root in (("GDLauncher", appdata / "gdlauncher_carbon" / "data" / "instances"),
                           ("GDLauncher", appdata / "gdlauncher_next" / "instances"),
                           ("ATLauncher", appdata / "ATLauncher" / "instances")):
        if root.is_dir():
            for inst in root.iterdir():
                if matches(inst.name):
                    add(launcher, inst.name, inst)

    # Official Minecraft Launcher profiles with their own game folder
    lp = read_json(appdata / ".minecraft" / "launcher_profiles.json", {})
    for prof in (lp.get("profiles") or {}).values():
        gd = prof.get("gameDir")
        if gd and matches(prof.get("name"), gd) and Path(gd).is_dir():
            add("Minecraft Launcher", prof.get("name") or Path(gd).name, Path(gd))

    seen, unique = set(), []
    for f in sorted(found, key=lambda x: -x["modified"]):
        if f["path"] not in seen:
            seen.add(f["path"])
            unique.append(f)
    return unique


def curseforge_roots() -> list[Path]:
    """CurseForge's Instances folder: the default one, and the usual spots if it was moved to another drive."""
    cands = [Path.home() / "curseforge" / "minecraft" / "Instances"]
    if os.name == "nt":
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            drive = Path(f"{letter}:/")
            try:
                if not drive.exists():
                    continue
            except OSError:
                continue
            for sub in ("CurseForge", "Games/CurseForge", "Program Files/CurseForge", "curseforge/minecraft"):
                cands += [drive / sub / "minecraft" / "Instances", drive / sub / "Instances"]
    seen, out = set(), []
    for c in cands:
        try:
            key = str(c.resolve()).lower()
            if c.is_dir() and key not in seen:
                seen.add(key)
                out.append(c)
        except OSError:
            pass
    return out


def curseforge_pack_version(meta: dict) -> str | None:
    """Pull the modpack version (e.g. 1.7.42) out of minecraftinstance.json, skipping the Minecraft version."""
    pack = meta.get("installedModpack") or {}
    pfile = pack.get("installedFile") or {}
    mc = str(meta.get("gameVersion") or (meta.get("baseModLoader") or {}).get("minecraftVersion") or "")
    for text in (pfile.get("displayName"), pfile.get("fileName"), meta.get("name")):
        if not text:
            continue
        nums = [n for n in re.findall(r"\d+\.\d+(?:\.\d+)*", str(text)) if n != mc]
        if nums:
            return nums[-1]
    return None


def describe_folder(path: str) -> dict | None:
    """For a folder the player picked by hand: find its game folder and say what's in it."""
    root = Path(path)
    gd = _game_dir(root)
    if gd is None:
        return None
    meta = read_json(root / "minecraftinstance.json", {}) or read_json(gd / "minecraftinstance.json", {})
    saves, mods = gd / "saves", gd / "mods"
    return {"launcher": "CurseForge" if meta else "Folder you picked",
            "name": meta.get("name") or root.name, "path": str(gd),
            "version": curseforge_pack_version(meta) if meta else None,
            "worlds": sum(1 for p in saves.iterdir() if p.is_dir()) if saves.is_dir() else 0,
            "mods": sum(1 for p in mods.iterdir() if p.suffix == ".jar") if mods.is_dir() else 0}


def seed_index(seed: Path, sizes: set) -> dict:
    """sha1 -> file, for files in another install whose size matches something the pack needs."""
    out = {}
    for sub in ("mods", "resourcepacks", "shaderpacks"):
        d = seed / sub
        if not d.is_dir():
            continue
        for p in d.iterdir():
            try:
                if p.is_file() and p.stat().st_size in sizes:
                    out[sha1_of(p)] = p
            except OSError:
                pass
    return out


def import_user_data(ui: "Api", src: Path) -> int:
    """Copy worlds/settings/maps from another install. Never overwrites anything already here."""
    files = []
    for item in IMPORT_ITEMS:
        p = src / item
        if p.is_file():
            files.append((p, GAME_DIR / item))
        elif p.is_dir():
            for f in p.rglob("*"):
                if f.is_file():
                    files.append((f, GAME_DIR / item / f.relative_to(p)))
    files = [(a, b) for a, b in files if not b.exists()]
    total = sum(a.stat().st_size for a, _ in files) or 1
    done = 0
    for n, (a, b) in enumerate(files, 1):
        b.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(a, b)
        done += a.stat().st_size
        if n % 25 == 0 or n == len(files):
            ui.emit(status=f"Copying worlds & settings  {n}/{len(files)}", progress=done / total)
    return len(files)


# --------------------------------------------------------------------------- launcher self-update

def _vtuple(v: str) -> tuple:
    return tuple(int(x) for x in "".join(c if c.isdigit() else " " for c in v).split()[:4] or [0])


def latest_release() -> dict | None:
    repo = CONFIG.get("launcher_update_repo", "").strip()
    if not repo:
        return None
    r = session.get(f"https://api.github.com/repos/{repo}/releases/latest", timeout=30)
    if r.status_code == 404:
        raise RuntimeError("No releases visible on GitHub (none yet, or the repo is private).")
    r.raise_for_status()
    return r.json()


def check_launcher_update(rel: dict | None = None) -> dict | None:
    """The latest release's .exe, if it is newer than this launcher."""
    rel = rel or latest_release()
    if not rel or _vtuple(rel["tag_name"]) <= _vtuple(LAUNCHER_VERSION):
        return None
    asset = next((a for a in rel.get("assets", []) if a["name"].lower().endswith(".exe")), None)
    if asset is None:
        return None
    return {"version": rel["tag_name"], "url": asset["browser_download_url"], "notes": rel.get("body") or ""}


# --------------------------------------------------------------------------- config.json sync

def fresh_env() -> dict:
    """Environment for starting a separate program. Without this, a new copy of this .exe inherits
    PyInstaller's settings from the old one and tries to use its temp folder, which is deleted
    when the old copy closes -> Python error on start."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("_PYI_") and k not in ("_MEIPASS2", "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS")}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def config_path() -> Path:
    """The config.json the launcher reads first (next to the .exe)."""
    return app_dir() / "config.json"


def fetch_release_config(rel: dict) -> dict | None:
    asset = next((a for a in rel.get("assets", []) if a["name"] == "config.json"), None)
    if asset is None:
        return None
    r = session.get(asset["browser_download_url"], timeout=30)
    r.raise_for_status()
    new = r.json()
    if not isinstance(new, dict) or not new.get("server_address") or not new.get("modrinth_project"):
        raise RuntimeError("The release's config.json looks broken, so it was not applied.")
    return new


def check_config_update(rel: dict | None = None) -> dict | None:
    """If the latest release's config.json differs from ours: the new config and which settings changed."""
    rel = rel or latest_release()
    if not rel:
        return None
    new = fetch_release_config(rel)
    if new is None:
        return None
    current = read_json(config_path(), None) or CONFIG
    changed = sorted(k for k in set(new) | set(current) if new.get(k) != current.get(k))
    if not changed:
        return None
    return {"config": new, "changed": changed, "release": rel["tag_name"]}


def apply_config(new: dict) -> None:
    """Replace config.json (keeping a .bak of the old one) and use it right away."""
    path = config_path()
    if path.exists():
        shutil.copy2(path, path.with_suffix(".json.bak"))
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(new, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    CONFIG.clear()
    CONFIG.update(new)


def apply_launcher_update(ui: "Api", info: dict, rel: dict | None = None) -> None:
    if not getattr(sys, "frozen", False):
        raise RuntimeError("Self-update only works from the built .exe.")
    exe = Path(sys.executable)
    new = exe.with_name(exe.stem + ".new.exe")
    ui.emit(status=f"Downloading launcher {info['version']}...", progress=0)
    download([info["url"]], new, on_bytes=lambda d, t: ui.emit(progress=d / t))
    # Bring config.json up to date with the same release.
    cfg = check_config_update(rel)
    if cfg:
        ui.emit(status="Updating server settings...")
        apply_config(cfg["config"])
    bat = exe.with_name("_update_launcher.bat")
    restart_via_batch(exe, f'move /y "{new}" "{exe}" >nul 2>&1 || goto wait')
    ui.close()


def restart_via_batch(exe: Path, swap_cmd: str = "", args: str = "") -> None:
    """Wait for this copy to exit, optionally swap the .exe, then start a fresh copy."""
    bat = exe.with_name("_update_launcher.bat")
    bat.write_text("@echo off\r\n:wait\r\nping -n 2 127.0.0.1 >nul\r\n"
                   + (swap_cmd + "\r\n" if swap_cmd else "")
                   + "ping -n 3 127.0.0.1 >nul\r\n"
                   + f'start "" /d "{exe.parent}" "{exe}" {args}\r\ndel "%~f0"\r\n', encoding="utf-8")
    subprocess.Popen(["cmd", "/c", str(bat)], env=fresh_env(), cwd=str(exe.parent),
                     creationflags=subprocess.CREATE_NO_WINDOW)


MUSIC_NAMES = ("music.ogg", "music.opus", "music.mp3", "music.m4a", "music.webm")


def prepare_music() -> str | None:
    """Put the player's own music file (next to the .exe) where the page can play it.
    Nothing is bundled: whoever runs the launcher supplies their own track."""
    for name in MUSIC_NAMES:
        src = app_dir() / name
        if src.is_file():
            dest = bundled_dir() / "ui" / name
            try:
                if src.resolve() != dest.resolve():
                    if not dest.exists() or dest.stat().st_size != src.stat().st_size:
                        shutil.copyfile(src, dest)
                return name
            except OSError:
                return None
    for name in MUSIC_NAMES:  # e.g. running from source with ui/music.ogg
        if (bundled_dir() / "ui" / name).is_file():
            return name
    return None


def background_url() -> str | None:
    """Drop background.jpg/png/webp next to the .exe (or in ui/) to use your own art."""
    for folder in (app_dir(), bundled_dir() / "ui"):
        for name, mime in (("background.jpg", "image/jpeg"), ("background.png", "image/png"),
                           ("background.webp", "image/webp")):
            p = folder / name
            if p.exists():
                return f"data:{mime};base64," + base64.b64encode(p.read_bytes()).decode()
    return None


# --------------------------------------------------------------------------- JS bridge

class Api:
    """Public methods are callable from ui/app.js as window.pywebview.api.<name>()."""

    def __init__(self) -> None:
        self._window = None
        self._busy = threading.Lock()
        self._versions_cache: list[dict] | None = None

    def emit(self, **event) -> None:
        """Push a status/progress event to the page."""
        if self._window is not None:
            self._window.evaluate_js(f"window.onLauncherEvent({json.dumps(event)})")

    def _bg(self, fn, done_msg: str | None = None) -> bool:
        if not self._busy.acquire(blocking=False):
            return False

        def run():
            try:
                fn()
                self.emit(done=True, **({"status": done_msg} if done_msg else {}))
            except Exception as e:  # noqa: BLE001
                (DATA / "launcher_error.log").write_text(traceback.format_exc(), encoding="utf-8")
                self.emit(done=True, error=str(e) or e.__class__.__name__)
            finally:
                self._busy.release()

        threading.Thread(target=run, daemon=True).start()
        return True

    def _versions(self, refresh: bool = False) -> list[dict]:
        if self._versions_cache is None or refresh:
            self._versions_cache = list_modpack_versions()
        return self._versions_cache

    # state -----------------------------------------------------------------
    def get_state(self) -> dict:
        settings = read_json(SETTINGS_FILE, {})
        installed = read_json(INSTALLED_FILE, {})
        return {
            "title": CONFIG.get("launcher_title", "Cobbleverse"),
            "serverName": CONFIG.get("server_name", "Server"),
            "address": CONFIG["server_address"],
            "serverVersion": str(CONFIG.get("modpack_version", "latest")),
            "installedVersion": installed.get("version_number"),
            "minecraft": installed.get("minecraft"),
            "launcherVersion": LAUNCHER_VERSION,
            "ram": int(settings.get("ram_gb", CONFIG.get("default_ram_gb", 6))),
            "ramMax": max(4, min(32, total_ram_gb() - 2)),
            "engineInstalled": prism_exe() is not None,
            "background": background_url(),
            "website": CONFIG.get("website"),
            "links": CONFIG.get("links", []),
            "music": prepare_music(),
            "musicEnabled": bool(settings.get("music_enabled", True)),
            "musicVolume": float(settings.get("music_volume", 0.35)),
        }

    def set_music(self, enabled, volume) -> None:
        s = read_json(SETTINGS_FILE, {})
        s["music_enabled"] = bool(enabled)
        s["music_volume"] = max(0.0, min(1.0, float(volume)))
        write_json(SETTINGS_FILE, s)

    def set_ram(self, gb) -> None:
        s = read_json(SETTINGS_FILE, {})
        s["ram_gb"] = int(gb)
        write_json(SETTINGS_FILE, s)

    def server_status(self) -> dict:
        return server_status()

    def wake_server(self) -> bool:
        def work():
            if not wake_and_wait(self):
                raise RuntimeError("The server didn't wake up. Try again in a minute.")
        return self._bg(work, "Server is awake - press PLAY")

    def open_url(self, url: str) -> None:
        if isinstance(url, str) and url.startswith(("https://", "http://")):
            webbrowser.open(url)

    def changelog(self) -> dict:
        try:
            installed = read_json(INSTALLED_FILE, {}).get("version_number")
            v = find_version(self._versions(), installed or str(CONFIG.get("modpack_version", "latest")))
            return {"version": v["version_number"], "date": (v.get("date_published") or "")[:10],
                    "text": v.get("changelog") or "No patch notes for this version."}
        except Exception as e:  # noqa: BLE001
            return {"error": str(e)}

    # actions ---------------------------------------------------------------
    def play(self) -> bool:
        def work():
            ram = int(read_json(SETTINGS_FILE, {}).get("ram_gb", CONFIG.get("default_ram_gb", 6)))
            prepare_game(self)
            configure_prism(ram)
            if CONFIG.get("auto_join_server", True):
                st = server_status()
                if st.get("sleeping") or st.get("starting"):
                    if not wake_and_wait(self):
                        raise RuntimeError("The server is still asleep. Try PLAY again in a minute.")
                    self.emit(status="Server is awake!", progress=None, server=server_status())
            exe = prism_exe()
            if exe is None:
                raise RuntimeError("Game engine missing - press Play again.")
            args = [str(exe), "--launch", INSTANCE_ID]
            if CONFIG.get("auto_join_server", True):
                args += ["--server", CONFIG["server_address"]]
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            subprocess.Popen(args, cwd=str(exe.parent), env=fresh_env(), creationflags=flags)
            self.emit(status="Starting Minecraft...", progress=1, launched=True)
        return self._bg(work)

    def check_updates(self) -> dict:
        out: dict = {"launcherVersion": LAUNCHER_VERSION,
                     "installed": read_json(INSTALLED_FILE, {}).get("version_number"),
                     "server": str(CONFIG.get("modpack_version", "latest")),
                     "updateRepo": bool(CONFIG.get("launcher_update_repo", "").strip())}
        try:
            rel = latest_release()
            out["launcher"] = check_launcher_update(rel)
            try:
                cfg = check_config_update(rel)
                if cfg:
                    labels = {"server_name": "server name", "server_address": "server address",
                              "modpack_version": "modpack version", "auto_join_server": "auto-join",
                              "default_ram_gb": "default memory", "extra_jvm_args": "Java options",
                              "launcher_title": "launcher title"}
                    out["config"] = {"changed": [labels.get(k, k) for k in cfg["changed"]],
                                     "release": cfg["release"],
                                     "modpack_version": cfg["config"].get("modpack_version")}
            except Exception as e:  # noqa: BLE001
                out["configError"] = str(e)
        except Exception as e:  # noqa: BLE001
            out["launcherError"] = str(e)
        try:
            vs = self._versions(refresh=True)
            out["versions"] = [{"id": v["id"], "number": v["version_number"],
                                "date": (v.get("date_published") or "")[:10], "type": v.get("version_type")}
                               for v in vs]
            out["latest"] = find_version(vs, "latest")["version_number"]
        except Exception as e:  # noqa: BLE001
            out["modpackError"] = str(e)
        try:
            cur = read_json(PRISM_FILE, {}).get("version")
            rel = latest_prism_release()
            out["engine"] = {"installed": cur, "latest": rel["version"],
                             "update": bool(cur) and _vtuple(rel["version"]) > _vtuple(cur)}
        except Exception as e:  # noqa: BLE001
            out["engineError"] = str(e)
        return out

    def install_version(self, version_id: str) -> bool:
        def work():
            v = next(x for x in self._versions() if x["id"] == version_id)
            if prism_exe() is None:
                install_prism(self)
            install_modpack(self, v)
        return self._bg(work, "Modpack updated")

    def update_engine(self) -> bool:
        return self._bg(lambda: install_prism(self), "Game engine updated")

    def update_launcher(self) -> bool:
        def work():
            rel = latest_release()
            info = check_launcher_update(rel)
            if not info:
                raise RuntimeError("You already have the newest launcher.")
            apply_launcher_update(self, info, rel)
        return self._bg(work)

    def update_config(self) -> bool:
        def work():
            cfg = check_config_update()
            if not cfg:
                raise RuntimeError("Your server settings are already up to date.")
            apply_config(cfg["config"])
            self._versions_cache = None
        return self._bg(work, "Server settings updated")

    # import from other launchers ------------------------------------------
    def find_imports(self) -> dict:
        try:
            versions = self._versions()
        except Exception:  # noqa: BLE001 - still detect by name when offline
            versions = []
        project_id = versions[0].get("project_id") if versions else None
        settings = read_json(SETTINGS_FILE, {})
        return {"installs": find_existing_installs(project_id, versions),
                "dismissed": bool(settings.get("import_dismissed")),
                "serverVersion": str(CONFIG.get("modpack_version", "latest")),
                "installed": read_json(INSTALLED_FILE, {}).get("version_number")}

    def browse_import(self) -> dict:
        """Let the player pick an install folder by hand (e.g. a CurseForge instance in a custom location)."""
        import webview
        start = next(iter(curseforge_roots()), Path.home())
        picked = self._window.create_file_dialog(webview.FOLDER_DIALOG, directory=str(start)) if self._window else None
        if not picked:
            return {"cancelled": True}
        info = describe_folder(picked[0] if isinstance(picked, (list, tuple)) else picked)
        if info is None:
            return {"error": "That folder doesn't look like a Minecraft install (no mods, saves or options.txt)."}
        return {"install": info}

    def dismiss_import(self) -> None:
        s = read_json(SETTINGS_FILE, {})
        s["import_dismissed"] = True
        write_json(SETTINGS_FILE, s)

    def import_install(self, path: str) -> bool:
        src = Path(path)

        def work():
            if not src.is_dir():
                raise RuntimeError("That folder doesn't exist anymore.")
            s = read_json(SETTINGS_FILE, {})
            s.update(import_from=str(src), import_dismissed=True)
            write_json(SETTINGS_FILE, s)
            migrate_v1()
            n = import_user_data(self, src)
            if not read_json(INSTALLED_FILE, {}).get("modrinth_version_id"):
                prepare_game(self)  # reuses matching mod files instead of downloading them
            self.emit(status=f"Imported {n} files from your other install", progress=1)
        return self._bg(work, "Import finished - ready to play")

    def open_folder(self) -> None:
        if os.name == "nt":
            os.startfile(GAME_DIR)  # type: ignore[attr-defined]
        else:
            webbrowser.open(GAME_DIR.as_uri())

    def minimize(self) -> None:
        if self._window:
            self._window.minimize()

    def close(self) -> None:
        if self._window:
            self._window.destroy()


def main() -> None:
    if "--selftest-restart" in sys.argv:
        # CI: restart exactly like an update does, then exit; the new copy writes a marker file.
        marker = sys.argv[sys.argv.index("--selftest-restart") + 1]
        restart_via_batch(Path(sys.executable), args=f'--selftest-mark "{marker}"')
        sys.exit(0)
    if "--selftest-mark" in sys.argv:
        import webview  # noqa: F401
        if os.name == "nt":
            import webview.platforms.winforms  # noqa: F401
        Path(sys.argv[sys.argv.index("--selftest-mark") + 1]).write_text("ok", encoding="utf-8")
        sys.exit(0)
    if "--selftest" in sys.argv:
        # Used by the GitHub build to check the .exe has everything it needs.
        import webview  # noqa: F401
        if os.name == "nt":
            import webview.platforms.winforms  # noqa: F401  (loads pythonnet + WebView2)
        assert (bundled_dir() / "ui" / "index.html").exists(), "ui missing"
        assert load_config()["server_address"]
        sys.exit(0)

    # Let the ambient music start without a click first.
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "") + " --autoplay-policy=no-user-gesture-required"
    ).strip()
    import webview
    api = Api()
    window = webview.create_window(
        CONFIG.get("launcher_title", "Cobbleverse Launcher"),
        url=str(bundled_dir() / "ui" / "index.html"),
        js_api=api, width=1040, height=640, resizable=False, frameless=True,
        easy_drag=False, background_color="#070a14",
    )
    api._window = window
    icon = bundled_dir() / "ui" / "icon.ico"
    webview.start(private_mode=False, storage_path=str(DATA / "webview"),
                  icon=str(icon) if icon.exists() else None)


if __name__ == "__main__":
    main()
