######################################################################
# @brief   Validate signed images and publish the signed result
# Copyright (c) 2026 MangoBoost, Inc.
######################################################################
"""Offline validation and packaging; never evidence of card programming or boot."""
import hashlib
import json
from pathlib import Path
import struct
import tempfile

from _field_policy import decode, verify_signed_policy

ROLES = {'SECURED_GOLDEN.BIN', 'SECURED_PRIMARY.BIN'}
INIT = 'INIT_PROVISION.BIN'
LIMIT = 152 * 1024 * 1024
BLOB = b'MEFK\x01\x00\x18\x00'
OPS = {'init': 0, 'image-update': 0, 'id-revoke': 3, 'ppk-add': 1, 'ppk-revoke': 2}


def boundary(data, secrets=(), *, provision=False):
    if b'PRIVATE KEY-----' in data or b'AUTH_JTAG' in data:
        raise ValueError('forbidden private key or AUTH_JTAG payload')
    if not provision and BLOB in data:
        raise ValueError('initial provisioning key blob in operational payload')
    for key in secrets:
        if not key:
            raise ValueError('empty secret scan pattern')
        forms = (key, key[::-1], b''.join(key[i:i+4][::-1] for i in range(0, len(key), 4)),
                 key.hex().encode(), key.hex().upper().encode())
        if not provision and any(value in data for value in forms):
            raise ValueError('secret payload in deployment artifact')


def facts(image):
    data = Path(image).read_bytes()
    if not 0 < len(data) <= LIMIT:
        raise ValueError('image exceeds slot size limit')
    def word(at):
        if at < 0 or at + 4 > len(data):
            raise ValueError('truncated PDI')
        return struct.unpack_from('<I', data, at)[0]
    def header(at):
        if at + 128 > len(data) or sum(struct.unpack_from('<32I', data, at)) & 0xffffffff != 0xffffffff:
            raise ValueError('invalid PDI header checksum')
    if word(16) != 0xaa995566 or word(20) != 0x584c4e58:
        raise ValueError('not a Versal PDI')
    mh = word(0xc4)
    header(mh)
    # The SMC's walker of a signed image takes at most 20 partitions.
    if word(mh) != 0x40000 or word(mh+64) or not 0 < word(mh+12) <= 20:
        raise ValueError('unsupported/encrypted metaheader')
    count, start = word(mh+12), word(mh+16)*4
    certs = [word(mh+72)*4]
    encryption, payloads = [], []
    for i in range(count):
        ph = start+i*128
        header(ph)
        cert, at, size = word(ph+52)*4, word(ph+32)*4, word(ph+4)*4
        if not cert or at+size > len(data):
            raise ValueError('unsigned or truncated partition')
        certs.append(cert)
        encryption.append(word(ph+68))
        payloads.append(data[at:at+size])
    if any(not c or c+3680 > len(data) or word(c) != 0x115 for c in certs):
        raise ValueError('unsupported authentication certificate')
    hashes = {hashlib.sha3_384(data[c+64:c+1092]).hexdigest()[:64] for c in certs}
    ids = {word(c+4) for c in certs}
    if len(hashes) != 1 or any(i > 255 for i in ids):
        raise ValueError('inconsistent PPK or invalid revoke ID')
    return dict(ppk=hashes.pop(), ids=sorted(ids),
                encryption=[word(24), word(mh+64), *encryption],
                payloads=payloads)


