#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Stage the Qualcomm audio processor and the board playback transport."""
import hashlib
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
AUDIO = PROJECT / 'drivers/soc/audio'
ADSP = PROJECT / 'drivers/soc/adsp'
CAPTURE = PROJECT / 'drivers/soc/audio-input'
LOCK = PROJECT / 'pins/audio.lock.toml'
PATCHES = [ADSP/'erhai-adsp.patch', AUDIO/'erhai-audioreach.patch']


def compiler_inputs():
    # compile_driver uses the native builder and its shared kext glue from driver-inputs.
    origins = tomllib.loads((PROJECT/'pins/kernel.lock.toml').read_text())['origin']
    builder = next(origin for origin in origins if origin['name'] == 'native')
    digest = hashlib.sha256(builder['commit'].encode())
    for path in ('tools/build-support/drivers.py', 'pins/kernel-build.lock.toml'):
        digest.update((PROJECT/path).read_bytes())
    return digest.digest()


def version():
    board = tomllib.loads((PROJECT/'boards/erhai/board.toml').read_text())
    digest = hashlib.sha256(repr((board['audio'], board['adsp'])).encode())
    digest.update(compiler_inputs())
    files = [LOCK, Path(__file__), PROJECT/'firmware/vendor/erhai/audio/aw88261_acf.bin']
    for folder in (AUDIO, ADSP, CAPTURE, PROJECT/'drivers/soc/audio-output'):
        files.extend(sorted(p for p in folder.rglob('*') if p.is_file() and p.suffix in ('.cpp', '.c', '.h', '.py', '.json', '.patch', '.toml')))
    for path in files:
        digest.update(path.read_bytes())
    return digest.hexdigest()


def stage(output, inputs, checkout):
    pin = tomllib.loads(LOCK.read_text())['source']
    wifi_pin = tomllib.loads((PROJECT/'pins/wifi.lock.toml').read_text())['source']
    shared = pin == wifi_pin
    tree = output / ('wifi-upstream' if shared else 'audio-upstream')
    checkout('wifi' if shared else 'audio', pin, inputs, tree)
    work = output / 'audio'
    work.mkdir(exist_ok=True)
    dest = work/'source'
    with tempfile.TemporaryDirectory(dir=work) as temp:
        root = Path(temp)/'source'
        root.mkdir()
        paths = ['package/PianoPower','package/PianoAudio','package/include',
                 'package/PianoWifi/WifiSmmuWindow.h','package/PianoWifi/WifiHw.h']
        with subprocess.Popen(['git','-C',tree,'archive',pin['commit'],*paths],stdout=subprocess.PIPE) as git:
            subprocess.run(['tar','-xf','-','-C',root],stdin=git.stdout,check=True)
            if git.wait():
                raise RuntimeError('Cannot export pinned audio driver sources')
        for patch in PATCHES:
            subprocess.run(['patch','--batch','--fuzz=0','-p1','-i',patch],cwd=root,check=True)
        if dest.exists():
            shutil.rmtree(dest)
        root.rename(dest)
