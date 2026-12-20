# Cobbleverse Launcher

A small private Windows launcher for you and your friend. Press **PLAY** and it:

1. Signs you in with your Microsoft account (you each need Minecraft: Java Edition).
2. On first run, downloads the **Cobbleverse** version set in `config.json` (1.7.42, the version your server runs). PLAY **never updates by itself**: updates happen only from the **Check for updates** button.
3. Installs the right Minecraft version, the Fabric loader and Java. Nothing else needs to be installed.
4. Adds your server to the multiplayer list and joins it straight away.

The game data lives in `%APPDATA%\CobbleverseLauncher`, separate from the normal Minecraft launcher.

---

## Step 1: Register the launcher with Microsoft (one time, about 10 min plus waiting for approval)

Every third-party launcher needs its own Azure "app" to sign people in with Microsoft.

1. Go to <https://portal.azure.com> → **App registrations** → **New registration**.
   * Name: `Cobbleverse Launcher`
   * Supported account types: **Personal Microsoft accounts only**
   * Redirect URI: platform **Public client/native (mobile & desktop)**, value `http://localhost:53682`
2. Copy the **Application (client) ID** into `config.json` → `azure_client_id`.
3. **Ask Mojang to approve the app for Minecraft sign-in.** New Azure apps are blocked from the
   Minecraft API until approved. Fill in the form at <https://aka.ms/mce-reviewappid> with your client ID.
   Approval can take days to weeks. Until then, sign-in fails with "Your Azure app isn't approved".

## Step 2: Edit `config.json`

| Key | What to put |
|---|---|
| `server_name` | Name shown in the launcher and the in-game server list |
| `server_address` | Your server, e.g. `play.myserver.net:25565` |
| `modpack_version` | The Cobbleverse version your server runs (`1.7.42`). Installed on first run and marked "(server)" in the updater. |
| `launcher_update_repo` | Optional: a GitHub repo like `yourname/cobbleverse-launcher` for launcher self-updates (see below). Leave empty to turn this off. |
| `default_ram_gb` | Starting RAM. Cobbleverse is happy with 6–8 GB |
| `auto_join_server` | `true` joins the server on launch, `false` opens the main menu |

You can change `config.json` next to the `.exe` at any time without rebuilding.

## Step 3: Get the .exe

Easiest: let GitHub build it (see *Launcher itself* below) and download it from the Releases page.
Or build it yourself on Windows:

1. Install Python 3.10+ from python.org and tick **"Add Python to PATH"**.
2. Optional: put an `icon.ico` in this folder.
3. Double-click **`build.bat`**.
4. Send your friend `dist\CobbleverseLauncher.exe` **and** `dist\config.json`, and tell them to keep both in the same folder.

> Windows SmartScreen may warn about an unsigned .exe the first time. Click *More info → Run anyway*.

To test without building: `pip install -r requirements.txt` then `python launcher.py`.

## Updating (always manual)

Click **Check for updates** at the bottom of the launcher. It never checks on its own.

**Modpack.** The window shows the installed version, the server's version and the newest version.
Pick a version from the list and click *Install selected version*. Only changed files are downloaded,
and mods the new version dropped are removed. If you pick a version that isn't the server's, it warns you first.

When you update the server to a new Cobbleverse version:
1. Update the server.
2. Change `modpack_version` in `config.json` (yours and your friend's). This just makes the right version show as "(server)".
3. Each of you clicks **Check for updates** and installs that version.

**Launcher itself.** The launcher checks the GitHub Releases of `Blixifyyy/cobbleverse-launcher`
(set in `launcher_update_repo`).

> ⚠️ **The repo must be public** for this to work. The launcher downloads without signing in to GitHub,
> so it can't see a private repo's releases. Note that `config.json`, and so your server address, is visible in a public repo.

GitHub builds the `.exe` for you (`.github/workflows/release.yml`). To release a new launcher version:
1. Raise `LAUNCHER_VERSION` at the top of `launcher.py`, e.g. `1.0.1`, and commit.
2. Push a matching tag:
   ```bash
   git tag v1.0.1
   ```
   ```bash
   git push origin v1.0.1
   ```
   (or on GitHub: *Releases → Draft a new release → new tag `v1.0.1` → Publish*).
3. A few minutes later the release has `CobbleverseLauncher.exe` and `config.json` attached.
   Clicking *Check for updates → Update launcher* downloads the new .exe, swaps it in and restarts.

The build fails on purpose if the tag doesn't match `LAUNCHER_VERSION`, so you can't publish a launcher that keeps offering itself as an update.

## Troubleshooting

* **"Open game folder"** opens the instance. Logs are in `logs/`, and the launcher's own logs
  (`last_launch.log`, `launcher_error.log`) are one folder up.
* Adding your own mods: drop them in `mods/`. The launcher only removes mods that came from the pack.
* Your `options.txt` (keybinds, video settings) and server list are never overwritten by updates.
* Sign-in data (a refresh token) is saved in `%APPDATA%\CobbleverseLauncher\account.json`. Don't share that file.
