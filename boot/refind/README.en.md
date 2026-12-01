<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->
# Arch Erhai multiboot with rEFInd

[中文](README.md)

This experimental entry targets the [Arch Erhai `arch-erhai` branch](https://github.com/shaklow/arch-erhai/tree/09bfd7e867111f7f1476e10a2b7a2d5275e9305b) on the unlocked 512 GB OnePlus Pad 2 Pro (OPD2413). Mu-Silicium and its existing Android dispatcher remain the normal boot path. The `macOS (Erhai)` entry writes a one-time request and reboots. The new `boot_a` consumes the request before entering Mu and hands control to the macOS BootShim. A conflict or failed request clear returns control to the original dispatcher.

## Prepare the inputs

- A full backup of the **current Mu-patched** `boot_a.img` from the same tablet and Android build, plus the stock boot triplet for recovery. Keep the standalone `Mu-erhai.img` as a reference, since it has no Android branch.
- `EFI/android/AndroidBootPkg.efi` from the current rEFInd ESP. The builder verifies the Omarchy 4.5.0 EFI, Mu firmware, and Android dispatcher against their locked SHA-256 values. See the [input lock](../../pins/boot-select.lock.toml).
- `boot-esp-persistent.img`, `BOOT.BIN`, and the matching system volume from the same local [desktop build](../../docs/BUILD.en.md). macOS uses dedicated `macos_esp`, `macos_root`, and `macos_data` partitions. The payload belongs at `EFI/DARWIN/BOOT.BIN` on `macos_esp`. Preserve the existing rEFInd ESP and Arch partitions.
- Python 3.11+, Clang, LLD, and `llvm-objcopy` on the build host. Install Python `lz4` if the Android kernel uses LZ4 compression. The builder uses the pinned `avbtool`.

## Build a candidate

```sh
python3 tools/boot-build-refind.py --inputs /path/to/inputs \
  --base-boot /path/to/private-backup/boot_a.img \
  --android-efi /path/to/private-backup/AndroidBootPkg.efi \
  --macos-image /path/to/build/boot-esp-persistent.img \
  --output /path/to/private-refind-candidate
```

The tool reads local images and writes a new directory. `boot-refind.img` is a candidate replacement for the existing Android v4 image, sealed with AVB `NONE` for an unlocked device. `refind-boot.json` records input and output digests. The `esp/` tree contains the request application and menu file. Keep the build products private.

## Verify on the tablet

1. Save the current `boot_a`, stock triplet, GPT, and rEFInd configuration. Check the three dedicated macOS partitions and payload against the tablet's partition table. The upstream `--layout dual` installer repartitions for Ubuntu and erases the existing data.
2. Verify the candidate's normal Mu/rEFInd route and the standalone macOS ESP boot image separately. A temporary `fastboot boot` lasts for one boot. The installed `boot_a` handles the next reboot.
3. After checking recovery and deploying the candidate `boot_a`, merge the staged `esp/` files into the rEFInd ESP and append `include refind-erhai-macos.conf` to its `EFI/BOOT/refind.conf`. Verify Android, Arch, and `macOS (Erhai)`, then check that a normal restart from macOS returns to rEFInd. To roll back, restore the saved Mu-patched `boot_a` for that device and slot and the saved `refind.conf`.

Validation currently covers local image assembly and the dispatcher. UEFI reboot retention, the macOS hardware handoff, and the three boot entries still require a physical tablet test.
