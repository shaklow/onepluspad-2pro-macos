# SPDX-License-Identifier: GPL-2.0-only
# Copyright (c) 2026 yzddmr6
# Origin: https://github.com/yzddmr6/onepluspad-2pro-mainline
# 0d1d32e870c94e5aff06f5b5b01aa5f3372ceaaf, tools/install.py (adapted workflow).
"""Standalone host installation, upgrade and recovery transactions."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import shutil
import sys
import tarfile
import tempfile
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, replace

from layout import CFG, GIB, SECTOR, TYPES, Partition, Table, commands, need, parse, plan, show, validate
import sensors
from sparse import encode, empty_overlay, logical_size
from transport import Fastboot, Serial, preflight, quote

TRIPLET = ('boot_a', 'init_boot_a', 'vendor_boot_a')
MEMORY_RULES = Path(__file__).resolve().parents[1] / 'erhai-memory.py'


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def save_json(path, obj):
    with Path(path).open('x') as stream:
        json.dump(obj, stream, indent=2)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())


def memory_identity(record):
    """SHA-256 of the RAM layout that tools/erhai-memory.py derives from a memory map (the record its extract()
    returns for a live device tree, or the erhai-memory.json saved from one): the DDR banks, the main range, the
    holes in it and the low runs outside it, which a build compiles into its firmware and device tree."""
    layout = runpy.run_path(str(MEMORY_RULES))['physical_layout'](record['banks'], record['granted'], record['reserved'])
    fields = {name: layout[name] for name in ('banks', 'main', 'excluded', 'outside')}
    return hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def linux_half(data):
    """Everything in a combined v2 boot image except the macOS half, item by item: OS version, command line,
    the Linux part of the kernel field (up to the selector its first branch targets, without the image-size
    field), ramdisk and DTB. None when the image is not a combined image."""
    u32 = lambda at: int.from_bytes(data[at:at + 4], 'little')
    if data[:8] != b'ANDROID!' or u32(40) != 2 or u32(36) != 4096:
        return None
    page = 4096
    up = lambda n: -(-n // page) * page
    kernel, ramdisk, dtb = u32(8), u32(16), u32(1648)
    code1 = u32(page + 4)
    if code1 & 0xFC000000 != 0x14000000:
        return None
    selector = (code1 & 0x03FFFFFF) * 4 + 4
    if not 64 <= selector < kernel:
        return None
    k = data[page:page + selector]
    r = page + up(kernel)
    d = r + up(ramdisk)
    sha = lambda part: hashlib.sha256(part).hexdigest()
    return {'OS version': u32(44), 'command line': sha(data[64:576]), 'kernel': sha(k[:16] + k[24:]),
            'ramdisk': sha(data[r:r + ramdisk]), 'DTB': sha(data[d:d + dtb])}


def plain_boot(data):
    """Kernel, command line and OS version of an Android v4 boot image, the form of the plain Ubuntu boot_a
    (its ramdisks are in init_boot_a and vendor_boot_a, the DTB in vendor_boot_a). None for other images."""
    u32 = lambda at: int.from_bytes(data[at:at + 4], 'little')
    if data[:8] != b'ANDROID!' or u32(40) != 4:
        return None
    kernel = data[4096:4096 + u32(8)]
    release = re.search(rb'Linux version (\S+)', kernel)
    return dict(kernel=hashlib.sha256(kernel).hexdigest(), cmdline=data[44:1580].partition(b'\0')[0].decode(errors='replace'),
                os_version=u32(16), release=release[1].decode(errors='replace') if release else 'an unidentified kernel')


class Installer:
    def __init__(self, args, fastboot=None, serial=None):
        self.args = args
        self.fb = fastboot or Fastboot(args.serial, args.fastboot)
        self.channel = serial
        self.work = args.work.resolve()
        self.bundle = args.bundle.resolve() if args.bundle else None
        self.manifest = json.loads((self.bundle / 'install.json').read_text()) if self.bundle else None
        # update writes only boot_a and the ESP: --execute; --erase-android remains its alias.
        self.apply = args.erase_android or args.execute
        self.verified = set()

    def file(self, role):
        entry = self.manifest['files'][role]
        path = self.bundle / entry['name']
        need(path.is_file(), f'Missing {role}: {path}')
        need(path.stat().st_size == entry['bytes'], f'{role} file size differs')
        return path

    def verify_files(self, roles):
        for role in roles:
            if role not in self.verified:
                need(digest(self.file(role)) == self.manifest['files'][role]['sha256'], f'{role} digest differs')
                self.verified.add(role)

    def connect(self):
        need(self.fb.variable('current-slot') == 'a', 'Only active slot A is supported')
        need(self.fb.variable('is-userspace') == 'no', 'Use bootloader fastboot, not fastbootd')
        need(self.fb.variable('unlocked').lower() in ('yes', 'true'), 'Unlock the tablet before installation')
        if not self.args.installer_image:
            self.verify_files(['installer'])
        image = self.args.installer_image or self.file('installer')
        if self.channel is None:
            preflight()
        self.fb.run('boot', image)
        if self.channel is None:
            self.channel = Serial(self.args.port)
        raw = self.channel.run('installer-device inspect')
        model = re.search(r'^MODEL=(.*)$', raw, re.M)
        cmdline = re.search(r'^CMDLINE=(.*)$', raw, re.M)
        need(model and (model[1] == 'OnePlus Pad 2 Pro' or ',erhai-' in model[1]), 'Wrong tablet model')
        need(cmdline is not None, 'Missing bootloader identity')
        words = cmdline[1].split()
        need('oplusboot.prjname=' + CFG['project_id'] in words, 'Wrong board project ID')
        need(any(s in words for s in ('oplusboot.serialno=' + self.args.serial, 'androidboot.serialno=' + self.args.serial)),
             'Serial port belongs to a different tablet')
        need('rdinit=/init' in words and 'erhai.installer=1' in words, 'Not running the RAM installer')
        mounts = raw.partition('\nMOUNTS\n')[2]
        need(not re.search(r'^/dev/(?:sd|disk/)', mounts, re.M), 'A storage filesystem is already mounted')
        self.raw = raw
        self.table = parse(raw)
        self.existing = self.validate_layout(self.table)
        show(self.table)

    def validate_layout(self, table):
        return validate(table)

    def inspect(self):
        if self.args.memory_output:
            save_json(self.args.memory_output, self.live_memory())
            print('Saved board memory grant: ' + str(self.args.memory_output))

    def live_memory(self):
        """This tablet's memory map, extracted from its live device tree."""
        with tempfile.TemporaryDirectory() as temporary:
            fdt = Path(temporary) / 'live.dtb'
            self.channel.download('/sys/firmware/fdt', fdt)
            return runpy.run_path(str(MEMORY_RULES))['extract'](fdt)

    def check_memory(self):
        """The bundle's firmware and device tree carry the memory map it was built with; on a tablet with another
        map (12 GB and 16 GB models, or a map copied from someone else's inputs) macOS would fail at the first
        start after the disk was erased. Read-only, before anything is written."""
        expected = self.manifest.get('memory_sha256')
        need(expected, 'This bundle does not record the memory map it was built for; rebuild it')
        need(memory_identity(self.live_memory()) == expected,
             'This bundle was built for a different memory map than this tablet\'s (memory_sha256); nothing was '
             'written. Remove erhai-memory.json from the build\'s inputs directory and build the bundle again with '
             '--serial, which reads this tablet\'s map')

    def preview(self, command):
        print('PLAN ' + command, flush=True)

    def boot_info(self):
        text = self.channel.run('installer-device boot-info')
        result = {}
        for name in TRIPLET:
            size = re.search(r'^' + name + r' (\d+)$', text, re.M)
            sha = re.search(r'^([a-f0-9]{64})\s+/dev/disk/by-partlabel/' + name + r'$', text, re.M)
            need(size and sha, f'Missing full-partition identity for {name}')
            result[name] = {'bytes': int(size[1]), 'sha256': sha[1]}
        return result

    def backup(self, info):
        # New directory only: failed runs never overwrite a known recovery set.
        backup = self.work / 'backup'
        need(not backup.exists(), 'Backup already exists; choose a new --work directory and retain the old backup')
        backup.mkdir(parents=True)
        self.channel.run('sgdisk --backup=/run/gpt.bin ' + CFG['disk'])
        self.channel.download('/run/gpt.bin', backup / 'gpt.bin')
        need(digest(backup / 'gpt.bin') == self.channel.run('sha256sum /run/gpt.bin').split()[0],
             'GPT backup transfer mismatch; refusing writes')
        (backup / 'table.txt').write_text(self.raw)
        current = backup / 'current'
        current.mkdir()
        for name in TRIPLET:
            path = current / (name + '.img')
            self.channel.download('/dev/disk/by-partlabel/' + name, path)
            need(path.stat().st_size == info[name]['bytes'] and digest(path) == info[name]['sha256'],
                 f'Incomplete {name} backup; refusing writes')
        android = backup / 'android'
        android.mkdir()
        android_info = {}
        if self.args.android_backup:
            source = 'host-archive'
            for name in TRIPLET:
                original = self.args.android_backup / (name + '.img')
                need(original.is_file() and original.stat().st_size == info[name]['bytes'],
                     f'Supply a full original {name}.img in --android-backup')
                shutil.copyfile(original, android / original.name)
        elif self.existing == 'stock':
            # A stock GPT alone does not prove a stock boot. Refuse the known
            # mainline marker; an explicitly supplied archive covers custom boot.
            with (current / 'boot_a.img').open('rb') as stream:
                head = stream.read(4096)
            # An earlier run parks the RAM installer in boot_a before it changes the table; if it stopped in between,
            # the table is still stock and boot_a is not Android's.
            need(b'erhai.installer=1' not in head,
                 'boot_a holds the RAM installer that an earlier installation put there before it stopped; it is not '
                 'the original Android boot. Run again with that installation\'s Android backup, '
                 '--android-backup EARLIER_WORK/backup/android, or first flash EARLIER_WORK/backup/current/boot_a.img '
                 'to boot_a')
            need(b'erhai.boot=mainline' not in head, 'Current boot is Linux; supply --android-backup')
            source = 'current-stock-layout'
            for name in TRIPLET:
                os.link(current / (name + '.img'), android / (name + '.img'))
        elif any(p.name == 'linux_rootfs' for p in self.table.parts):
            source = 'erhai-switch-android-archive'
            self.channel.run('installer-device android-archive')
            try:
                for name in TRIPLET:
                    remote = '/run/linux/var/lib/erhai/switch/android/' + name.removesuffix('_a') + '.img'
                    path = android / (name + '.img')
                    self.channel.download(remote, path)
                    expected = self.channel.run('sha256sum ' + quote(remote)).split()[0]
                    need(path.stat().st_size == info[name]['bytes'] and digest(path) == expected,
                         f'Incomplete original {name} backup')
            finally:
                self.channel.run('umount /run/linux')
        else:
            raise ValueError('Reinstallation needs the original --android-backup triplet')
        for name in TRIPLET:
            path = android / (name + '.img')
            android_info[name] = {'bytes': path.stat().st_size, 'sha256': digest(path)}
        save_json(backup / 'backup.json', dict(serial=self.args.serial, disk_guid=self.table.guid,
                  table_sha256=digest(backup / 'table.txt'), gpt_sha256=digest(backup / 'gpt.bin'),
                  current=info, android=android_info, android_source=source))
        return backup

    def validate_bundle(self):
        need(self.manifest and self.manifest.get('format') == 1, 'Expected installer bundle format 1')
        need(self.manifest['data_bytes'] > 0, 'Invalid logical Data size')
        need(logical_size(self.file('root')) == self.manifest['root_bytes'], 'Root logical size differs')
        need(self.file('esp').stat().st_size == GIB, 'Expected a 1 GiB ESP')

    def install(self):
        self.validate_bundle()
        self.check_memory()
        need(self.manifest.get('layout', self.args.layout) == self.args.layout,
             'Bundle was built for a different layout')
        new = plan(self.table, self.args.layout, self.manifest['root_bytes'], self.manifest['data_bytes'])
        print('Proposed layout (all Android, Linux and macOS user data will be lost):')
        show(new)
        new.parts = [replace(p, guid=str(uuid.uuid4()).upper()) if not p.guid else p for p in new.parts]
        cmd = commands(self.table, new)
        boot_role = 'boot_' + self.args.layout
        self.file(boot_role)
        if self.args.layout == 'dual':
            self.linux_next()
        self.preview('installer-device boot-info')
        self.preview_sensor_read()
        self.preview('sgdisk --backup=/run/gpt.bin ' + CFG['disk'])
        self.preview('download /run/gpt.bin -> ' + str(self.work / 'backup/gpt.bin'))
        self.preview('sha256sum /run/gpt.bin')
        for name in TRIPLET:
            self.preview('download /dev/disk/by-partlabel/' + name + ' -> ' +
                         str(self.work / 'backup/current' / (name + '.img')))
        if self.args.android_backup:
            self.preview('copy original host Android triplet -> ' + str(self.work / 'backup/android'))
        elif self.existing == 'stock':
            self.preview('retain current stock triplet -> ' + str(self.work / 'backup/android'))
        elif any(p.name == 'linux_rootfs' for p in self.table.parts):
            self.preview('installer-device android-archive')
            for name in TRIPLET:
                remote = '/run/linux/var/lib/erhai/switch/android/' + name.removesuffix('_a') + '.img'
                self.preview('download ' + remote + ' -> ' + str(self.work / 'backup/android' / (name + '.img')))
                self.preview('sha256sum ' + remote)
            self.preview('umount /run/linux')
        self.preview('sync; reboot-bootloader; fastboot flash boot_a installer.img; fastboot boot installer.img; '
                     'sha256sum /dev/disk/by-partlabel/boot_a')
        self.preview('installer-device inspect')
        self.preview('blockdev --setrw ' + CFG['disk'])
        self.preview(shlex.join(cmd))
        self.preview('sgdisk --verify ' + CFG['disk'])
        self.preview('installer-device inspect')
        self.preview('sync; reboot-bootloader')
        for part in new.parts[14:]:
            self.preview(shlex.join([*self.fb.base, 'getvar', 'partition-size:' + part.name]))
        for name in ('userdata', 'metadata'):
            self.preview(shlex.join([*self.fb.base, 'erase', name]))
        for name, file in [('macos_esp', self.work / 'esp.sparse'), ('macos_root', self.file('root')),
                           ('macos_data', self.work / 'data-init.sparse')]:
            self.preview(shlex.join([*self.fb.base, '-S', '256M', 'flash', name, str(file)]))
        self.preview_sensor_write(new)
        if self.args.layout == 'macos':
            self.preview(shlex.join([*self.fb.base, '-S', '256M', 'flash', 'boot_a', str(self.file(boot_role))]))
        if not self.apply:
            print('Read-only plan. Add --erase-android to execute this destructive installation.')
            return
        self.verify_files(['root', 'esp', boot_role])
        live_sizes = self.boot_info()
        need(self.file(boot_role).stat().st_size == live_sizes['boot_a']['bytes'],
             'Sealed boot image must fill the boot_a partition')
        self.work.mkdir(parents=True, exist_ok=True)
        # Prepare host images before touching the GPT or erasing any partition.
        encode(self.file('esp'), self.work / 'esp.sparse', first_lba=new.part('macos_esp').first)
        empty_overlay(self.work / 'data-init.sparse', new.part('macos_data').size, self.manifest['data_bytes'])
        # Read-only, before any write. Without a pack the installation goes on; only the sensors stay off.
        self.sensor_pack()
        self.backup(live_sizes)
        self.state = dict(serial=self.args.serial, layout=self.args.layout,
                          manifest_sha256=digest(self.bundle / 'install.json'),
                          table=asdict(new), completed=[])
        self.save_state()
        self.channel.reboot_bootloader()
        need(self.fb.variable('current-slot') == 'a', 'Active slot changed')
        original = self.table
        self.park_boot()
        # Compare the complete live GPT after potentially long backup transfers.
        need(parse(self.channel.run('installer-device inspect')) == original, 'GPT changed since planning')
        self.channel.run('blockdev --setrw ' + CFG['disk'])
        self.channel.run(shlex.join(cmd))
        checked = self.channel.run('sgdisk --verify ' + CFG['disk'])
        need('No problems found' in checked, 'GPT verification failed; keep backup and stop')
        actual = parse(self.channel.run('installer-device inspect'))
        need(actual == new, 'Written GPT differs from plan')
        self.finish_install(new)

    def reconnect(self):
        self.channel.close()
        self.channel = None
        self.connect()

    def park_boot(self):
        """Put the sealed RAM installer in boot_a before the table changes, then start it again.
        An old system left in boot_a would start after any reset on partitions the new table re-points;
        an erased boot_a is no way out either, as this bootloader then refuses `fastboot boot` (Load
        Error). A reset now starts the read-only RAM installer, whose session ends in fastboot."""
        image = self.args.installer_image or self.file('installer')
        with image.open('rb') as stream:
            stream.seek(-64, os.SEEK_END)
            sealed = stream.read(4) == b'AVBf'
        need(sealed and image.stat().st_size == int(self.fb.variable('partition-size:boot_a'), 16),
             'The RAM installer image must be AVB sealed to fill boot_a')
        self.fb.flash('boot_a', image)
        self.reconnect()
        text = self.channel.run('sha256sum /dev/disk/by-partlabel/boot_a')
        need(text.split()[:1] == [digest(image)], 'boot_a does not hold the RAM installer; the GPT is unchanged, stop')

    def save_state(self):
        path = self.work / 'install-state.json'
        temporary = path.with_suffix('.tmp')
        with temporary.open('w') as stream:
            json.dump(self.state, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        fd = os.open(self.work, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def resume(self):
        self.validate_bundle()
        self.state = json.loads((self.work / 'install-state.json').read_text())
        need(self.state['serial'] == self.args.serial and
             self.state['manifest_sha256'] == digest(self.bundle / 'install.json'),
             'Resume requires the original tablet and bundle')
        self.args.layout = self.state['layout']
        saved = self.state['table']
        new = Table(saved['sectors'], saved['last'], saved['guid'],
                    [Partition(**p) for p in saved['parts']])
        need(self.table == new, 'Live GPT differs from saved plan; restore GPT before continuing')
        need('No problems found' in self.channel.run('sgdisk --verify ' + CFG['disk']),
             'Live GPT is invalid')
        show(new)
        if not self.apply:
            print('Read-only resume plan. Add --erase-android to finish installation.')
            return
        self.verify_files(['root', 'esp', 'boot_' + self.args.layout])
        encode(self.file('esp'), self.work / 'esp.sparse', first_lba=new.part('macos_esp').first)
        empty_overlay(self.work / 'data-init.sparse', new.part('macos_data').size, self.manifest['data_bytes'])
        if 'sensors:macos_esp' not in self.state['completed'] and not (self.work / 'sensors/erhai-sensors.pack').is_file():
            self.sensor_pack()
        self.finish_install(new)

    def preview_sensor_read(self):
        self.preview('installer-device sensors')
        self.preview('download /run/sensors/persist.tar -> ' + str(self.work / 'sensors/persist.tar'))
        self.preview('sha256sum /run/sensors/persist.tar')
        self.preview('make-erhai-sensor-pack.py -> ' + str(self.work / 'sensors/erhai-sensors.pack'))

    def sensor_retry_command(self):
        return ['python3', 'tools/install', 'update', '--serial', self.args.serial, '--bundle', str(self.bundle),
                '--work', '/path/to/new-private-work', '--execute']

    def sensor_pack(self):
        """This tablet's sensor pack, built on the host from its persist registry and SoC identity; the RAM
        environment mounts persist read-only and ends the read within its own deadline. None, with a warning,
        when the pack cannot be built: macOS still installs and runs, without automatic brightness and rotation."""
        stage = self.work / 'sensors'
        try:
            text = self.channel.run('installer-device sensors', timeout=120)
            shutil.rmtree(stage, ignore_errors=True)
            stage.mkdir(parents=True)
            self.channel.download('/run/sensors/persist.tar', stage / 'persist.tar')
            need(digest(stage / 'persist.tar') == self.channel.run('sha256sum /run/sensors/persist.tar').split()[0],
                 'Sensor registry transfer mismatch')
            return sensors.build(text, stage)
        except (RuntimeError, ValueError, tarfile.TarError) as error:
            shutil.rmtree(stage, ignore_errors=True)
            print('WARNING No sensor pack was built: ' + ' '.join(str(error).split()), flush=True)
            print('WARNING macOS works without it, but automatic brightness and automatic rotation stay off. '
                  'To add it later, run update with this bundle; it builds the pack when the ESP has none:', flush=True)
            print('WARNING   ' + shlex.join(self.sensor_retry_command()), flush=True)
            return None

    def preview_sensor_write(self, table):
        esp = CFG['disk'] + str(table.part('macos_esp').number)
        self.preview('fastboot boot installer.img; upload ' + str(self.work / 'sensors/erhai-sensors.pack') +
                     ' -> /run/erhai-sensors.pack; sha256sum /run/erhai-sensors.pack')
        self.preview(f'blockdev --setrw {CFG["disk"]}; mount -t vfat -o rw {esp} /run/esp')
        self.preview(f'cp /run/erhai-sensors.pack /run/esp/{sensors.PACK}.NEW && sync && '
                     f'mv /run/esp/{sensors.PACK}.NEW /run/esp/{sensors.PACK} && sync')
        self.preview(f'sha256sum /run/esp/{sensors.PACK}; umount /run/esp; sync; reboot-bootloader')

    def write_sensor_pack(self, table):
        """Add the pack to the freshly written ESP from the RAM installer, which boot_a still holds."""
        self.reconnect()
        self.install_pack(self.work / 'sensors/erhai-sensors.pack', CFG['disk'] + str(table.part('macos_esp').number))
        self.channel.reboot_bootloader()
        need(self.fb.variable('current-slot') == 'a', 'Active slot changed')

    def install_pack(self, pack, esp):
        target = '/run/esp/' + sensors.PACK
        self.channel.upload(pack, '/run/erhai-sensors.pack')
        need(self.channel.run('sha256sum /run/erhai-sensors.pack').split()[0] == digest(pack),
             'Sensor pack transfer mismatch')
        with self.mounted_macos_esp(esp, writable=True):
            self.channel.run(f'cp /run/erhai-sensors.pack {target}.NEW && sync && mv {target}.NEW {target} && sync')
            need(self.channel.run('sha256sum ' + target).split()[0] == digest(pack), 'Sensor pack readback mismatch')

    @contextmanager
    def mounted_macos_esp(self, esp, writable=False):
        if writable:
            self.channel.run('blockdev --setrw ' + CFG['disk'])
        self.channel.run(f'mkdir -p /run/esp; mount -t vfat -o {"rw" if writable else "ro"} {esp} /run/esp')
        try:
            yield
        finally:
            self.channel.run('if mountpoint -q /run/esp; then umount /run/esp; fi')

    def finish_install(self, new):
        self.channel.reboot_bootloader()
        need(self.fb.variable('current-slot') == 'a', 'Active slot changed')
        for part in new.parts[14:]:
            size = int(self.fb.variable('partition-size:' + part.name), 16)
            need(size == part.size, f'Fastboot has stale geometry for {part.name}')
        actions = [('erase', name, None) for name in ('userdata', 'metadata')]
        actions += [('flash', name, file) for name, file in [
            ('macos_esp', self.work / 'esp.sparse'), ('macos_root', self.file('root')),
            ('macos_data', self.work / 'data-init.sparse')]]
        if (self.work / 'sensors/erhai-sensors.pack').is_file():
            actions.append(('sensors', 'macos_esp', None))
        if self.args.layout == 'macos':
            actions.append(('flash', 'boot_a', self.file('boot_macos')))
        for operation, name, file in actions:
            key = operation + ':' + name
            if key in self.state['completed']:
                continue
            if operation == 'erase':
                self.fb.run('erase', name)
            elif operation == 'sensors':
                self.write_sensor_pack(new)
            else:
                self.fb.flash(name, file)
            self.state['completed'].append(key)
            self.save_state()
        print('Installation written. Keep the complete host backup.')
        if self.args.layout == 'dual':
            print('boot_a holds the RAM installer: until Linux is installed, a reset starts it and it returns to fastboot.')
            self.linux_next()
        else:
            self.fb.run('reboot')

    def linux_next(self):
        print('Linux partitions are empty. Install Linux using its own installer before booting the selector.')
        prefix = 'python3 /path/to/onepluspad-2pro-mainline/tools/install.py'
        base = prefix + ' --serial ' + quote(self.args.serial) + ' --work /path/to/linux-install'
        print('NEXT Restore the saved original Android triplet to boot Android for the Linux installer:')
        for name in TRIPLET:
            print(shlex.join([*self.fb.base, 'flash', name, str(self.work / 'backup/android' / (name + '.img'))]))
        print(shlex.join([*self.fb.base, 'reboot']))
        print(base + ' --phase backup')
        print(base + ' --phase prepare --rootfs /path/to/rootfs.squashfs')
        print(base + ' --phase install --erase-linux')
        print('Once Ubuntu has started, return to bootloader fastboot and write the coexistence entry over its boot_a:')
        print(shlex.join(['python3', 'tools/install', 'update', '--serial', self.args.serial, '--bundle', str(self.bundle),
                          '--work', '/path/to/new-private-work', '--execute']))

    def installed_version(self):
        need(all(any(p.name == name and p.kind == kind for p in self.table.parts)
                 for name, kind in TYPES.items() if name.startswith('macos_')), 'Missing typed macOS partitions')
        text = self.channel.run('installer-device version')
        print('Installed VERSION: ' + text)
        print('Candidate VERSION: ' + self.manifest['version'])
        try:
            installed = json.loads(text)
        except json.JSONDecodeError:
            return None
        if self.manifest.get('project_sha256'):
            # BOOT.BIN carries the project's components with the kernel collection and the trust cache for them.
            before = installed.get('project_sha256') if isinstance(installed, dict) else None
            print('Project image: ' + (before or 'none (components in the Data volume; the image takes their place)') +
                  ' -> ' + self.manifest['project_sha256'])
        return installed

    def update_boot_role(self, info):
        return 'boot_' + ('dual' if any(p.name == 'linux_rootfs' for p in self.table.parts) else 'macos')

    def update(self):
        self.validate_bundle()
        self.check_memory()
        installed = self.installed_version()
        esp_device = CFG['disk'] + str(self.table.part('macos_esp').number)
        info = self.boot_info()
        boot_role = self.update_boot_role(info)
        boot_changes = boot_role is not None and info['boot_a']['sha256'] != self.manifest['files'][boot_role]['sha256']
        # One directory per run, so the same --work serves every later upgrade and each run keeps its own backup.
        backup = self.work / 'update-backup' / time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
        self.preview(f'mkdir -p /run/esp; mount -t vfat -o ro {esp_device} /run/esp')
        for name in ('BOOT.BIN', 'VERSION'):
            self.preview('sha256sum /run/esp/EFI/DARWIN/' + name)
        for name in ('BOOT.BIN', 'VERSION'):
            self.preview('download /run/esp/EFI/DARWIN/' + name + ' -> ' + str(backup / name) +
                         ' (when either differs from the bundle)')
        self.preview(f'test -f /run/esp/{sensors.PACK}')
        if boot_changes:
            self.preview('download /dev/disk/by-partlabel/boot_a -> ' + str(backup / 'boot_a.img'))
        self.preview('umount /run/esp')
        self.preview('when the ESP has no sensor pack:')
        self.preview_sensor_read()
        for role, name in [('payload', 'BOOT.NEW'), ('version', 'VERSION.NEW')]:
            self.preview('upload ' + str(self.file(role)) + ' -> /run/' + name)
            self.preview('sha256sum /run/' + name)
        self.preview('blockdev --setrw ' + CFG['disk'])
        self.preview(f'mount -t vfat -o rw {esp_device} /run/esp')
        self.preview('cp /run/BOOT.NEW /run/esp/EFI/DARWIN/BOOT.NEW && cp /run/VERSION.NEW /run/esp/EFI/DARWIN/VERSION.NEW && sync')
        self.preview('mv /run/esp/EFI/DARWIN/BOOT.NEW /run/esp/EFI/DARWIN/BOOT.BIN && mv /run/esp/EFI/DARWIN/VERSION.NEW /run/esp/EFI/DARWIN/VERSION && sync')
        for name in ('BOOT.BIN', 'VERSION'):
            self.preview('sha256sum /run/esp/EFI/DARWIN/' + name)
        self.preview('umount /run/esp')
        self.preview(f'when a sensor pack was built: upload, mount -t vfat -o rw {esp_device} /run/esp, '
                     f'cp and mv /run/esp/{sensors.PACK}, sha256sum, umount')
        self.preview('sync; reboot-bootloader')
        if boot_changes:
            self.preview(shlex.join([*self.fb.base, '-S', '256M', 'flash', 'boot_a', str(self.file(boot_role))]))
            self.preview('fastboot boot installer.img; sha256sum /dev/disk/by-partlabel/boot_a; reboot-bootloader')
        if self.apply or boot_role is None:
            self.check_update_version(installed)
        if not self.apply:
            print('Read-only update plan. Add --execute to write it; update never erases Android or Data.')
            return
        self.verify_files(['payload', 'version'])
        if boot_role is not None:
            self.verify_files([boot_role])
            need(self.file(boot_role).stat().st_size == info['boot_a']['bytes'], 'boot_a image capacity differs')
        backup.mkdir(parents=True)
        with self.mounted_macos_esp(esp_device):
            live = {name: self.channel.run('sha256sum /run/esp/EFI/DARWIN/' + name).split()[0]
                    for name in ('BOOT.BIN', 'VERSION')}
            esp_changes = (live['BOOT.BIN'], live['VERSION']) != (self.manifest['files']['payload']['sha256'],
                                                                  self.manifest['files']['version']['sha256'])
            has_pack = self.channel.run(f'if [ -f /run/esp/{sensors.PACK} ]; then echo present; fi') == 'present'
            if esp_changes:
                for name in ('BOOT.BIN', 'VERSION'):
                    self.channel.download('/run/esp/EFI/DARWIN/' + name, backup / name)
                    need(digest(backup / name) == live[name], f'{name} backup transfer mismatch')
            if boot_changes:
                self.channel.download('/dev/disk/by-partlabel/boot_a', backup / 'boot_a.img')
                need(digest(backup / 'boot_a.img') == info['boot_a']['sha256'], 'boot_a backup mismatch')
                if boot_role == 'boot_dual':
                    # Write the entry only over this bundle's Ubuntu: our entry with another macOS half, or the plain
                    # Ubuntu boot the entry is built from (after the Linux installer). Anything else (Ubuntu after a
                    # kernel upgrade, Android after a switch) would be replaced with another kernel or with Ubuntu;
                    # stop before the ESP is writable.
                    differences = self.ubuntu_differences((backup / 'boot_a.img').read_bytes(), info)
                    need(not differences, 'boot_a does not hold the Ubuntu this bundle\'s macOS entry is built for; '
                         'nothing was written:\n  ' + '\n  '.join(differences) + '\nSwitch to Ubuntu if Android is '
                         'active; after an Ubuntu kernel upgrade, use a bundle built for that kernel')
        # An installation that could not build the sensor pack gets it now; the read is read-only.
        pack = None if has_pack else self.sensor_pack()
        if esp_changes:
            # Both new files are staged in RAM and checked before ESP becomes writable.
            for role, name in [('payload', 'BOOT.NEW'), ('version', 'VERSION.NEW')]:
                self.channel.upload(self.file(role), '/run/' + name)
                need(self.channel.run('sha256sum /run/' + name).split()[0] == self.manifest['files'][role]['sha256'],
                     f'{name} transfer mismatch')
            with self.mounted_macos_esp(esp_device, writable=True):
                self.channel.run('cp /run/BOOT.NEW /run/esp/EFI/DARWIN/BOOT.NEW && '
                                 'cp /run/VERSION.NEW /run/esp/EFI/DARWIN/VERSION.NEW && sync && '
                                 'mv /run/esp/EFI/DARWIN/BOOT.NEW /run/esp/EFI/DARWIN/BOOT.BIN && '
                                 'mv /run/esp/EFI/DARWIN/VERSION.NEW /run/esp/EFI/DARWIN/VERSION && sync')
                for role, name in [('payload', 'BOOT.BIN'), ('version', 'VERSION')]:
                    need(self.channel.run('sha256sum /run/esp/EFI/DARWIN/' + name).split()[0] ==
                         self.manifest['files'][role]['sha256'], 'ESP update readback mismatch')
        if pack:
            self.install_pack(pack, esp_device)
        self.channel.reboot_bootloader()
        if boot_changes:
            need(self.fb.variable('current-slot') == 'a', 'Active slot changed')
            self.fb.flash('boot_a', self.file(boot_role))
            self.reconnect()
            need(self.channel.run('sha256sum /dev/disk/by-partlabel/boot_a').split()[:1] == [digest(self.file(boot_role))],
                 'boot_a readback differs from the written image; the backup is in ' + str(backup))
            self.channel.reboot_bootloader()
        print('Boot payload ' + ('updated' if esp_changes else 'unchanged') +
              ('; sensor pack added' if pack else '') +
              ('; boot_a written and read back' if boot_changes else '') + '. Root and Data were not written.')
        if boot_changes and boot_role == 'boot_dual':
            print('NEXT In Ubuntu, store this boot_a in the switch archive and install the macOS menu entry with the '
                  "bundle's boot-dual.img; see step 4 of Dual boot in docs/INSTALL.en.md.")
        self.fb.run('reboot')

    def check_update_version(self, installed):
        need(isinstance(installed, dict), 'The ESP has no readable VERSION; a boot-only update cannot check compatibility')
        # A boot payload fits the installed system volume when its trust cache covers the same Mach-O code; the
        # APFS image bytes differ between builds. Installations from before the code identity compare the image.
        if 'root_code_sha256' in installed and 'root_code_sha256' in self.manifest:
            need(installed['root_code_sha256'] == self.manifest['root_code_sha256'],
                 'The programs on the installed system volume differ from this bundle\'s (root_code_sha256); '
                 'reinstall the system volume')
            # The rest of the volume (scripts, mount points, firmware files) follows from its inputs.
            if 'root_inputs_sha256' in installed and 'root_inputs_sha256' in self.manifest:
                need(installed['root_inputs_sha256'] == self.manifest['root_inputs_sha256'],
                     'The installed system volume was built from other inputs than this bundle\'s (root_inputs_sha256: '
                     'the Apple images, its files or the scripts that assemble it); reinstall the system volume')
        else:
            need(installed.get('root_sha256') == self.manifest['root_sha256'],
                 'The installed system volume image differs from this bundle\'s (root_sha256; installed before code '
                 'identities were recorded); reinstall the system volume')
        need(installed['data_bytes'] == self.manifest['data_bytes'], 'The logical Data size differs from this bundle\'s')

    def ubuntu_differences(self, live, info):
        """What keeps boot_a from taking this bundle's coexistence entry, item by item; empty when it may."""
        entry = linux_half(self.file('boot_dual').read_bytes())
        combined = linux_half(live)
        if combined is not None:
            return [f'{item} of the Ubuntu in boot_a\'s combined entry differs from this bundle\'s'
                    for item in entry if combined[item] != entry[item]]
        plain = plain_boot(live)
        if plain is None:
            return ['boot_a holds neither a combined entry nor an Android v4 boot image such as plain Ubuntu']
        ubuntu = self.manifest.get('ubuntu')
        if not ubuntu:
            return ['this bundle does not record the plain Ubuntu boot its entry is built from; rebuild the bundle']
        differences = []
        if plain['kernel'] != ubuntu['kernel_sha256']:
            differences.append(f'kernel: boot_a holds {plain["release"]}, this bundle is built for {ubuntu["kernelrelease"]}')
        if plain['cmdline'] != ubuntu['cmdline']:
            differences.append(f'command line: boot_a has "{plain["cmdline"]}", this bundle "{ubuntu["cmdline"]}"')
        if plain['os_version'] != ubuntu['os_version']:
            differences.append(f'OS version: boot_a has {plain["os_version"]:#x}, this bundle {ubuntu["os_version"]:#x}')
        for name, content in (('init_boot_a', 'generic ramdisk'), ('vendor_boot_a', 'vendor ramdisk and DTB')):
            if info[name]['sha256'] != ubuntu[name]:
                differences.append(f'{name} ({content}) differs from the Ubuntu release this bundle is built for')
        if not differences and info['boot_a']['sha256'] != ubuntu['boot_a']:
            differences.append('boot_a: kernel, command line and OS version match, the rest of the image (AVB) differs')
        return differences

    def restore_android(self):
        backup = self.args.backup.resolve()
        record = json.loads((backup / 'backup.json').read_text())
        need(record['serial'] == self.args.serial and record['disk_guid'] == self.table.guid,
             'Backup belongs to a different tablet or disk')
        need(digest(backup / 'table.txt') == record['table_sha256'] and
             digest(backup / 'gpt.bin') == record['gpt_sha256'], 'GPT backup differs from saved record')
        original = parse((backup / 'table.txt').read_text())
        validate(original)
        need(original.parts[:14] == self.table.parts[:14], 'Protected partitions differ from backup')
        for name in TRIPLET:
            path = backup / 'android' / (name + '.img')
            need(path.stat().st_size == record['android'][name]['bytes'] and
                 digest(path) == record['android'][name]['sha256'], 'Original Android triplet backup differs')
        show(original)
        self.preview('sync; reboot-bootloader; fastboot flash boot_a installer.img; fastboot boot installer.img; '
                     'sha256sum /dev/disk/by-partlabel/boot_a')
        self.preview('upload saved gpt.bin to RAM; sgdisk --load-backup=/run/restore-gpt.bin ' + CFG['disk'])
        self.preview('fastboot erase userdata; fastboot erase metadata')
        for name in ('init_boot_a', 'vendor_boot_a', 'boot_a'):
            self.preview(shlex.join([*self.fb.base, '-S', '256M', 'flash', name, str(backup / 'android' / (name + '.img'))]))
        self.preview('fastboot reboot')
        if not self.apply:
            print('Read-only recovery plan. Add --erase-android to restore and erase Android data.')
            return
        self.channel.reboot_bootloader()
        need(self.fb.variable('current-slot') == 'a', 'Active slot changed')
        self.park_boot()
        self.channel.upload(backup / 'gpt.bin', '/run/restore-gpt.bin')
        need(self.channel.run('sha256sum /run/restore-gpt.bin').split()[0] == record['gpt_sha256'], 'GPT transfer mismatch')
        self.channel.run('blockdev --setrw ' + CFG['disk'])
        self.channel.run('sgdisk --load-backup=/run/restore-gpt.bin ' + CFG['disk'])
        need('No problems found' in self.channel.run('sgdisk --verify ' + CFG['disk']), 'Restored GPT is invalid')
        need(parse(self.channel.run('installer-device inspect')) == original, 'Restored GPT differs')
        self.channel.reboot_bootloader()
        need(self.fb.variable('current-slot') == 'a', 'Active slot changed')
        for name in ('userdata', 'metadata'):
            self.fb.run('erase', name)
        for name in ('init_boot_a', 'vendor_boot_a', 'boot_a'):
            self.fb.flash(name, backup / 'android' / (name + '.img'))
        self.fb.run('reboot')
        print('Original Android boot and saved GPT restored. Complete Android setup again.')
        print('This does not recover erased files or old Linux/macOS filesystems. Keep the bootloader unlocked.')


def cli(argv=None):
    p = argparse.ArgumentParser(description='Standalone Erhai installer. Default: read-only plan.')
    p.add_argument('action', nargs='?', choices=('inspect', 'install', 'refind', 'resume', 'update', 'restore-android'),
                   default='install')
    p.add_argument('--serial', required=True)
    p.add_argument('--bundle', type=Path, help='Local bundle produced by tools/installer-pack')
    p.add_argument('--layout', choices=('macos', 'dual'), default='macos')
    p.add_argument('--work', type=Path, default=Path('erhai-install'), help='Private host backup and scratch directory')
    p.add_argument('--backup', type=Path, help='Saved backup directory for restore-android')
    p.add_argument('--android-backup', type=Path, help='Original full boot_a.img/init_boot_a.img/vendor_boot_a.img')
    p.add_argument('--installer-image', type=Path, help='RAM image, required for restore without a bundle')
    p.add_argument('--refind-candidate', type=Path, help='refind or update: local output of tools/boot-build-refind.py')
    p.add_argument('--refind-esp-partuuid', type=uuid.UUID, help='refind, update or inspect: Arch rEFInd ESP PARTUUID')
    p.add_argument('--memory-output', type=Path, help='inspect: export this tablet memory map for the build')
    p.add_argument('--port', help='Optional USB ACM path; auto-detected when exactly one exists')
    p.add_argument('--fastboot', default='fastboot', help='Fastboot executable')
    p.add_argument('--erase-android', action='store_true', help='Execute the printed transaction (install/restore destroy data)')
    p.add_argument('--execute', action='store_true', help='refind or update: write the printed changes')
    args = p.parse_args(argv)
    refind_update = args.action == 'update' and (args.refind_candidate is not None or args.refind_esp_partuuid is not None)
    if args.refind_esp_partuuid is not None and args.action not in ('refind', 'update', 'inspect'):
        p.error('--refind-esp-partuuid applies to refind, update or inspect')
    if args.refind_candidate and args.action not in ('refind', 'update'):
        p.error('--refind-candidate applies to refind or update')
    if args.action == 'refind' or refind_update:
        if not (args.refind_candidate and args.refind_esp_partuuid):
            p.error('rEFInd installation and update need --refind-candidate and --refind-esp-partuuid')
        if args.erase_android or args.installer_image:
            p.error('rEFInd installation and update use the bundle RAM image and accept --execute for writing')
    if args.action in ('install', 'refind', 'resume', 'update') and not args.bundle:
        p.error('--bundle is required')
    if args.action == 'inspect' and not (args.bundle or args.installer_image):
        p.error('inspect needs --installer-image or --bundle')
    if args.action == 'inspect' and (args.erase_android or args.execute):
        p.error('inspect is always read-only; omit --erase-android and --execute')
    if args.execute and args.action not in ('refind', 'update'):
        p.error('--execute applies to refind and update; install, resume and restore-android need --erase-android')
    if args.action == 'restore-android' and (not args.backup or not (args.bundle or args.installer_image)):
        p.error('restore-android needs --backup and --bundle or --installer-image')
    if not re.fullmatch(r'[A-Za-z0-9_-]+', args.serial):
        p.error('Invalid serial')
    os.umask(0o077)
    if args.refind_esp_partuuid is not None:
        from refind import RefindInstaller
        app = RefindInstaller(args)
    else:
        app = Installer(args)
    if args.action == 'update' and app.manifest.get('layout') == 'refind' and not refind_update:
        p.error('updating a rEFInd bundle needs --refind-candidate and --refind-esp-partuuid')
    if args.action == 'refind' or refind_update:
        app.prepare(update=refind_update)
    if app.apply and app.manifest and args.action in ('install', 'resume', 'update') and not refind_update:
        # Hash the bundle (the root image alone is tens of GB) before the RAM installer's session timer starts.
        app.verify_files([role for role in ('root', 'esp', 'payload', 'version', 'boot_macos', 'boot_dual')
                          if role in app.manifest['files']])
    try:
        app.connect()
        getattr(app, args.action.replace('-', '_'))()
        if not app.apply:
            app.channel.reboot_bootloader()
            need(app.fb.variable('current-slot') == 'a', 'RAM session did not return to slot-A fastboot')
            print('Returned to fastboot without issuing storage write commands.')
    finally:
        if app.channel:
            app.channel.close()


if __name__ == '__main__':
    cli()
