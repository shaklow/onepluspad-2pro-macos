#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build a private macOS selector for the pinned Arch Erhai Mu-Silicium/rEFInd setup."""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import runpy
import stat
import struct
import subprocess
import sys
import tempfile
import tomllib
import zlib

REPO = Path(__file__).resolve().parents[1]
BOOT = tomllib.loads((REPO / 'boards/erhai/board.toml').read_text())['boot']
CFG = BOOT['refind']
PIN = tomllib.loads((REPO / 'pins/arch-erhai.lock.toml').read_text())['arch_erhai']
FORMAT = runpy.run_path(str(REPO / 'tools/boot-build-coexist.py'))
PAGE, align, need, u32, u64 = (FORMAT[name] for name in ('PAGE', 'align', 'need', 'u32', 'u64'))
LIMIT = CFG['boot_partition_bytes']
QCOM = b'UNCOMPRESSED_IMG'
FDT = b'\xd0\x0d\xfe\xed'
LZ4_FRAME = b'\x04\x22\x4d\x18'
LZ4_LEGACY = b'\x02\x21\x4c\x18'
LZ4_BLOCK = 8 * 1024 ** 2
MENU = r'''# SPDX-License-Identifier: BSD-2-Clause-Patent
menuentry "macOS (Erhai)" {
    loader \EFI\tools\RequestMacOS.efi
}
'''


def sha(data):
    return hashlib.sha256(data).hexdigest()


def boot_parts(blob):
    need(len(blob) >= PAGE and blob[:8] == b'ANDROID!' and u32(blob, 40) == 4 and u32(blob, 20) == 1584,
         'Expected the current Mu-patched Android v4 boot image')
    kernel_size, ramdisk_size, signature_size = (u32(blob, i) for i in (8, 12, 1580))
    ramdisk_at = PAGE + align(kernel_size)
    signature_at = ramdisk_at + align(ramdisk_size)
    end = signature_at + align(signature_size)
    need(kernel_size > 0 and end <= len(blob) <= LIMIT, 'Invalid Android kernel, ramdisk or signature extent')
    tail = blob[end:]
    if any(tail):
        need(len(blob) == LIMIT and blob[-64:-60] == b'AVBf', 'Unexpected Android v4 trailing data')
        original, vbmeta, size = struct.unpack_from('>QQQ', blob, len(blob) - 52)
        need(original == end and end <= vbmeta <= len(blob) - 64 - size and size >= 256
             and blob[vbmeta:vbmeta + 4] == b'AVB0', 'Invalid original AVB footer')
    return blob[:PAGE], blob[PAGE:PAGE + kernel_size], blob[ramdisk_at:ramdisk_at + ramdisk_size]


def lz4_codec():
    try:
        import lz4.block
        import lz4.frame
    except ImportError as error:
        raise ValueError('Install the Python lz4 package for an LZ4-compressed Android kernel') from error
    return lz4


