<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->
# Arch Erhai multiboot with rEFInd

[中文](README.md)

This experimental entry targets the [Arch Erhai `arch-erhai` branch](https://github.com/shaklow/arch-erhai/tree/09bfd7e867111f7f1476e10a2b7a2d5275e9305b) on the unlocked 512 GB OnePlus Pad 2 Pro (OPD2413). Mu-Silicium and its existing Android dispatcher remain the normal boot path. The `macOS (Erhai)` entry writes a one-time request and reboots. The new `boot_a` consumes the request before entering Mu and hands control to the macOS BootShim. A conflict or failed request clear returns control to the original dispatcher.

## Prepare the inputs

- A full backup of the **current Mu-patched** `boot_a.img` from the same tablet and Android build, plus the stock boot triplet for recovery. Keep the standalone `Mu-erhai.img` as a reference, since it has no Android branch.
- `EFI/android/AndroidBootPkg.efi` from the current rEFInd ESP. The builder verifies the Omarchy 4.5.0 EFI, Mu firmware, and Android dispatcher against their locked SHA-256 values. See the [input lock](../../pins/boot-select.lock.toml).
- Three dedicated partitions already reserved on the primary disk. `macos_esp` must have the EFI GPT type and be 1 GiB. `macos_root` and `macos_data` must have the Apple APFS GPT type. `macos_root` must fit the generated system image.
- Python 3.11+, Clang, LLD, and `llvm-objcopy` on the build host. Install Python `lz4` if the Android kernel uses LZ4 compression. The builder uses the pinned `avbtool`.

## Build the bundle and candidate

From Arch, run `lsblk -b -o NAME,PATH,SIZE,PARTLABEL,PARTTYPE,PARTUUID` and record the PARTUUID of `esp` and the byte length of `macos_data`. Prepare your local inputs using the [build guide](../../docs/BUILD.en.md). Put the tablet in bootloader fastboot and build the bundle.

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

Set up USB access using the [installation requirements](../../docs/INSTALL.en.md#preparation). You can temporarily boot the candidate to check Mu/rEFInd. After a temporary `fastboot boot`, the installed `boot_a` handles the next reboot.

```sh
python3 tools/install refind --serial DEVICE_SERIAL \
  --bundle /path/to/build/bundle-refind \
  --refind-candidate /path/to/private-refind-candidate \
  --refind-esp-partuuid ESP_PARTUUID --work /path/to/private-install
```

The command defaults to a read-only preview. Check it and add `--execute`. The installer backs up the GPT, original Mu-patched `boot_a`, and `refind.conf`, then initializes and checks the three macOS partitions. It adds the menu files and one `include` on the selected ESP after verifying the flashed `boot_a`. It returns to fastboot when done.

**The first execution clears data on the three dedicated macOS partitions.** The existing GPT, Android user data, and Arch system and data partitions are preserved. If the partitions do not exist yet, reserve them based on the actual disk layout. Upstream `--layout dual` repartitions for Ubuntu and erases existing data.

When the macOS ESP has no calibration pack, the installer reads this tablet's calibration from `persist` in read-only mode and adds a pack. Installation continues if calibration is unavailable. A later update can add the missing pack.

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

After an interruption, rerun with the same bundle, candidate, and `--work`. Volumes that passed verification are skipped. The installer stops if the `boot_a` digest matches neither the original nor the candidate. From bootloader fastboot, you can flash back `--work/backup/boot_a.img`. From Arch, restore `--work/backup/refind.conf` to the rEFInd ESP and remove the added `EFI/BOOT/refind-erhai-macos.conf` and `EFI/tools/RequestMacOS.efi`. Keep the backups for recovery.

After rebooting, verify Android, Arch, and `macOS (Erhai)`, then check that a normal macOS restart returns to rEFInd. Testing covers local images and simulated transport. Physical OPD2413 validation is pending.
