# LenovoYGamingMouse

Linux CLI (`lymouse`) and GTK 4 / libadwaita GUI (`lymouse-gtk`) for the **Lenovo Y Gaming Optical Mouse** (`USB 17ef:608e`), sharing a Go backend over `/dev/hidraw`.

Settings are stored in onboard mouse memory and persist across unplug/replug.

## Features

- **Polling rate:** `125`, `250`, `500`, `1000 Hz`
- **DPI stages:** Active stage (`1..3`) and 3 preset slots (`400, 800, 1200, 1800, 2400, 3600, 4800, 8200 DPI`)
- **Live DPI button sync:** Pressing the physical DPI button on the mouse emits a vendor report on interface 1; both `lymouse watch` and `lymouse-gtk` update live
- **Y-logo LED:** Brightness `0..4` (`0` = off) and breathing speed (`static`, `fast`, `slow`, `very-slow`)
- **Backlight sleep timer:** `0` (disabled) or sleep timer byte (`1..255`)
- **One-step permissions:** Built-in `setup-udev` helper (`lymouse setup-udev` or the **Set Up Access** banner in `lymouse-gtk`)

## Repository Layout

```text
cmd/
  lymouse/        Static CLI (CGO_ENABLED=0)
  lymouse-gtk/    GTK 4 + libadwaita GUI (CGO_ENABLED=1)
internal/
  hidraw/         Sysfs discovery, HIDIOCSFEATURE ioctl, deadline reads
  mouse/          17ef:608e protocol encoder/decoder and device client
  control/        Thread-safe controller shared by CLI and GUI
  udev/           /etc/udev/rules.d/70-lenovo-y-mouse.rules installer
data/             Desktop entry and SVG icon
packaging/arch/   PKGBUILD, install hook, and pacman signing public key
scripts/          Check, build, install, pacman repo, and release helpers
```

## Install

### Arch Linux and Manjaro (`pacman`)

Releases publish a signed `pacman` repository under the `repo` release tag. Trust the signing key and add `[lymouse]` to `/etc/pacman.conf` once per machine:

```bash
git clone https://github.com/dervishixhoni/LenovoYGamingMouse
LenovoYGamingMouse/scripts/add-pacman-repo.sh
sudo pacman -Sy lymouse lymouse-gtk        # or just one of them
```

Updates arrive automatically via `sudo pacman -Syu`. Run `scripts/add-pacman-repo.sh --remove` to remove the repository and key. To build the Arch packages locally instead: `cd packaging/arch && makepkg -si`.

## Permissions (`udev`)

`lymouse` needs read/write access to interface 1 (`/dev/hidrawN`). Install the rule once:

```bash
sudo lymouse setup-udev
```

Or click **Set Up Access** in `lymouse-gtk` (uses `pkexec`). The rule written to `/etc/udev/rules.d/70-lenovo-y-mouse.rules` is:

```udev
KERNEL=="hidraw*", ATTRS{idVendor}=="17ef", ATTRS{idProduct}=="608e", TAG+="uaccess"
```

## CLI Usage

```bash
# Check USB presence and hidraw permissions
lymouse status

# Read current settings from the mouse
lymouse get
lymouse get --json

# Change settings (omitted options keep their current mouse values)
lymouse set --poll 1000
lymouse set --bright 4 --breath static
lymouse set --dpi-stage 2 --dpi-presets 800,2400,4800
lymouse set --sleep 0

# Watch physical DPI button presses in real time
lymouse watch
```

## Building from Source

### Requirements

- Go `1.27+`
- For `lymouse-gtk`: `gcc`, `pkg-config`, GTK 4 and libadwaita development headers (`gtk4 libadwaita` on Arch/Manjaro, `gtk4-devel libadwaita-devel` on Fedora, `libgtk-4-dev libadwaita-1-dev` on Debian/Ubuntu)

### Build & Run

```bash
# Build static CLI
make build
./lymouse get

# Build GTK 4 GUI
make build-gtk
./lymouse-gtk

# Install GTK app, desktop entry, and icon to ~/.local
make install-gtk

# Run formatting, go vet, and tests
make check
make check-gtk
```

## Hardware Protocol Summary

- **Interface 0** (`/dev/input/event*` / `hidraw` `if0`): Standard 6-byte HID mouse reports (5 buttons, 16-bit X/Y, 8-bit wheel). Button remaps, macros, and pointer speed curves live in Linux userspace (`evdev`/`uinput`, e.g. `input-remapper`).
- **Interface 1** (`hidraw` `if1`, Usage Page `0xFF00`):
  - **8-byte Feature reports** (`HIDIOCSFEATURE`, report ID `0`):
    - `01 <rate>`: Polling rate (`01`=1000 Hz, `02`=500 Hz, `03`=250 Hz, `04`=125 Hz)
    - `02 <bright 0..4> <breath 0..3>`: Y-logo brightness and breathing (`0`=static, `1`=fast, `2`=slow, `3`=very-slow)
    - `03 <stage 1..3> <d1> <d2> <d3>`: Active DPI stage and 1-indexed presets (`1..8` = `400..8200`)
    - `05 <val>`: Backlight sleep timer (`0`=disabled)
    - `81`, `82`, `83`, `85`: Status queries
  - **32-byte Input reports** (`read()` on `if1`): Replies to `81/82/83/85` and unsolicited `83` notifications on hardware DPI button presses.

## Releases

Publishing a GitHub Release runs [`.github/workflows/release.yml`](.github/workflows/release.yml) automatically to test and build:
- `lymouse-<tag>-linux-amd64.tar.gz` (static CLI)
- `lymouse-gtk-<tag>-linux-amd64.tar.gz` (GTK 4 GUI + desktop entry + icon)
- `SHA256SUMS`

It also rebuilds the signed pacman repository in the `repo` release.

## Dependency & Security Maintenance

[`.github/workflows/dependency-maintenance.yml`](.github/workflows/dependency-maintenance.yml) runs every Monday at 06:00 UTC (or manually, optionally as a dry run):

1. Scans all packages, including the GTK app, with `govulncheck` against the Go vulnerability database. The scan covers the required modules and the Go toolchain's standard library.
2. Looks for updates to the Go modules, the `toolchain` in `go.mod`, the SHA-pinned GitHub Actions and the Fedora and Arch CI images. `gotk4` and `gotk4-adwaita` have no recent release tags, so they follow their default branches and are always updated together.
3. Verifies the updates with `scripts/check.sh` and `scripts/check.sh gtk`. Updates that fail are isolated so the rest can still go in.
4. Opens a single `chore/dependency-updates` PR. Once the `release` workflow's `cli` and `gtk` jobs pass on it, it pushes that same commit to `main` as a fast-forward, which merges the PR. It does nothing if `main` has moved in the meantime.
5. The merge runs [`.github/workflows/dependency-merge-release.yml`](.github/workflows/dependency-merge-release.yml), which publishes the next patch release. That release then builds and uploads the binaries and the pacman repository as above.

Updates that fail verification and vulnerabilities no update fixes are tracked in issues labelled `action-needed`, and those issues are closed again once resolved. The run fails when the scan is incomplete or the PR can't be merged.

It needs a `MAINTENANCE_TOKEN` repository secret: a fine-grained token for this repository with **Contents**, **Workflows** and **Pull requests** read/write. Without it the run only reports, because `GITHUB_TOKEN` can't update workflow files and its PRs, merges and releases don't trigger other workflows.

## License

[MIT](LICENSE)
