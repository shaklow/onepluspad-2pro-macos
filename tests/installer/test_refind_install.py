# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the Arch install entry and its write boundary with fake transports."""
import argparse
from contextlib import redirect_stdout
from dataclasses import replace
import io
import json
from pathlib import Path
import runpy
import shlex
import struct
from unittest import TestCase
from unittest.mock import patch
import uuid

import test_install
from test_install import FakeFastboot, FakeSerial, SERIAL, original_table, sha
from layout import EFI, LINUX, SECTOR, overlay_capacity_mib
from refind import ANDROID_EFI, CONFIG, FALLBACK, LOADER, MENU, MOUNT, RefindInstaller, add_include, device

BUILD = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'tools/boot-build-refind.py'))


class RefindSerial(FakeSerial):
    def __init__(self, table, manifest):
        super().__init__(table)
        self.files.update({f'{MOUNT}/{CONFIG}': b'timeout 10\r\ninclude themes/test.conf\r\n',
                           f'{MOUNT}/{FALLBACK}': b'rEFInd launcher',
                           '/run/refind-gpt.bin': b'fixture GPT'})
        self.manifest = manifest
        self.partition = None
        self.writable = False
        self.fail_publish = False

    def run(self, command, **kwargs):
        if command == f'sha256sum {MOUNT}/{ANDROID_EFI}':
            return BUILD['PIN']['android_efi_sha256']
        if command.startswith('mount -t vfat '):
            _, _, _, _, mode, self.partition, _ = shlex.split(command)
            self.writable = mode == 'rw'
            if self.writable and self.partition != device(self.table.part('esp')):
                raise AssertionError('Unexpected writable mount')
        elif command == f'umount {MOUNT}':
            self.partition = None
            self.writable = False
        elif command.startswith('if test -e '):
            path = shlex.split(command)[3].removesuffix(';')
            return sha(self.files[path]) if path in self.files else 'absent'
        elif command.startswith('head -c '):
            return self.manifest['root_sha256']
        elif command.startswith('dd if='):
            return sha(bytes(SECTOR))
        elif command.startswith('cp /run/refind-file-'):
            if not self.writable:
                raise AssertionError('The rEFInd mount is read-only')
            words = shlex.split(command)
            path = words[9]
            if self.fail_publish and path.endswith(CONFIG):
                raise RuntimeError('Lost connection while publishing config')
            self.files[path] = self.files[words[1]]
        elif command.startswith(f'sha256sum {MOUNT}/EFI/DARWIN/'):
            role = {'BOOT.BIN': 'payload', 'VERSION': 'version'}[command.rsplit('/', 1)[1]]
            return self.manifest['files'][role]['sha256']
        return super().run(command, **kwargs)