def unpack_lz4_legacy(field):
    codec = lz4_codec()
    blocks = bytearray()
    offset = len(LZ4_LEGACY)
    while offset < len(field) and field[offset:offset + 4] != FDT:
        need(offset + 4 <= len(field), 'Truncated legacy LZ4 block length')
        length = u32(field, offset)
        offset += 4
        need(0 < length <= min(len(field) - offset, LZ4_BLOCK + LZ4_BLOCK // 255 + 16),
             'Invalid legacy LZ4 block extent')
        blocks.extend(codec.block.decompress(field[offset:offset + length], uncompressed_size=LZ4_BLOCK))
        need(len(blocks) <= LIMIT + 20, 'Oversized legacy LZ4 kernel')
        offset += length
    return blocks, field[offset:]


def unpack_kernel(kernel):
    compression = 'raw'
    suffix = b''
    if kernel.startswith(b'\x1f\x8b'):
        compression = 'gzip'
        decoder = zlib.decompressobj(31)
        kernel = decoder.decompress(kernel, LIMIT + 21)
        need(decoder.eof and len(kernel) <= LIMIT + 20, 'Invalid or oversized gzip kernel')
        suffix = decoder.unused_data
    elif kernel.startswith(LZ4_FRAME):
        compression = 'lz4'
        decoder = lz4_codec().frame.LZ4FrameDecompressor()
        kernel = decoder.decompress(kernel, max_length=LIMIT + 21)
        need(decoder.eof and len(kernel) <= LIMIT + 20, 'Invalid or oversized LZ4 kernel')
        suffix = decoder.unused_data
    elif kernel.startswith(LZ4_LEGACY):
        compression = 'lz4-legacy'
        kernel, suffix = unpack_lz4_legacy(kernel)
    if suffix:
        need(len(suffix) >= 40 and suffix.startswith(FDT)
             and struct.unpack_from('>I', suffix, 4)[0] == len(suffix), 'Unexpected compressed kernel suffix')
    qcom = kernel.startswith(QCOM)
    if qcom:
        need(len(kernel) > 20 and u32(kernel, 16) == len(kernel) - 20, 'Invalid Qualcomm uncompressed header')
        kernel = kernel[20:]
    need(len(kernel) >= 64 and kernel[56:60] == b'ARMd', 'Expected an uncompressed, gzip or LZ4 ARM64 Image')
    return kernel, compression, qcom, suffix or b''


def pack_kernel(body, compression, suffix):
    if compression == 'gzip':
        return gzip.compress(body, mtime=0) + suffix
    if compression == 'lz4':
        return lz4_codec().frame.compress(body) + suffix
    if compression == 'lz4-legacy':
        codec = lz4_codec()
        field = bytearray(LZ4_LEGACY)
        for offset in range(0, len(body), LZ4_BLOCK):
            block = codec.block.compress(body[offset:offset + LZ4_BLOCK], store_size=False)
            field += struct.pack('<I', len(block)) + block
        return field + suffix
    return body


def image_layout(kernel, shim):
    code_bytes = PIN['shellcode_bytes']
    need(64 + code_bytes <= len(kernel) and u32(kernel, 0) == 0x14000010
         and sha(kernel[64:64 + code_bytes]) == PIN['shellcode_sha256'],
         'The image is missing the locked Erhai Mu/Android dispatcher')
    fd = u64(kernel, 48)
    need(fd % 16 == 0 and u64(kernel, 32) == CFG['mu_fd_base'] and u64(kernel, 40) == CFG['mu_fd_bytes']
         and fd + CFG['mu_fd_bytes'] == len(kernel) and sha(kernel[fd:]) == PIN['mu_fd_sha256'],
         'The embedded Erhai Mu firmware differs from the reference')
    branch = u32(kernel, 4)
    need(branch >> 26 == 0b000101 and 64 + code_bytes <= 4 + (branch & 0x03ffffff) * 4 < fd,
         'The saved Android branch does not enter the original kernel')
    span = u64(kernel, 16)
    need(64 <= span <= LIMIT, 'Invalid ARM64 execution span')
    offset = align(max(len(kernel), span))
    macos = align(offset + PAGE, 2 << 20)
    need(offset < 1 << 27 and macos + len(shim) <= LIMIT, 'Combined kernel exceeds the supported boot window')
    return offset, macos


def assemble_selector(work, offset, macos):
    source = REPO / 'boot/refind/Entry.S'
    values = {name.upper(): CFG[name] for name in
              ('request_base', 'request_stride', 'request_slots', 'android_request', 'macos_request')}
    values.update(MACOS_DELTA=macos - offset, MU_DELTA=offset - 64)
    obj, elf, binary = (work / name for name in ('selector.o', 'selector.elf', 'selector.bin'))
    subprocess.run(['clang', '--target=aarch64-none-elf', *(f'-D{k}={v:#x}' for k, v in values.items()),
                    '-c', source, '-o', obj], check=True)
    subprocess.run(['ld.lld', '--no-undefined', '-Ttext=0', '-e', '_start', obj, '-o', elf], check=True)
    subprocess.run(['llvm-objcopy', '-O', 'binary', elf, binary], check=True)
    return binary.read_bytes()


def combined_boot(original, shim, work):
    header, kernel_field, ramdisk = boot_parts(original)
    kernel, compression, qcom, suffix = unpack_kernel(kernel_field)
    offset, macos = image_layout(kernel, shim)
    selector = assemble_selector(work, offset, macos)
    need(0 < len(selector) <= PAGE, 'Unexpected selector size')
    new = bytearray(macos + len(shim))
    new[:len(kernel)] = kernel
    new[offset:offset + len(selector)] = selector
    new[macos:] = shim
    struct.pack_into('<I', new, 0, 0x14000000 | (offset // 4))
    struct.pack_into('<Q', new, 16, len(new))
    body = QCOM + struct.pack('<I', len(new)) + new if qcom else new
    field = pack_kernel(body, compression, suffix)
    updated = bytearray(header)
    struct.pack_into('<I', updated, 8, len(field))
    struct.pack_into('<I', updated, 1580, 0)  # The old Android kernel signature covers different bytes.
    payload = updated + field + bytes(-len(field) % PAGE) + ramdisk + bytes(-len(ramdisk) % PAGE)
    need(len(payload) < LIMIT, 'Android v4 payload does not fit boot_a')
    return payload, dict(kernel_compression=compression, selector_offset=offset, macos_offset=macos)


def request_efi(android):
    need(sha(android) == PIN['android_efi_sha256'], 'AndroidBootPkg.efi differs from the locked Omarchy 4.5.0 input')

    def instructions(value):
        # The reference builds the 48-bit request value in x2 with MOVZ + two MOVKs.
        opcodes = (0xd2800002, 0xf2a00002, 0xf2c00002)
        return struct.pack('<3I', *(op | (((value >> (16 * i)) & 0xffff) << 5)
                                   for i, op in enumerate(opcodes)))

    old = instructions(CFG['android_request'])
    need(android.count(old) == 1, 'Expected one Android request constant in the reference EFI')
    return android.replace(old, instructions(CFG['macos_request']), 1)


def check_input(path, maximum):
    info = path.stat()
    need(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= maximum, f'Expected a local regular image: {path}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    # Older build commands supplied a download cache before avbtool was bundled.
    parser.add_argument('--inputs', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--base-boot', type=Path, required=True, help='Local backup of the current Mu-patched boot_a')
    parser.add_argument('--android-efi', type=Path, required=True, help='Original AndroidBootPkg.efi from the rEFInd ESP')
    parser.add_argument('--macos-image', type=Path, required=True, help='Locally built boot-esp-persistent.img')
    parser.add_argument('--output', type=Path, required=True, help='New private output directory outside the repository')
    args = parser.parse_args()
    try:
        out = args.output.resolve()
        need(not out.is_relative_to(REPO) and not os.path.lexists(args.output),
             'Choose a new output directory outside the repository')
        for path, maximum in ((args.base_boot, LIMIT), (args.android_efi, 64 * 1024),
                              (args.macos_image, 8 * 1024 ** 2)):
            check_input(path, maximum)
        original = args.base_boot.read_bytes()
        efi = request_efi(args.android_efi.read_bytes())
        shim = FORMAT['macos_shim'](args.macos_image)
        need(u32(shim, 4) == 0 and u64(shim, 8) == 0 and u64(shim, 24) == 8,
             'Expected the board ESP-loader BootShim')
        build = runpy.run_path(str(REPO / 'tools/build'))
        seal = runpy.run_path(str(REPO / 'tools/boot-seal-coexist.py'))
        os.umask(0o077)
        out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=out.parent) as temporary:
            work = Path(temporary)
            payload, offsets = combined_boot(original, shim, work)
            staged = work / 'result'
            menu = staged / 'esp/EFI/BOOT/refind-erhai-macos.conf'
            menu.parent.mkdir(parents=True)
            menu.write_text(MENU)
            loader = staged / 'esp/EFI/tools/RequestMacOS.efi'
            loader.parent.mkdir()
            loader.write_bytes(efi)
            # The AVB hash descriptor resolves the image by partition name during verification.
            image = work / 'boot.img'
            image.write_bytes(payload)
            avb = seal['avb_tool'](work)
            subprocess.run([sys.executable, avb, 'add_hash_footer', '--image', image, '--partition_name', 'boot',
                            '--partition_size', str(LIMIT), '--algorithm', 'NONE', '--salt', sha(payload)], check=True)
            subprocess.run([sys.executable, avb, 'verify_image', '--image', image], check=True)
            report = dict(base_boot_sha256=sha(original), android_efi_sha256=PIN['android_efi_sha256'],
                          macos_loader_sha256=sha(shim), boot_sha256=build['digest'](image),
                          request_efi_sha256=sha(efi), **offsets)
            image.rename(staged / 'boot-refind.img')
            (staged / 'refind-boot.json').write_text(json.dumps(report, indent=2) + '\n')
            staged.rename(out)
        print(f'Private rEFInd boot candidate: {out}')
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError, struct.error, zlib.error) as error:
        parser.exit(1, f'boot-build-refind: {error}\n')


if __name__ == '__main__':
    main()
