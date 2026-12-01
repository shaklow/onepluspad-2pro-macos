<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->
# Arch Erhai 的 rEFInd 多系统启动

[English](README.en.md)

这是给 [Arch Erhai 的 `arch-erhai` 分支](https://github.com/shaklow/arch-erhai/tree/09bfd7e867111f7f1476e10a2b7a2d5275e9305b) 的实验性入口，目标设备是已解锁的一加平板 2 Pro（OPD2413）512 GB 版本。它以现有 Mu-Silicium 和 Android 分派器为正常启动路径，在 rEFInd 菜单中加一个 `macOS (Erhai)` 入口。选择 macOS 时，EFI 应用写入单次启动请求并重启，新的 `boot_a` 在进入 Mu 之前消费请求，再把控制交给本项目的 macOS BootShim。请求冲突或清除失败时交回原分派器。

## 准备输入

- 同一设备、同一 Android 版本的**当前 Mu 补丁版** `boot_a.img` 完整备份，以及用于回退的原厂启动三件套。独立的 `Mu-erhai.img` 缺少 Android 分支，应保留作参考。
- 当前 rEFInd ESP 的 `EFI/android/AndroidBootPkg.efi`。构建工具核对 Omarchy 4.5.0 的 EFI、Mu 固件和 Android 分派代码的 SHA-256。匹配条件见[锁定清单](../../pins/boot-select.lock.toml)。
- 由[构建说明](../../docs/BUILD.md)生成的 `boot-esp-persistent.img`，以及同一构建的 `BOOT.BIN` 和系统卷。macOS 要使用专用的 `macos_esp`、`macos_root` 和 `macos_data`。`macos_esp` 上的载荷路径是 `EFI/DARWIN/BOOT.BIN`。现有 rEFInd ESP 和 Arch 的分区需要保留。
- 构建主机需要 Python 3.11+、Clang、LLD 和 `llvm-objcopy`。若 Android 内核采用 LZ4 压缩，还需安装 Python `lz4`。构建器使用已锁定的 `avbtool`。

## 生成候选镜像

```sh
python3 tools/boot-build-refind.py --inputs /path/to/inputs \
  --base-boot /path/to/private-backup/boot_a.img \
  --android-efi /path/to/private-backup/AndroidBootPkg.efi \
  --macos-image /path/to/build/boot-esp-persistent.img \
  --output /path/to/private-refind-candidate
```

工具只读取本地镜像并写入新目录。`boot-refind.img` 是现有 Android v4 镜像的候选替换件，使用 AVB `NONE`，用于已解锁的设备。`refind-boot.json` 记录输入和候选镜像的摘要。`esp/` 树包含 macOS EFI 应用和单独的菜单文件。构建产物仅在本地保留。

## 实机验证顺序

1. 保存当前 `boot_a`、原厂启动三件套、GPT 和 rEFInd 配置。根据实机分区表确认三块专用 macOS 分区和载荷；上游 `--layout dual` 是 Ubuntu 重分区安装，会清空已有数据。
2. 先分别验证候选镜像的正常 Mu/rEFInd 路径和单独的 macOS ESP 启动镜像。单次 `fastboot boot` 只能验证当前这一次启动，后续重启会由已装的 `boot_a` 接管。
3. 在确认具备回退条件并部署候选 `boot_a` 后，合并输出中的 `esp/` 文件到原 rEFInd ESP；在其 `EFI/BOOT/refind.conf` 末尾追加 `include refind-erhai-macos.conf`。验证 Android、Arch 和 `macOS (Erhai)` 三项，再确认 macOS 普通重启回到 rEFInd。若回退，恢复同一设备和槽的 Mu 补丁版 `boot_a` 与保存的 `refind.conf`。

当前验证覆盖本地镜像构建和分派代码。平板上的 UEFI 重启保留、macOS 接管硬件和三项启动仍需实机验证。
