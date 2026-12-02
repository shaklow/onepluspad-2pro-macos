#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Seal the Erhai combined v2 image in a full-size boot_a AVB hash container."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import struct
import subprocess
import sys
import tempfile
import tomllib

REPO = Path(__file__).resolve().parents[1]
PAGE = 4096
LINUX = tomllib.loads((REPO / 'pins/linux-build.lock.toml').read_text())['release']


def need(condition, message):
    if not condition:
        raise ValueError(message)


def avb_tool(work):
    # AOSP avbtool.py, imported unchanged (see NOTICE); callers load it from the work directory.
    path = work / 'avbtool.py'
    shutil.copyfile(REPO / 'tools/build-support/avbtool.py', path)
    return path


def descriptors(avb, image):
    # Use avbtool's parser at the pinned revision for both the release and the result.
    handler = avb['ImageHandler'](str(image), read_only=True)
    footer, header, records, full_size = avb['Avb']()._parse_image(handler)
    need(footer is not None, 'Missing AVB footer')
    hashes = [d for d in records if isinstance(d, avb['AvbHashDescriptor'])]
    props = [d for d in records if isinstance(d, avb['AvbPropertyDescriptor'])]
    need(len(hashes) == 1 and len(records) == len(props) + 1, 'Expected one boot hash and optional property descriptors')
    h, = hashes
    need(h.partition_name == 'boot' and h.flags == 0 and header.flags == 0 and h.hash_algorithm == 'sha256',
         'Expected the released slot-aware boot hash descriptor and zero AVB flags')
    return footer, header, h, {p.key: bytes(p.value) for p in props}, full_size


