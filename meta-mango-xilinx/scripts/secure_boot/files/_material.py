######################################################################
# @brief   Validate secure boot signing-materials archives
# Copyright (c) 2026 MangoBoost, Inc.
######################################################################
"""Validate signing inputs without extracting them.

The name only gates entry (check_name): *-signing-materials.tgz. The old
*-secured-img.tgz is refused. Contents are validated regardless of name."""
import fnmatch
import hashlib
from pathlib import PurePosixPath
import re
import sys
import tarfile
import zipfile

REQUIRED = (
    'images/linux/boot.scr', 'images/linux/image.ub',
    'bifs/bootgen_secured.bif', 'bifs/bootgen_provision.bif',
    'bifs/bootgen_provision_secured.bif', 'bifs/_selftest.bif',
    'common/files/psmfw.elf', 'common/files/plm.elf', 'common/fw-tool.py',
    'mblp/files/bl31.elf', 'mblp/files/u-boot.elf', 'mblp/files/u-boot.dtb',
    'mblp/files/mblp.elf',
    'nonsecured/BOOT_PROVISION.BIN',
)


NAME_SUFFIX = '-signing-materials.tgz'


def check_name(path):
    name = PurePosixPath(str(path)).name
    if not name.endswith(NAME_SUFFIX):
        raise ValueError(f'{name}: signing materials must be named *{NAME_SUFFIX}')


def safe_name(name):
    path = PurePosixPath(name)
    if path.is_absolute() or '..' in path.parts:
        raise ValueError(f'unsafe material path: {name}')
    return str(path)


def validate_material(path):
    try:
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as archive:
                files = {}
                for entry in archive.infolist():
                    name = safe_name(entry.filename)
                    if entry.is_dir():
                        continue
                    if (entry.external_attr >> 16) & 0o170000 == 0o120000 or name in files:
                        raise ValueError(f'invalid material entry: {name}')
                    files[name] = archive.read(entry)
        else:
            with tarfile.open(path, 'r:*') as archive:
                files = {}
                for entry in archive:
                    name = safe_name(entry.name)
                    if entry.isdir():
                        continue
                    if not entry.isfile() or name in files:
                        raise ValueError(f'invalid material entry: {name}')
                    files[name] = archive.extractfile(entry).read()
    except (tarfile.TarError, zipfile.BadZipFile) as exc:
        raise ValueError(f'invalid signing-materials archive: {exc}') from exc
    for name in (*REQUIRED, 'manifest.txt'):
        if not files.get(name):
            raise ValueError(f'missing or empty signing material: {name}')
    for name in files:
        if name.startswith('keys/') or any(fnmatch.fnmatch(PurePosixPath(name).name, pat)
                for pat in ('*.pem', '*.nky', '*.key', 'secret_key*', 'efuse_keys*',
                            'ppk0_hash*', 'authenticatedJtagImage*')):
            raise ValueError(f'key material is forbidden: {name}')
    if 'images/linux/BOOT.BIN' in files:
        raise ValueError('signing materials must not carry images/linux/BOOT.BIN')
    manifest = files['manifest.txt'].decode('utf-8')
    target = re.search(r'^id_code\s*:\s*(\S+)\s+device=xcvp1202\b', manifest, re.M)
    if not target:
        raise ValueError('manifest target must be device=xcvp1202')
    if not re.search(r'^\.efuse_keys\s*:\s*unprogrammed', manifest, re.M):
        raise ValueError('manifest must record unprogrammed provisioning key slots')
    listed = {}
    for digest, name in re.findall(r'^([0-9a-f]{64})  (.+)$',
                                  manifest.partition('--- files ---')[2], re.M):
        name = safe_name(name)
        if name not in files or hashlib.sha256(files[name]).hexdigest() != digest:
            raise ValueError(f'material manifest hash mismatch: {name}')
        listed[name] = digest
    for name in REQUIRED:
        if name not in listed:
            raise ValueError(f'material missing from manifest: {name}')
    if not any(n.startswith('common/pdi_files/') and files[n] for n in listed):
        raise ValueError('missing hardware signing materials: common/pdi_files/')
    for name in REQUIRED:
        if not name.endswith('.bif'):
            continue
        bif = re.sub(r'//[^\n]*', '', files[name].decode('utf-8'))
        ids = re.findall(r'\bid_code\s*=\s*(\w+)', bif)
        if ids != [target.group(1)]:
            raise ValueError(f'BIF target differs from manifest: {name}')
        refs = re.findall(r'\bfile\s*=\s*([^\s;}]+)', bif)
        if not refs:
            raise ValueError(f'BIF has no signing inputs: {name}')
        for ref in refs:
            ref = safe_name(ref.strip('"'))
            if not files.get(ref) or ref not in listed:
                raise ValueError(f'BIF input missing or unlisted: {ref}')


if __name__ == '__main__':
    try:
        check_name(sys.argv[1])
        validate_material(sys.argv[1])
    except (OSError, ValueError) as exc:
        sys.exit(f'invalid signing materials: {exc}')
    print('Signing materials validated (contents and manifest).')
