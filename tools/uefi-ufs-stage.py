#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Stage the read-only UFS probe in a fresh Darwin firmware build tree."""
import argparse
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOADER = ROOT / "firmware/ufs-loader"
SOC = ROOT / "drivers/soc/ufs"


def stage(tree, esp_name, mode):
    board = tree / "Platforms/OnePlus/erhaiPkg"
    dest = board / ("DarwinRam" if mode == "boot" else "UfsLoader")
    if mode == "probe":
        dest.mkdir()
    common = ("EspVolume.c", "EspVolume.h", "Transport.c", "Transport.h", "Stream.cpp")
    # The wire layouts and the GPT reader are Project-SunUEFI's uefi/core/storage files (see NOTICE).
    sunuefi = ("PianoUfsDmaLayout.c", "PianoUfsDmaLayout.h", "PianoGpt.c", "PianoGpt.h")
    specific = ("EspBundle.c", "EspBundle.h") if mode == "boot" else ("Probe.inf", "Probe.c")
    for name in (*common, *sunuefi, *specific):
        shutil.copyfile(LOADER / name, dest / name)
    for name in ("SmmuTakeover.h", "Erhai.h"):
        shutil.copyfile(SOC / name, dest / name)
    shutil.copyfile(ROOT / "firmware/diagnostic/Checkpoint.h", dest / "Checkpoint.h")
    registers = (SOC / "Erhai.h").read_text().splitlines()
    (dest / "BoardRegisters.h").write_text("/* SPDX-License-Identifier: BSD-2-Clause-Patent */\n" +
        "\n".join(line for line in registers if re.match(r"#define (?:GCC_|UFS_).+\s+0x", line)) + "\n")
    (dest / "BoardPartition.h").write_text(
        '/* SPDX-License-Identifier: BSD-2-Clause-Patent */\n#define UFS_ESP_NAME L"' + esp_name + '"\n')
    drivers = ["MdeModulePkg/Universal/Disk/UnicodeCollation/EnglishDxe/EnglishDxe.inf",
               "MdeModulePkg/Universal/Disk/DiskIoDxe/DiskIoDxe.inf",
               "FatPkg/EnhancedFatDxe/Fat.inf"]
    probe = "erhaiPkg/UfsLoader/Probe.inf"
    original = "erhaiPkg/DarwinRam/DarwinRam.inf"
    def replace_exact(text, old, new, label):
        if text.count(old) != 1:
            raise ValueError(f'Unexpected {label} source (expected 1 match for {old!r})')
        return text.replace(old, new)

    if mode == "boot":
        # Compile the storage frontend into the normal DarwinRam DXE. The
        # existing image loader remains the only KC parser and XNU entry.
        probe = original
        info = dest / "DarwinRam.inf"
        text = info.read_text()
        text = replace_exact(text, "  DarwinRam.c", "  DarwinRam.c\n  EspBundle.c\n  EspVolume.c\n  Transport.c\n  Stream.cpp\n  PianoGpt.c\n  PianoUfsDmaLayout.c", 'DarwinRam.inf sources')
        text = replace_exact(text, "[LibraryClasses]", "[LibraryClasses]\n  ArmSmcLib\n  PrintLib\n  CacheMaintenanceLib\n  IoLib", 'DarwinRam.inf libraries')
        text += "\n[Protocols]\n  gEfiBlockIoProtocolGuid\n  gEfiDevicePathProtocolGuid\n  gEfiSimpleFileSystemProtocolGuid\n"
        text += "\n[BuildOptions]\n  *_*_*_CC_FLAGS = -DDARWIN_ESP\n"
        info.write_text(text)
    for name, prefix in [("erhai.dsc", "  "), ("erhai.fdf", "  INF ")]:
        path = board / name
        text = path.read_text()
        text = replace_exact(text, prefix + original, "\n".join(prefix + d for d in [*drivers, probe]), name)
        if name.endswith(".fdf"):
            timer = "    INF ArmPkg/Drivers/TimerDxe/TimerDxe.inf\n"
            text = replace_exact(text, timer, timer + "".join("    INF " + d + "\n" for d in drivers), 'erhai.fdf APRIORI')
        path.write_text(text)
    memory = board / "Library/MemoryMapLib/MemoryMapLib.c"
    def number(name):
        line = next(v for v in registers if v.startswith("#define " + name + " "))
        return int(line.split()[2].rstrip("UL"), 0)
    def region(name, base, length):
        return f'  {{"{name}", 0x{base:X}, 0x{length:X}, AddDev, MMAP_IO, UNCACHEABLE, MmIO, NS_DEVICE}},\n'
    key = "  // Register Regions\n"
    text = memory.read_text()
    if text.count(key) != 1:
        raise ValueError("Unknown board MMIO map")
    clock_page = (number("GCC_BASE") + number("GCC_UFS_PHY_GDSCR")) & ~4095
    memory.write_text(text.replace(key, key + region("UFS_GCC", clock_page, 4096) +
        region("UFS_HCI", number("UFS_HC_BASE"), number("UFS_HC_SIZE"))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("probe","boot"), default="probe",
                        help="diagnose the ESP or load its Darwin bundle")
    parser.add_argument("--tree", type=Path, required=True)
    parser.add_argument("--esp-name", required=True)
    args = parser.parse_args()
    if not re.fullmatch("[A-Za-z0-9_-]{1,35}", args.esp_name):
        parser.error("Expected an ASCII GPT partition label")
    stage(args.tree, args.esp_name, args.mode)


if __name__ == "__main__":
    main()
