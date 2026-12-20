"""
Cobbleverse Launcher - a small private launcher for one Minecraft server.

What it does:
  * Signs in with a real Microsoft account (Minecraft Java Edition required).
  * Downloads / updates the Cobbleverse modpack from Modrinth (.mrpack),
    only re-downloading files that changed and removing mods that were dropped.
  * Installs the right Minecraft + Fabric version and Java runtime.
  * Adds your server to the in-game list and (optionally) joins it on launch.

Settings live in config.json (next to the .exe, or bundled inside it).
Player data lives in %APPDATA%\\CobbleverseLauncher.
"""

from __future__ import annotations

import hashlib
import http.server
import json
import os
import queue
import shutil
import struct
import subprocess
import sys
import threading
import traceback
import urllib.parse
import webbrowser
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import tkinter as tk
from tkinter import messagebox, ttk

import requests
import minecraft_launcher_lib as mll

LAUNCHER_VERSION = "1.0.0"
USER_AGENT = f"CobbleverseLauncher/{LAUNCHER_VERSION} (private launcher)"
MODRINTH_API = "https://api.modrinth.com/v2"

# Files the player is allowed to change; the modpack never overwrites them once they exist.
USER_OWNED_FILES = {"options.txt", "servers.dat", "optionsof.txt", "optionsshaders.txt"}


# --------------------------------------------------------------------------- paths / config