def validate_images(images, plan, *, secrets=(), private_patterns=(), inspect_payload=None, bootgen='bootgen'):
    """inspect_payload(role, snapshot, facts) returns verified plaintext inputs, or raises.
    It must bind decrypted bytes and generation input provenance to this exact snapshot."""
    op = plan['operation']
    if op not in OPS or set(images) != set(plan['roles']):
        raise ValueError('unsupported operation or role set')
    allowed = ROLES | ({INIT} if op == 'init' else set())
    required = ROLES | {INIT} if op == 'init' else ROLES
    if not required <= set(images) <= allowed:
        raise ValueError('missing or forbidden image role')
    source_mask, target_mask = plan['source_mask'], plan['target_mask']
    if not 0 <= source_mask <= target_mask < 2**256 or source_mask & ~target_mask:
        raise ValueError('invalid or decreasing revoke mask')
    policy = decode(plan['policy'])
    expected_mask = source_mask | ((1 << policy['below_id'])-1) if op == 'id-revoke' else source_mask
    if policy['operation'] != OPS[op] or target_mask != expected_mask:
        raise ValueError('policy operation/revoke mask differs from plan')
    if policy['signing_slot'] != plan['signing_slot']:
        raise ValueError('policy signing slot differs from plan')
    if not plan['target_crypto'] or (op != 'init' and not plan['source_crypto']):
        raise ValueError('source/target AES and IV evidence required')
    if inspect_payload is None or not secrets:
        raise ValueError('generation input tracing and secret scan inputs required')
    for state in ([plan['target_crypto']] if op == 'init' else
                  [plan['source_crypto'], plan['target_crypto']]):
        if set(state) != {'AES_KEY', 'METAHEADER_IV', 'PLM_IV'} or any(
                len(state[k]) != (32 if k == 'AES_KEY' else 12) for k in state):
            raise ValueError('incomplete AES/IV preservation evidence')
    if plan['target_crypto']['AES_KEY'] not in secrets:
        raise ValueError('AES payload scan input missing')
    if op != 'init' and plan['source_crypto'] != plan['target_crypto']:
        raise ValueError('AES/IV preservation failed')
    if op in ('ppk-add', 'ppk-revoke') and (
            policy['target_slot'] != plan['target_slot'] or policy['target_hash'] != plan['target_ppk']):
        raise ValueError('policy target PPK differs from plan')
    if ((op != 'ppk-revoke' and plan['source_slot'] != plan['signing_slot']) or
            (op == 'ppk-revoke' and (plan['source_slot'] != plan['target_slot'] or
                                    plan['source_ppk'] != plan['target_ppk']))):
        raise ValueError('source/target PPK slot transition differs from plan')
    if op not in ('init', 'ppk-revoke') and plan['source_ppk'] != plan['signing_ppk']:
        raise ValueError('unexpected signing PPK change')
    if op in ('ppk-add', 'ppk-revoke'):
        slots = plan.get('ppk_slots', [])
        if len(slots) != 3:
            raise ValueError('PPK slot state required')
        signer, target = slots[plan['signing_slot']], slots[plan['target_slot']]
        if (signer['hash'] != plan['signing_ppk'] or signer['invalid'] != 'none'
                or target['hash'] != plan['target_ppk']):
            raise ValueError('PPK slot state differs from signing/target plan')
        if op == 'ppk-add' and (target['registration'] != 'pending' or target['invalid'] != 'none'):
            raise ValueError('PPK add must only plan registration')
        if op == 'ppk-revoke' and (target['invalid'] != 'pending' or signer['registration'] not in ('pending', 'confirmed')):
            raise ValueError('PPK revoke requires a planned valid replacement')
    results = {}
    with tempfile.TemporaryDirectory(prefix='release-verify-') as tmp:
        for role, data in images.items():
            snapshot = Path(tmp) / role
            if not 0 < len(data) <= LIMIT:
                raise ValueError('image exceeds slot size limit')
            snapshot.write_bytes(data)
            boundary(data, secrets, provision=role == INIT)
            for pattern in private_patterns:
                if pattern in data or pattern[::-1] in data:
                    raise ValueError('private RSA material in deployment image')
            if role == INIT:
                if inspect_payload(role, snapshot, None) is not True:
                    raise ValueError('initial provisioning verification failed')
                if snapshot.read_bytes() != data:
                    raise ValueError('provisioning inspector modified snapshot')
                results[role] = {'validation': 'initial provisioning callback; not field authentication'}
                continue
            f = facts(snapshot)
            want = plan['roles'][role]
            if f['ppk'] != plan['signing_ppk'] or f['ids'] != want['ids'] or f['encryption'] != want['encryption']:
                raise ValueError('image PPK/revoke ID/encryption differs from plan')
            if any(target_mask & (1 << i) for i in f['ids']):
                raise ValueError('image needs a revoked ID')
            verify_signed_policy(snapshot, plan['policy'], bytes.fromhex(plan['signing_ppk']), bootgen=bootgen)
            payloads = inspect_payload(role, snapshot, f)
            if not payloads:
                raise ValueError('payload inspection unavailable')
            if snapshot.read_bytes() != data:
                raise ValueError('payload inspector modified verified snapshot')
            if sum(payload.count(plan['policy']) for payload in payloads) != 1:
                raise ValueError('resident SMC policy differs from plan')
            for payload in payloads:
                if any(p in payload or p[::-1] in payload for p in private_patterns):
                    raise ValueError('private RSA material in payload')
                boundary(payload, secrets)
            results[role] = {'ppk': f['ppk'], 'revoke_ids': f['ids'], 'encryption': f['encryption'],
                             'validation': 'Bootgen signatures and policy; offline only'}
    return results


