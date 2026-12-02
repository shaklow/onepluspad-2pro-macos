<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->
# Installation, upgrades and recovery

[中文](INSTALL.md)

This page covers the first installation, moving to a new version, and getting back when something goes wrong. Other questions are in the [FAQ](FAQ.en.md).

If this tablet already boots Arch Erhai through Mu-Silicium and rEFInd, build with `tools/build bundle --layout refind` and install with `tools/install refind`. This workflow uses preallocated partitions and supports data-preserving updates and rollback. [Arch Erhai installation guide](../boot/refind/README.en.md)

> [!CAUTION]
> The standard first-install procedures below (`--layout macos` and `--layout dual`) repartition the tablet and erase Android, Linux and macOS user data. Save a separate copy of your files on the computer. The installer's backup holds the partition table and boot partitions.

## Preparation

**Tablet**: OnePlus Pad 2 Pro, model OPD2413, 512 GB version (12 GB or 16 GB of RAM), with the bootloader unlocked and slot A active. Ubuntu does not need to be installed first.

**Computer**:

| Purpose | Requirements |
| --- | --- |
| Building the bundle | An x86_64 Linux computer with Docker, Python 3.12 or later, Git, GNU patch and dpkg-deb; assembling the system volume also needs QEMU with access to `/dev/kvm`; the full list is in [building](BUILD.en.md). About 70 GiB free on a Linux file system that supports sparse files; the build needs access to Apple and GitHub |
| Apple developer files | The iPhoneOS SDK from Xcode 26.5, the macOS SDK from Xcode 26.1 and Kernel Debug Kit 26.5.2, downloaded from the Apple Developer website, which requires signing in; where to put them is in [build inputs](BUILD.en.md#inputs) |
| Installing | A Linux or macOS computer with Python 3.11 or later, fastboot and permission to access USB serial devices. It can be the same Linux computer as the build host |
| Connection | A USB-C data cable |

On Linux, install the udev rule once. It lets the installer access the tablet's serial port and keeps ModemManager away from that port; without it, or with an older copy, the installer stops before booting the tablet.

```sh
sudo install -m 644 tools/installer/70-onepluspad-2pro-macos-installer.rules /etc/udev/rules.d/
sudo udevadm control --reload
```

**Entering fastboot**: installation, upgrades and recovery all start from bootloader fastboot, not fastbootd. Use the same method you used to enter fastboot when unlocking the bootloader; with Ubuntu installed you can also run `sudo reboot bootloader` in Ubuntu. If the tablet does not respond at all, hold the power key to force a restart.

**Building the bundle**: the bundle contains Apple files and inputs from this tablet; it is for this tablet only and cannot be distributed. Prepare the inputs directory as [build inputs](BUILD.en.md#inputs) describes, put the tablet in fastboot connected to the computer, then run (`--layout macos` for macOS only, `--layout dual` for dual boot):

```sh
tools/build bundle --inputs /path/to/inputs --output /path/to/build --layout macos --serial DEVICE_SERIAL
```

Midway the command starts the tablet once to read its memory map, and does not touch it again; with a memory map already in the inputs directory, `--serial` can be left out. The bundle is in `/path/to/build/bundle-macos` (or `bundle-dual`). On a 12-core computer with 32 GB of memory it takes about an hour, not counting downloads; the inputs take about 40 GB and the build directory about 70 GB. The step-by-step commands are in [building](BUILD.en.md#step-by-step-developers).

**What gets erased and what is never written**:

| Partition | During installation |
| --- | --- |
| Android `userdata`, `metadata` | Erased; `userdata` shrinks to 16 GiB |
| Space after `userdata` | Repartitioned for macOS, plus Linux with dual boot |
| `boot_a` | Replaced by the macOS boot entry; with dual boot it first holds the RAM installer, and becomes the coexistence entry after Linux is installed |
| `init_boot_a`, `vendor_boot_a` | Written only when the stock Android triplet is flashed back: restoring Android, or before installing Linux with dual boot |
| Stock bootloaders and firmware (xbl, abl, tz, hyp, aop, devcfg, uefi), Android system partitions, slot B, vbmeta, persist and calibration partitions, dtbo, recovery, misc | Never written by installation or upgrades |

## Installation

Leave the tablet in bootloader fastboot, connected to the computer. Preview read-only first, without `--erase-android`:

```sh
python3 tools/install --serial DEVICE_SERIAL --bundle /path/to/build/bundle-macos \
  --layout macos --work /path/to/private-install
```

The preview temporarily boots the RAM installer with `fastboot boot`, checks the model, project ID, device identity and partition table over USB serial, prints the new layout and the write commands, then returns to fastboot without writing. With several serial devices, add `--port /dev/ttyACM0` on Linux or `/dev/cu.usbmodem…` on macOS.

When it looks right, add `--erase-android` to execute. **This repartitioning installation destroys Android, Linux and macOS user data.** Before any write, the installer backs up the partition table and boot partitions to `--work/backup/` and checks the transfers; see [where the backups are](#where-the-backups-are). The stock Android triplet comes from the `erhai-switch` archive (mounted read-only) when Linux is already installed, and is the current triplet on a stock layout; if the boot partitions were modified, or macOS alone was installed before, supply `--android-backup /path/to/original-android` with this tablet's original `boot_a.img`, `init_boot_a.img` and `vendor_boot_a.img`. A modified boot image is not a stock backup. Keep `--work` outside the project checkout and use a new directory for every installation; never overwrite an earlier backup.

The installer accepts only the known 512 GB stock layout, the Linux dual-boot layout and the compatible three-system layout, and rejects anything else. The space after `userdata` is divided like this:

| `--layout` | Allocation | At power-on |
| --- | --- | --- |
| `macos` | 1 GiB ESP, a system volume of at least 48 GiB, Data takes all the rest (about 395 GiB) | Starts macOS directly |
| `dual` | About 222 GiB each for Linux and macOS: 60 GiB Linux system, the rest Linux data; about 173 GiB macOS Data | Ubuntu by default, macOS on a one-time request |

Auto-brightness and auto-rotation use this tablet's sensor calibration pack: in the read-only RAM environment the installer reads the sensor registry from `persist` and the SoC identity, combines them with the bundled stock sensor configuration and writes the pack to the ESP. If they cannot be read, it warns and carries on without auto-brightness and auto-rotation; a later [upgrade](#upgrade) with the same bundle tries again.

### macOS only

```sh
python3 tools/install --serial DEVICE_SERIAL --bundle /path/to/build/bundle-macos \
  --layout macos --work /path/to/private-install --erase-android
```

After the backup, the installer writes the RAM installer to `boot_a` and reads it back, changes the partition table, erases `userdata` and `metadata`, writes the three macOS partitions, and finally writes the direct macOS `boot_a` and restarts. The tablet starts straight into the desktop; the default account is in the [FAQ](FAQ.en.md#what-are-the-default-account-and-password).

### Dual boot

1. Install macOS with a `--layout dual` bundle:

   ```sh
   python3 tools/install --serial DEVICE_SERIAL --bundle /path/to/build/bundle-dual \
     --layout dual --work /path/to/private-install --erase-android
   ```

   The installer creates both sets of partitions and writes macOS. `boot_a` keeps the RAM installer: until Linux is installed, a restart enters it and returns to fastboot.

2. Install Linux with the commands the installer prints at the end: flash the stock triplet from `--work/backup/android/` back with fastboot and boot Android, then run the Linux project's installer with `--phase backup`, `--phase prepare --rootfs …` and `--phase install --erase-linux` in turn. The Linux installer has its own prerequisites (rooted Android, KernelSU switching components, adb and its build environment); prepare them as its documentation says. It installs Linux and does nothing for macOS.

3. Write the coexistence entry: once the tablet has started Ubuntu, return it to bootloader fastboot and, with the same bundle, preview and then execute.

   ```sh
   python3 tools/install update --serial DEVICE_SERIAL --bundle /path/to/build/bundle-dual \
     --work /path/to/private-coexist
   python3 tools/install update --serial DEVICE_SERIAL --bundle /path/to/build/bundle-dual \
     --work /path/to/private-coexist --execute
   ```

   The entry is written only when `boot_a` holds exactly the Ubuntu this bundle is built for (the same kernel, command line, OS version, `init_boot_a` and `vendor_boot_a`). Otherwise nothing is written and each difference is listed, for example an upgraded Ubuntu kernel or Android being active. The old `boot_a` is saved to `--work/update-backup/<time>/`, the new one is read back, and the tablet restarts into Ubuntu.

4. In the tablet's Ubuntu, refresh the switch archive and install the "Restart to macOS" menu entry: copy the repository you built from and the bundle's `boot-dual.img` to the tablet, then run, on the tablet, from the repository root:

   ```sh
   live=$(sudo sha256sum /dev/disk/by-partlabel/boot_a)
   sudo python3 tools/boot-update-switch-store.py --install /path/to/boot-dual.img \
     --live-boot-sha256 "${live%% *}"
   sudo erhai-switch verify --slot _a
   sudo boot/select/launcher/install
   ```

   The first three commands store the coexistence entry in the `erhai-switch` Ubuntu archive; without this, switching from Android back to Ubuntu restores the old entry without macOS. The last one adds "Restart to macOS" to the application menu: one click starts macOS once, and the next restart returns to Ubuntu. Clicking restarts immediately, so save your work first.

   Installing the menu entry holds Ubuntu's kernel package `erhai-kernel` at its current version (`apt-mark` shows it as held), because upgrading it writes a plain Ubuntu entry over the coexistence entry, after which macOS cannot be started. Do not release the hold; to change the kernel, first rebuild the coexistence entry for the new kernel; see the [coexistence entry](../boot/select/README.en.md#preserve-switching-between-android-ubuntu-and-macos).

## Upgrade

The Arch Erhai update command also needs the installed rEFInd candidate directory and the Arch ESP PARTUUID. [rEFInd data-preserving updates and rollback](../boot/refind/README.en.md#update-and-roll-back-while-keeping-data)

To move an installed system to a new version, use `tools/install update`. **It replaces only the boot payload: it does not erase Android, write the system volume or Data, or change the partition table**, so your files and settings stay.

| Content | During an upgrade |
| --- | --- |
| `BOOT.BIN` and `VERSION` on the ESP | Replaced by the new version: the kernel, the drivers and the project's own components are all in `BOOT.BIN` |
| `boot_a` | Written only when the new bundle's boot image differs from the one on the tablet |
| Other firmware and calibration files on the ESP | Kept |
| System volume (`macos_root`), Data (your files and settings), Android, partition table | Untouched |

The project's own components (graphics plugin, Wi‑Fi and Bluetooth services, camera app, command-line tools, peripheral firmware) live in the read-only project image in `BOOT.BIN`, with the programs under `/opt/erhai`; the commands in `/usr/local/bin` and the app in the Applications folder are links to it, checked at each boot, and those directories stay writable. When upgrading from an earlier version, project files the old version left in those directories are moved to `/private/var/db/erhai-relocated/` at the first boot, not deleted.

The installer decides from the installed `VERSION` whether an upgrade applies; if not, it refuses and writes nothing:

- The new bundle's system volume and Data capacity must match the installed ones. The installer checks the system volume's code identity (the code-signing hashes of all its programs), its build inputs (the Apple system images, the files on the volume and the scripts that assemble it) and the Data length, not the image bytes, so a fresh clone or a rebuild in another directory still upgrades in place. Changing the system volume or the Data capacity needs a new installation.
- Without a recognizable `VERSION` on the ESP it refuses rather than guess compatibility.
- With dual boot, it updates `boot_a` only when it holds the coexistence entry for this bundle's Ubuntu kernel. If Ubuntu's kernel has been upgraded, or Android is currently switched in, it stops; switch back to Ubuntu first, or use a bundle built for the current kernel.

Build the new version's bundle as in [preparation](#preparation), with the installed layout; put the tablet in fastboot, preview, then execute:

```sh
python3 tools/install update --serial DEVICE_SERIAL --bundle /path/to/new-bundle \
  --work /path/to/private-update
python3 tools/install update --serial DEVICE_SERIAL --bundle /path/to/new-bundle \
  --work /path/to/private-update --execute
```

Both commands first show the installed and the new version, including the project image identity `project_sha256`. Executing first backs up the old `BOOT.BIN`, `VERSION` and any `boot_a` it replaces to `--work/update-backup/<time>/` (one directory per upgrade, so the same `--work` can be reused), then writes `.NEW` files on the ESP, syncs and renames them; a missing sensor calibration pack is added. When it finishes, the tablet restarts into the new version. The older spelling `--erase-android` works here the same as `--execute`.

**Rolling back**: keep the old bundle and the backups in `--work/update-backup/`. If the new version has problems, run `update` again with the old bundle to put the old `BOOT.BIN` back.

## Recovery

To recover from an Arch Erhai first installation, use the original Mu-patched `boot_a.img` and `refind.conf` under `--work/backup/`. [rEFInd interruption and rollback](../boot/refind/README.en.md#interruption-and-rollback)

Almost every recovery uses the backups saved on the computer during installation. First see where the tablet has stopped, then follow the matching section.

### Where the backups are

During installation and upgrades, the installer stores its backups on the computer in the directory given by `--work`:

| Location | Contents | When it is used |
| --- | --- | --- |
| `backup/gpt.bin`, `backup/table.txt`, `backup/backup.json` | The partition table from before installation and its record | Restoring the partition table when restoring Android |
| `backup/current/` | `boot_a.img`, `init_boot_a.img`, `vendor_boot_a.img` of slot A from before installation | Returning to the previous system while the partition table is still unchanged |
| `backup/android/` | The stock Android versions of these three boot partitions | Restoring Android; booting Android before installing Linux with dual boot |
| `install-state.json` | How far the installation got | Resuming an interrupted installation |
| `update-backup/<time>/` | `BOOT.BIN`, `VERSION` and any replaced `boot_a` from before an upgrade | Comparing and rolling back after a problem with an upgrade |

Keep the entire `--work` directory of every installation and upgrade, and the matching bundle (recovery uses its RAM installer `installer.img`). These backups are the only basis for restoring Android; they hold only the partition table and boot partitions, **not your files**. Slot B is not a recovery option.

### The tablet does not boot

The macOS boot guard checks 180 seconds after power-on whether the desktop has started, and restarts the tablet if not: with dual boot it returns to Ubuntu; with macOS only it starts macOS again, and if it keeps failing, [enter fastboot](#preparation) and then:

- **A problem right after an upgrade**: run `update` once with the old bundle; see rolling back under [upgrade](#upgrade).
- **Look at the tablet's current state first**: the command below is read-only; it starts the RAM installer, checks the model, prints the current partition table and returns to fastboot without writing.

  ```sh
  python3 tools/install inspect --serial DEVICE_SERIAL \
    --installer-image /path/to/bundle/installer.img
  ```

- **Return to stock Android**: see [restore Android](#restore-android). This erases data.
- **Install again**: follow [installation](#installation) from the start with a new `--work`. This erases data.

### Installation stopped midway

On an error the installer stops and does not retry writes. The tablet ends up in one of these states:

| Progress | Where the tablet stops | How to get back |
| --- | --- | --- |
| Read-only preview, or before any write | RAM installer; returns to fastboot when the session ends, or once the host has sent no command for 900 seconds | Nothing changed. `fastboot reboot` returns to the previous system |
| `boot_a` holds the RAM installer, partition table not yet changed | Every restart enters the RAM installer, which then returns to fastboot | Flash the saved `boot_a` back to return to the previous system (commands below) |
| Partition table written, erasing or flashing not finished | Same as above | Run `resume` with the same bundle and the same `--work` (below) |
| Partition table not completely written | Same as above | `resume` refuses. If the current table still passes inspection, restore the saved table with [restore Android](#restore-android); otherwise write nothing more, keep the whole `--work` directory, and open an issue with the installer's complete output |
| Dual boot: macOS written, Linux not yet installed | Same as above | Install Linux as in step 2 of [dual boot](#dual-boot) |

If you are not sure whether the partition table has changed, run `inspect` from the previous section first. While the partition table is unchanged, flash the saved `boot_a` back:

```sh
fastboot -s DEVICE_SERIAL flash boot_a /path/to/private-install/backup/current/boot_a.img
fastboot -s DEVICE_SERIAL reboot
```

Once the partition table has been written, resume from fastboot (without `--erase-android` it only checks):

```sh
python3 tools/install resume --serial DEVICE_SERIAL --bundle /path/to/bundle \
  --work /path/to/private-install --erase-android
```

`resume` requires the geometry, types, names, unique GUIDs and attributes of the tablet's partition table to match the saved plan; it does not change the table or overwrite backups, and performs only the erases and flashes not yet recorded as complete. A step interrupted after it finished but before the host recorded it is repeated, so `resume` is only for a first installation whose partitions are not yet in use, never for Data volumes in daily use. Dual boot still finishes without writing the coexistence entry.

Before changing the partition table, the installer backs up the complete old `boot_a` and replaces it with the RAM installer, which carries an AVB footer and fills the partition, and reads the whole partition back before the table changes; any reset afterwards starts only the read-only RAM installer, never the old system on re-pointed partitions. **Do not erase `boot_a` yourself**: this tablet's ABL refuses `fastboot boot` when `boot_a` lacks an AVB footer (`Load Error`), which would strand the installation. However slow a transfer is, the RAM session does not end while the host is still sending commands.

### Restore Android

Returns the tablet to the partition table from before installation and stock Android. **This erases `userdata` and `metadata`.** With the tablet in fastboot, omit `--erase-android` to see the recovery plan, then run:

```sh
python3 tools/install restore-android --serial DEVICE_SERIAL \
  --installer-image /path/to/installer.img --backup /path/to/private-install/backup \
  --erase-android
```

The installer checks the backup's device, disk and protected partitions, writes the RAM installer to `boot_a` and temporarily boots it to restore the saved partition table, then uses fastboot to erase `userdata` and `metadata` and flash back the stock slot-A triplet (`boot_a` last) before booting Android. It restores **the partition table saved before installation**: a backup from a dual- or three-system layout keeps those partitions. Erased Android files and earlier Linux or macOS file systems cannot be recovered. Complete Android setup again; keep the bootloader unlocked and the backups on the computer.

### Back to Ubuntu with dual boot

- **From macOS to Ubuntu**: just restart normally. The coexistence entry boots Ubuntu by default; "Restart to macOS" applies only to the next boot. If macOS does not start, the boot guard also restarts the tablet into Ubuntu.
- **Ubuntu can no longer start macOS**: an upgrade of the kernel package `erhai-kernel` replaced the coexistence entry; see the kernel hold in step 4 of [dual boot](#dual-boot).
- **From Android to Ubuntu**: use the Linux project's `erhai-switch to-ubuntu`. If the switch archive was not refreshed as in step 4 of [dual boot](#dual-boot), switching back restores the old entry without macOS.
