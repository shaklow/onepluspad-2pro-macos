<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->
# 安装、升级与恢复

[English](INSTALL.en.md)

本页讲第一次安装、换新版本，以及出了问题怎么回来。其他问题见 [FAQ](FAQ.md)。

已经通过 Mu-Silicium 和 rEFInd 启动 Arch Erhai 的设备，用 `tools/build bundle --layout refind` 构建安装包，再用 `tools/install refind` 安装。这套流程使用预留分区，并提供保留数据更新和回退步骤。 [Arch Erhai 安装指南](../boot/refind/README.md)

> [!CAUTION]
> 下方的标准首次安装流程（`--layout macos` 和 `--layout dual`）会重新分区并清空 Android、Linux、macOS 的用户数据。请在电脑上另存个人文件。安装器备份的是分区表和启动分区。

## 准备

**平板**：一加平板 2 Pro，型号 OPD2413，512 GB 版本（内存 12 GB 或 16 GB）；Bootloader 已解锁，当前活动槽是 A。不需要先装 Ubuntu。

**电脑**：

| 用途 | 要求 |
| --- | --- |
| 构建安装包 | x86_64 Linux 电脑，装有 Docker、Python 3.12 以上、Git、GNU patch、dpkg-deb；组装系统卷还要 QEMU 和可访问的 `/dev/kvm`，完整清单见[构建](BUILD.md)。在支持稀疏文件的 Linux 文件系统上留出约 70 GiB；构建时要能访问 Apple 和 GitHub |
| Apple 开发者文件 | Xcode 26.5 的 iPhoneOS SDK、Xcode 26.1 的 macOS SDK 和 Kernel Debug Kit 26.5.2，从 Apple Developer 网站下载，需要登录，放法见[构建的输入](BUILD.md#输入) |
| 安装 | Linux 或 macOS 电脑，Python 3.11 以上、fastboot，有权限访问 USB 串口。可以和构建用同一台 Linux 电脑 |
| 连接 | 一根 USB-C 数据线 |

Linux 电脑先装一次 udev 规则。它让安装器能访问平板的串口，并让 ModemManager 不去碰这个串口；没装或者是旧版时，安装器在启动平板之前就会提示。

```sh
sudo install -m 644 tools/installer/70-onepluspad-2pro-macos-installer.rules /etc/udev/rules.d/
sudo udevadm control --reload
```

**进 fastboot**：安装、升级和恢复都从 bootloader fastboot 开始，不要用 fastbootd。用解锁 Bootloader 时进 fastboot 的方法；已装 Ubuntu 时，也可以在 Ubuntu 里运行 `sudo reboot bootloader`。平板完全没有反应时，长按电源键强制重启。

**构建安装包**：安装包含 Apple 的文件和这台平板的输入，只给这台平板用，不能分发。按[构建的输入](BUILD.md#输入)准备好输入目录，让平板停在 fastboot 并连上电脑，然后运行（只装 macOS 用 `--layout macos`，双系统用 `--layout dual`）：

```sh
tools/build bundle --inputs /path/to/inputs --output /path/to/build --layout macos --serial DEVICE_SERIAL
```

命令中途临时启动平板一次，只读取它的内存表，之后不再碰平板；输入目录里已有内存表时可以省略 `--serial`。安装包在 `/path/to/build/bundle-macos`（或 `bundle-dual`）。在 12 核、32 GB 内存的电脑上，不算下载约 1 小时；输入目录约 40 GB，构建目录约 70 GB。分步命令见[构建](BUILD.md#分步构建开发者)。

**会清空什么、不写什么**：

| 分区 | 安装时 |
| --- | --- |
| Android 的 `userdata`、`metadata` | 擦除；`userdata` 缩到 16 GiB |
| `userdata` 之后的空间 | 重新分成 macOS 的分区，双系统时还有 Linux 的分区 |
| `boot_a` | 换成 macOS 的启动入口；双系统时先放 RAM 安装环境，Linux 装好后再换成共存入口 |
| `init_boot_a`、`vendor_boot_a` | 只在刷回原厂 Android 三件套时写：恢复 Android，或双系统装 Linux 之前 |
| 原厂引导程序和固件（xbl、abl、tz、hyp、aop、devcfg、uefi）、Android 系统分区、B 槽、vbmeta、persist 和校准分区、dtbo、recovery、misc | 安装、升级都不写 |

## 安装

平板停在 bootloader fastboot，连上电脑。先不加 `--erase-android` 只读预览：

```sh
python3 tools/install --serial DEVICE_SERIAL --bundle /path/to/build/bundle-macos \
  --layout macos --work /path/to/private-install
```

预览用 `fastboot boot` 临时运行 RAM 安装环境，从 USB 串口核对机型、project ID、设备身份和分区表，打印新布局和写入命令，然后回到 fastboot，不写盘。串口有多个时加 `--port /dev/ttyACM0`（Linux）或 `/dev/cu.usbmodem…`（macOS）。

确认无误再加上 `--erase-android` 执行。**这是重新分区安装，会清空 Android、Linux 和 macOS 的用户数据。** 写盘之前，安装器把分区表和启动分区备份到 `--work/backup/` 并核对传输完整，见[备份放在哪](#备份放在哪)。原厂 Android 的三个启动分区：已有 Linux 时取自 `erhai-switch` 存档（只读挂载），原厂布局时就是当前的三个分区；启动分区改过、或之前只装过 macOS 时，用 `--android-backup /path/to/original-android` 指定这台平板原厂的 `boot_a.img`、`init_boot_a.img`、`vendor_boot_a.img`，改过的 boot 不能当原厂备份。`--work` 放在项目目录之外，每次安装用新的目录，不覆盖之前的备份。

安装器只接受已知的 512 GB 原厂布局、Linux 双系统布局和兼容的三系统布局，不认识的直接拒绝。`userdata` 之后的空间这样分：

| `--layout` | 分配 | 开机 |
| --- | --- | --- |
| `macos` | ESP 1 GiB、系统卷至少 48 GiB、Data 占其余全部（约 395 GiB） | 直接进 macOS |
| `dual` | Linux 与 macOS 各约 222 GiB：Linux 系统 60 GiB，其余是 Linux 数据；macOS 的 Data 约 173 GiB | 默认进 Ubuntu，可以一次性请求进 macOS |

自动亮度和自动旋转要用这台平板的传感器校准包：安装器在只读的 RAM 环境里读取 `persist` 里的传感器注册表和 SoC 标识，和随仓的原厂传感器配置合成，写进 ESP。读不到时给出警告、继续安装，这时没有自动亮度和自动旋转；以后用同一个安装包[升级](#升级)会再试一次。

### 只装 macOS

```sh
python3 tools/install --serial DEVICE_SERIAL --bundle /path/to/build/bundle-macos \
  --layout macos --work /path/to/private-install --erase-android
```

备份完成后，安装器把 RAM 安装环境写进 `boot_a` 并读回核对，然后改分区表，擦除 `userdata` 和 `metadata`，写入 macOS 的三个分区，最后写直启 macOS 的 `boot_a` 并重启。开机直接进桌面，默认账户见 [FAQ](FAQ.md#默认账户和密码是什么)。

### 双系统

1. 用 `--layout dual` 的安装包装 macOS：

   ```sh
   python3 tools/install --serial DEVICE_SERIAL --bundle /path/to/build/bundle-dual \
     --layout dual --work /path/to/private-install --erase-android
   ```

   安装器建好两套分区、写好 macOS。`boot_a` 里留着 RAM 安装环境，装好 Linux 之前重启都会进它、再回到 fastboot。

2. 装 Linux：按安装器最后打印的命令，先用 fastboot 刷回 `--work/backup/android/` 里的原厂三件套、启动 Android，再依次运行 Linux 项目安装器的 `--phase backup`、`--phase prepare --rootfs …`、`--phase install --erase-linux`。Linux 安装器有自己的前提（root 过的 Android、KernelSU 切换组件、adb 和它的构建环境），按它的安装文档准备；它只装 Linux，不管 macOS。

3. 写共存入口：平板进过一次 Ubuntu 之后，回到 bootloader fastboot，用同一个安装包先预览、再执行。

   ```sh
   python3 tools/install update --serial DEVICE_SERIAL --bundle /path/to/build/bundle-dual \
     --work /path/to/private-coexist
   python3 tools/install update --serial DEVICE_SERIAL --bundle /path/to/build/bundle-dual \
     --work /path/to/private-coexist --execute
   ```

   只有 `boot_a` 正是这个安装包对应的 Ubuntu（内核、命令行、OS 版本、`init_boot_a`、`vendor_boot_a` 都相同）时才写；否则什么都不写，并逐项列出不同之处，比如 Ubuntu 内核已经升级、或者当前是 Android。写入前把 `boot_a` 备份到 `--work/update-backup/<时间>/`，写入后读回核对，然后重启进 Ubuntu。

4. 在平板的 Ubuntu 里更新切换存档、装“重启到 macOS”菜单：把构建用的这份仓库和安装包里的 `boot-dual.img` 拷到平板上，在平板上、仓库的根目录运行

   ```sh
   live=$(sudo sha256sum /dev/disk/by-partlabel/boot_a)
   sudo python3 tools/boot-update-switch-store.py --install /path/to/boot-dual.img \
     --live-boot-sha256 "${live%% *}"
   sudo erhai-switch verify --slot _a
   sudo boot/select/launcher/install
   ```

   前三条把共存入口存进 `erhai-switch` 的 Ubuntu 存档；不更新存档，从 Android 切回 Ubuntu 时会恢复没有 macOS 的旧入口。最后一条在应用菜单里加上“重启到 macOS”：点一下进一次 macOS，之后再重启就回到 Ubuntu。点击会立即重启，请先保存文件。

   装菜单时，Ubuntu 的内核包 `erhai-kernel` 被固定在当前版本（`apt-mark` 显示为 hold），因为它升级时会用普通 Ubuntu 入口覆盖共存入口，之后就进不了 macOS。不要解除固定；要换内核，先基于新内核重新构建共存入口，见[共存入口](../boot/select/README.md#保留-androidubuntu-与-macos-的切换入口)。

## 升级

Arch Erhai 的更新命令还需要已安装的 rEFInd 候选目录和 Arch ESP 的 PARTUUID。 [rEFInd 保留数据更新与回退](../boot/refind/README.md#保留数据更新和回退)

已装好的系统换成新版本，用 `tools/install update`。**它只换启动载荷：不擦 Android，不写系统卷和 Data，不改分区表**，你的文件和设置都留着。

| 内容 | 升级时 |
| --- | --- |
| ESP 上的 `BOOT.BIN` 和 `VERSION` | 换成新版本：内核、驱动和项目自己的组件都在 `BOOT.BIN` 里 |
| `boot_a` | 只在新安装包的启动镜像和平板上的不同时才写 |
| ESP 上的其他固件和校准文件 | 保留 |
| 系统卷（`macos_root`）、Data（你的文件和设置）、Android、分区表 | 不动 |

项目自己的组件（图形插件、Wi‑Fi 和蓝牙服务、相机应用、命令行工具、外设固件）在 `BOOT.BIN` 的只读项目映像里，装在 `/opt/erhai`；`/usr/local/bin` 里的命令和“应用程序”里的应用是指向它的链接，每次启动时自动核对，这些目录照常可写。从更早的版本升级时，旧版本留在这些目录里的项目文件，第一次启动时移到 `/private/var/db/erhai-relocated/`，不会删除。

安装器按已装的 `VERSION` 判断能不能升级，不能就拒绝，什么都不写：

- 新安装包的系统卷和 Data 容量要和已装的一样。安装器核对系统卷的代码身份（全部程序的代码签名哈希）、构建输入（Apple 系统映像、系统卷里的文件和组装脚本）和 Data 长度，不要求镜像逐字节相同，所以重新克隆仓库、换目录重建之后照样能升级。换系统卷或者改 Data 容量要重新安装。
- ESP 上没有可识别的 `VERSION` 时拒绝，不猜兼容性。
- 双系统时，只在 `boot_a` 是这个安装包里 Ubuntu 内核的共存入口时才更新它。Ubuntu 的内核升级过、或者当前切到了 Android，就停下；先切回 Ubuntu，或者换用按当前内核构建的安装包。

按[准备](#准备)构建新版本的安装包，布局和已装的一致；平板进 fastboot，先预览、再执行：

```sh
python3 tools/install update --serial DEVICE_SERIAL --bundle /path/to/new-bundle \
  --work /path/to/private-update
python3 tools/install update --serial DEVICE_SERIAL --bundle /path/to/new-bundle \
  --work /path/to/private-update --execute
```

两条命令都先显示已装的版本和新版本，包括项目映像的标识 `project_sha256`。执行时先把旧的 `BOOT.BIN`、`VERSION` 和要替换的 `boot_a` 备份到 `--work/update-backup/<时间>/`（每次升级一个目录，同一个 `--work` 可以反复使用），在 ESP 上先写 `.NEW` 文件、同步再改名；ESP 上没有传感器校准包时补写。完成后平板自动重启进新版本。旧写法 `--erase-android` 在这里和 `--execute` 等效。

**回退**：保留旧的安装包和 `--work/update-backup/` 里的备份。新版本有问题时，用旧安装包再运行一次 `update`，换回旧的 `BOOT.BIN`。

## 恢复

Arch Erhai 的首装恢复使用 `--work/backup/` 里的原 Mu 补丁版 `boot_a.img` 和 `refind.conf`。 [rEFInd 中断和回退](../boot/refind/README.md#中断和回退)

几乎所有恢复都要用安装时存在电脑上的备份。先看平板停在哪，再按对应的一节做。

### 备份放在哪

安装和升级时，安装器把备份存在电脑上 `--work` 指定的目录里：

| 位置 | 内容 | 什么时候用 |
| --- | --- | --- |
| `backup/gpt.bin`、`backup/table.txt`、`backup/backup.json` | 安装前的分区表和它的记录 | 恢复 Android 时还原分区表 |
| `backup/current/` | 安装前 A 槽的 `boot_a.img`、`init_boot_a.img`、`vendor_boot_a.img` | 分区表还没改时回到原来的系统 |
| `backup/android/` | 原厂 Android 的这三个启动分区 | 恢复 Android；双系统装 Linux 之前启动 Android |
| `install-state.json` | 安装做到了哪一步 | 安装中断后续跑 |
| `update-backup/<时间>/` | 每次升级前的 `BOOT.BIN`、`VERSION`，以及被替换的 `boot_a` | 升级以后出问题时对照、回退 |

要保留每次安装和升级的整个 `--work` 目录，以及对应的安装包（恢复时要用里面的 RAM 安装环境 `installer.img`）。这些备份是恢复 Android 的唯一依据，只有分区表和启动分区，**不含你的文件**。B 槽不是回退方案。

### 平板开不了机

macOS 的启动守卫在开机 180 秒时检查桌面是否已经启动，没有就重启平板：双系统时回到 Ubuntu；只装 macOS 时会再次启动 macOS，连续进不了桌面就[进 fastboot](#准备)，然后：

- **刚升级完出的问题**：用旧安装包运行一次 `update`，见[升级](#升级)的回退。
- **先看看平板现在的状态**：下面的命令只读，启动 RAM 安装环境核对机型、打印当前分区表，然后回到 fastboot，不写盘。

  ```sh
  python3 tools/install inspect --serial DEVICE_SERIAL \
    --installer-image /path/to/bundle/installer.img
  ```

- **回到原厂 Android**：见[恢复 Android](#恢复-android)。会清空数据。
- **重新安装**：按[安装](#安装)重来一遍，用新的 `--work`。会清空数据。

### 安装中途停下

安装器出错就停下，不重试写盘。平板停在下面几种状态之一：

| 进行到哪一步 | 平板停在哪 | 怎么回来 |
| --- | --- | --- |
| 只读预览，或者写盘之前 | RAM 安装环境；会话结束，或主机 900 秒没有发来命令后，回到 fastboot | 什么都没改。`fastboot reboot` 回到原来的系统 |
| `boot_a` 已换成 RAM 安装环境，分区表还没改 | 每次重启都进 RAM 安装环境，之后回到 fastboot | 刷回备份的 `boot_a`，回到原来的系统（命令见下） |
| 分区表已改好，擦除或刷写没做完 | 同上 | 用同一个安装包和同一个 `--work` 运行 `resume`（见下） |
| 分区表没写完整 | 同上 | `resume` 会拒绝。当前分区表仍能通过检查时，按[恢复 Android](#恢复-android) 还原保存的分区表；否则不要再写任何分区，保留整个 `--work` 目录，提 Issue 并附上安装器的完整输出 |
| 双系统：macOS 已写好，Linux 还没装 | 同上 | 按[双系统](#双系统)第 2 步装好 Linux |

不确定分区表有没有改，先运行上一节的 `inspect`。分区表还没改时，刷回备份的 `boot_a`：

```sh
fastboot -s DEVICE_SERIAL flash boot_a /path/to/private-install/backup/current/boot_a.img
fastboot -s DEVICE_SERIAL reboot
```

分区表已改好时，从 fastboot 续跑（不加 `--erase-android` 只读核对）：

```sh
python3 tools/install resume --serial DEVICE_SERIAL --bundle /path/to/bundle \
  --work /path/to/private-install --erase-android
```

`resume` 要求平板上分区表的几何、类型、名字、唯一 GUID 和属性都与保存的计划相同；不再改表、不覆盖备份，只做还没记录完成的擦除和刷写。一步做完、主机还没记下时中断，这一步会重做，所以 `resume` 只用于首次安装、还没投入使用的分区，不能续跑已经日用的数据卷。双系统续跑完同样不写共存入口。

改分区表之前，安装器把旧的 `boot_a` 完整备份，换成带 AVB 尾部、填满整个分区的 RAM 安装环境，整分区读回核对后才改表，所以之后任何复位都只进只读的 RAM 安装环境，不会在已改的分区上启动旧系统。**不要自己擦除 `boot_a`**：这台平板的 ABL 在 `boot_a` 缺 AVB 尾部时拒绝 `fastboot boot`（`Load Error`），安装就没法继续。只要主机还在发命令，传输再慢 RAM 会话也不会中途结束。

### 恢复 Android

把平板恢复成安装前的分区表和原厂 Android。**会擦除 `userdata` 和 `metadata`。** 平板在 fastboot 时，先去掉 `--erase-android` 查看恢复计划，再执行：

```sh
python3 tools/install restore-android --serial DEVICE_SERIAL \
  --installer-image /path/to/installer.img --backup /path/to/private-install/backup \
  --erase-android
```

安装器核对备份所属的设备、磁盘和保留分区，把 RAM 安装环境写进 `boot_a`、临时启动它恢复保存的分区表，再用 fastboot 擦除 `userdata` 和 `metadata`、刷回原厂 A 槽三件套（`boot_a` 最后写），然后启动 Android。恢复的是**安装前保存的分区表**：备份来自双系统或三系统时，那些分区仍会存在。已擦掉的 Android 文件和之前的 Linux、macOS 文件系统都找不回来。启动后重新完成 Android 设置；Bootloader 保持解锁，电脑上的备份继续留着。

### 双系统时回 Ubuntu

- **从 macOS 回 Ubuntu**：正常重启就行。共存入口默认进 Ubuntu，“重启到 macOS”只管下一次启动。macOS 起不来时，启动守卫也会把平板重启回 Ubuntu。
- **Ubuntu 里进不了 macOS 了**：内核包 `erhai-kernel` 升级换掉了共存入口，见[双系统](#双系统)第 4 步的内核固定。
- **从 Android 回 Ubuntu**：用 Linux 项目的 `erhai-switch to-ubuntu`。切换存档没按[双系统](#双系统)第 4 步更新过时，切回来的是没有 macOS 的旧入口。
