# Hyprnew

Personal setup tool for a **fresh CachyOS Hyprland desktop**, not an OS installer.
The first version supports the reviewed **Hyprland 0.57 / Noctalia 5.8** APIs.
Other versions and legacy Hyprland `.conf` layouts are rejected, not migrated
automatically.

## Run

From this folder, as the normal desktop user:

```sh
./install
```

Use arrow keys and Space to select components, then Enter to review. Q or Escape
cancels. Nothing is applied unless you type `APPLY` after the preview. Package
managers retain their own confirmation and AUR build/review prompts.

For a completely read-only preview:

```sh
./install --plan
./install --plan --wizard
./install --plan --components desktop,apps --diff
```

`--plan --wizard` opens the interactive picker but cannot apply changes, even
after selecting components. Its title explicitly identifies read-only mode.

The launcher needs Python 3.11+ and uses only its standard library, including
curses for the terminal interface. CachyOS normally supplies `paru`; it is
required if selected AUR packages are missing. The tool never installs an AUR
helper behind your back or runs the installer/AUR builds as root.

For a fresh installation, ensure the `git` and `python` packages are installed
(normally already present), then run:

```sh
git clone https://github.com/therealcalle/hypr-setup.git
cd hypr-setup
./install
```

## Components

| Component | Purpose | Default |
|---|---|---|
| `desktop` | Noctalia palette/bar/plugin, terminal, Fastfetch, GTK/Nemo, defaults and screenshots | On |
| `apps` | Zen, Discord, Spotify Launcher, VLC, Microsoft VS Code, Krita and its selected optional features | On |
| `machine` | German layout and this desktop's four-monitor/workspace arrangement | Off |
| `tablet` | Reviewed Huion repair, Input Remapper preset and Krita/Magma shortcuts | Off |
| `rgb` | Reviewed ASRock/Corsair profile and apply-once login integration | Off |
| `greeter` | Appearance of an already-installed Noctalia Greeter; preserves auth/session settings | Off |

Krita's selected extras enable G'MIC, SeExpr generator layers, HEIF images,
MyPaint brushes and Python plugins. The `apps` component sets Krita's interface
to English on its next start without changing the system or other apps' language.
The `desktop` component makes Prism Launcher's main window tile by default;
it does not install Prism Launcher.
It removes the supported CachyOS gaming-workspace routing so games open on the
current workspace. The workspace bar displays numbered workspaces only.

Hardware components require the explicitly named `drawing-desktop` profile;
this is not a generic device configurator. The RGB profile is for the ASRock
X870 Pro RS with the tested Corsair CMH64GX5M2B5200C40 kit. Hardware checks read
sysfs metadata, not arbitrary HID/I2C registers. Installation does not run
OpenRGB discovery, grab tablet input, or change lighting.

The tablet preset maps the lower pen button to F12, which toggles reference
images in Krita. F12 is sent globally, including outside Krita. The pen and
its Input Remapper forwarding device are mapped to HDMI-A-1.

The RGB one-shot applies the profile in two separate, sequential OpenRGB processes,
then exits. This works around suspected OpenRGB 1.1 ASRock channel-swap handling:
the driver caches hardware swap flags at detection, then clears the hardware flags
for Direct mode without refreshing that cache. The first process normalizes the
hardware flags; the second detects the controller afresh. A 30-second startup
delay did not prevent the observed red/green-swapped colours after reboot.
Each pass checks a newly saved profile and stops on errors. This checks software
state, not physical LED output. Both a manual run and a login after reboot
completed in about 16 seconds and the physical colours were confirmed correct.
The first pass may briefly show incorrect colours. The on-demand GUI remains a
single process.

```sh
./install --plan --components machine,tablet,rgb --machine drawing-desktop
```

Actual application of a CLI-selected plan is still interactive: omit `--plan`,
review it, and type `APPLY`. No unattended `--yes` mode is provided.

Desktop and greeter use the bundled forest wallpaper by default. You can choose
another local image instead:

```sh
./install --plan --components desktop,greeter --wallpaper /absolute/path/image.jpg
```

