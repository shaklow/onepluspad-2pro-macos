# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Verify rEFInd packaging without private images or a connected tablet."""
import importlib.util
import json
import os
from pathlib import Path
import runpy
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
MODULE = runpy.run_path(str(REPO / 'tools/boot-build-refind.py'))
CFG, PIN, PAGE = (MODULE[key] for key in ('CFG', 'PIN', 'PAGE'))
sha = MODULE['sha']


class Refind(unittest.TestCase):
    def setUp(self):
        self.code = bytes(range(PIN['shellcode_bytes']))
        fd = bytes([0x51]) * CFG['mu_fd_bytes']
        kernel = bytearray(PAGE)
        struct.pack_into('<II6Q', kernel, 0, 0x14000010, 0x1400003f, 0, 4 * PAGE, 8,
                         CFG['mu_fd_base'], len(fd), len(kernel))
        kernel[56:60] = b'ARMd'
        kernel[64:64 + len(self.code)] = self.code
        self.kernel = bytes(kernel) + fd
        pin = patch.dict(PIN, shellcode_sha256=sha(self.code), mu_fd_sha256=sha(fd))
        pin.start()
        self.addCleanup(pin.stop)

    def boot(self, compression, qcom):
        kernel = self.kernel
        if qcom:
            kernel = MODULE['QCOM'] + struct.pack('<I', len(kernel)) + kernel
        dtb = MODULE['FDT'] + struct.pack('>I', 40) + bytes(32) if compression != 'raw' else b''
        kernel = MODULE['pack_kernel'](kernel, compression, dtb)
        header = bytearray(PAGE)
        ramdisk = b'ramdisk from the active slot'
        struct.pack_into('<8s4I', header, 0, b'ANDROID!', len(kernel), len(ramdisk), 0x010000, 1584)
        struct.pack_into('<I', header, 40, 4)
        struct.pack_into('<I', header, 1580, 4096)
        header[44:56] = b'test_cmdline'
        return bytes(header) + kernel + bytes(-len(kernel) % PAGE) + ramdisk + bytes(-len(ramdisk) % PAGE) + b'G' * PAGE

    def test_combining_preserves_the_dispatcher_and_v4_payloads(self):
        variants = [('raw', False), ('gzip', False), ('gzip', True), ('lz4', False), ('lz4-legacy', True)]
        for compression, qcom in variants:
            with self.subTest(compression=compression, qcom=qcom):
                if compression.startswith('lz4') and not importlib.util.find_spec('lz4'):
                    self.skipTest('optional Python lz4 package is missing')
                original = self.boot(compression, qcom)
                shim = b'local macOS shim'
                with patch.dict(MODULE['combined_boot'].__globals__,
                                assemble_selector=lambda *args: b'selector'):
                    combined, offsets = MODULE['combined_boot'](original, shim, None)
                original_header, original_kernel, original_ramdisk = MODULE['boot_parts'](original)
                new_header, new_kernel, ramdisk = MODULE['boot_parts'](combined)
                self.assertEqual(ramdisk, original_ramdisk)
                self.assertEqual(new_header[12:1580], original_header[12:1580])
                self.assertEqual(MODULE['u32'](new_header, 1580), 0)
                new_raw, new_compression, new_qcom, new_dtb = MODULE['unpack_kernel'](new_kernel)
                self.assertEqual((new_compression, new_qcom, new_dtb),
                                 (compression, qcom, MODULE['unpack_kernel'](original_kernel)[3]))
                self.assertEqual(new_raw[4:16], self.kernel[4:16])
                self.assertEqual(new_raw[24:len(self.kernel)], self.kernel[24:])
                self.assertEqual(MODULE['u64'](new_raw, 16), len(new_raw))
                self.assertEqual(MODULE['u32'](new_raw, 0) & 0x03ffffff, offsets['selector_offset'] // 4)
                self.assertEqual(new_raw[offsets['selector_offset']:][:8], b'selector')
                self.assertEqual(new_raw[offsets['macos_offset']:], shim)

    def test_rejects_foreign_dispatcher_or_firmware(self):
        for offset, message in ((64, 'Mu/Android dispatcher'), (len(self.kernel) - 1, 'Mu firmware')):
            with self.subTest(offset=offset):
                kernel = bytearray(self.kernel)
                kernel[offset] ^= 1
                with self.assertRaisesRegex(ValueError, message):
                    MODULE['image_layout'](kernel, b'shim')

    def test_replaces_only_the_pinned_efi_request(self):
        old = struct.pack('<3I', 0xd29bbda2, 0xf2a1bd42, 0xf2c00182)
        new = struct.pack('<3I', 0xd2958c82, 0xf2a1bd42, 0xf2c00182)
        android = b'prefix' + old + b'suffix'
        with patch.dict(PIN, android_efi_sha256=sha(android)):
            self.assertEqual(MODULE['request_efi'](android), b'prefix' + new + b'suffix')
            with self.assertRaisesRegex(ValueError, 'locked Omarchy'):
                MODULE['request_efi'](android + b'extra')

    def test_candidate_seals_with_the_bundled_avbtool(self):
        shim = bytearray(64)
        struct.pack_into('<QQ', shim, 16, len(shim), 8)
        shim[56:60] = b'ARMd'
        header = bytearray(PAGE)
        struct.pack_into('<8sI', header, 0, b'ANDROID!', len(shim))
        struct.pack_into('<II', header, 36, PAGE, 2)
        efi = struct.pack('<3I', 0xd29bbda2, 0xf2a1bd42, 0xf2c00182)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'base.img').write_bytes(self.boot('raw', False))
            (root / 'macos.img').write_bytes(header + shim)
            (root / 'android.efi').write_bytes(efi)
            out = root / 'candidate'
            argv = ['boot-build-refind', '--base-boot', str(root / 'base.img'),
                    '--macos-image', str(root / 'macos.img'), '--android-efi', str(root / 'android.efi'),
                    '--output', str(out)]
            limit = 8 * 1024 ** 2
            with (patch.object(sys, 'argv', argv), patch.object(os, 'umask'),
                  patch.dict(PIN, android_efi_sha256=sha(efi)),
                  patch.dict(MODULE['main'].__globals__, LIMIT=limit,
                             assemble_selector=lambda *args: b'selector')):
                MODULE['main']()
            candidate = (out / 'boot-refind.img').read_bytes()
            report = json.loads((out / 'refind-boot.json').read_text())
            self.assertEqual(len(candidate), limit)
            self.assertEqual(candidate[-64:-60], b'AVBf')
            self.assertEqual(report['boot_sha256'], sha(candidate))


if __name__ == '__main__':
    unittest.main()
