######################################################################
# @brief   Track PPK slot state and apply PPK add/revoke
# Copyright (c) 2026 MangoBoost, Inc.
######################################################################
"""Private host slot inventory."""
import copy
import re


def key_hash(keys, reference, work):
    from _image_update import run
    path = (keys / reference).resolve(strict=True)
    if keys.resolve() not in path.parents or not path.is_file():
        raise ValueError('PPK signing reference escapes keys')
    (work / 'hash.bif').write_text(f'hash: {{ pskfile = {path} }}\n')
    run(['bootgen', '-arch', 'versal', '-image', 'hash.bif', '-efuseppkbits', 'ppk.txt'], work)
    value = (work / 'ppk.txt').read_text().strip().lower()
    if not re.fullmatch('[0-9a-f]{64}', value) or int(value, 16) == 0:
        raise ValueError('invalid Bootgen PPK hash')
    return value


def inventory(keys, info, work):
    from _key_manager_lib import KeyFile
    from _image_update import run
    kf = KeyFile(keys / 'efuse_keys.txt')
    slots = copy.deepcopy(info.get('ppk_slots'))
    if slots is None:
        value = key_hash(keys, 'RSA/psk1_rsa.pem', work)
        matches = [n for n in range(3) if (kf.value(f'PPK{n}_HASH') or '').lower() == value]
        signer = info.get('signing_slot')
        if signer is None and len(matches) == 1:
            signer = matches[0]
        if type(signer) is not int or signer not in matches:
            raise ValueError('missing/ambiguous current PPK')
        slots = []
        for n in range(3):
            digest = (kf.value(f'PPK{n}_HASH') or '').lower()
            digest = digest if re.fullmatch('[0-9a-f]{64}', digest) and int(digest, 16) else None
            slots.append(dict(hash=digest, registration='pending' if digest else 'empty', invalid='none',
                              psk='RSA/psk1_rsa.pem' if n == signer else None,
                              ssk='RSA/ssk1_rsa.pem' if n == signer else None))
    else:
        signer = info.get('signing_slot')
    if type(signer) is not int or signer not in range(3) or not isinstance(slots, list) or len(slots) != 3:
        raise ValueError('invalid PPK slot inventory')
    for n, slot in enumerate(slots):
        if (not isinstance(slot, dict) or slot.get('registration') not in ('empty', 'pending', 'confirmed')
                or slot.get('invalid') not in ('none', 'pending', 'confirmed')):
            raise ValueError('invalid PPK state')
        digest = slot.get('hash')
        if slot['registration'] == 'empty':
            if digest or slot.get('psk') or slot.get('ssk') or slot['invalid'] != 'none':
                raise ValueError('inconsistent empty PPK slot')
            if re.fullmatch('[0-9a-fA-F]{64}', kf.value(f'PPK{n}_HASH') or ''):
                raise ValueError('occupied PPK slot marked empty')
            continue
        if (not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest)
                or digest != (kf.value(f'PPK{n}_HASH') or '').lower()):
            raise ValueError('PPK slot hash differs from eFuse settings')
        if bool(slot.get('psk')) != bool(slot.get('ssk')):
            raise ValueError('incomplete signing pair')
        if slot.get('psk'):
            for attr in ('psk', 'ssk'):
                ref = slot[attr]
                if not isinstance(ref, str) or not re.fullmatch('[A-Za-z0-9_./-]+', ref):
                    raise ValueError('invalid signing reference')
                path = (keys / ref).resolve(strict=True)
                if keys.resolve() not in path.parents:
                    raise ValueError('signing reference escapes keys')
                run(['openssl', 'rsa', '-in', str(path), '-check', '-noout', '-passin', 'pass:'], work)
            if key_hash(keys, slot['psk'], work) != digest:
                raise ValueError('PPK private key/hash mismatch')
    if not slots[signer].get('psk') or slots[signer]['invalid'] != 'none':
        raise ValueError('current signer missing or invalid')
    return slots, signer


def change(keys, slots, signer, operation, target, work):
    from _key_manager_lib import KeyFile
    from _image_update import run
    source = signer
    if type(target) is not int or target not in range(3):
        raise ValueError('PPK slot must be in 0..2')
    if operation == 'ppk-add':
        if target == signer or slots[target]['registration'] != 'empty' or slots[target]['invalid'] != 'none':
            raise ValueError('PPK target occupied, invalid or current signer')
        directory = keys / f'ppk/slot-{target}'
        directory.mkdir(parents=True, mode=0o700)
        for name in ('psk', 'ssk'):
            run(['openssl', 'genrsa', '-out', str(directory / f'{name}.pem'), '4096'], work)
        slot = dict(psk=f'ppk/slot-{target}/psk.pem', ssk=f'ppk/slot-{target}/ssk.pem',
                    registration='pending', invalid='none')
        slot['hash'] = key_hash(keys, slot['psk'], work)
        slots[target] = slot
        kf = KeyFile(keys / 'efuse_keys.txt')
        kf.set_field(f'PPK{target}_HASH', slot['hash'].upper(), '')
        kf.write(keys / 'efuse_keys.txt')
    elif operation == 'ppk-revoke':
        if target != signer or slots[target]['invalid'] != 'none':
            raise ValueError('revoke target must be the current valid signer')
        candidates = [n for n, s in enumerate(slots) if n != target
                      and s['registration'] in ('pending', 'confirmed') and s['invalid'] == 'none']
        if len(candidates) != 1:
            raise ValueError('exactly one planned valid replacement PPK required')
        signer = candidates[0]
        if not slots[signer].get('psk'):
            raise ValueError('replacement PPK signing material missing')
        slots[target]['invalid'] = 'pending'
    return slots, source, signer
