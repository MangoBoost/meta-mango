######################################################################
# @brief   Sign field update images with an existing key set
# Copyright (c) 2026 MangoBoost, Inc.
######################################################################
"""Existing-key image generation; no provisioning or card access."""
from pathlib import Path
import re
import shutil
import subprocess
import struct

from _field_policy import make_record, prepare
from _material import validate_material
from _secure_release import ROLES, boundary, facts, package_release, signed_images

IV_NOTICE = ('IV safety: A-HWRoT only; every image uses the eFuse PLM IV. The IV is public '
             'in the boot header; RSA authenticates the image, and key rolling limits '
             'the red-key/PLM-IV block to the first 1728 bytes. PMC IVs are generated '
             'by Bootgen; the metaheader is authenticated plaintext. Stored AES/eFuse IV '
             'settings are preserved. S-HWRoT is unsupported; offline validation is not '
             'card boot evidence.')


def run(args, cwd, **kwargs):
    result = subprocess.run(args, cwd=cwd, capture_output=True, **kwargs)
    if result.returncode:
        # Bootgen diagnostics can contain keys: do not forward captured output.
        raise ValueError(f'image-update: {Path(args[0]).name} failed (status {result.returncode})')
    return result.stdout


def inputs(root, bif):
    text = re.sub(r'//[^\n]*', '', (root / bif).read_text())
    if re.search(r'\b(include|bootimage|boot_config|presign|spksignature|headersignature|compression)\b', text):
        raise ValueError('unsupported indirect/pre-signed/compressed signing input')
    refs = re.findall(r'\bfile\s*=\s*([^\s;}]+)', text)
    result = {}
    for name in refs:
        if not re.fullmatch(r'[A-Za-z0-9_./-]+', name):
            raise ValueError('unsupported BIF input path')
        path = (root / name).resolve(strict=True)
        if root not in path.parents or 'keys' in Path(name).parts:
            raise ValueError('BIF payload must be inside signing materials, outside keys')
        data = path.read_bytes()
        if data[16:24] == bytes.fromhex('665599aa584e4c58'):
            raise ValueError('nested boot images are not supported as field inputs')
        result[name] = data
    if not result:
        raise ValueError('empty signing inputs')
    return result


def payloads(data):
    if not data.startswith(b'\x7fELF'):
        return [data]
    if data[5] != 1 or data[4] not in (1, 2):
        raise ValueError('unsupported ELF input')
    if data[4] == 1:
        at = struct.unpack_from('<I', data, 28)[0]
        size, count = struct.unpack_from('<HH', data, 42)
        layout = '<8I'
    else:
        at = struct.unpack_from('<Q', data, 32)[0]
        size, count = struct.unpack_from('<HH', data, 54)
        layout = '<II6Q'
    result = []
    for i in range(count):
        ph = struct.unpack_from(layout, data, at+i*size)
        if ph[0] != 1:
            continue
        offset, length = (ph[1], ph[4]) if data[4] == 1 else (ph[2], ph[5])
        if offset+length > len(data):
            raise ValueError('truncated ELF segment')
        result.append(data[offset:offset+length])
    if not result:
        raise ValueError('ELF has no loadable payload')
    return result


def without_signatures(data):
    data = bytearray(data)
    word = lambda at: struct.unpack_from('<I', data, at)[0]
    mh = word(0xc4)
    ph = word(mh+16)*4
    certificates = [word(mh+72)*4] + [word(ph+i*128+52)*4 for i in range(word(mh+12))]
    for cert in certificates:
        data[cert+0x860:cert+3680] = bytes(3680-0x860)
    return data


def _source_plm_iv_ok(data, efuse_iv):
    """A source image from an earlier release may carry a rolled PLM IV: the
    upper 64 bits match the eFuse PLM_IV and only the last word differs.
    New images still need the exact eFuse PLM_IV."""
    return data[0x64:0x6C] == efuse_iv[:8]


