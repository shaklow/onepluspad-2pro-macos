<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->
# Arch Erhai 的 rEFInd 多系统启动

[English](README.en.md)

这是给 [Arch Erhai 的 `arch-erhai` 分支](https://github.com/shaklow/arch-erhai/tree/09bfd7e867111f7f1476e10a2b7a2d5275e9305b) 的实验性入口，目标设备是已解锁的一加平板 2 Pro（OPD2413）512 GB 版本。它以现有 Mu-Silicium 和 Android 分派器为正常启动路径，在 rEFInd 菜单中加一个 `macOS (Erhai)` 入口。选择 macOS 时，EFI 应用写入单次启动请求并重启，新的 `boot_a` 在进入 Mu 之前消费请求，再把控制交给本项目的 macOS BootShim。请求冲突或清除失败时交回原分派器。

## 准备输入

- 同一设备、同一 Android 版本的**当前 Mu 补丁版** `boot_a.img` 完整备份，以及用于回退的原厂启动三件套。独立的 `Mu-erhai.img` 缺少 Android 分支，应保留作参考。
- 当前 rEFInd ESP 的 `EFI/android/AndroidBootPkg.efi`。构建工具核对 Omarchy 4.5.0 的 EFI、Mu 固件和 Android 分派代码的 SHA-256。匹配条件见[锁定清单](../../pins/boot-select.lock.toml)。
- 主盘上已经预留的三块 macOS 专用分区。`macos_esp` 的 GPT 类型是 EFI，大小是 1 GiB。`macos_root` 和 `macos_data` 的 GPT 类型是 Apple APFS，前者必须能放下生成的系统镜像。
- 构建主机需要 Python 3.11+、Clang、LLD 和 `llvm-objcopy`。若 Android 内核采用 LZ4 压缩，还需安装 Python `lz4`。构建器使用已锁定的 `avbtool`。

## 构建安装包和候选镜像

先在 Arch 中运行 `lsblk -b -o NAME,PATH,SIZE,PARTLABEL,PARTTYPE,PARTUUID`，记下 `esp` 的 PARTUUID 和 `macos_data` 的字节数。按[构建说明](../../docs/BUILD.md)准备本地输入。在平板进入 bootloader fastboot 后构建安装包。

```sh
tools/build bundle --inputs /path/to/inputs --output /path/to/build \
  --layout refind --macos-data-bytes MACOS_DATA_BYTES \
  --serial DEVICE_SERIAL --refind-esp-partuuid ESP_PARTUUID
```

构建器按现有 `macos_data` 容量生成 Data 种子。如果需要采集内存表，它会临时启动只读 RAM 环境。产物是 `bundle-refind/` 和 `boot-esp-persistent.img`。用同一次构建的启动镜像制作候选。

```sh
python3 tools/boot-build-refind.py --inputs /path/to/inputs \
  --base-boot /path/to/private-backup/boot_a.img \
  --android-efi /path/to/private-backup/AndroidBootPkg.efi \
  --macos-image /path/to/build/boot-esp-persistent.img \
  --output /path/to/private-refind-candidate
```

工具只读取本地镜像并写入新目录。`boot-refind.img` 是现有 Android v4 镜像的候选替换件，使用 AVB `NONE`，用于已解锁的设备。`refind-boot.json` 记录输入和候选镜像的摘要。`esp/` 树包含 macOS EFI 应用和单独的菜单文件。构建产物仅在本地保留。

## 预览和安装

按[安装环境说明](../../docs/INSTALL.md#准备)设置 USB 权限。可先临时启动候选镜像检查 Mu/rEFInd。单次 `fastboot boot` 后的下次重启由已安装的 `boot_a` 接管。

```sh
python3 tools/install refind --serial DEVICE_SERIAL \
  --bundle /path/to/build/bundle-refind \
  --refind-candidate /path/to/private-refind-candidate \
  --refind-esp-partuuid ESP_PARTUUID --work /path/to/private-install
```

命令默认只读预览。核对后加 `--execute`。安装器先备份 GPT、原 Mu 补丁版 `boot_a` 和 `refind.conf`，再初始化三块 macOS 分区并读回检查。它验证刷入的 `boot_a` 后，才在选定的 ESP 增加菜单文件和一个 `include`，完成后回到 fastboot。

**第一次执行会清空这三块专用 macOS 分区上的数据。** 现有 GPT、Android 用户数据和 Arch 系统及数据分区保持原样。若还没有预留空间，需先根据实际磁盘布局准备好专用分区。上游 `--layout dual` 会为 Ubuntu 重新分区并清空已有数据。

首次安装时，ESP 里缺少传感器校准包就从这台平板的 `persist` 只读采集并生成本机校准包。采集失败时安装继续，可在后续更新时补齐校准。

## 保留数据更新和回退

用原布局和 Data 容量构建新的 `bundle-refind`。保留安装时使用的候选目录，其中的 `boot-refind.img` 必须与设备当前的 `boot_a` 一致。让平板进入 bootloader fastboot，先预览更新。

```sh
python3 tools/install update --serial DEVICE_SERIAL \
  --bundle /path/to/new-build/bundle-refind \
  --refind-candidate /path/to/installed-refind-candidate \
  --refind-esp-partuuid ESP_PARTUUID --work /path/to/private-update
```

确认后加 `--execute`。更新器校验内存表、已装 `boot_a`、新版 macOS 加载器、系统卷身份和 Data 容量。它把旧的 `BOOT.BIN` 和 `VERSION` 备份到 `--work/update-backup/`，再更新 `macos_esp` 并读回校验。用户数据、系统卷、Arch ESP、`boot_a` 和 GPT 都保留。若新版本需要更换 macOS 加载器，更新器会在写入前停止。回退时用同一命令指定先前兼容的 `bundle-refind`。

## 中断和回退

中断后可用同一安装包、候选镜像和 `--work` 重跑。已通过验证的 macOS 分区会跳过初始化。如果 `boot_a` 摘要既不是原始镜像也不是候选镜像，安装器会停止。可在 bootloader fastboot 刷回 `--work/backup/boot_a.img`，在 Arch 中把 `--work/backup/refind.conf` 恢复到原 rEFInd ESP，并移除新增的 `EFI/BOOT/refind-erhai-macos.conf` 和 `EFI/tools/RequestMacOS.efi`。保留备份以供恢复。

重启后验证 Android、Arch 和 `macOS (Erhai)` 三项，以及 macOS 普通重启是否回到 rEFInd。目前仅做了本地镜像和模拟传输验证，仍需 OPD2413 实机验证。
