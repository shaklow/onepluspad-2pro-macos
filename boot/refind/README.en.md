<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->
# Arch Erhai multiboot with rEFInd

[中文](README.md)

This experimental entry targets the [Arch Erhai `arch-erhai` branch](https://github.com/shaklow/arch-erhai/tree/09bfd7e867111f7f1476e10a2b7a2d5275e9305b) on the unlocked 512 GB OnePlus Pad 2 Pro (OPD2413). Mu-Silicium and its existing Android dispatcher remain the normal boot path. The `macOS (Erhai)` entry writes a one-time request and reboots. The new `boot_a` consumes the request before entering Mu and hands control to the macOS BootShim. A conflict or failed request clear returns control to the original dispatcher.

## Prepare the inputs

- The tablet must be on slot A, with Arch and Android already booting from its rEFInd menu. The builder verifies the Omarchy 4.5.0 EFI, Mu firmware, and Android dispatcher against their locked SHA-256 values. [Boot input lock](../../pins/boot-select.lock.toml)
- The installation host needs bootloader fastboot access and USB serial permissions. Building the bundle requires x86_64 Linux, Docker, Python 3.12+, KVM, and local inputs from Apple. Building the rEFInd candidate requires Clang, LLD, and `llvm-objcopy`. For an LZ4-compressed Android kernel, also install Python `lz4`. [Host and USB setup](../../docs/INSTALL.en.md#preparation) · [Build dependencies and Apple inputs](../../docs/BUILD.en.md#inputs)

### Check the existing partitions

From Arch, list the disks and partitions. Record the **PARTUUID** of `esp`, the `SIZE` of `macos_data` in bytes, and the capacity of `macos_root`.

```sh
lsblk -b -o NAME,PATH,SIZE,LOG-SEC,FSTYPE,PARTLABEL,PARTTYPE,PARTUUID,MOUNTPOINTS
```

On the supported 512 GB tablet, the installer checks the GPT and the 4096-byte logical sectors on `/dev/sda`. Keep the existing `esp` and `linux` partitions and reserve the following on the same main disk.

| PARTLABEL | GPT type | Capacity |
| --- | --- | --- |
| `macos_esp` | EFI System `C12A7328-F81F-11D2-BA4B-00A0C93EC93B` | Exactly 1 GiB |
| `macos_root` | Apple APFS `7C3457EF-0000-11AA-AA11-00306543ECAC` | At least the logical size of this build's `desktop/volumes/root.img` |
| `macos_data` | Apple APFS `7C3457EF-0000-11AA-AA11-00306543ECAC` | Space for user data. Use the actual partition size in bytes when building |

If the partitions are missing, inspect the unallocated space with `sudo sfdisk --list-free /dev/sda`. Back up your files and partition table before preparing the partitions separately. `tools/install refind` uses the preallocated partitions. Its first execution initializes all three macOS partitions, so back up any existing macOS files separately.

### Save boot and recovery files

From Arch, save the current **Mu-patched** `boot_a` and copy the loader and menu configuration from `esp`. Set `arch_esp` to the mount point of the ESP identified by the PARTUUID above. If needed, mount that partition read-only before copying.

```sh
(
  set -eu
  umask 077
  backup="$HOME/erhai-refind-backup"
  arch_esp=/path/to/mounted-arch-esp
  mkdir -m 700 "$backup"
  sudo sfdisk --json /dev/sda > "$backup/layout.json"
  sudo cat /dev/disk/by-partlabel/boot_a > "$backup/boot_a.img"
  sudo cat "$arch_esp/EFI/android/AndroidBootPkg.efi" > "$backup/AndroidBootPkg.efi"
  sudo cat "$arch_esp/EFI/BOOT/refind.conf" > "$backup/refind.conf"
  live=$(sudo sha256sum /dev/disk/by-partlabel/boot_a)
  saved=$(sha256sum "$backup/boot_a.img")
  test "${live%% *}" = "${saved%% *}"
  printf '%s\n' "$saved"
)
```

The command checks the backup against the live `boot_a` and prints its SHA-256 on success. Copy the backup to the computer. Keep a separate copy of the factory `boot_a.img`, `init_boot_a.img`, and `vendor_boot_a.img` from this tablet and ColorOS build. The patched `boot_a.img` is used to build the candidate and restore the Arch rEFInd boot path. [Arch Erhai stock backup verification](https://github.com/shaklow/arch-erhai/blob/09bfd7e867111f7f1476e10a2b7a2d5275e9305b/docs/hardware-matrix.md#offline-backup-files)

## Build the bundle and candidate

Run these commands from the root of the fork's `codex/arch-erhai-multiboot` branch. Substitute the recorded values for `ESP_PARTUUID` and `MACOS_DATA_BYTES`, connect the tablet in bootloader fastboot, and get `DEVICE_SERIAL` from `fastboot devices`. Keep the inputs, build, candidate and backup directories outside the repository. [Build guide](../../docs/BUILD.en.md)

```sh
tools/build bundle --inputs /path/to/inputs --output /path/to/build \
  --layout refind --macos-data-bytes MACOS_DATA_BYTES \
  --serial DEVICE_SERIAL --refind-esp-partuuid ESP_PARTUUID
```

The builder sizes the Data seed for the existing `macos_data` partition. If it needs to capture the memory map, it temporarily boots the read-only RAM environment. It produces `bundle-refind/` and `boot-esp-persistent.img`. Build the candidate from that same boot image.

```sh
python3 tools/boot-build-refind.py --inputs /path/to/inputs \
  --base-boot /path/to/private-backup/boot_a.img \
  --android-efi /path/to/private-backup/AndroidBootPkg.efi \
  --macos-image /path/to/build/boot-esp-persistent.img \
  --output /path/to/private-refind-candidate
```

The tool reads local images and writes a new directory. `boot-refind.img` is a candidate replacement for the existing Android v4 image, sealed with AVB `NONE` for an unlocked device. `refind-boot.json` records input and output digests. The `esp/` tree contains the request application and menu file. Keep the build products private.

## Preview and install

Leave the tablet in bootloader fastboot. You can first run `fastboot -s DEVICE_SERIAL boot /path/to/private-refind-candidate/boot-refind.img` to check that Mu/rEFInd appears. The installed `boot_a` handles the next reboot after a temporary boot. Return to bootloader fastboot for the install preview. [USB access and connection](../../docs/INSTALL.en.md#preparation)

```sh
python3 tools/install refind --serial DEVICE_SERIAL \
  --bundle /path/to/build/bundle-refind \
  --refind-candidate /path/to/private-refind-candidate \
  --refind-esp-partuuid ESP_PARTUUID --work /path/to/private-install
```

The command defaults to a read-only preview. Check the tablet, `esp` PARTUUID, the three macOS partitions and the `--work` directory, then add `--execute` to the same command. The installer saves the GPT, original Mu-patched `boot_a`, and `refind.conf` under `--work/backup/`, then initializes and verifies the three macOS partitions. It adds the menu files and one `include` on the selected Arch ESP after verifying the flashed `boot_a`. It returns to fastboot when done.

**The first execution clears data on the three dedicated macOS partitions.** The existing GPT, Android user data, and Arch system and data partitions are preserved. If the partitions do not exist yet, reserve them based on the actual disk layout. Upstream `--layout dual` repartitions for Ubuntu and erases existing data.

When the macOS ESP has no calibration pack, the installer reads this tablet's calibration from `persist` in read-only mode and adds a pack. Installation continues if calibration is unavailable. A later update can add the missing pack.

## First boot checks

1. After installation returns to bootloader fastboot, run `fastboot -s DEVICE_SERIAL reboot`. Confirm that rEFInd appears and that the existing Arch and Android entries each start.
2. Select `macOS (Erhai)` in rEFInd. The tablet is expected to warm-reboot once and enter macOS. See the [FAQ](../../docs/FAQ.en.md) for the first login.
3. Restart normally from macOS and confirm that rEFInd returns. Keep the original bundle, candidate directory, and `--work` directory for updates and recovery.

## Update and roll back while keeping data

Build a new `bundle-refind` with the original layout and Data capacity. Keep the candidate directory used for installation. Its `boot-refind.img` must match the current `boot_a`. From bootloader fastboot, preview the update.

```sh
python3 tools/install update --serial DEVICE_SERIAL \
  --bundle /path/to/new-build/bundle-refind \
  --refind-candidate /path/to/installed-refind-candidate \
  --refind-esp-partuuid ESP_PARTUUID --work /path/to/private-update
```

Add `--execute` after reviewing the plan. The installer checks the memory map, installed `boot_a`, candidate macOS loader, installed system volume identity and Data capacity. It saves the previous `BOOT.BIN` and `VERSION` under `--work/update-backup/`, updates them on `macos_esp`, and verifies the written files. The Data and system volumes, Arch ESP, `boot_a`, and GPT are preserved. If the new bundle requires a different macOS loader, the update stops before any write. To roll back, run the same command with the previous compatible `bundle-refind`.

## Interruption and rollback

After an interrupted first install, rerun with the same bundle, candidate, and `--work`. The installer skips macOS volumes it verified and recorded as complete. It requires the original or candidate `boot_a` digest.

To undo the first installation, verify the tablet and active slot A in bootloader fastboot, then restore the Mu-patched boot image backed up during this installation.

```sh
fastboot -s DEVICE_SERIAL flash boot_a /path/to/private-install/backup/boot_a.img
fastboot -s DEVICE_SERIAL reboot
```

From Arch, identify the Arch ESP by its original PARTUUID, restore `--work/backup/refind.conf` to `EFI/BOOT/refind.conf`, then remove the added `EFI/BOOT/refind-erhai-macos.conf` and `EFI/tools/RequestMacOS.efi`. Keep the backups for recovery.

Testing covers local images and simulated transport. The boot and switching checks above still need verification on an OPD2413.
