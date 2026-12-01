<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->
# Contributing

[中文](CONTRIBUTING.md)

## Where things go

| Change | Place |
| --- | --- |
| XNU changes | a patch in `kernel/patches/<xnu version>/` and a line in its `series` |
| A driver for SoC hardware | `drivers/soc/` |
| A driver for a part found on one board | `drivers/board/<board>/` |
| A fixed address, GPIO, bus, voltage or timing | `boards/<board>/board.toml`, never a constant in shared code |
| A new external input | `pins/`, with URL, revision and SHA-256 |

## Rules

1. **One topic per pull request**, based on the latest `main`. Each commit is one logical change with an English message that says why.
2. **Hardware parameters have a source.** Name the stock firmware, the Linux driver and commit, or the datasheet a value comes from. A value must hold for every memory variant of the board. A driver written from a Linux driver names that driver and commit in its header.
3. **Storage safety.** Code that can write to the internal storage accepts only the partitions macOS owns, those whose type GUID is Apple APFS and whose name is `macos_root` or `macos_data`, and refuses other partitions at runtime. Host installation tools may provision the dedicated `macos_esp` after checking its EFI type GUID and name; boot partitions belong to the explicit coexistence installation workflow. Driver writes are disabled by default. After explicit `--erase-android` and host backups, the standalone host installer may edit userdata and the Linux/macOS GPT tail for known layouts, erase userdata/metadata and write boot_a. With `--execute` and host backups, the rEFInd workflow may initialize the three dedicated macOS partitions, write boot_a, and add the macOS menu files to the verified Arch ESP. A compatible rEFInd update with `--execute` and verified backups writes the payload files and any missing calibration on `macos_esp`. Only original-triplet recovery may also write init_boot_a and vendor_boot_a. All other partitions remain read-only.
4. **Make claims checkable.** A statement about a feature or a fix matches the final diff; a test statement names the build, the scenario and the result (built only, ran on hardware from a temporary boot, installed and in daily use). Do not report a test you did not see run.
5. **Imported code** keeps its author, date, message and licence; add an `Origin:` line with the repository and commit, record it in `NOTICE` and `pins/`, and put local changes in separate commits.
6. **Every file carries an SPDX identifier** (in the file or in a `.license` file beside it).
7. **Record firmware provenance.** Model-wide stock firmware can be included under `firmware/vendor/` with the original image and member path, SHA-256, vendor notices and known license terms. Keep Apple restore image members, kernel collections, system volumes, boot images containing them, per-device calibration and identifiers, credentials and private keys out of commits, issues, pull requests and attachments. Scripts for acquiring private inputs locally are welcome.
8. **No personal device data**: serial numbers, radio addresses, per-unit calibration, credentials, personal paths, session logs.
9. **Commit under your own identity.** If an AI model wrote the change, add `Co-Authored-By:` naming the model; never add `Signed-off-by:`, `Tested-by:` or `Reviewed-by:` for someone else.

Device tests are yours to run. Nothing in this repository's documentation authorises a tool or an agent to flash, wipe or reboot a device.