The bundled desktop image is copied to user data so it remains available if the
project folder is removed; the greeter uses a separate shared root-owned copy.
For a custom image, the desktop keeps the supplied path, so keep it accessible.
The forest artwork is by [Anato Finnstark](https://www.artstation.com/artwork/NR65d);
the project owner has confirmed permission to redistribute this copy. Respect
the applicable permission terms when redistributing it.

## License and artwork

The project's own code and configuration are available under the [MIT License](LICENSE).
This does not license the bundled [wallpaper](assets/wallpaper.jpg) or the
[Fastfetch ASCII logo](fastfetch/arch-bi.txt). The project owner has confirmed
permission to include both in the public repository; their reuse terms are separate.

## Safety and recovery

- Preview does not create config files, backups, services, or install packages.
- Existing config values outside the selected changes are retained. Alacritty
  colour overrides are deliberately removed so its Noctalia import can work.
  Edited TOML/INI files are reserialized: values are preserved, comments and
  formatting are not. Use `--diff` to review.
- Hyprland keeps its CachyOS base modules. The installer adds managed modules and
  changes only the existing Super+A binding rather than registering duplicates.
  It does not copy an old Hyprland directory over the new one.
- File symlinks, symlink parents, unsupported entrypoints, and files edited since
  preview are rejected. Only missing selected packages are installed.
- Root operations use the OS's `sudo` prompt, or its configured `SUDO_ASKPASS`
  provider when present. The installer never reads passwords. There is no full system
  upgrade, removal of old applications, display-manager switch/restart, reboot,
  logout, or automatic Hyprland reload.
- A running Noctalia receives the explicitly previewed palette/template commands.
  Offline configuration is prepared for its next start. Other Hyprland changes
  take effect at the next login. The tablet service is enabled for the next boot,
  not started immediately: reboot when convenient and reconnect USB.
  Magma's Delete layer shortcut must be set to Shift+Delete in the user's account.
- Private greeter configuration is read through the OS privilege prompt only
  after approval and before modifications. Preview displays the appearance/clock
  patch rather than exposing authentication configuration. An absent greeter
  configuration stops the install; the tool never creates a new login manager.
- Apply is serialized. Each run records private backups and a journal under
  `${XDG_STATE_HOME:-~/.local/state}/hyprnew/backups/`.
- Failures stop immediately and report possible partial application and the
  backup location. Packages and completed external commands are **not**
  transactionally rolled back.
- Backups cover installer-managed files and settings, not the entire system or
  every generated file produced by Noctalia's template engine.

### Rollback

For installer runs created with this version, list backups and preview recovery:

```sh
./install --list-backups
./install --plan --rollback BACKUP_ID
./install --rollback BACKUP_ID
```

Replace `BACKUP_ID` with a listed directory name. The last command shows the
preview again and requires typing `ROLLBACK`; anything else cancels. Recovery
does not require a working Hyprland configuration or the usual version checks.
Root-owned files may require the normal privilege prompt.

Rollback restores recorded files and dconf settings, including their original
file permissions and ownership, or removes files created by that run. It checks
the backups and refuses to start if a tracked file or setting has been changed
since installation. Restore runs in reverse order. If interrupted, preview the
same backup again: already restored items are skipped and remaining items are
rechecked. Roll back newer runs first if they changed the same files or settings.

Packages are **not removed**. Generated theme/icon files, enabled services,
runtime effects, and Noctalia changes made through IPC are not automatically
undone. Operations interrupted before their outcome could be recorded are
listed for manual review rather than guessed. A rollback with such items is
reported as partial. Backups made by older installer versions lack the required
metadata and are available only for manual recovery.

For manual file recovery, `journal.json` maps each destination to its numbered
`.before` file and original permission mode. A null backup means the file did
not exist before this run. Compare before restoring; restore root-owned files
with the OS's privileged `install -o root -g root -m MODE BACKUP DESTINATION`. The journal
also records each dconf key's previous value: restore with `dconf write KEY VALUE`,
or `dconf reset KEY` if it was unset. Automatic rollback is not an uninstaller.

## Validation

```sh
PYTHONDONTWRITEBYTECODE=1 python -m unittest test_installer -v
PYTHONDONTWRITEBYTECODE=1 python -m unittest test_installer_functional -v
bash -n install
luac -p hypr/machine.lua
```

No VM or additional package installation is needed for functional testing here.
The functional suite uses **already-installed Bubblewrap** and Python's standard
library; it explicitly skips if Bubblewrap is unavailable, rather than installing
anything.

It runs the actual launcher and CLI in a disposable filesystem, including the
interactive `APPLY` gate, all six components, real file writes, icon generation,
backups, repeat runs, cancellation, rollback, and recovery after a deliberate
external-step failure. The repository is read-only, real home directories/service sockets/device
nodes are hidden, and the network is isolated. Package, privilege and service
commands are strict fixture implementations, never real installs or root actions.
Fixtures and temporary files are removed afterward; no VM disk is created.

The isolated suite verifies installer behaviour, not a complete fresh OS.
All six components have also been applied successfully on the existing CachyOS
desktop, including real repository package installs and privileged file writes.
Post-install checks cover the completed private backup journal, a repeat preview
with no readable file changes or missing packages, native Noctalia validation and
the enabled workspace plugin, Lua syntax, monitor layout, desktop defaults and
service health. The private greeter config remains a deferred merge in previews.
The existing system has since rebooted successfully; tablet controls and RGB
were confirmed after follow-up fixes. Fresh-install/AUR builds remain untested;
a later fresh installation (real or disposable) would add confidence.