def app_dir() -> Path:
    """Folder that holds the .exe (or this script)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).parent


def bundled_dir() -> Path:
    return Path(getattr(sys, "_MEIPASS", app_dir()))


def load_config() -> dict:
    # A config.json next to the .exe wins over the one baked into it,
    # so you can change the server address without rebuilding.
    for p in (app_dir() / "config.json", bundled_dir() / "config.json"):
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
    raise FileNotFoundError("config.json not found")


CONFIG = load_config()
DATA = Path(os.environ.get("APPDATA", Path.home())) / "CobbleverseLauncher"
MC_DIR = DATA / "minecraft"     # shared: versions, libraries, assets, java runtime
GAME_DIR = DATA / "instance"    # the modpack: mods, config, saves, logs
CACHE = DATA / "cache"
ACCOUNT_FILE = DATA / "account.json"
SETTINGS_FILE = DATA / "settings.json"
INSTALLED_FILE = DATA / "installed.json"
for d in (MC_DIR, GAME_DIR, CACHE):
    d.mkdir(parents=True, exist_ok=True)


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)


def split_address(addr: str) -> tuple[str, str]:
    host, _, port = addr.strip().rpartition(":")
    if not host or not port.isdigit():
        return addr.strip(), "25565"
    return host, port


# --------------------------------------------------------------------------- downloads

session = requests.Session()
session.headers["User-Agent"] = USER_AGENT


def sha1_of(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(urls: list[str], dest: Path, sha1: str | None = None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    last_err: Exception | None = None
    for url in urls:
        for _attempt in range(3):
            try:
                tmp = dest.with_name(dest.name + ".part")
                with session.get(url, stream=True, timeout=60) as r:
                    r.raise_for_status()
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_content(1 << 16):
                            f.write(chunk)
                if sha1 and sha1_of(tmp) != sha1:
                    raise IOError(f"checksum mismatch for {dest.name}")
                tmp.replace(dest)
                return
            except Exception as e:  # noqa: BLE001 - retry anything
                last_err = e
    raise RuntimeError(f"Could not download {dest.name}: {last_err}")


def safe_join(root: Path, rel: str) -> Path:
    p = (root / rel).resolve()
    if root.resolve() not in p.parents and p != root.resolve():
        raise RuntimeError(f"Modpack tried to write outside its folder: {rel}")
    return p


# --------------------------------------------------------------------------- modpack

def list_modpack_versions() -> list[dict]:
    """All Cobbleverse versions on Modrinth, newest first."""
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
    raise RuntimeError(
        f"Modpack version '{wanted}' not found. Available: "
        + ", ".join(v["version_number"] for v in versions[:10])
    )


def prepare_game(ui: "UI") -> str:
    """Called by PLAY. Never updates: first run installs the version from config.json,
    later runs only repair missing files of whatever version is installed."""
    installed = read_json(INSTALLED_FILE, {})
    if installed.get("launch_version"):
        missing = [p for p in installed.get("hashes", {}) if not (GAME_DIR / p).exists()]
        if not missing:
            return installed["launch_version"]
        ui.status(f"Repairing {len(missing)} missing file(s)...")
        r = session.get(f"{MODRINTH_API}/version/{installed['modrinth_version_id']}", timeout=30)
        r.raise_for_status()
        return install_modpack(ui, r.json())

    ui.status("First run - fetching Cobbleverse...")
    version = find_version(list_modpack_versions(), str(CONFIG.get("modpack_version", "latest")))
    return install_modpack(ui, version)


def install_modpack(ui: "UI", version: dict) -> str:
    """Make GAME_DIR match the given Modrinth version. Returns the Minecraft version id to launch."""
    installed = read_json(INSTALLED_FILE, {})

    pack_file = next((f for f in version["files"] if f.get("primary")), version["files"][0])
    mrpack = CACHE / pack_file["filename"]
    if not mrpack.exists() or sha1_of(mrpack) != pack_file["hashes"]["sha1"]:
        ui.status(f"Downloading Cobbleverse {version['version_number']}...")
        download([pack_file["url"]], mrpack, pack_file["hashes"]["sha1"])

    with zipfile.ZipFile(mrpack) as zf:
        index = json.loads(zf.read("modrinth.index.json"))

        # 1) Mod / resource files listed in the index
        files = [f for f in index["files"]
                 if f.get("env", {}).get("client", "required") == "required"]
        new_hashes: dict[str, str] = {}
        todo = []
        for f in files:
            rel = f["path"].replace("\\", "/")
            dest = safe_join(GAME_DIR, rel)
            new_hashes[rel] = f["hashes"]["sha1"]
            if not (dest.exists() and sha1_of(dest) == f["hashes"]["sha1"]):
                todo.append((f["downloads"], dest, f["hashes"]["sha1"]))

        ui.status(f"Downloading {len(todo)} of {len(files)} mod files...")
        ui.progress(0, max(len(todo), 1))
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(download, *t) for t in todo]
            for n, fut in enumerate(as_completed(futures), 1):
                fut.result()
                ui.progress(n, len(todo))

        # 2) Overrides (configs, datapacks, etc.)
        ui.status("Applying modpack configs...")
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
                    new_hashes[rel] = new_hashes.get(rel) or "override"

    # 3) Remove files that the previous pack version had but this one doesn't
    for rel in set(installed.get("hashes", {})) - set(new_hashes):
        p = GAME_DIR / rel
        if p.is_file():
            p.unlink()

    # 4) Minecraft + mod loader + Java
    deps = index["dependencies"]
    mc_version = deps["minecraft"]
    cb = ui.lib_callback()
    loader_id = next((k for k in ("fabric-loader", "quilt-loader", "neoforge", "forge") if k in deps), None)
    if loader_id is None:
        ui.status(f"Installing Minecraft {mc_version}...")
        mll.install.install_minecraft_version(mc_version, str(MC_DIR), callback=cb)
        launch_version = mc_version
    else:
        name = {"fabric-loader": "fabric", "quilt-loader": "quilt"}.get(loader_id, loader_id)
        ui.status(f"Installing Minecraft {mc_version} + {name} {deps[loader_id]}...")
        loader = mll.mod_loader.get_mod_loader(name)
        launch_version = loader.install(mc_version, str(MC_DIR), loader_version=deps[loader_id], callback=cb)

    write_json(INSTALLED_FILE, {
        "modrinth_version_id": version["id"],
        "version_number": version["version_number"],
        "launch_version": launch_version,
        "hashes": new_hashes,
    })
    ensure_server_in_list()
    ui.status(f"Cobbleverse {version['version_number']} installed")
    return launch_version


# --------------------------------------------------------------------------- servers.dat (minimal NBT writer)

def _nbt_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack(">H", len(b)) + b


def ensure_server_in_list() -> None:
    path = GAME_DIR / "servers.dat"
    if path.exists():
        return  # don't clobber the player's own list
    entry = (b"\x08" + _nbt_str("name") + _nbt_str(CONFIG["server_name"])
             + b"\x08" + _nbt_str("ip") + _nbt_str(CONFIG["server_address"])
             + b"\x01" + _nbt_str("acceptTextures") + b"\x01"
             + b"\x00")
    data = (b"\x0a" + _nbt_str("")
            + b"\x09" + _nbt_str("servers") + b"\x0a" + struct.pack(">i", 1) + entry
            + b"\x00")
    path.write_bytes(data)


# --------------------------------------------------------------------------- Microsoft login

def redirect_uri() -> str:
    return f"http://localhost:{CONFIG.get('redirect_port', 53682)}"


def client_id() -> str:
    cid = CONFIG.get("azure_client_id", "").strip()
    if not cid or cid.startswith("PUT-YOUR"):
        raise RuntimeError("No Azure client ID set in config.json. See README.md, step 1.")
    return cid


def interactive_login() -> dict:
    """Open the browser, catch the redirect on localhost, finish the Xbox/Minecraft handshake."""
    cid = client_id()
    url, state, verifier = mll.microsoft_account.get_secure_login_data(cid, redirect_uri())
    result: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            full = redirect_uri() + self.path
            ok = mll.microsoft_account.url_contains_auth_code(full)
            if ok:
                result["url"] = full
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = ("Signed in! You can close this tab and go back to the launcher."
                   if ok else "Sign-in was cancelled or failed. Close this tab and try again.")
            self.wfile.write(f"<html><body style='font-family:sans-serif'><h2>{msg}</h2></body></html>".encode())
            result.setdefault("done", True)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", CONFIG.get("redirect_port", 53682)), Handler)
    server.timeout = 1
    webbrowser.open(url)
    try:
        for _ in range(300):  # wait up to 5 minutes
            server.handle_request()
            if result.get("done"):
                break
    finally:
        server.server_close()
    if "url" not in result:
        raise RuntimeError("Sign-in was not completed.")

    code = mll.microsoft_account.parse_auth_code_url(result["url"], state)
    data = mll.microsoft_account.complete_login(cid, None, redirect_uri(), code, verifier)
    save_account(data)
    return data


def save_account(data: dict) -> None:
    write_json(ACCOUNT_FILE, {"name": data["name"], "id": data["id"],
                              "refresh_token": data["refresh_token"]})


def refreshed_account() -> dict | None:
    acc = read_json(ACCOUNT_FILE, None)
    if not acc:
        return None
    data = mll.microsoft_account.complete_refresh(client_id(), None, redirect_uri(), acc["refresh_token"])
    save_account(data)
    return data


# --------------------------------------------------------------------------- launching

def launch_game(ui: "UI", account: dict, launch_version: str, ram_gb: int) -> None:
    host, port = split_address(CONFIG["server_address"])
    options = {
        "username": account["name"],
        "uuid": account["id"],
        "token": account["access_token"],
        "gameDirectory": str(GAME_DIR),
        "launcherName": "CobbleverseLauncher",
        "launcherVersion": LAUNCHER_VERSION,
        "jvmArguments": [f"-Xmx{ram_gb}G", f"-Xms{min(ram_gb, 2)}G", *CONFIG.get("extra_jvm_args", [])],
    }
    if CONFIG.get("auto_join_server", True) and "CHANGE-ME" not in host:
        options["quickPlayMultiplayer"] = f"{host}:{port}"

    cmd = mll.command.get_minecraft_command(launch_version, str(MC_DIR), options)
    # Use javaw on Windows so no black console window pops up.
    if os.name == "nt" and cmd[0].lower().endswith("java.exe"):
        javaw = cmd[0][:-8] + "javaw.exe"
        if os.path.exists(javaw):
            cmd[0] = javaw

    log = open(DATA / "last_launch.log", "w", encoding="utf-8", errors="replace")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    subprocess.Popen(cmd, cwd=str(GAME_DIR), stdout=log, stderr=subprocess.STDOUT, creationflags=flags)
    ui.status("Minecraft is starting - have fun!")


# --------------------------------------------------------------------------- launcher self-update

def _vtuple(v: str) -> tuple:
    return tuple(int(x) for x in "".join(c if c.isdigit() else " " for c in v).split()[:4] or [0])


def check_launcher_update() -> dict | None:
    """Return the latest GitHub release if it is newer than this launcher, else None."""
    repo = CONFIG.get("launcher_update_repo", "").strip()
    if not repo:
        return None
    r = session.get(f"https://api.github.com/repos/{repo}/releases/latest", timeout=30)
    if r.status_code == 404:
        raise RuntimeError("No releases found on GitHub (the repo has none yet, or it is private).")
    r.raise_for_status()
    rel = r.json()
    if _vtuple(rel["tag_name"]) <= _vtuple(LAUNCHER_VERSION):
        return None
    asset = next((a for a in rel.get("assets", []) if a["name"].lower().endswith(".exe")), None)
    if asset is None:
        return None
    return {"version": rel["tag_name"], "url": asset["browser_download_url"], "notes": rel.get("body") or ""}


def apply_launcher_update(ui: "UI", info: dict) -> None:
    """Download the new .exe, then let a tiny batch script swap it in once we exit."""
    if not getattr(sys, "frozen", False):
        raise RuntimeError("Self-update only works from the built .exe (you're running launcher.py).")
    exe = Path(sys.executable)
    new = exe.with_name(exe.stem + ".new.exe")
    ui.status(f"Downloading launcher {info['version']}...")
    download([info["url"]], new)
    bat = exe.with_name("_update_launcher.bat")
    bat.write_text(
        "@echo off\r\n"
        ":wait\r\n"
        "timeout /t 1 /nobreak >nul\r\n"
        f'move /y "{new}" "{exe}" >nul 2>&1 || goto wait\r\n'
        f'start "" "{exe}"\r\n'
        'del "%~f0"\r\n',
        encoding="utf-8",
    )
    subprocess.Popen(["cmd", "/c", str(bat)], creationflags=subprocess.CREATE_NO_WINDOW)
    ui.q.put(("quit", None))


# --------------------------------------------------------------------------- UI

BG, FG, ACCENT, MUTED = "#1e2230", "#f2f2f2", "#e4572e", "#9aa3b5"


class UI:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title(CONFIG.get("launcher_title", "Cobbleverse Launcher"))
        self.root.geometry("520x360")
        self.root.resizable(False, False)
        self.root.configure(bg=BG)
        icon = bundled_dir() / "icon.ico"
        if icon.exists():
            try:
                self.root.iconbitmap(str(icon))
            except tk.TclError:
                pass

        self.q: queue.Queue = queue.Queue()
        self.settings = read_json(SETTINGS_FILE, {"ram_gb": CONFIG.get("default_ram_gb", 6)})
        self.busy = False
        self.pending_updates = None

        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TProgressbar", troughcolor="#2c3245", background=ACCENT, bordercolor=BG)

        tk.Label(self.root, text=CONFIG.get("launcher_title", "Cobbleverse"), bg=BG, fg=FG,
                 font=("Segoe UI", 22, "bold")).pack(pady=(22, 0))
        tk.Label(self.root, text=f"{CONFIG['server_name']}  ·  {CONFIG['server_address']}",
                 bg=BG, fg=MUTED, font=("Segoe UI", 10)).pack()

        row = tk.Frame(self.root, bg=BG)
        row.pack(pady=(20, 4))
        self.account_lbl = tk.Label(row, text="", bg=BG, fg=FG, font=("Segoe UI", 10))
        self.account_lbl.pack(side="left", padx=6)
        self.account_btn = tk.Button(row, text="", command=self.on_account, relief="flat",
                                     bg="#2c3245", fg=FG, activebackground="#3a415a",
                                     activeforeground=FG, padx=10)
        self.account_btn.pack(side="left")

        ramrow = tk.Frame(self.root, bg=BG)
        ramrow.pack(pady=4)
        tk.Label(ramrow, text="Memory (GB):", bg=BG, fg=MUTED, font=("Segoe UI", 10)).pack(side="left")
        self.ram = tk.IntVar(value=int(self.settings.get("ram_gb", 6)))
        tk.Spinbox(ramrow, from_=3, to=32, width=4, textvariable=self.ram,
                   command=self.save_settings).pack(side="left", padx=6)

        self.play_btn = tk.Button(self.root, text="PLAY", command=self.on_play, font=("Segoe UI", 16, "bold"),
                                  bg=ACCENT, fg="white", activebackground="#c8461f", activeforeground="white",
                                  relief="flat", width=14, pady=4)
        self.play_btn.pack(pady=(14, 10))

        self.bar = ttk.Progressbar(self.root, length=440, mode="determinate")
        self.bar.pack()
        self.status_lbl = tk.Label(self.root, text="Ready", bg=BG, fg=MUTED, font=("Segoe UI", 9))
        self.status_lbl.pack(pady=(6, 0))

        foot = tk.Frame(self.root, bg=BG)
        foot.pack(side="bottom", fill="x", pady=8, padx=10)
        tk.Button(foot, text="Open game folder", command=self.open_folder, relief="flat", bg=BG, fg=MUTED,
                  activebackground=BG, bd=0).pack(side="left")
        self.update_btn = tk.Button(foot, text="Check for updates", command=self.on_check_updates, relief="flat",
                                    bg=BG, fg=MUTED, activebackground=BG, bd=0)
        self.update_btn.pack(side="left", padx=14)
        tk.Label(foot, text=f"v{LAUNCHER_VERSION}", bg=BG, fg="#5c6479").pack(side="right")

        self.refresh_account_label()
        self.root.after(100, self.pump)

    # thread-safe helpers ---------------------------------------------------
    def status(self, text: str) -> None:
        self.q.put(("status", text))

    def progress(self, value: int, maximum: int) -> None:
        self.q.put(("progress", (value, maximum)))

    def lib_callback(self) -> dict:
        state = {"max": 1}

        def set_max(m):
            state["max"] = max(int(m), 1)

        return {"setStatus": lambda s: self.status(str(s)),
                "setMax": set_max,
                "setProgress": lambda v: self.progress(int(v), state["max"])}

    def pump(self) -> None:
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "status":
                    self.status_lbl.config(text=val[:90])
                elif kind == "progress":
                    v, m = val
                    self.bar.config(maximum=m, value=v)
                elif kind == "error":
                    messagebox.showerror("Something went wrong", val)
                elif kind == "updates":
                    self.pending_updates = val
                elif kind == "quit":
                    self.root.destroy()
                    return
                elif kind == "done":
                    self.set_busy(False)
                    self.refresh_account_label()
                    if self.pending_updates is not None:
                        info, self.pending_updates = self.pending_updates, None
                        self.show_updates(info)
        except queue.Empty:
            pass
        self.root.after(100, self.pump)

    # actions ---------------------------------------------------------------
    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.play_btn.config(state=state)
        self.account_btn.config(state=state)
        self.update_btn.config(state=state)

    def refresh_account_label(self) -> None:
        acc = read_json(ACCOUNT_FILE, None)
        if acc:
            self.account_lbl.config(text=f"Signed in as {acc['name']}")
            self.account_btn.config(text="Sign out")
        else:
            self.account_lbl.config(text="Not signed in")
            self.account_btn.config(text="Sign in with Microsoft")

    def save_settings(self) -> None:
        try:
            self.settings["ram_gb"] = int(self.ram.get())
        except (tk.TclError, ValueError):
            return
        write_json(SETTINGS_FILE, self.settings)

    def open_folder(self) -> None:
        if os.name == "nt":
            os.startfile(GAME_DIR)  # type: ignore[attr-defined]
        else:
            webbrowser.open(GAME_DIR.as_uri())

    def run_bg(self, fn) -> None:
        if self.busy:
            return
        self.set_busy(True)

        def wrapper():
            try:
                fn()
            except mll.exceptions.AzureAppNotPermitted:
                self.q.put(("error", "Your Azure app isn't approved for Minecraft sign-in yet.\n\n"
                                     "See README.md, step 1 (Mojang approval form)."))
            except mll.exceptions.AccountNotOwnMinecraft:
                self.q.put(("error", "This Microsoft account doesn't own Minecraft: Java Edition."))
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                (DATA / "launcher_error.log").write_text(traceback.format_exc(), encoding="utf-8")
                self.q.put(("error", str(e) or e.__class__.__name__))
                self.status("Error - see launcher_error.log in the game data folder")
            finally:
                self.q.put(("done", None))

        threading.Thread(target=wrapper, daemon=True).start()

    def on_account(self) -> None:
        if read_json(ACCOUNT_FILE, None):
            ACCOUNT_FILE.unlink(missing_ok=True)
            self.refresh_account_label()
            self.status("Signed out")
            return

        def work():
            self.status("Waiting for Microsoft sign-in in your browser...")
            acc = interactive_login()
            self.status(f"Signed in as {acc['name']}")
        self.run_bg(work)

    def on_play(self) -> None:
        self.save_settings()
        ram = int(self.settings.get("ram_gb", 6))

        def work():
            self.status("Signing in...")
            try:
                account = refreshed_account()
            except Exception:  # noqa: BLE001 - expired/revoked token
                account = None
            if account is None:
                self.status("Waiting for Microsoft sign-in in your browser...")
                account = interactive_login()
            launch_version = prepare_game(self)
            launch_game(self, account, launch_version, ram)
        self.run_bg(work)

    # updates (manual only) ------------------------------------------------
    def on_check_updates(self) -> None:
        def work():
            self.status("Checking for updates...")
            launcher = None
            launcher_err = None
            try:
                launcher = check_launcher_update()
            except Exception as e:  # noqa: BLE001 - modpack check should still work
                launcher_err = str(e)
            versions = list_modpack_versions()
            self.q.put(("updates", {"launcher": launcher, "launcher_err": launcher_err,
                                    "versions": versions}))
            self.status("Update check finished")
        self.run_bg(work)

    def show_updates(self, info: dict) -> None:
        installed = read_json(INSTALLED_FILE, {})
        current = installed.get("version_number", "not installed")
        server_ver = str(CONFIG.get("modpack_version", "latest"))
        versions = info["versions"]
        latest = find_version(versions, "latest")

        win = tk.Toplevel(self.root)
        win.title("Updates")
        win.configure(bg=BG)
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()

        def lbl(text, fg=FG, bold=False, pady=(2, 0)):
            tk.Label(win, text=text, bg=BG, fg=fg, justify="left", wraplength=420,
                     font=("Segoe UI", 10, "bold" if bold else "normal")).pack(anchor="w", padx=16, pady=pady)

        def btn(text, cmd):
            tk.Button(win, text=text, command=cmd, relief="flat", bg=ACCENT, fg="white",
                      activebackground="#c8461f", activeforeground="white", padx=12, pady=3
                      ).pack(anchor="w", padx=16, pady=(6, 0))

        # Launcher -------------------------------------------------------------
        lbl("Launcher", bold=True, pady=(14, 0))
        if not CONFIG.get("launcher_update_repo", "").strip():
            lbl("Self-update is not set up (launcher_update_repo in config.json).", MUTED)
        elif info["launcher_err"]:
            lbl(f"Couldn't check: {info['launcher_err']}", MUTED)
        elif info["launcher"]:
            new = info["launcher"]
            lbl(f"Version {new['version']} is available (you have v{LAUNCHER_VERSION}).")
            if new["notes"]:
                lbl(new["notes"][:300], MUTED)

            def do_launcher():
                if messagebox.askyesno("Update launcher",
                                       f"Download launcher {new['version']} and restart?", parent=win):
                    win.destroy()
                    self.run_bg(lambda: apply_launcher_update(self, new))
            btn("Update launcher", do_launcher)
        else:
            lbl(f"You have the newest launcher (v{LAUNCHER_VERSION}).", MUTED)

        # Modpack --------------------------------------------------------------
        lbl("Cobbleverse modpack", bold=True, pady=(16, 0))
        lbl(f"Installed: {current}     Server runs: {server_ver}     Newest: {latest['version_number']}", MUTED)
        if current != "not installed" and _vtuple(latest["version_number"]) > _vtuple(current):
            lbl("A newer Cobbleverse is out. Only update once the server is updated too, "
                "or you won't be able to join.", "#f0b429")

        names = [v["version_number"] + (" (server)" if v["version_number"] == server_ver else "")
                 for v in versions]
        default = next((i for i, v in enumerate(versions) if v["version_number"] == server_ver),
                       versions.index(latest))
        choice = ttk.Combobox(win, values=names, state="readonly", width=30)
        choice.current(default)
        choice.pack(anchor="w", padx=16, pady=(8, 0))

        def do_modpack():
            v = versions[choice.current()]
            if v["version_number"] == current:
                if not messagebox.askyesno("Reinstall", f"{current} is already installed. "
                                           "Re-check and repair all files?", parent=win):
                    return
            elif v["version_number"] != server_ver and not messagebox.askyesno(
                    "Different from server",
                    f"The server runs {server_ver}, but you picked {v['version_number']}.\n"
                    "You probably won't be able to join. Install anyway?", parent=win, icon="warning"):
                return
            win.destroy()
            self.run_bg(lambda: install_modpack(self, v))
        btn("Install selected version", do_modpack)
        lbl("Close Minecraft before installing.", MUTED, pady=(4, 14))

    def run(self) -> None:
        self.root.mainloop()


if __name__ == "__main__":
    UI().run()
