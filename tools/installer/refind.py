# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Install and update macOS alongside the existing Arch rEFInd setup."""
from contextlib import contextmanager
from dataclasses import asdict
import fcntl
import hashlib
import json
from pathlib import Path
import re
import runpy
import tempfile
import uuid

from layout import ANDROID, CFG, EFI, GIB, LINUX, REPO, SECTOR, TYPES, need, overlay_capacity_mib, parse, validate_disk
from main import Installer, digest, save_json
import sensors
from sparse import empty_overlay, encode, overlay_header_block
from transport import quote

MACOS = ('macos_esp', 'macos_root', 'macos_data')
MOUNT = '/run/refind-install'
CONFIG = 'EFI/BOOT/refind.conf'
MENU = 'EFI/BOOT/refind-erhai-macos.conf'
LOADER = 'EFI/tools/RequestMacOS.efi'
ANDROID_EFI = 'EFI/android/AndroidBootPkg.efi'
FALLBACK = 'EFI/BOOT/BOOTAA64.EFI'
INCLUDE = b'include refind-erhai-macos.conf'
PART_BOOT = '/dev/disk/by-partlabel/boot_a'


def validate_refind(table, esp_partuuid):
    validate_disk(table)
    data = table.part('userdata')
    need(data.number == 15 and data.first == CFG['userdata_first_lba'] and data.kind in (ANDROID, LINUX),
         'Unrecognized Arch/Android userdata')
    need(table.part('linux').kind == LINUX, 'Expected the existing Arch linux partition')
    esp = table.part('esp')
    need(esp_partuuid.int and uuid.UUID(esp.guid) == esp_partuuid and esp.kind == EFI,
         'The EFI partition named esp must match --refind-esp-partuuid')
    guids = [uuid.UUID(part.guid) for part in table.parts]
    need(all(g.int for g in guids) and len(set(guids)) == len(guids), 'Duplicate or zero partition GUID')
    for name in MACOS:
        part = table.part(name)
        need(part.number > data.number and part.kind == TYPES[name], f'Unexpected GPT identity for {name}')
    need(table.part('macos_esp').size == GIB, 'Expected a 1 GiB macos_esp partition')
    return 'refind'


def add_include(config):
    need(b'\0' not in config and re.search(rb'(?im)^\s*include\s+[^\r\n]*refind-erhai-macos\.conf', config) is None,
         'Unexpected rEFInd config or an existing macOS include')
    newline = b'\r\n' if b'\r\n' in config else b'\n'
    return config + (b'' if config.endswith(b'\n') else newline) + newline + INCLUDE + newline


def device(part):
    return CFG['disk'] + str(part.number)