class RefindInstall(TestCase):
    def setUp(self):
        test_install.Acceptance.setUp(self)
        parts = []
        for part in original_table().parts:
            name = {'linux_rootfs': 'esp', 'linux_data': 'linux'}.get(part.name, part.name)
            kind = {'esp': EFI, 'userdata': LINUX}.get(name, part.kind)
            parts.append(replace(part, name=name, kind=kind, guid=str(uuid.UUID(int=part.number)).upper()))
        self.table = replace(original_table(), parts=parts)
        self.esp_id = uuid.UUID(self.table.part('esp').guid)
        self.manifest['layout'] = 'refind'
        self.manifest['data_bytes'] = overlay_capacity_mib(self.table.part('macos_data').size) * 1024 ** 2
        shim = bytearray(4096)
        shim[56:60] = b'ARMd'
        struct.pack_into('<Q', shim, 16, len(shim))
        header = bytearray(4096)
        header[:8] = b'ANDROID!'
        struct.pack_into('<I', header, 8, len(shim))
        struct.pack_into('<II', header, 36, 4096, 2)
        direct = self.bundle / 'boot_macos'
        direct.write_bytes(header + shim)
        self.manifest['files']['boot_macos'].update(bytes=direct.stat().st_size, sha256=sha(direct.read_bytes()))
        (self.bundle / 'install.json').write_text(json.dumps(self.manifest))
        self.candidate = self.root / 'candidate'
        self.candidate.mkdir()
        boot = self.candidate / 'boot-refind.img'
        with boot.open('wb') as stream:
            stream.truncate(BUILD['LIMIT'])
            stream.seek(-64, 2)
            stream.write(b'AVBf')
        assets = {MENU: BUILD['MENU'].encode(), LOADER: b'fixture macOS launcher'}
        for name, data in assets.items():
            path = self.candidate / 'esp' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.serial = RefindSerial(self.table, self.manifest)
        self.fastboot = FakeFastboot(self.serial)
        self.original = self.serial.live['boot_a'].ljust(BUILD['LIMIT'] - 64, b'\0') + b'AVBf' + bytes(60)
        self.serial.live['boot_a'] = self.original
        self.report = dict(base_boot_sha256=sha(self.original), boot_sha256=sha(boot.read_bytes()),
                           macos_loader_sha256=sha(shim), request_efi_sha256=sha(assets[LOADER]),
                           android_efi_sha256=BUILD['PIN']['android_efi_sha256'])
        (self.candidate / 'refind-boot.json').write_text(json.dumps(self.report))

    def install(self, apply=False, esp_id=None):
        args = argparse.Namespace(serial=SERIAL, work=self.root / 'work', bundle=self.bundle, installer_image=None,
                                  erase_android=False, execute=apply, refind_candidate=self.candidate,
                                  refind_esp_partuuid=esp_id or self.esp_id)
        app = RefindInstaller(args, self.fastboot, self.serial)
        app.reconnect = app.connect
        with redirect_stdout(io.StringIO()), patch('refind.encode', return_value='fixture'):
            app.prepare()
            app.connect()
            app.refind()

    def flashes(self):
        return [cmd[-2] for cmd in self.fastboot.commands if 'flash' in cmd]

    def test_preview_and_wrong_esp_never_write(self):
        self.install()
        with self.assertRaisesRegex(ValueError, 'must match'):
            self.install(esp_id=uuid.UUID(int=1))
        self.assertFalse(self.flashes())
        self.assertFalse((self.root / 'work').exists())
        self.assertFalse(any(' --setrw ' in cmd for cmd in self.serial.commands))

    def test_rejects_mismatching_candidate_and_bundle(self):
        self.report['macos_loader_sha256'] = sha(b'other build')
        (self.candidate / 'refind-boot.json').write_text(json.dumps(self.report))
        with self.assertRaisesRegex(ValueError, 'same macOS build'):
            self.install(apply=True)
        self.assertEqual(self.fastboot.commands, [])

    def test_resume_after_boot_flash_without_resetting_macos_data(self):
        config = self.serial.files[f'{MOUNT}/{CONFIG}']
        self.serial.fail_publish = True
        with self.assertRaisesRegex(RuntimeError, 'Lost connection'):
            self.install(apply=True)
        self.assertEqual(self.flashes(), ['macos_esp', 'macos_root', 'macos_data', 'boot_a'])
        self.assertEqual(self.serial.files[f'{MOUNT}/{CONFIG}'], config)
        backup = self.root / 'work/backup'
        self.assertEqual(sha((backup / 'boot_a.img').read_bytes()), self.report['base_boot_sha256'])
        self.assertEqual((backup / 'refind.conf').read_bytes(), config)
        self.assertEqual(self.serial.table, self.table)
        self.serial.fail_publish = False
        self.install(apply=True)
        self.assertEqual(self.flashes(), ['macos_esp', 'macos_root', 'macos_data', 'boot_a'])
        self.assertEqual(self.serial.files[f'{MOUNT}/{CONFIG}'], add_include(config))
        self.install(apply=True)
        self.assertEqual(self.serial.commands.count('blockdev --setrw /dev/sda'), 2)
        self.assertFalse(any(cmd[:1] == ('erase',) for cmd in self.fastboot.commands))