def check_payload(blob, baseline, ramdisk, cmdline, version, addresses, b4):
    u32, u64, align = b4['u32'], b4['u64'], b4['align']
    need(blob[:8] == b'ANDROID!' and u32(blob, 40) == 2 and u32(blob, 36) == PAGE and u32(blob, 1644) == 1660,
         'Expected a combined v2 RAM image')
    need(u32(blob, 24) == u32(blob, 1632) == 0, 'Unexpected second stage or recovery DTBO')
    need((u32(blob, 12), u32(blob, 20), u32(blob, 32), u64(blob, 1652)) == addresses,
         'V2 legacy load hints differ from the Erhai release')
    need(len(cmdline) < 512 and u32(blob, 44) == version and blob[64:576] == cmdline.ljust(512, b'\0') and not any(blob[608:1632]),
         'Ubuntu OS version or command line differs')
    size, initrd_size, dt_size = (u32(blob, at) for at in (8, 16, 1648))
    r = PAGE + align(size)
    d = r + align(initrd_size)
    need(d + align(dt_size) == len(blob) and dt_size > 0, 'Unexpected v2 payload size or existing trailing data')
    need(blob[r:r + initrd_size] == ramdisk, 'The released initramfs must be preserved')
    kernel = memoryview(blob)[PAGE:PAGE + size]
    offset = align(u64(baseline, 16))
    need(size > offset and u64(kernel, 16) == size and u32(kernel, 4) == (0x14000000 | ((offset - 4) // 4)),
         'Expected a selector beyond the released Linux execution span')
    # The selector replaces code1 and Image size. Both underlying header fields
    # and the executable length match the release for this pinned driver change.
    restored = bytearray(kernel[:len(baseline)])
    restored[4:8] = baseline[4:8]
    restored[16:24] = baseline[16:24]
    need(hashlib.sha256(restored).hexdigest() == LINUX['image_sha256'] and not any(kernel[len(baseline):offset]),
         'Combined Linux executable differs from the pinned rebuild')
    digest = hashlib.sha1()
    for entry in (kernel, ramdisk, b'', b'', blob[d:d + dt_size]):
        digest.update(entry)
        digest.update(struct.pack('<I', len(entry)))
    need(blob[576:596] == digest.digest(), 'Invalid v2 payload ID')
    return digest.hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--image', type=Path, required=True, help='unsealed combined or direct v2 image')
    p.add_argument('--direct-macos', action='store_true', help='seal a direct ESP-loader image without a Linux selector')
    p.add_argument('--inputs', type=Path, required=True, help='project download cache')
    p.add_argument('--manifest', type=Path, help='optional meta.json matching the pinned Linux deb')
    p.add_argument('--linux-extra-cmdline', default='', help='require the exact diagnostic arguments supplied to the v2 builder')
    p.add_argument('--key', type=Path, help='optional local RSA-4096 PEM signing key')
    p.add_argument('--output', type=Path, required=True, help='directory for boot.img and seal.json')
    args = p.parse_args()
    out = args.output.resolve()
    need(not out.is_relative_to(REPO) or out.is_relative_to(REPO / 'out'), 'Build outside tracked source directories')
    out.parent.mkdir(parents=True, exist_ok=True)
    need(not out.exists() or (out.is_dir() and not any(out.iterdir())), 'Choose an unused output directory')
    tools = runpy.run_path(str(REPO / 'tools/build'))
    b4 = runpy.run_path(str(REPO / 'tools/boot-build-coexist.py'))
    inputs = args.inputs.resolve()
    with tempfile.TemporaryDirectory(dir=out.parent) as scratch:
        work = Path(scratch)
        tool = avb_tool(work)
        avb = runpy.run_path(str(tool))
        pin = tools['PIN']['linux_boot']
        package = work / pin['filename']
        tools['stage_file'](pin, inputs, package)
        linux, ramdisk, _, cmdline, version, addresses, capacity = b4['linux_inputs'](package, work)
        cmdline = b4['linux_cmdline'](cmdline, args.linux_extra_cmdline)
        release, = (work / 'package/usr/lib/erhai/boot').iterdir()
        meta_file = release / 'meta.json'
        if args.manifest:
            need(args.manifest.read_bytes() == meta_file.read_bytes(), 'Manifest differs from the pinned Linux deb')
        meta = json.loads(meta_file.read_text())
        reference = release / 'boot.img'
        need(tools['digest'](reference) == meta['images_sha256']['boot'], 'Invalid release boot reference')
        _, header, descriptor, properties, ref_size = descriptors(avb, reference)
        need(ref_size == capacity and header.rollback_index == meta['avb']['partitions']['boot']['rollback_index'] and
             header.algorithm_type == avb['ALGORITHMS'][meta['avb']['algorithm']].algorithm_type,
             'Release AVB reference and Linux manifest disagree')
        need(0 < args.image.stat().st_size <= capacity, 'Combined v2 image exceeds boot capacity')
        payload = args.image.read_bytes()
        if args.direct_macos:
            kernel = b4['macos_shim'](args.image)
            need(struct.unpack_from('<I', payload, 44)[0] == version, 'Direct boot OS version differs')
            need(struct.unpack_from('<I', payload, 1644)[0] == 1660, 'Invalid direct v2 header size')
            ksize, dsize = b4['u32'](payload, 8), b4['u32'](payload, 1648)
            start = PAGE + b4['align'](ksize)
            need(dsize > 0 and start + b4['align'](dsize) == len(payload), 'Invalid direct DTB extent')
            need((b4['u32'](payload, 12), b4['u32'](payload, 20), b4['u32'](payload, 32),
                  b4['u64'](payload, 1652)) == addresses, 'Direct boot load hints differ')
            need(not any(payload[64:576]) and not any(payload[608:1632]), 'Unexpected direct boot command line')
            digest_id = hashlib.sha1()
            for block in (kernel, b'', b'', b'', payload[start:start + dsize]):
                digest_id.update(block)
                digest_id.update(struct.pack('<I', len(block)))
            need(payload[576:596] == digest_id.digest(), 'Direct v2 ID differs')
            v2_id = digest_id.hexdigest()
        else:
            v2_id = check_payload(payload, linux, ramdisk, cmdline, version, addresses, b4)
        checksum = hashlib.sha256(payload).hexdigest()
        result_dir = work / 'sealed'
        result_dir.mkdir()
        sealed = result_dir / 'boot.img'
        sealed.write_bytes(payload)
        salt = hashlib.sha256(b'erhai-avb-salt\0boot\0' + bytes.fromhex(checksum)).hexdigest()
        algorithm = meta['avb']['algorithm'] if args.key else 'NONE'
        need(algorithm in ('NONE', 'SHA256_RSA4096'), 'Unsupported release signing algorithm')
        key_args = ['--key', str(args.key.resolve())] if args.key else []
        flags = ['--partition_name', 'boot', '--partition_size', str(capacity), '--algorithm', algorithm, *key_args,
                 '--hash_algorithm', descriptor.hash_algorithm, '--salt', salt, '--rollback_index', str(header.rollback_index),
                 '--rollback_index_location', str(header.rollback_index_location)]
        for index, (key, value) in enumerate(properties.items()):
            prop = work / f'prop-{index}'
            prop.write_bytes(value)
            flags.extend(['--prop_from_file', f'{key}:{prop}'])
        cli = [sys.executable, tool]
        subprocess.run([*cli, 'add_hash_footer', '--image', sealed, *flags], check=True)
        subprocess.run([*cli, 'verify_image', '--image', sealed, *key_args], check=True)
        result, new_header, new_hash, new_props, size = descriptors(avb, sealed)
        need(size == capacity and result.original_image_size == len(payload) and new_hash.image_size == len(payload),
             'AVB partition or payload length differs')
        need(new_header.algorithm_type == avb['ALGORITHMS'][algorithm].algorithm_type and
             new_hash.salt == bytes.fromhex(salt) and new_header.rollback_index == header.rollback_index and
             new_header.rollback_index_location == header.rollback_index_location and new_props == properties and
             new_header.release_string == header.release_string, 'AVB metadata differs')
        with sealed.open('rb') as stream:
            need(stream.read(len(payload)) == payload, 'AVB changed the v2 image')
            stream.seek(-avb['AvbFooter'].SIZE, os.SEEK_END)
            need(stream.read(4) == b'AVBf', 'Footer is not at the end of the partition')
            if args.key:
                aux_start = result.vbmeta_offset + avb['AvbVBMetaHeader'].SIZE + new_header.authentication_data_block_size
                stream.seek(aux_start + new_header.public_key_offset)
                public = stream.read(new_header.public_key_size)
                need(len(public) == 1032, 'Invalid embedded AVB RSA-4096 public key')
        report = dict(mode='direct-macos' if args.direct_macos else 'coexist', partition='boot', target_slot='a', image_bytes=size, payload_bytes=len(payload), payload_sha256=checksum,
                      linux_image_sha256=LINUX['image_sha256'],
                      v2_id=v2_id, os_version=version, rollback_index=header.rollback_index,
                      rollback_index_location=header.rollback_index_location, flags=new_header.flags,
                      avb_properties=list(new_props), avb_algorithm=algorithm, hash_algorithm=descriptor.hash_algorithm,
                      release_string=new_header.release_string, vbmeta_offset=result.vbmeta_offset,
                      vbmeta_bytes=result.vbmeta_size, footer_offset=size - avb['AvbFooter'].SIZE,
                      sha256=tools['digest'](sealed))
        if args.key:
            report['avb_public_key_sha256'] = hashlib.sha256(public).hexdigest()
        if args.linux_extra_cmdline:
            report['linux_extra_cmdline'] = args.linux_extra_cmdline
        (result_dir / 'seal.json').write_text(json.dumps(report, indent=2) + '\n')
        result_dir.rename(out)
        print(out / 'boot.img')


if __name__ == '__main__':
    main()
