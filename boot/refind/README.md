<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->
# Arch Erhai 的 rEFInd 多系统启动

[English](README.en.md)

这是给 [Arch Erhai 的 `arch-erhai` 分支](https://github.com/shaklow/arch-erhai/tree/09bfd7e867111f7f1476e10a2b7a2d5275e9305b) 的实验性入口，目标设备是已解锁的一加平板 2 Pro（OPD2413）512 GB 版本。它以现有 Mu-Silicium 和 Android 分派器为正常启动路径，在 rEFInd 菜单中加一个 `macOS (Erhai)` 入口。选择 macOS 时，EFI 应用写入单次启动请求并重启，新的 `boot_a` 在进入 Mu 之前消费请求，再把控制交给本项目的 macOS BootShim。请求冲突或清除失败时交回原分派器。

## 准备输入

- 平板处于 A 槽，Arch 和 Android 已能从现有 rEFInd 启动。构建工具核对 Omarchy 4.5.0 的 EFI、Mu 固件和 Android 分派代码的 SHA-256。 [启动输入锁定清单](../../pins/boot-select.lock.toml)
- 电脑能进入 bootloader fastboot 并识别平板，安装主机已配置 USB 串口权限。构建安装包还需要 x86_64 Linux、Docker、Python 3.12+、KVM 和从 Apple 获取的本地输入。构建候选镜像需要 Clang、LLD 和 `llvm-objcopy`。若 Android 内核采用 LZ4 压缩，还需安装 Python `lz4`。 [主机和 USB 设置](../../docs/INSTALL.md#准备) · [构建依赖及 Apple 输入](../../docs/BUILD.md#输入)

### 核对现有分区

在 Arch 中列出磁盘和分区。记录 `esp` 的 **PARTUUID**、`macos_data` 的 `SIZE` 字节数和 `macos_root` 的容量。

```sh
lsblk -b -o NAME,PATH,SIZE,LOG-SEC,FSTYPE,PARTLABEL,PARTTYPE,PARTUUID,MOUNTPOINTS
```

在受支持的 512 GB 设备上，安装器检查 `/dev/sda` 的 GPT 和 4096 字节逻辑扇区。保留现有 `esp` 和 `linux` 分区，并在同一主盘预留以下独立分区。

| PARTLABEL | GPT 类型 | 容量 |
| --- | --- | --- |
| `macos_esp` | EFI System `C12A7328-F81F-11D2-BA4B-00A0C93EC93B` | 恰好 1 GiB |
| `macos_root` | Apple APFS `7C3457EF-0000-11AA-AA11-00306543ECAC` | 至少能容纳本次构建的 `desktop/volumes/root.img` 的逻辑大小 |
| `macos_data` | Apple APFS `7C3457EF-0000-11AA-AA11-00306543ECAC` | 给用户数据预留的空间。构建时使用实际分区字节数 |

缺少这些分区时，用 `sudo sfdisk --list-free /dev/sda` 查看未分配空间。先备份文件和分区表，再按本机布局单独完成分区准备。`tools/install refind` 使用已经预留的分区。首次执行会初始化三块 macOS 专用分区，已有的 macOS 数据需另行备份。

### 保存启动和恢复文件

在 Arch 中保存当前 **Mu 补丁版** `boot_a`，并从 `esp` 上复制加载器和菜单配置。把命令中的 `arch_esp` 改成已按上一步 PARTUUID 确认的 ESP 挂载路径。若它尚未挂载，可以按该 PARTUUID 只读挂载后再复制。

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

命令核对备份和设备上的 `boot_a` 摘要，通过后打印备份的 SHA-256。把备份复制到电脑。另行保留同一台平板、同一 ColorOS 版本的原厂 `boot_a.img`、`init_boot_a.img` 和 `vendor_boot_a.img`。当前补丁版 `boot_a.img` 用于构建候选和恢复 Arch 的 rEFInd 入口。 [Arch 端的原厂备份校验](https://github.com/shaklow/arch-erhai/blob/09bfd7e867111f7f1476e10a2b7a2d5275e9305b/docs/hardware-matrix.md#offline-backup-files)

## 构建安装包和候选镜像

从 fork 的 `codex/arch-erhai-multiboot` 分支仓库根目录执行以下命令。用上一步记录的数值替换 `ESP_PARTUUID` 和 `MACOS_DATA_BYTES`，连接已进入 bootloader fastboot 的平板，用 `fastboot devices` 确认 `DEVICE_SERIAL`。输入、构建、候选和备份都放在仓库外。 [完整构建说明](../../docs/BUILD.md)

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

平板停在 bootloader fastboot。可先用 `fastboot -s DEVICE_SERIAL boot /path/to/private-refind-candidate/boot-refind.img` 临时检查 Mu/rEFInd 是否出现。单次临时启动后的重启由已安装的 `boot_a` 接管。随后回到 bootloader fastboot，运行安装预览。 [USB 权限与连接](../../docs/INSTALL.md#准备)

```sh
python3 tools/install refind --serial DEVICE_SERIAL \
  --bundle /path/to/build/bundle-refind \
  --refind-candidate /path/to/private-refind-candidate \
  --refind-esp-partuuid ESP_PARTUUID --work /path/to/private-install
```

命令默认只读预览。核对平板、`esp` 的 PARTUUID、三块 macOS 专用分区及 `--work` 后，在同一条命令末尾加 `--execute`。安装器先把 GPT、原 Mu 补丁版 `boot_a` 和 `refind.conf` 保存到 `--work/backup/`，再初始化三块 macOS 分区并读回检查。它验证刷入的 `boot_a` 后，才在选定的 Arch ESP 增加菜单文件和一个 `include`，完成后回到 fastboot。

**第一次执行会清空这三块专用 macOS 分区上的数据。** 现有 GPT、Android 用户数据和 Arch 系统及数据分区保持原样。若还没有预留空间，需先根据实际磁盘布局准备好专用分区。上游 `--layout dual` 会为 Ubuntu 重新分区并清空已有数据。

首次安装时，ESP 里缺少传感器校准包就从这台平板的 `persist` 只读采集并生成本机校准包。采集失败时安装继续，可在后续更新时补齐校准。

## 首次启动验收

1. 安装成功并返回 bootloader fastboot 后，执行 `fastboot -s DEVICE_SERIAL reboot`。确认 rEFInd 出现，现有 Arch 和 Android 入口分别能启动。
2. 在 rEFInd 选择 `macOS (Erhai)`。预期平板热重启一次后进入 macOS。首次登录信息见[常见问题](../../docs/FAQ.md#默认账户和密码是什么)。
3. 从 macOS 普通重启，确认返回 rEFInd。保留原安装包、候选目录和 `--work`，供数据更新及恢复使用。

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

首装中断后，用同一安装包、候选目录和 `--work` 重跑。已通过验证并记录完成的 macOS 分区会跳过初始化。安装器只接受原始或候选的 `boot_a` 摘要。

要撤回首装，先在 bootloader fastboot 确认设备和 A 槽，再使用这次安装备份的 Mu 补丁版启动镜像。

```sh
fastboot -s DEVICE_SERIAL flash boot_a /path/to/private-install/backup/boot_a.img
fastboot -s DEVICE_SERIAL reboot
```

在 Arch 中按原 PARTUUID 找到 Arch ESP，把 `--work/backup/refind.conf` 恢复到 `EFI/BOOT/refind.conf`，再移除本次新增的 `EFI/BOOT/refind-erhai-macos.conf` 和 `EFI/tools/RequestMacOS.efi`。保留备份以供后续恢复。

目前的验证覆盖本地镜像和模拟传输。上述启动和切换仍需 OPD2413 实机验收。
