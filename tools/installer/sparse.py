# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Android sparse RAW/FILL images. FILL zeros replace stale filesystem bytes."""
import hashlib
import struct
from pathlib import Path

BLOCK = 4096
MAGIC = 0xED26FF3A


def logical_size(path):
    with Path(path).open('rb') as stream:
        header = stream.read(28)
    if len(header) == 28 and struct.unpack_from('<I', header)[0] == MAGIC:
        magic, major, minor, fh, ch, block, total, chunks, crc = struct.unpack('<IHHHHIIII', header)
        if major != 1 or fh != 28 or ch != 12 or block != BLOCK:
            raise ValueError('Unsupported sparse image format')
        return block * total
    return Path(path).stat().st_size


def encode(source, destination, first_lba=None):
    """Stream conversion; patch FAT32 hidden-sector fields when installing ESP."""
    size = Path(source).stat().st_size
    if size % BLOCK:
        raise ValueError('Image must have a 4 KiB logical length')
    content_hash = hashlib.sha256()
    with Path(source).open('rb') as src, Path(destination).open('wb') as dst:
        dst.write(bytes(28))
        chunks = 0
        while data := src.read(4 * 1024 * 1024):
            offset = src.tell() - len(data)
            if first_lba is not None:
                if offset == 0:
                    if data[82:90] != b'FAT32   ' or struct.unpack_from('<H', data, 11)[0] != BLOCK:
                        raise ValueError('Expected a 4 KiB-sector FAT32 ESP')
                    backup = struct.unpack_from('<H', data, 50)[0] * BLOCK
                patch = bytearray(data)
                for at in (28, backup + 28):
                    if offset <= at < offset + len(patch):
                        struct.pack_into('<I', patch, at - offset, first_lba)
                data = bytes(patch)
            content_hash.update(data)
            count = len(data) // BLOCK
            # All-zero extents are explicit FILL, never DONT_CARE on reused space.
            if data == bytes(len(data)):
                dst.write(struct.pack('<HHIII', 0xCAC2, 0, count, 16, 0))
            else:
                dst.write(struct.pack('<HHII', 0xCAC1, 0, count, 12 + len(data)))
                dst.write(data)
            chunks += 1
        dst.seek(0)
        dst.write(struct.pack('<IHHHHIIII', MAGIC, 1, 0, 28, 12, BLOCK, size // BLOCK, chunks, 0))
    return content_hash.hexdigest()


def overlay_header_block(partition_bytes, data_bytes):
    blocks = partition_bytes // BLOCK
    if blocks < 1 or partition_bytes % BLOCK:
        raise ValueError('Data partition is not a whole number of blocks')
    pages = -(-data_bytes // BLOCK)
    window = 1 + -(-pages // 32768) + pages
    if window > blocks:
        raise ValueError('Data does not fit its partition')
    return blocks - window


def empty_overlay(path, partition_bytes, data_bytes):
    # A blank store for the driver to expand the packed seed into. The driver puts its window (header block, presence
    # bitmap, one block per Data page) at the end of the partition, so the header block to clear is partition blocks
    # minus window blocks, not block 0; a reinstall over the same layout otherwise found the previous store intact.
    # The image spans the whole partition (zero blocks where the header can be, DONT_CARE between): given a shorter
    # image, this bootloader writes zeros over the rest of the partition, five minutes and 185 GB of writes.
    blocks = partition_bytes // BLOCK
    header = overlay_header_block(partition_bytes, data_bytes)
    chunks = [(0xCAC2, 1)] + ([(0xCAC3, header - 1)] if header > 1 else []) + ([(0xCAC2, 1)] if header else [])
    if header + 1 < blocks:
        chunks.append((0xCAC3, blocks - header - 1))
    data = struct.pack('<IHHHHIIII', MAGIC, 1, 0, 28, 12, BLOCK, blocks, len(chunks), 0)
    for kind, count in chunks:
        data += struct.pack('<HHII', kind, 0, count, 16 if kind == 0xCAC2 else 12) + (struct.pack('<I', 0) if kind == 0xCAC2 else b'')
    Path(path).write_bytes(data)
