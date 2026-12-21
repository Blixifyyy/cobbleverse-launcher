# Cobbleverse Launcher

A private Windows launcher for our Cobbleverse server. Press **PLAY** and it:

1. Downloads the **Cobbleverse** modpack from Modrinth (the version set in `config.json`, 1.7.42) the first time.
2. Sets up Minecraft, Fabric and Java.
3. Starts the game and joins **76.179.160.165:25566**.

It also shows whether the server is online and who's on it, plus the modpack's patch notes.

## No Azure needed: how sign-in works

Signing in to Minecraft needs a Microsoft-approved app. Instead of registering our own, the launcher
uses a hidden, portable copy of [Prism Launcher](https://prismlauncher.org) for sign-in and starting the game.
Prism is a popular open-source launcher that already has that approval.

* On the **first PLAY**, a Prism window asks you to sign in with Microsoft. Do it once and it remembers you.
* After that, PLAY goes straight into the game.
* Everyone still needs their own Minecraft: Java Edition account.

Everything lives in `%APPDATA%\CobbleverseLauncher` (Prism in `prism\`, the game in `prism\instances\cobbleverse\minecraft\`).

## blixi.xyz integration

* **Server status** comes from `blixi.xyz/api/status/minecraft` (`status_api` in `config.json`), so the launcher
  can tell when the server is **sleeping** or **starting**, not just online/offline. If the site can't be reached it
  pings the server directly.
* **The server wakes up from the launcher.** When AMP has put it to sleep, click **Wake up server** and wait a couple
  of minutes. **PLAY stays locked until the server is awake**, and the launcher checks every few seconds so it unlocks
  as soon as the server is up. It works like the website's wake-up: a join attempt on the game port,
  which AMP's sleep mode answers by starting the server. No code word is needed or stored.
* **Links** to blixi.xyz, YouTube and Twitch sit under the server card (`website` and `links` in `config.json`).

## Already have Cobbleverse in another launcher?

On first start the launcher looks for existing Cobbleverse installs in **Modrinth App, Prism Launcher,
PolyMC, CurseForge, GDLauncher, ATLauncher** and **Minecraft Launcher** profiles. If it finds one, it offers to import it:

* Copies over worlds, keybinds and video settings, map data and waypoints (JourneyMap, Xaero),
  screenshots, and resource and shader packs. Nothing already in this launcher gets overwritten.
* Reuses mod files that are identical to the server's modpack version, so most of the download is skipped.
  Mods are matched by checksum, so you still end up with exactly the server's version.
* Your other launcher's install is only read, never changed.

For CurseForge it checks the default `curseforge\minecraft\Instances` folder and the usual spots on other drives
(e.g. `D:\CurseForge`), and reads the pack version from `minecraftinstance.json`. If you moved CurseForge somewhere else,
click **Choose folder…** and pick the modpack's folder (in CurseForge: right-click the modpack → *Open Folder*).

You can run it again any time from **Settings → Import from another launcher**.

## Getting the launcher

Download `CobbleverseLauncher.exe` and `config.json` from the
[Releases page](https://github.com/Blixifyyy/cobbleverse-launcher/releases) and keep them in the same folder.

> Windows SmartScreen may warn about an unsigned .exe the first time: *More info → Run anyway*.
> Some antivirus programs flag unsigned PyInstaller apps as a false positive. The build compiles PyInstaller's
> bootloader from source and adds proper file details to reduce this. If it still happens, restore the file and
> [report it to Microsoft as a false positive](https://www.microsoft.com/en-us/wdsi/filesubmission).
> The window uses Microsoft Edge WebView2, which Windows 10/11 already has.

## `config.json`

| Key | What it does |
|---|---|
| `server_name`, `server_address` | Shown in the launcher; the address is also the server you join |
| `modpack_version` | The Cobbleverse version the server runs. Installed on first PLAY and marked "(server)" in Updates |
| `auto_join_server` | `true` = join the server on launch, `false` = open the main menu |
| `launcher_update_repo` | GitHub repo the launcher checks for its own updates |
| `default_ram_gb` | Starting memory (also adjustable in Settings) |

**Background music:** put a `music.ogg` (or `.mp3` / `.m4a`) next to the .exe. It plays on a loop while the
launcher is open and fades out when you press PLAY. Turn it on/off and set the volume in **Settings**.
Music isn't included in the download. Each player adds their own file (keeps copyrighted tracks out of this public repo).

**Custom background:** put a `background.jpg` (or `.png` / `.webp`) next to the .exe, e.g. a screenshot of your base.

## Updating (always manual)

PLAY never updates anything. Click **Updates** in the launcher:

* **Modpack**: pick a version and click *Install*. Only changed files download, and mods the new version
  dropped are removed. Your keybinds, video settings and server list are kept. It warns you if the version doesn't match the server.
* **Launcher**: installs a newer release from GitHub and restarts. It also replaces your `config.json`
  with the one attached to that release (the old one is kept as `config.json.bak`).
* **Server settings**: if the latest release's `config.json` differs from yours (new server name, address,
  modpack version…), click *Apply settings*. No new .exe is needed.
* **Game engine**: updates the hidden copy of Prism Launcher.

**Changing settings for everyone** (e.g. a new Cobbleverse version on the server, or a new server name):
1. Edit `config.json` in this repo and commit.
2. Publish a new release (raise `LAUNCHER_VERSION` first; the build checks it matches the tag).
3. Each player clicks **Updates**. The launcher update brings the new `config.json` with it. If the
   modpack version changed, they then install it from the modpack list.

> ⚠️ Launcher self-updates only work if this repo is **public**. The launcher can't see a private repo's releases.

## Releasing a new launcher version

GitHub builds the .exe for you (`.github/workflows/release.yml`):

1. Raise `LAUNCHER_VERSION` at the top of `launcher.py` (e.g. `2.0.1`) and commit.
2. On GitHub: *Releases → Draft a new release → new tag `v2.0.1` → Publish*.
3. A few minutes later the release has `CobbleverseLauncher.exe` and `config.json` attached.

The build fails if the tag doesn't match `LAUNCHER_VERSION`, and it runs the finished .exe once as a self-test.

To build locally instead: install Python 3.10+, then double-click `build.bat`.
To run from source: `pip install -r requirements.txt`, then `python launcher.py`.

## Project layout

* `launcher.py`: backend (modpack install, Prism setup, server status, updates)
* `ui/`: the interface (HTML/CSS/JS), shown with pywebview
* `config.json`: server and modpack settings

## Troubleshooting

* **Game folder** button opens the Minecraft folder (mods, screenshots, logs).
* Errors are saved to `%APPDATA%\CobbleverseLauncher\launcher_error.log`.
* Your own extra mods can go in `mods/`. The launcher only removes mods that came from the pack.
