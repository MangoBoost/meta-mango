######################################################################
# @brief   Build, extract and verify the signed field policy record
# Copyright (c) 2026 MangoBoost, Inc.
######################################################################
"""Authenticated field-policy producer. Extraction alone is not signature verification."""
import struct
from pathlib import Path

MAGIC = b"MBPOL001"
SIZE = 64
OPERATIONS = {"none": 0, "ppk-add": 1, "ppk-invalidate": 2, "id-revoke": 3}


def decode(record):
    if len(record) != SIZE:
        raise ValueError("policy record must be 64 bytes")
    magic, version, size, op, below, signer, target, digest = struct.unpack("<8s6I32s", record)
    if magic != MAGIC or version != 1 or size != SIZE or op not in OPERATIONS.values():
        raise ValueError("unsupported policy record")
    if signer > 2 or target > 2:
        raise ValueError("PPK slot outside 0..2")
    if (op == 3 and not 1 <= below <= 255) or (op != 3 and below):
        raise ValueError("invalid policy ID boundary")
    if op in (0, 3) and (target or any(digest)):
        raise ValueError("unused target fields must be zero")
    if op in (1, 2) and (target == signer or not any(digest)):
        raise ValueError("PPK operation requires a distinct target and nonzero hash")
    return dict(operation=op, below_id=below, signing_slot=signer,
                target_slot=target, target_hash=digest.hex())


def make_record(operation="none", *, below_id=0, signing_slot=0, target_slot=0, target_hash=bytes(32)):
    record = struct.pack("<8s6I32s", MAGIC, 1, SIZE, OPERATIONS[operation], below_id,
                         signing_slot, target_slot, target_hash)
    if len(target_hash) != 32:
        raise ValueError("target hash must be 32 bytes")
    decode(record)
    return record


def elf_sections(data, name, strict=False):
    if (strict and len(data) < 52) or data[:6] != b"\x7fELF\x01\x01":
        raise ValueError("expected little-endian ELF32")
    phoff, shoff = struct.unpack_from("<II", data, 28)
    phsize, phnum, shsize, shnum, names = struct.unpack_from("<5H", data, 42)
    if (phsize != 32 or shsize != 40 or names >= shnum or
            (strict and (phoff + phsize * phnum > len(data) or shoff + shsize * shnum > len(data)))):
        raise ValueError("unsupported ELF headers")
    sections = [struct.unpack_from("<10I", data, shoff + i * shsize) for i in range(shnum)]
    strings = sections[names]
    if strict and strings[4] + strings[5] > len(data):
        raise ValueError("invalid ELF section names")
    names_data = data[strings[4]:strings[4]+strings[5]]
    return [s for s in sections if names_data[s[0]:].split(b"\0", 1)[0] == name]


def elf_loaded(data, section, strict=False):
    _, _, _, address, offset, size, *_ = section
    phoff = struct.unpack_from("<I", data, 28)[0]
    phsize, phnum = struct.unpack_from("<2H", data, 42)
    loaded = False
    for i in range(phnum):
        typ, off, va, _, filesz, _, _, _ = struct.unpack_from("<8I", data, phoff+i*phsize)
        loaded |= (typ == 1 and off <= offset and offset+size <= off+filesz
                   and (not strict or off+filesz <= len(data)) and address == va+offset-off)
    return loaded


def inject_elf(source, output, record):
    """Patch only an allocated, file-backed ELF32 section covered by PT_LOAD."""
    decode(record)
    data = bytearray(Path(source).read_bytes())
    matches = elf_sections(data, b".field_policy")
    if len(matches) != 1:
        raise ValueError("material FW has no unique field-policy capability")
    _, typ, flags, address, offset, size, *_ = matches[0]
    if typ != 1 or not flags & 2 or size != SIZE or offset + size > len(data):
        raise ValueError("policy section is not allocated data")
    if not elf_loaded(data, matches[0]):
        raise ValueError("policy section is outside PT_LOAD")
    data[offset:offset+SIZE] = record
    Path(output).write_bytes(data)


def render_bif(text):
    """Keep metaheaders readable; policy is carried only by the SMC ELF."""
    import re
    match = re.search(r"metaheader\s*\{([^{}]*)\}", text)
    if not match or "authentication = rsa" not in match[1] or MAGIC.decode() in text:
        raise ValueError("expected RSA metaheader without an existing policy")
    body = re.sub(r"(?m)^\s*(encryption|blocks|keysrc|aeskeyfile)\s*=.*$", "", match[1])
    return text[:match.start()] + "metaheader {" + body + "}" + text[match.end():]


def verify_signed_policy(image, expected, trusted_ppk_hash, *, bootgen="bootgen"):
    """Verify Bootgen signatures against a trusted PPK; payload provenance binds the policy."""
    import hashlib
    import subprocess
    import tempfile
    if len(trusted_ppk_hash) != 32 or not any(trusted_ppk_hash):
        raise ValueError("trusted PPK hash required")
    decode(expected)
    data = Path(image).read_bytes()
    with tempfile.TemporaryDirectory(prefix="field-policy-verify-") as tmp:
        snapshot = Path(tmp) / "image.pdi"
        snapshot.write_bytes(data)
        iht = struct.unpack_from("<I", data, 0xc4)[0]
        cert = struct.unpack_from("<I", data, iht+72)[0]*4
        if hashlib.sha3_384(data[cert+64:cert+64+1028]).digest()[:32] != trusted_ppk_hash:
            raise ValueError("policy certificate PPK does not match trusted source")
        result = subprocess.run([bootgen, "-arch", "versal", "-verify", str(snapshot)],
                                capture_output=True, timeout=120, cwd=tmp)
        if result.returncode:
            raise ValueError("Bootgen authentication verification failed")
    return decode(expected)


def prepare(package, bif, record):
    """Prepare a private unpacked signing stage; never modify the source materials."""
    root = Path(package).resolve()
    record = bytes(record)
    decode(record)
    source = root / "mblp/files/mblp.elf"
    target = root / "mblp/files/mblp-policy.elf"
    text = (root / bif).read_text()
    if text.count("file = mblp/files/mblp.elf") != 1:
        raise ValueError("expected one operational SMC ELF in product BIF")
    inject_elf(source, target, record)
    (root / "field-policy.bin").write_bytes(record)
    text = text.replace("file = mblp/files/mblp.elf", "file = mblp/files/mblp-policy.elf")
    out = root / "bifs/bootgen_field_policy.bif"
    out.write_text(render_bif(text))
    return out.relative_to(root)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("bif")
    parser.add_argument("record", type=Path)
    args = parser.parse_args()
    print(prepare(args.package, args.bif, args.record.read_bytes()))