def package_release(stage, images, plan, *, secrets, inspect_payload, material,
                    bootgen='bootgen'):
    """Validate image snapshots and publish the signed result <T>-signed/.
    Keep temporary keys/logs under stage/work; only keys and release metadata survive."""
    import shutil
    stage = Path(stage)
    from _key_manager_lib import private_exponent
    private_patterns = [private_exponent(str(p)) for p in (stage / 'keys').rglob('*.pem')]
    verified = validate_images(images, plan, secrets=secrets, private_patterns=private_patterns,
                               inspect_payload=inspect_payload, bootgen=bootgen)
    from _key_manager_lib import load_fwtool
    footer = load_fwtool(str(Path(__file__).resolve().parents[2] / 'gen_sha_footer.py'), 'release_footer')
    packaged = {}
    for name, data in images.items():
        if footer.find_trailing_footer(data) is None:
            data += b'\0' * ((-len(data)) % footer.DEFAULT_ALIGN)
            data += footer.build_footer(data)
        if len(data) > 152 * 1024 * 1024:
            raise ValueError('boot image with footer exceeds transfer limit')
        packaged[name] = data
    images = packaged
    metadata = {k: plan[k] for k in ('operation', 'source_mask', 'target_mask', 'source_ppk',
                                    'signing_ppk', 'signing_slot')}
    for key in ('security_change', 'iv_safety', 'source_burn_request', 'current_burn_request',
                'confidential', 'init_plan', 'application_verified', 'ppk_slots', 'target_slot', 'target_ppk'):
        if key in plan:
            metadata[key] = plan[key]
    metadata['source_slot'] = plan.get('source_slot')
    metadata['context'] = 'generation'
    metadata['payload_provenance'] = 'generation-inputs'
    metadata['encrypted_payload_inspected'] = True
    metadata.update(format='mango-secure-release/1', policy=decode(plan['policy']), roles=verified,
                    trust='auxiliary planning only; SMC resident policy controls burn',
                    files={name: hashlib.sha256(data).hexdigest() for name, data in images.items()})
    metadata['payload_inspections'] = {
        name: {'image_sha256': hashlib.sha256(
            data[:footer.find_trailing_footer(data)]).hexdigest(),
               'result': 'passed', 'method': metadata['payload_provenance']}
        for name, data in images.items() if name in ROLES}
    inventory = dict(images)
    for name, data in inventory.items():
        boundary(data, secrets, provision=name == INIT)
    with tempfile.TemporaryDirectory(prefix='.release-', dir=stage) as tmp:
        work = stage / 'work'
        if work.exists():
            shutil.rmtree(work)
        if set(p.name for p in stage.iterdir()) - {'keys', Path(tmp).name}:
            raise ValueError('unclassified build files/logs remain in stage')
        metadata['files'] = {name: hashlib.sha256(data).hexdigest()
                             for name, data in inventory.items()}
        from _material import NAME_SUFFIX, check_name
        check_name(material)
        name = Path(material).name
        prefix = name[:-len(NAME_SUFFIX)]
        metadata['material_name'] = name
        metadata['material_sha256'] = hashlib.sha256(Path(material).read_bytes()).hexdigest()
        signed = stage / (prefix + '-signed')
        if signed.exists():
            raise ValueError('signed result already exists')
        result = Path(tmp) / signed.name
        (result / 'signing').mkdir(parents=True, mode=0o700)
        for role in ROLES:
            (result / role).write_bytes(inventory[role])
        notes = (f"# Secure image signed result\n\n"
                 f"Operation: {plan['operation']}\n"
                 f"Materials: {name}\n"
                 f"Golden and Primary are signed with the same key set.\n")
        if INIT in inventory:
            # The wrapper makes the blank-card tar from this signed result.
            init_dir = result / 'init'
            init_dir.mkdir(mode=0o700)
            (init_dir / INIT).write_bytes(inventory[INIT])
            init_notes = (notes + f'\nwrap-package.sh creates {prefix}-init.tar from this image and '
                          'the two secured BINs. INIT_PROVISION.BIN contains AES provisioning material; '
                          'keep it restricted. Flash it as the temporary Primary, '
                          'verify boot, then install SECURED_PRIMARY.BIN.\n')
            (init_dir / 'FLASH_NOTES.md').write_text(init_notes)
            notes += (f'\nBlank card: run wrap-package.sh to create {prefix}-init.tar '
                      'for mango-ctl -s init; see init/FLASH_NOTES.md.\n')
        (result / 'FLASH_NOTES.md').write_text(notes)
        (result / 'signing/signer').write_text(
            f"key_manager\n{plan['operation']} in {stage.parent}\n")
        (result / 'signing/package_sha256').write_text(metadata['material_sha256'] + '\n')
        record = json.dumps(metadata, indent=2) + '\n'
        (result / 'signing/release-info.json').write_text(record)
        _write_sums(result)
        for path in result.rglob('*'):
            path.chmod(0o700 if path.is_dir() else 0o600)
        result.rename(signed)
        (stage / 'release-info.json').write_text(record)
    return metadata


