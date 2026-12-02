<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->
# Changelog

[中文](CHANGELOG.md)

## Unreleased

- **Build**: rebuilding on an existing output now recompiles the Metal plugin, Turnip and the graphics bundle when their inputs change. They used to be reused whenever the old files were present, so 0.1.1 built on a 0.1.0 output kept the old Turnip and missed the 0.1.1 GPU memory cache budget fix. If you built that way, run `tools/build bundle` once more with the current version; builds in a fresh output are not affected.
- **Build**: the few files and the XNU patches taken from community sources (Droid-VM, veil, lenzhang, UniXNU, DarwinBoot, Project-SunUEFI, UniXNU-erhai) ship with the repository instead of being downloaded one by one; their origins and licences are listed in `NOTICE`. The build products are unchanged.
- **Build**: the optional path that re-extracted stock firmware from a full OTA package is gone; the stock files ship with the repository.
- **Build**: the RAM installer is now the same on every build.
- **Documentation**: the home page and the FAQ state which tablets are supported: 512 GB storage with 12 GB or 16 GB of memory.

## 0.1.1

2026-12-01

A fix release for the problems found in daily use on the night 0.1.0 was published.

- **Touch**: the touchscreen did not respond after a fresh installation. The touch firmware was never part of the build; it is now bundled and installed.
- **Graphics**: the screen flickered with many apps open, and apps such as Freeform and Weather crashed. The GPU driver now uses upstream's paged GPU memory, so the mapping table and the number of connections no longer hit fixed limits; under the same load, refused GPU connections went from 9 processes per run to none. Chrome recognises the GPU.
- **Chrome and other third-party apps**: they crashed with a pointer authentication failure when throwing an exception. arm64 apps now run with all user pointer authentication keys off, as on Apple hardware.
- **System Settings**: panes that need an administrator to unlock them (Date & Time, for example) rejected the correct password. Credential checks now run in Apple's AppleCredentialManager in its software mode.
- **System services**: usermanagerd crashed at boot. The persistent Data volume is no longer marked as ephemeral storage.
- **Storage**: the disks report as internal solid-state drives.
- **Defaults**: a fresh installation presets the time zone from the system language (Shanghai for Simplified Chinese) and no longer downloads macOS updates it cannot install.
- **Build and upgrade**: `tools/build bundle --development` opens the USB debug channel (off by default); `tools/install update` can be run repeatedly with the same work directory; changing a kernel patch no longer requires a fresh build directory.

## 0.1.0 (preview)

2026-11-30

The first preview that can be installed and used day to day. Some features are still in development, and it is not yet recommended as your main system; read the [disclaimer](README.en.md#disclaimer) before use.

### What it can do

- **Installation**: install with one command on a computer, macOS alone or as a dual-boot setup with Linux. Before writing, the installer backs up the partition table and boot partitions to the computer, so Android can be restored if something goes wrong.
- **Upgrades**: only the boot payload is replaced; the system volume and your files and settings in Data stay untouched.
- **System**: macOS 27.3 developer beta, booting straight to the desktop in Simplified Chinese by default, with Pinyin input. The system files are downloaded from Apple's servers at build time.
- **Performance**: all eight CPU cores on, single-threaded about 104% and multi-threaded about 98% of Linux on the same tablet; Adreno 830 hardware graphics acceleration, 120 Hz screen.
- **Touch and input**: touchscreen, active pen (pressure, tilt), keyboard cover (keyboard, touchpad and gestures), USB keyboards and mice.
- **Display**: auto-brightness, auto-rotation, screen off when the keyboard cover closes.
- **Connectivity**: Wi‑Fi, Bluetooth, USB-C peripherals.
- **Sound**: six speakers, two microphones.
- **Power**: battery level, USB PD 9 V fast charging, sleep and wake.
- **Cameras**: front and rear photos (dedicated app), torch.

### Known issues

- Hardware video decoding is off by default; video and the aerial lock-screen wallpaper are decoded in software and use a lot of power.
- External displays do not work yet.
- Bluetooth peripherals cannot be paired yet.
- The original 67 W fast charging and deep standby are not supported yet.
- Apple Account, iCloud, the App Store, online system updates, FileVault and x86 apps are not available.
- The installer supports only the 512 GB model.
- With dual boot, Ubuntu's kernel package is held at its current version.

Details for each item are in the [status on the front page](README.en.md).
