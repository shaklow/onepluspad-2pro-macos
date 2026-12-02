#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Export verified source objects into a fresh board firmware build directory."""
import argparse
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]

def board_memory(config, layout=None):
    """Render the hardware DTS and return the matching UEFI physical window."""
    template = (ROOT / "boards/erhai/erhai.dts").read_text()
    marker = "/* XNU_RAM_REG */"
    node = re.search(r'\bmemory@([\da-fA-F]+)\s*\{[^}]*?' + re.escape(marker), template)
    if node is None or template.count(marker) != 1:
        raise ValueError("Expected one XNU_RAM_REG marker in the board memory node")
    if layout is None:
        raise ValueError('Supply the target memory map from tools/erhai-memory.py')
    base = layout['main'][0][0]
    size = layout['main'][-1][1] - base
    cells = ' '.join(f'{a >> 32:#x} {a & 0xffffffff:#x} {(b-a)>>32:#x} {(b-a)&0xffffffff:#x}' for a,b in layout['banks'])
    return base, size, template.replace('memory@' + node[1], f'memory@{layout["banks"][0][0]:x}').replace(marker, f'reg = <{cells}>;')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("uefi", "secpart", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    pins = tomllib.loads((ROOT / "pins/firmware.lock.toml").read_text())
    # linux0922/UniXNU-erhai's board package (see NOTICE).
    patch = (ROOT / "firmware/erhai/uefi-erhai.patch").read_bytes()
    args.output.mkdir(parents=True, exist_ok=False)
    for tree in pins["tree"]:
        path = tree["path"]
        destination = args.output / path
        destination.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=args.output) as archive:
            subprocess.run(["git", "-C", args.uefi / path, "archive", "--format=tar", tree["commit"]],
                           stdout=archive, check=True)
            archive.seek(0)
            with tarfile.open(fileobj=archive, mode="r:") as tar:
                tar.extractall(destination, filter="data")
    for directory, diff in [(args.output, patch)] + [
        (args.output / "Mu_Basecore", path.read_bytes()) for path in sorted(
            (args.output / "Resources/MuPatches").glob("*.patch"))]:
        subprocess.run(["patch", "--batch", "--forward", "--binary", "-s", "-p1"], cwd=directory, input=diff, check=True)
    subprocess.run([sys.executable, ROOT / "tools/fw-stage-profile.py", args.output, ROOT / "firmware/diagnostic",
                    args.secpart], check=True)

if __name__ == "__main__":
    main()