def _write_sums(root, *, exclude_init=False):
    files = sorted(p for p in root.rglob('*') if p.is_file() and p.name != 'SHA256SUMS'
                   and not (exclude_init and 'init' in p.relative_to(root).parts))
    (root / 'SHA256SUMS').write_text(''.join(
        f'{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(root)}\n'
        for path in files))


def signed_images(root, info):
    """Read a retained modern result and bind its image bytes to release metadata."""
    name = info.get('material_name')
    if (not isinstance(name, str) or Path(name).name != name or
            not name.endswith('-signing-materials.tgz')):
        return None
    signed = Path(root) / (name[:-len('-signing-materials.tgz')] + '-signed')
    if not signed.exists():
        return None
    if not signed.is_dir() or signed.is_symlink():
        raise ValueError('invalid signed result directory')
    if json.loads((signed / 'signing/release-info.json').read_text()) != info:
        raise ValueError('signed result metadata differs from source record')
    if (signed / 'signing/package_sha256').read_text().strip() != info.get('material_sha256'):
        raise ValueError('signed result materials hash differs from source record')
    expected = {}
    for path in signed.rglob('*'):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError('invalid signed result entry')
        if path.is_file() and path != signed / 'SHA256SUMS':
            expected[str(path.relative_to(signed))] = hashlib.sha256(path.read_bytes()).hexdigest()
    lines = (signed / 'SHA256SUMS').read_text().splitlines()
    actual = {}
    for line in lines:
        if len(line) < 67 or line[64:66] != '  ' or line[66:] in actual:
            raise ValueError('invalid signed result SHA256SUMS')
        actual[line[66:]] = line[:64]
    if actual != expected:
        raise ValueError('signed result SHA256SUMS differs from files')
    images = {role: (signed / role).read_bytes() for role in ROLES}
    if {role: hashlib.sha256(data).hexdigest() for role, data in images.items()} != {
            role: info['files'][role] for role in ROLES}:
        raise ValueError('signed images differ from source release metadata')
    return images