class ImageUpdate:
    def __init__(self, source, material, *, revoke_upto=None, ppk_operation=None, ppk_target=None):
        from _key_manager_lib import efuse_data_read
        self.source, self.source_info = efuse_data_read(source)
        self.material = Path(material).resolve(strict=True)
        if revoke_upto is not None and (type(revoke_upto) is not int or not 0 <= revoke_upto <= 254):
            raise ValueError('revoke ID must be in 0..254')
        self.revoke_upto = revoke_upto
        self.ppk_operation, self.ppk_target = ppk_operation, ppk_target

    def build(self, stage):
        from _key_manager_lib import KeyFile, revoke_rows, private_exponent
        work = stage / 'work'
        work.mkdir(mode=0o700)
        root = work / 'package'
        root.mkdir()
        archive = work / 'material.tgz'
        shutil.copyfile(self.material, archive)
        validate_material(archive)
        # Validated archive entries are regular files/directories with confined paths.
        import tarfile
        import zipfile
        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as src:
                src.extractall(root)
        else:
            with tarfile.open(archive) as src:
                src.extractall(root)
        from _ppk_state import inventory, change
        slots, source_slot = inventory(stage / 'keys', self.source_info, work)
        source_ppk = slots[source_slot]['hash']
        slot = source_slot
        operation = getattr(self, 'ppk_operation', None)
        if operation:
            slots, source_slot, slot = change(stage / 'keys', slots, source_slot,
                                              operation, self.ppk_target, work)
        ppk = slots[slot]['hash']
        shutil.copytree(stage / 'keys', root / 'keys')
        # The material template names are aliases in private staging, never slot numbers.
        for attr, alias in (('psk', 'psk1_rsa.pem'), ('ssk', 'ssk1_rsa.pem')):
            shutil.copyfile(stage / 'keys' / slots[slot][attr], root / 'keys/RSA' / alias)
        kf = KeyFile(stage / 'keys/efuse_keys.txt')
        crypto = {name: bytes.fromhex(kf.value(name))
                  for name in ('AES_KEY', 'METAHEADER_IV', 'PLM_IV')}
        previous = {}
        release_info = self.source / 'release-info.json'
        if release_info.exists():
            import json
            previous = json.loads(release_info.read_text())
            if (previous.get('signing_slot', source_slot) != source_slot
                    or previous.get('signing_ppk', source_ppk) != source_ppk):
                raise ValueError('current signing key differs from source release metadata')
        mask = sum(v << (32*i) for i, v in enumerate(revoke_rows(kf)))
        ids = {rid for role in previous.get('roles', {}).values()
               for rid in role.get('revoke_ids', [])}
        retained = signed_images(self.source, previous)
        if retained:
            for role, data in retained.items():
                if not _source_plm_iv_ok(data, crypto['PLM_IV']):
                    raise ValueError(f'source {role} PLM IV differs from eFuse PLM_IV')
                snapshot = work / role
                snapshot.write_bytes(data)
                ids.update(facts(snapshot)['ids'])
        if (self.source / 'release.tar').exists():
            with tarfile.open(self.source / 'release.tar') as src:
                for role in ROLES & set(src.getnames()):
                    data = src.extractfile(role).read()
                    if not _source_plm_iv_ok(data, crypto['PLM_IV']):
                        raise ValueError(f'source {role} PLM IV differs from eFuse PLM_IV')
                    snapshot = work / role
                    snapshot.write_bytes(data)
                    ids.update(facts(snapshot)['ids'])
        for metadata in (self.source_info, previous):
            iv = metadata.get('iv_safety', {}).get('plm_iv')
            if iv is not None and (not isinstance(iv, str) or
                                   not re.fullmatch(r'[0-9A-Fa-f]{24}', iv) or
                                   bytes.fromhex(iv)[:8] != crypto['PLM_IV'][:8]):
                raise ValueError('source PLM IV metadata differs from eFuse PLM_IV')
        if len(ids) > 1:
            raise ValueError('source image IDs differ; cannot preserve a single image ID')
        rid = next(iter(ids)) if ids else mask.bit_length()
        if type(rid) is not int or not 0 <= rid <= 255 or mask & (1 << rid):
            raise ValueError('source image ID is invalid or revoked')
        target_mask = mask
        if self.revoke_upto is not None:
            target_mask |= (1 << (self.revoke_upto + 1)) - 1
            rid = target_mask.bit_length()
            if rid > 255:
                raise ValueError('no valid image ID remains')
            if target_mask == mask:
                raise ValueError('requested IDs already revoked; use image-update without --revoke')
            for i in range(8):
                kf.set_field(f'REVOKE_ID_{i}', f'{(target_mask >> (32*i)) & 0xffffffff:08X}', '')
            kf.write(stage / 'keys/efuse_keys.txt')
        self.key_bytes = {str(p.relative_to(stage / 'keys')): p.read_bytes()
                          for p in (stage / 'keys').rglob('*') if p.is_file()}
        policy = make_record('none', signing_slot=slot) if self.revoke_upto is None else make_record(
            'id-revoke', below_id=self.revoke_upto + 1, signing_slot=slot)
        if operation:
            policy = make_record('ppk-add' if operation == 'ppk-add' else 'ppk-invalidate',
                                 signing_slot=slot, target_slot=self.ppk_target,
                                 target_hash=bytes.fromhex(slots[self.ppk_target]['hash']))
        bif = Path('bifs/bootgen_secured.bif')
        text = (root / bif).read_text()
        text = re.sub(r'//[^\n]*', '', text)
        for attr, want in (('pskfile', 'keys/RSA/psk1_rsa.pem'),
                           ('sskfile', 'keys/RSA/ssk1_rsa.pem')):
            if re.findall(r'\b' + attr + r'\s*=\s*([^\s;}]+)', text) != [want]:
                raise ValueError('material must reference the current signing pair')
        for name in re.findall(r'\baeskeyfile\s*=\s*([^\s;}]+)', text):
            if not re.fullmatch(r'keys/AES/[A-Za-z0-9_-]+\.nky', name):
                raise ValueError('AES working files must remain inside private staging')
        def set_id(match):
            if match[1] == 'partition':
                for attr, value in (('encryption', 'aes'), ('keysrc', 'efuse_red_key')):
                    if not re.search(r'\b' + attr + r'\s*=\s*' + value + r'\b', match[2]):
                        raise ValueError('all operational inputs must use AES/eFuse red key')
                if ('pmcdata' not in match[2]
                        and not re.search(r'\bauthentication\s*=\s*rsa\b', match[2])):
                    raise ValueError('operational input lacks RSA authentication')
            body = re.sub(r'\brevoke_id\s*=\s*(0x[0-9a-fA-F]+|[0-9]+)', '', match[2])
            if re.search(r'\bauthentication\s*=\s*rsa\b', body):
                body += f'\n revoke_id = {rid}\n'
            return match[1] + ' {' + body + '}'
        text = re.sub(r'\b(metaheader|partition)\s*\{([^{}]*)\}', set_id, text)
        (root / bif).write_text(text)
        bif = prepare(root, bif, policy)
        plain = inputs(root, bif)
        patterns = [private_exponent(str(p)) for p in (stage / 'keys').rglob('*.pem')]
        loaded = [part for data in plain.values() for part in payloads(data)]
        for data in loaded:
            boundary(data, (crypto['AES_KEY'],))
            if any(p in data or p[::-1] in data for p in patterns):
                raise ValueError('private RSA material in signing input')
        engine = Path(__file__).with_name('_sign_secure_boot.sh')
        run(['bash', str(engine), '--field-product', str(root), str(bif), str(root / 'product.bin')],
            root)
        if inputs(root, bif) != plain:
            raise ValueError('signing input changed during generation')
        self.data = (root / 'product.bin').read_bytes()
        f = facts(root / 'product.bin')
        if f['encryption'][0] != 0xa5c3c5a3 or f['encryption'][1] != 0:
            raise ValueError('expected encrypted PLM and authenticated plaintext metaheader')
        for nky in [*(root / 'keys/AES').glob('*.nky'), *root.glob('*.nky')]:
            text = nky.read_text()
            key0 = re.search(r'Key 0\s+([0-9A-Fa-f]+);', text)
            iv0 = re.search(r'IV 0\s+([0-9A-Fa-f]+);', text)
            if not key0 or bytes.fromhex(key0[1]) != crypto['AES_KEY']:
                raise ValueError('generated encryption input does not preserve AES key')
            if not iv0 or len(bytes.fromhex(iv0[1])) != 12:
                raise ValueError('generated encryption input has invalid IV 0')
        plm_nky = root / 'keys/AES/mango_plm.nky'
        plm_nky_iv = re.search(r'IV 0\s+([0-9A-Fa-f]+);', plm_nky.read_text())
        if not plm_nky_iv or bytes.fromhex(plm_nky_iv[1]) != crypto['PLM_IV']:
            raise ValueError('mango_plm.nky IV 0 differs from eFuse PLM_IV')
        if self.data[0x64:0x70] != crypto['PLM_IV']:
            raise ValueError('image boot header PLM IV differs from eFuse PLM_IV')
        self.root, self.bif, self.plain, self.loaded = root, bif, plain, loaded
        self.plan = dict(operation='image-update' if self.revoke_upto is None else 'id-revoke',
                         policy=policy, source_mask=mask, target_mask=target_mask,
                         application_verified=False,
                         source_slot=source_slot, signing_slot=slot, source_ppk=source_ppk, signing_ppk=ppk,
                         ppk_slots=slots,
                         source_crypto=crypto, target_crypto=dict(crypto), security_change=self.revoke_upto is not None,
                         source_burn_request=kf.armed(),
                         current_burn_request=[] if self.revoke_upto is None else ['IdRevoke'],
                         iv_safety={'mode': 'A-HWRoT-only', 'plm_iv': crypto['PLM_IV'].hex(),
                                    'plm_iv_source': 'efuse', 'efuse_settings_preserved': True,
                                    'card_boot_verified': False, 'detail': IV_NOTICE},
                         roles={role: dict(ids=[rid], encryption=f['encryption']) for role in ROLES})

        if operation:
            self.plan.update(operation=operation, security_change=True,
                             target_slot=self.ppk_target, target_ppk=slots[self.ppk_target]['hash'],
                             current_burn_request=['PpkAdd' if operation == 'ppk-add' else 'PpkInvalidate'])

    def validate(self, stage):
        if self.key_bytes != {str(p.relative_to(stage / 'keys')): p.read_bytes()
                              for p in (stage / 'keys').rglob('*') if p.is_file()}:
            raise ValueError('source keys/settings changed')
        if inputs(self.root, self.bif) != self.plain:
            raise ValueError('generation input provenance changed')
        # Reuse the exact NKYs to bind inspected plaintext inputs to encrypted payloads.
        run(['bootgen', '-arch', 'versal', '-image', str(self.bif), '-w', '-o', 'replay.bin',
             '-p', 'xcvp1202'], self.root)
        original, replay = facts(self.root / 'product.bin'), facts(self.root / 'replay.bin')
        if (original != replay or without_signatures(self.data) !=
                without_signatures((self.root / 'replay.bin').read_bytes())):
            raise ValueError('encrypted generation replay differs from inspected inputs')
        def inspect(role, snapshot, verified):
            if snapshot.read_bytes() != self.data or verified != original:
                raise ValueError('generation snapshot mismatch')
            return self.loaded
        self.package(stage, inspect)

    def package(self, stage, inspect):
        package_release(stage, {role: self.data for role in ROLES}, self.plan,
                        secrets=(self.plan['source_crypto']['AES_KEY'],), inspect_payload=inspect,
                        material=self.material)