class RefindInstaller(Installer):
    def validate_layout(self, table):
        return validate_refind(table, self.args.refind_esp_partuuid)

    def prepare(self, update=False):
        build = runpy.run_path(str(REPO / 'tools/boot-build-refind.py'))
        candidate = self.args.refind_candidate.resolve()
        self.report = json.loads((candidate / 'refind-boot.json').read_text())
        self.image = candidate / 'boot-refind.img'
        self.assets = {name: candidate / 'esp' / name for name in (MENU, LOADER)}
        self.android_sha = build['PIN']['android_efi_sha256']
        need(self.report['android_efi_sha256'] == self.android_sha, 'Unexpected Android EFI input')
        need(self.image.stat().st_size == build['LIMIT'] and digest(self.image) == self.report['boot_sha256'],
             'Candidate boot image does not match its build report')
        need(self.assets[MENU].read_bytes() == build['MENU'].encode() and
             digest(self.assets[LOADER]) == self.report['request_efi_sha256'], 'Candidate menu or EFI differs')
        self.validate_bundle()
        need(self.manifest['layout'] == 'refind', 'Use a bundle built with --layout refind')
        self.verify_files(['boot_macos', 'payload', 'version'])
        shim = build['FORMAT']['macos_shim'](self.file('boot_macos'))
        if update:
            need(build['sha'](shim) == self.report['macos_loader_sha256'],
                 'The new macOS loader differs from the installed rEFInd candidate; an ESP-only update is incompatible')
        else:
            need(build['sha'](shim) == self.report['macos_loader_sha256'],
                 'The rEFInd candidate and the bundle need the same macOS build')
        if self.apply:
            need(not self.work.is_relative_to(REPO), 'Keep the backup outside the repository')
            self.verify_files(['installer'] if update else ['root', 'esp', 'installer'])

    def sensor_retry_command(self):
        return super().sensor_retry_command() + [
            '--refind-candidate', str(self.args.refind_candidate),
            '--refind-esp-partuuid', str(self.args.refind_esp_partuuid),
        ]

    def remote_digest(self, path):
        return self.channel.run('sha256sum ' + quote(path)).split()[0]

    @contextmanager
    def mounted(self, partition, writable=False, mount_point=MOUNT):
        self.channel.run('mkdir -p ' + mount_point)
        if writable:
            need(partition in (device(self.table.part('esp')), device(self.table.part('macos_esp'))),
                 'Unexpected writable ESP')
            disk = CFG['disk']
            self.channel.run(f'test "$(blockdev --getro {disk})" = 1')
            for part in self.table.parts:
                if device(part) != partition:
                    self.channel.run(f'blockdev --setro {device(part)}')
            self.channel.run(f'blockdev --setrw {disk}')
        try:
            self.channel.run(f'mount -t vfat -o {"rw" if writable else "ro"} {partition} {mount_point}')
            try:
                yield
            finally:
                self.channel.run('umount ' + mount_point)
        finally:
            if writable:
                self.channel.run(f'blockdev --setro {disk}')

    def mounted_macos_esp(self, esp, writable=False):
        need(esp == device(self.table.part('macos_esp')), 'Expected the verified macOS ESP')
        return self.mounted(esp, writable=writable, mount_point='/run/esp')

    def read_menu(self, temp, backup=None):
        with self.mounted(device(self.table.part('esp'))):
            need(self.remote_digest(f'{MOUNT}/{ANDROID_EFI}') == self.android_sha, 'Android EFI differs from the pin')
            self.channel.run(f'test -s {MOUNT}/{FALLBACK}')
            config = temp / 'live-refind.conf'
            config.unlink(missing_ok=True)
            self.channel.download(f'{MOUNT}/{CONFIG}', config)
            current = config.read_bytes()
            merged = add_include(current if backup is None else backup)
            if backup is not None:
                need(current in (backup, merged), 'rEFInd configuration changed since backup')
            complete = current == merged
            for name, asset in self.assets.items():
                path = f'{MOUNT}/{name}'
                expected = 'absent' if backup is None else digest(asset)
                actual = self.channel.run(f'if test -e {path}; then sha256sum {path}; else echo absent; fi').split()[0]
                need(actual in ('absent', expected), f'Existing rEFInd file conflicts: {name}')
                complete = complete and actual != 'absent'
        return current, complete

    def check_macos_partitions(self, table):
        for name in MACOS:
            part = table.part(name)
            self.channel.run(f'test {device(part)} -ef /dev/disk/by-partlabel/{name}')
        need(self.manifest['root_bytes'] <= table.part('macos_root').size, 'The system image does not fit macos_root')
        capacity = overlay_capacity_mib(table.part('macos_data').size)
        need(self.manifest['data_bytes'] == capacity * 1024 ** 2,
             f'Rebuild the bundle for the live macos_data capacity ({capacity} MiB for Data)')

    def update_boot_role(self, info):
        need(info['boot_a']['bytes'] == self.image.stat().st_size and
             info['boot_a']['sha256'] == self.report['boot_sha256'],
             'The current boot_a is not the installed rEFInd candidate')
        return None

    def update(self):
        self.check_macos_partitions(self.table)
        super().update()

    def complete_sensor_setup(self):
        esp = device(self.table.part('macos_esp'))
        with self.mounted_macos_esp(esp):
            has_pack = self.channel.run(f'if [ -f /run/esp/{sensors.PACK} ]; then echo present; fi') == 'present'
        if not has_pack:
            pack = self.sensor_pack()
            if pack:
                self.install_pack(pack, esp)

    def flash_parts(self, images, table):
        # Leave the RAM environment with every filesystem unmounted. Check all sizes before any flash.
        self.channel.reboot_bootloader()
        need(self.fb.variable('current-slot') == 'a' and self.fb.variable('is-userspace') == 'no',
             'Expected bootloader fastboot on slot A')
        for name in images:
            size = self.image.stat().st_size if name == 'boot_a' else table.part(name).size
            need(int(self.fb.variable('partition-size:' + name), 16) == size, f'Fastboot size differs for {name}')
        for name, image in images.items():
            self.fb.flash(name, image)
        self.reconnect()
        need(self.table == table, 'The GPT changed during installation')

    def verify_macos(self, initialized=False):
        with self.mounted(device(self.table.part('macos_esp'))):
            for role, name in (('payload', 'BOOT.BIN'), ('version', 'VERSION')):
                path = f'{MOUNT}/EFI/DARWIN/{name}'
                need(self.remote_digest(path) == self.manifest['files'][role]['sha256'], f'Written {role} differs')
            self.channel.run(f'test ! -e {MOUNT}/{FALLBACK}')
        root = device(self.table.part('macos_root'))
        result = self.channel.run(f'head -c {self.manifest["root_bytes"]} {root} | sha256sum', timeout=840)
        need(result.split()[0] == self.manifest['root_sha256'], 'Written macOS system volume differs')
        if initialized:
            part = self.table.part('macos_data')
            header = overlay_header_block(part.size, self.manifest['data_bytes'])
            result = self.channel.run(f'dd if={device(part)} bs={SECTOR} skip={header} count=1 2>/dev/null | sha256sum')
            need(result.split()[0] == hashlib.sha256(bytes(SECTOR)).hexdigest(), 'macOS Data header was not cleared')

    def publish_menu(self, temp, config):
        merged = temp / 'refind.conf'
        merged.write_bytes(add_include(config))
        assets = {**self.assets, CONFIG: merged}
        for index, (name, asset) in enumerate(assets.items()):
            remote = f'/run/refind-file-{index}'
            self.channel.upload(asset, remote)
            need(self.remote_digest(remote) == digest(asset), f'rEFInd file transfer differs: {name}')
        with self.mounted(device(self.table.part('esp')), writable=True):
            self.channel.run(f'mkdir -p {MOUNT}/EFI/tools')
            for index, (name, asset) in enumerate(assets.items()):
                path = f'{MOUNT}/{name}'
                self.channel.run(f'cp /run/refind-file-{index} {path}.erhai-new && sync && '
                                 f'mv -f {path}.erhai-new {path} && sync')
                need(self.remote_digest(path) == digest(asset), f'rEFInd file readback differs: {name}')

    def refind(self):
        self.check_macos_partitions(self.table)
        self.check_memory()
        need(self.boot_info()['boot_a']['bytes'] == self.image.stat().st_size, 'Candidate must fill boot_a')
        if not self.apply:
            with tempfile.TemporaryDirectory() as directory:
                base = self.work / 'backup/refind.conf'
                self.read_menu(Path(directory), base.read_bytes() if base.is_file() else None)
            need(self.remote_digest(PART_BOOT) in (self.report['base_boot_sha256'], self.report['boot_sha256']),
                 'The current boot_a is neither the source Mu image nor this candidate')
            print('Read-only plan. --execute initializes the three macOS volumes, replaces boot_a, '
                  'and adds the macOS menu to the selected rEFInd ESP. macOS Data will be reset on initial install.')
            return
        self.work.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.work / '.lock').open('a') as lock, tempfile.TemporaryDirectory(dir=self.work) as directory:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.apply_refind(Path(directory))
        self.channel.reboot_bootloader()
        need(self.fb.variable('current-slot') == 'a', 'Expected to return to slot-A fastboot')
        print('macOS and the rEFInd entry are installed. Backups: ' + str(self.work / 'backup'))

    def apply_refind(self, temp):
        table = self.table
        backup = self.work / 'backup'
        state = dict(serial=self.args.serial, table=asdict(table), candidate=self.report,
                     manifest_sha256=digest(self.bundle / 'install.json'))
        current = self.remote_digest(PART_BOOT)
        original, candidate = (self.report[key] for key in ('base_boot_sha256', 'boot_sha256'))
        need(current in (original, candidate), 'Unexpected boot_a; keep the backup and stop')
        if backup.exists():
            need(json.loads((backup / 'state.json').read_text()) == state, 'This work directory is for another install')
            config = (backup / 'refind.conf').read_bytes()
            need(digest(backup / 'boot_a.img') == original, 'The saved boot_a differs from the source')
            self.read_menu(temp, config)
        else:
            need(current == original, 'The candidate is already installed; use the original --work directory')
            config, _ = self.read_menu(temp)
            staged = temp / 'backup'
            staged.mkdir()
            self.channel.run('sgdisk --backup=/run/refind-gpt.bin ' + CFG['disk'])
            self.channel.download('/run/refind-gpt.bin', staged / 'gpt.bin')
            self.channel.download(PART_BOOT, staged / 'boot_a.img')
            need(digest(staged / 'gpt.bin') == self.remote_digest('/run/refind-gpt.bin') and
                 digest(staged / 'boot_a.img') == original, 'Backup transfer differs')
            (staged / 'refind.conf').write_bytes(config)
            save_json(staged / 'state.json', state)
            staged.rename(backup)
        ready = self.work / 'macos-volumes-ready.json'
        if ready.exists():
            need(json.loads(ready.read_text()) == state, 'The macOS volume record belongs to another install')
            if current == original:
                self.verify_macos()
        else:
            need(current == original, 'The boot candidate is present without a completed macOS volume record')
            esp, data = temp / 'esp.sparse', temp / 'data.sparse'
            encode(self.file('esp'), esp, first_lba=table.part('macos_esp').first)
            empty_overlay(data, table.part('macos_data').size, self.manifest['data_bytes'])
            need(parse(self.channel.run('installer-device inspect')) == table, 'The GPT changed since planning')
            self.flash_parts(dict(macos_esp=esp, macos_root=self.file('root'), macos_data=data), table)
            self.verify_macos(initialized=True)
            save_json(ready, state)
        if current == original:
            self.complete_sensor_setup()
            self.flash_parts({'boot_a': self.image}, table)
        need(self.remote_digest(PART_BOOT) == candidate, 'Written boot_a differs; use the saved backup')
        _, complete = self.read_menu(temp, config)
        if not complete:
            self.publish_menu(temp, config)
