#!/usr/bin/env python3
# Copyright (c) 2026 MangoBoost, Inc.
"""Helpers for key_manager.sh. Parsing, slot choice, BIF editing and image checks live
here so the shell script only sequences runs. Nothing in this file prints a key
value: keys are identified by the first 12 hex digits of their sha256.

Every subcommand exits 0 on success and 1 with a message on stderr otherwise.
"""
import argparse
import ctypes
from contextlib import contextmanager
import json
import shutil
from pathlib import Path
import hashlib
import importlib.util
import os
import re
import struct
import subprocess
import sys
import stat
import tempfile

# Versal key-source words as stored in the image (read little-endian).
KEYSRC_NONE = 0x00000000
KEYSRC_EFUSE_RED = 0xA5C3C5A3

# Boot header / IHT offsets, confirmed against 'bootgen -read'.
BH_KEYSRC = 0x18
BH_METAHDR_OFF = 0xC4
PLM_AC_OFF = 0xF80
IHT_TOTAL_IMAGES = 0x04
IHT_TOTAL_PARTS = 0x0C
IHT_KEYSRC = 0x40
IHT_HDR_AC = 0x48           # words
AC_PPK = 0x40
AC_PPK_LEN = 0x404          # mod 512 + mod ext 512 + exp 4

NO_VALUE = ('-', '0', '')
LINE_RE = re.compile(r'^([A-Z0-9_]+)\s*=\s*([^#]*?)\s*(?:#\s?(.*))?$')
HEADER_KEYS = ('FORMAT', 'GENERATED', 'PROJECT', 'ARMED')

EFUSE_INPUT = {'AES_KEY', 'METAHEADER_IV', 'PLM_IV'} | {f'PPK{i}_HASH' for i in range(3)} | {f'REVOKE_ID_{i}' for i in range(8)}


def die(msg):
    print(f"key_manager: {msg}", file=sys.stderr)
    sys.exit(1)


def fid(data):
    """Identifier for key material: sha256 prefix, never the value."""
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()[:12]

def read_hex(path, nibbles):
    try:
        txt = open(path).read()
    except OSError as e:
        die(f"cannot read {path}: {e}")
    m = re.search(r'[0-9A-Fa-f]{%d}' % nibbles, txt)
    if not m:
        die(f"no {nibbles}-hex value in {path}")
    v = m.group(0).upper()
    if set(v) == {'0'}:
        die(f"{path}: value is all zeros")
    return v


def load_fwtool(path, name='fwtool'):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --------------------------------------------------------------- key files
class KeyFile:
    """A mango-efuse-keys/1 file as lines, so it can be rewritten in place."""

    def __init__(self, path):
        self.path = path
        try:
            self.lines = open(path).read().splitlines()
        except OSError as e:
            die(f"cannot read {path}: {e}")
        self.header, self.fields = {}, {}      # name -> (index, value, comment)
        for i, raw in enumerate(self.lines):
            if re.search(r'#\s*armed\s*:', raw, re.I):
                die(f'{path}:{i + 1}: legacy ARMED comment requires explicit conversion')
            if raw.lstrip().startswith('#') or not raw.strip():
                continue
            m = LINE_RE.match(raw.strip())
            if not m:
                die(f"{path}:{i + 1}: not 'NAME = VALUE': {raw!r}")
            name, value, comment = m.group(1), m.group(2).strip(), (m.group(3) or '').strip()
            if name in HEADER_KEYS:
                if name in self.header:
                    die(f'{path}:{i + 1}: duplicate {name}')
                self.header[name] = (i, value)
            else:
                if name not in EFUSE_INPUT:
                    die(f'{path}:{i + 1}: removed/unknown field {name}; explicit legacy conversion required')
                if name in self.fields:
                    die(f"{path}:{i + 1}: {name} appears twice")
                self.fields[name] = (i, value, comment)
        if self.header.get('FORMAT', (0, ''))[1] != 'mango-efuse-keys/1':
            die(f"{path}: FORMAT is not mango-efuse-keys/1")

        if any(n not in EFUSE_INPUT for n in self.armed()):
            die(f'{path}: unsupported ARMED field; explicit legacy conversion required')

    def value(self, name):
        v = self.fields.get(name, (0, '-', ''))[1]
        return None if v in NO_VALUE else v.upper()

    def armed(self):
        v = self.header.get('ARMED', (0, ''))[1]
        return [] if v in ('', '<none>') else v.split()

    def set_header(self, key, value):
        if key in self.header:
            i = self.header[key][0]
            self.lines[i] = f"{key:<9} = {value}"
        else:
            self.lines.insert(1, f"{key:<9} = {value}")
            self.__init__from_lines()

    def __init__from_lines(self):
        tmp = self.lines
        self.header, self.fields = {}, {}
        for i, raw in enumerate(tmp):
            if raw.lstrip().startswith('#') or not raw.strip():
                continue
            m = LINE_RE.match(raw.strip())
            name, value, comment = m.group(1), m.group(2).strip(), (m.group(3) or '').strip()
            if name in HEADER_KEYS:
                self.header[name] = (i, value)
            else:
                self.fields[name] = (i, value, comment)

    def set_field(self, name, value, comment):
        line = f"{name:<17} = {value}" + (f"   # {comment}" if comment else '')
        if name in self.fields:
            self.lines[self.fields[name][0]] = line
        else:
            self.lines.append(line)
        self.__init__from_lines()

    def insert_comment(self, text_lines):
        """After the header block, before the first comment/field."""
        at = max(i for i, _ in self.header.values()) + 1
        self.lines[at:at] = ['#'] + [f"# {t}" if t else '#' for t in text_lines] + ['#']
        self.__init__from_lines()

    def write(self, path):
        body = '\n'.join(self.lines) + '\n'
        if re.search(r'#[^\n]*\barmed\s*:', body, re.I):
            die(f"refusing to write {path}: a comment says 'armed:', which fw-tool "
                f"reads as an advisory arm list")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f:
            f.write(body)


def source_tail(comment):
    """The provenance part of a field comment: what follows the first ';'."""
    return comment.split(';', 1)[1].strip() if ';' in comment else ''


# ------------------------------------------------------------------ plan
# Fields the before key set burned at provisioning and that no later burn may change.
FIXED = ('PPK0_HASH', 'METAHEADER_IV', 'PLM_IV')


def provisioned(a):
    """What the before key set burned at provisioning, from its own sources (the key
    files and _efuse_iv.sh), not from efuse_keys.txt edit history."""
    return {'AES_KEY': read_hex(a.before_key, 64), 'PPK0_HASH': a.ppk_before.upper(),
            'METAHEADER_IV': a.iv_meta.upper(), 'PLM_IV': a.iv_plm.upper()}


REVOKE_ROWS = tuple(f"REVOKE_ID_{i}" for i in range(8))
REVOKE_ID_MAX = 255


def revoke_rows(kf):
    """The eight revocation rows of a key file as ints (a '-' row is 0)."""
    return [int(kf.value(r) or '0', 16) for r in REVOKE_ROWS]


def next_id(rows):
    """Return one above the highest revoked ID; never reuse holes."""
    top = max((i for i in range(256) if (rows[i // 32] >> (i % 32)) & 1), default=-1)
    if top == REVOKE_ID_MAX:
        die("revoke ID 255 is revoked - no ID remains for a new image")
    return top + 1


def revoke_mask_upto(n):
    """The eight REVOKE_ID rows with every ID 0..n set. Revoking an ID revokes every
    lower one too: a board that refuses ID n must not accept an older image either, and
    a register of which lower IDs were skipped is exactly what nobody keeps."""
    if not 0 <= n <= REVOKE_ID_MAX - 1:
        die(f"revoke ID {n}: production IDs are 0..{REVOKE_ID_MAX}, and {REVOKE_ID_MAX} itself cannot be "
            f"revoked (no ID would be left to sign with)")
    rows = []
    for i in range(8):
        lo, hi = 32 * i, 32 * i + 31
        if n >= hi:
            rows.append(0xFFFFFFFF)
        elif n >= lo:
            rows.append((1 << (n - lo + 1)) - 1)
        else:
            rows.append(0)
    return rows


def revoke_holes(rows):
    """IDs below the highest revoked one that are NOT revoked - a non-cumulative mask."""
    top = max((i for i in range(REVOKE_ID_MAX + 1) if (rows[i // 32] >> (i % 32)) & 1), default=-1)
    return [i for i in range(top) if not (rows[i // 32] >> (i % 32)) & 1]


def cmd_revoke(a):
    """Set the REVOKE_ID rows of a key file so that IDs 0..N are revoked (cumulative),
    keeping any bit already set. Rewrites only those eight lines."""
    kf = KeyFile(a.file)
    have = revoke_rows(kf)
    want = revoke_mask_upto(a.upto)
    new = [h | w for h, w in zip(have, want)]
    if new == have:
        print(f"revoke: IDs 0..{a.upto} already revoked in {a.file}; nothing to change")
        return
    for i, (r, h, v) in enumerate(zip(REVOKE_ROWS, have, new)):
        if r not in kf.fields:
            die(f"{a.file}: no {r} line")
        idx = kf.fields[r][0]
        if v == 0:
            continue
        note = f"IDs 0..{a.upto} revoked (cumulative, key_manager.sh --revoke {a.upto})"
        if h and h != v:
            note += f"; was {h:08X}"
        kf.lines[idx] = f"{r:<17} = {v:08X}   # {note}"
    kf.write(a.file)
    changed = [f"{r}={v:08X}" for r, h, v in zip(REVOKE_ROWS, have, new) if h != v]
    print(f"revoke: {' '.join(changed)}  (IDs 0..{a.upto}); new images will be signed with revoke_id {next_id(new)}")


def cmd_plan(a):
    """Legacy revoke-only plan; the AES red key cannot change."""
    burned = provisioned(a)
    after_key = read_hex(a.after_key, 64)
    before, after = KeyFile(a.before_efuse), KeyFile(a.after_efuse)

    # 1. nothing the before set burned may change
    after_vals = {f: after.value(f) for f in FIXED}
    after_vals['PPK0_HASH'] = a.ppk_after.upper()      # from the PSK, not the text file
    bad = [f"{f} is burned by the before key set; the after key set wants a different value"
           for f in FIXED if burned.get(f) and after_vals.get(f) and burned[f] != after_vals[f]]

    # 2. revoke rows: fuses only go 0 -> 1, so the after row must keep every bit the
    #    before row has. Adding bits to a row that already has some needs a
    #    provisioning firmware that writes only the new bits (mango-bsp gate 4 revoke
    #    rule); a row that is blank on the card works with any firmware.
    b_rows, a_rows = revoke_rows(before), revoke_rows(after)
    rv_arm, rv_grow = [], []
    for i, (bv, av) in enumerate(zip(b_rows, a_rows)):
        if bv & ~av:
            bad.append(f"REVOKE_ID_{i}: the after set clears bits the before set revoked "
                       f"({bv:08X} -> {av:08X}); a revoke cannot be undone")
        elif av != bv:
            rv_arm.append((f"REVOKE_ID_{i}", f"{av:08X}"))
            if bv:
                rv_grow.append(f"REVOKE_ID_{i}")
    if bad:
        die("the after key set asks for something the card cannot do:\n  " + "\n  ".join(bad)
            + "\n  (eFUSE is one-time: keep the before tree's RSA pair and IVs, and only add revoke bits)")

    # 3. the AES key must be the same: a different one would mean a USER_KEY burn, and
    #    the card's AES row is never moved off the red key (decided 2026-10-07).
    if burned['AES_KEY'] != after_key:
        die(f"FAIL: the AES key differs between before (secret_key.txt id {fid(burned['AES_KEY'])}) "
            f"and after (id {fid(after_key)}). The red key is burned once and never changes; "
            f"a re-provision only adds revoke bits. Restore the before tree's secret_key.txt.")
    arm = [r for r, _ in rv_arm]
    if not arm:
        die("the after key set is the same as the before one - nothing to burn")
    prov_rid, prod_rid = next_id(b_rows), next_id(a_rows)
    print(f"ARM='{' '.join(arm)}'")
    print(f"REVOKE='{' '.join(f'{r}={v}' for r, v in rv_arm)}'")
    print(f"PROV_RID={prov_rid}")
    print(f"PROD_RID={prod_rid}")
    print(f"BEFORE_KEY_ID={fid(burned['AES_KEY'])}")
    print(f"AFTER_KEY_ID={fid(after_key)}")
    print(f"REVOKE_GROW='{' '.join(rv_grow)}'")
    print(f"REVOKE_HOLES='{' '.join(str(i) for i in revoke_holes(a_rows))}'")


def cmd_mkinit(a):
    """Build init value requests; the serializer adds automatic key/hash locks."""
    _tpl = KeyFile(a.template)
    if _tpl.armed() or any(_tpl.value(n) for n in ('PPK1_HASH', 'PPK2_HASH')):
        die('init template carries a legacy arm plan or additional PPK; explicit conversion required')
    kf = KeyFile(a.template)
    rows = revoke_rows(kf)
    for name, (_i, value, _c) in list(kf.fields.items()):
        if value not in NO_VALUE:
            kf.set_field(name, '-', '')
    burn = [('AES_KEY', read_hex(a.key, 64), f"armed; {a.key}"),
            ('PPK0_HASH', a.ppk.upper(), "armed; derived from RSA/psk1_rsa.pem"),
            ('METAHEADER_IV', a.iv_meta.upper(), "armed; _efuse_iv.sh"),
            ('PLM_IV', a.iv_plm.upper(), "armed; _efuse_iv.sh")]
    burn += [(r, f"{v:08X}", "armed; revoke bits") for r, v in zip(REVOKE_ROWS, rows) if v]
    for name, value, comment in burn:
        kf.set_field(name, value, comment)
    arm = [n for n, _v, _c in burn]
    kf.set_header('ARMED', ' '.join(arm))
    kf.insert_comment(["key_manager.sh first-burn request, built from the key files: only the ARMED fields are burned."])
    kf.write(a.out)
    print(f"ARM='{' '.join(arm)}'")
    print(f"REVOKE='{' '.join(f'{r}={v:08X}' for r, v in zip(REVOKE_ROWS, rows) if v)}'")
    print(f"PROD_RID={next_id(rows)}")
    print(f"AFTER_KEY_ID={fid(read_hex(a.key, 64))}")


# ------------------------------------------------------------- mkrun1 / mkrun2
def cmd_mkrun1(a):
    """The burn request for Run 1: the before tree's efuse_keys.txt as a format
    template, the provisioning values restored from the before key files (verify
    compares the image against them), every other field cleared, and the fields
    this burn writes."""
    kf = KeyFile(a.template)
    after_key = read_hex(a.after_key, 64)
    for name, (_i, value, _c) in list(kf.fields.items()):
        if value not in NO_VALUE:
            kf.set_field(name, '-', '')
    for name, value in provisioned(a).items():
        kf.set_field(name, value, "burned at provisioning, NOT armed this run")
    arm = []
    for item in (a.revoke or '').split():
        row, value = item.split('=')
        kf.set_field(row, value, "armed; revoke bits from the after key set")
        arm.append(row)
    kf.set_header('ARMED', ' '.join(arm))
    kf.insert_comment([
        "key_manager.sh Run 1 burn request: only the ARMED fields are burned.",
        f"  before key id {fid(read_hex(a.before_key, 64))}, after key id {fid(after_key)}",
    ])
    kf.write(a.out)


def cmd_mkrun2(a):
    kf = KeyFile(a.src)
    kf.set_header('ARMED', '<none>')
    kf.insert_comment(["key_manager.sh Run 2 work tree. NOT a burn request: no inject runs from it.",
                       "Value fields are reference only."])
    kf.write(a.out)


# ------------------------------------------------------------------ setrid
def cmd_setrid(a):
    """Put revoke_id = N on the metaheader and on every authenticated partition, so
    every certificate in the image carries an ID the card has not revoked."""
    lines = open(a.src).read().split('\n')
    out, i, n_meta, n_part = [], 0, 0, 0
    rid = f"0x{a.id:x}"
    while i < len(lines):
        code = lines[i].split('//', 1)[0]
        if re.match(r'^\s*(metaheader|partition)\s*$', code):
            kind = code.strip()
            j = i + 1
            while '{' not in lines[j].split('//', 1)[0]:
                j += 1
            depth, k = 0, j
            while True:
                c = lines[k].split('//', 1)[0]
                depth += c.count('{') - c.count('}')
                if depth == 0:
                    break
                k += 1
            body = [b for b in lines[i:k + 1] if not re.match(r'^\s*revoke_id\s*=', b)]
            auth = [n for n, b in enumerate(body) if re.match(r'^\s*authentication\s*=\s*rsa\s*$', b)]
            if auth:
                ind = re.match(r'^(\s*)', body[auth[0]]).group(1)
                body.insert(auth[0] + 1, f"{ind}revoke_id = {rid}")
                n_meta += kind == 'metaheader'
                n_part += kind == 'partition'
            out += body
            i = k + 1
        else:
            out.append(lines[i])
            i += 1
    if n_meta != 1 or n_part == 0:
        die(f"setrid: {a.src}: revoke_id set on {n_meta} metaheader(s) and {n_part} partition(s)")
    open(a.out, 'w').write('\n'.join(out))
    print(f"setrid  : {os.path.basename(a.out)} revoke_id = {a.id} on the metaheader and {n_part} partitions")


def expected_arm(fw, requested):
    """The first burn's one plan, which the request must name field for field."""
    if not hasattr(fw, 'EFUSE_INIT_ARM'):
        die("the firmware tool predates the fixed INIT plan: collect materials from a current mango-bsp")
    plan = {name for name, bit in fw.EFUSE_BIT.items() if fw.EFUSE_INIT_ARM & (1 << bit)}
    if set(requested) != {name for name in plan if fw.EFUSE_FIELDS[fw.EFUSE_BIT[name]][1]}:
        die("requested fields differ from the firmware's fixed INIT plan")
    return plan


def requested_blob(fw, values, arm):
    expected_arm(fw, arm)
    return fw.build_efuse_blob(values)


def cmd_expected_arm(a):
    print(' '.join(sorted(expected_arm(load_fwtool(a.fwtool), a.arm.split()))))


# ---------------------------------------------------------------- blobcheck
def cmd_blobcheck(a):
    fw = load_fwtool(a.fwtool)
    values, _adv = fw.parse_efuse_key_file(a.request)
    arm = a.arm.split()
    expect = requested_blob(fw, values, arm)
    with open(a.elf, 'rb') as f:
        off, size = fw.find_section(f, fw.EFUSE_KEYS_SECTION)
        f.seek(off)
        got = f.read(len(expect))
    fails = []
    if size < len(expect):
        fails.append(f"section {size} B < blob {len(expect)} B")
    magic, ver, hlen, blen, present, armm, crc = struct.unpack(fw.FMT_EFUSE_KEYS_HDR, got[:24])
    mask = sum(1 << fw.EFUSE_BIT[n] for n in expected_arm(fw, arm))
    if (magic, ver, hlen, blen) != (fw.EFUSE_KEYS_MAGIC, fw.EFUSE_KEYS_VER, 24, len(expect)):
        fails.append("header magic/version/lengths")
    if present != mask or armm != mask:
        fails.append("present/arm mask != arm list")
    if fw.efuse_blob_crc(got) != crc:
        fails.append("crc32")
    # independent of the key file: the slot holds exactly the after key
    if a.aes_slot:
        at = fw.EFUSE_SLOT_AT[a.aes_slot] * 4 + 24
        want = struct.pack('<8I', *fw._efuse_hex_to_words(read_hex(a.after_key, 64), 8, fw.CONV_LE))
        if got[at:at + 32] != want:
            fails.append(f"{a.aes_slot} slot != after secret_key.txt")
    if a.ppk_slot:
        at = fw.EFUSE_SLOT_AT[a.ppk_slot] * 4 + 24
        want = struct.pack('<8I', *fw._efuse_hex_to_words(a.ppk_after.upper(), 8, fw.CONV_BE))
        if got[at:at + 32] != want:
            fails.append(f"{a.ppk_slot} slot != after PPK hash")
    if got != expect:
        fails.append("blob bytes != blob rebuilt from the request file")
    if fails:
        die("blobcheck FAIL: " + '; '.join(fails))
    print(f"blobcheck: PASS ({' '.join(arm)}; other slots zero)")


# ---------------------------------------------------------------- imgcheck
def u32(b, off):
    return struct.unpack_from('<I', b, off)[0]


def ac_ppk_hash(b, ac):
    return hashlib.sha3_384(b[ac + AC_PPK:ac + AC_PPK + AC_PPK_LEN]).hexdigest().upper()[:64]

def cmd_imgcheck(a):
    b = open(a.bin, 'rb').read()
    fails, info = [], []
    mh = u32(b, BH_METAHDR_OFF)
    bh_ks, iht_ks = u32(b, BH_KEYSRC), u32(b, mh + IHT_KEYSRC)
    n_img, n_part = u32(b, mh + IHT_TOTAL_IMAGES), u32(b, mh + IHT_TOTAL_PARTS)
    info.append(f"images/partitions {n_img}/{n_part}")
    meta_ac = u32(b, mh + IHT_HDR_AC) * 4
    if a.kind == 'unsigned':
        if bh_ks != KEYSRC_NONE or iht_ks != KEYSRC_NONE:
            fails.append(f"keysrc BH 0x{bh_ks:08X} IHT 0x{iht_ks:08X}, expected 0 (plaintext)")
        if meta_ac:
            fails.append("the image carries an authentication certificate - it should be unsigned")
        if a.images is not None and n_img != a.images:
            fails.append(f"total_images {n_img} != bif image blocks {a.images}")
        if fails:
            die("imgcheck unsigned FAIL: " + '; '.join(fails))
        print(f"imgcheck unsigned: PASS (images/partitions {n_img}/{n_part}, no signature, plaintext)")
        return
    for label, ac in (('meta AC', meta_ac), ('PLM AC', PLM_AC_OFF)):
        h = ac_ppk_hash(b, ac)
        if h != a.expect_ppk.upper():
            fails.append(f"{label} PPK hash != expected (got id {fid(h)})")
        if u32(b, ac + 4) != a.revoke_id:
            fails.append(f"{label} revoke_id {u32(b, ac + 4)}, expected {a.revoke_id}")
    info.append(f"revoke_id {a.revoke_id}")
    if bh_ks != KEYSRC_EFUSE_RED or iht_ks != KEYSRC_EFUSE_RED:
        fails.append(f"keysrc BH 0x{bh_ks:08X} IHT 0x{iht_ks:08X}, expected efuse_red_key")
    if a.images is not None and n_img != a.images:
        fails.append(f"total_images {n_img} != bif image blocks {a.images}")
    if fails:
        die(f"imgcheck {a.kind} FAIL: " + '; '.join(fails))
    print(f"imgcheck {a.kind}: PASS ({', '.join(info)})")


# ---------------------------------------------------------------- jtagcheck
JTAG_REVOKE_ID = 0x04   # revoke ID the message is signed over (u32 LE); offset confirmed
                        # by diffing builds of one BIF with revoke_id 0x00 / 0x05 / 0x1f
JTAG_PPK = 0x68   # PPK block in the 2048-byte AUTH_JTAG message; the signature
                  # (0x478..0x677) is RSA-PSS and differs on every build


def cmd_jtagcheck(a):
    b = open(a.bin, 'rb').read()
    if len(b) != 2048:
        die(f"jtagcheck: {a.bin} is {len(b)} bytes, expected 2048")
    fails = []
    h = hashlib.sha3_384(b[JTAG_PPK:JTAG_PPK + AC_PPK_LEN]).hexdigest().upper()[:64]
    if h != a.expect_ppk.upper():
        fails.append(f"signed by PPK {fid(h)}, not the expected one")
    rid = u32(b, JTAG_REVOKE_ID)
    if rid != a.revoke_id:
        fails.append(f"revoke_id {rid}, expected {a.revoke_id} (a revoked ID makes the message useless "
                     f"on that card)")
    if fails:
        die(f"jtagcheck: {os.path.basename(a.bin)}: " + '; '.join(fails))
    print(f"jtagcheck: PASS ({os.path.basename(a.bin)} PPK {h[:12]}, revoke_id {rid})")


# -------------------------------------------------------------------- scan
def private_exponent(pem):
    out = subprocess.run(['openssl', 'rsa', '-in', pem, '-noout', '-text'],
                         capture_output=True, text=True).stdout
    m = re.search(r'privateExponent:\s*\n((?:\s+[0-9a-f:]+\n)+)', out)
    if not m:
        die(f"cannot read the private exponent of {pem}")
    d = bytes.fromhex(re.sub(r'[\s:]', '', m.group(1)))
    return d.lstrip(b'\x00')[:64]


def cmd_scan(a):
    pats = []
    for kf in a.key:
        k = bytes.fromhex(read_hex(kf, 64))
        for form, v in (('raw', k), ('rev', k[::-1]),
                        ('wordrev', b''.join(k[i:i + 4][::-1] for i in range(0, 32, 4)))):
            pats.append((f"{fid(k)}:{form}", v))
        hx = k.hex()
        pats += [(f"{fid(k)}:hex", hx.encode()), (f"{fid(k)}:HEX", hx.upper().encode())]
    for pem in a.pem:
        d = private_exponent(pem)
        pats += [(f"{os.path.basename(pem)}:d", d), (f"{os.path.basename(pem)}:d-rev", d[::-1])]
    pats.append(('PEM', b'-----BEGIN'))
    files = []
    for root in a.path:
        if os.path.isfile(root) and not os.path.islink(root):
            files.append(root)
        for dp, dn, fn in os.walk(root, followlinks=False):
            for f in fn:
                p = os.path.join(dp, f)
                if not os.path.islink(p):
                    files.append(p)
    allow = [os.path.abspath(x) for x in (a.allow or [])]
    bad, hits = [], []
    for p in files:
        try:
            data = open(p, 'rb').read()
        except OSError:
            continue
        found = [n for n, v in pats if v in data]
        if found:
            ap = os.path.abspath(p)
            hits.append(ap)
            if not any(ap == x or ap.startswith(x.rstrip('/') + '/') for x in allow):
                bad.append(f"{ap} [{', '.join(found)}]")
    if a.list:
        with open(a.list, 'w') as f:
            f.write('\n'.join(hits) + ('\n' if hits else ''))
    if bad:
        die("scan: key material outside the allow list:\n  " + '\n  '.join(bad))
    print(f"scan    : {len(files)} files, {len(hits)} allowed hit(s), 0 outside the allow list")


EFUSE_DATA_METADATA = 'efuse-data.json'
EFUSE_DATA_FORMAT = 'mango-efuse-data/1'
EFUSE_DATA_REQUIRED_KEYS = ('secret_key.txt', 'RSA/psk1_rsa.pem',
                            'RSA/ssk1_rsa.pem', 'efuse_keys.txt')


def _efuse_regular_tree(root):
    """Reject links and special files before copying or publishing private data."""
    for path in [root, *root.rglob('*')]:
        mode = path.lstat().st_mode
        if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
            raise ValueError(f'efuse-data: link or special file: {path}')


def _efuse_validate_keys(root):
    keys = root / 'keys'
    _efuse_regular_tree(keys)
    for name in EFUSE_DATA_REQUIRED_KEYS:
        path = keys / name
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f'efuse-data: missing required key/config: {name}')
    secret = (keys / 'secret_key.txt').read_text().strip().removesuffix(';')
    if not re.fullmatch(r'[0-9a-fA-F]{64}', secret) or int(secret, 16) == 0:
        raise ValueError('efuse-data: invalid secret_key.txt format')
    for name in EFUSE_DATA_REQUIRED_KEYS[1:3]:
        check = subprocess.run(['openssl', 'rsa', '-in', str(keys / name),
                                '-check', '-noout', '-passin', 'pass:'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if check.returncode:
            raise ValueError(f'efuse-data: invalid RSA key: {name}')
    fields = {}
    for line in (keys / 'efuse_keys.txt').read_text().splitlines():
        if re.search(r'#\s*armed\s*:', line, re.I):
            raise ValueError('efuse-data: legacy ARMED comment requires explicit conversion')
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        match = LINE_RE.fullmatch(line.strip())
        if not match or match[1] in fields:
            raise ValueError('efuse-data: malformed or duplicate eFuse setting')
        if match[1] not in EFUSE_INPUT | set(HEADER_KEYS):
            raise ValueError(f'efuse-data: removed/unknown field {match[1]}; explicit conversion required')
        fields[match[1]] = match[2].strip()
    if fields.get('FORMAT') != 'mango-efuse-keys/1':
        raise ValueError('efuse-data: unsupported eFuse configuration format')
    if any(n not in EFUSE_INPUT for n in fields.get('ARMED', '').split() if n != '<none>'):
        raise ValueError('efuse-data: unsupported ARMED field; explicit conversion required')
    widths = {'AES_KEY': 64, 'PPK0_HASH': 64, 'METAHEADER_IV': 24, 'PLM_IV': 24}
    for name, width in widths.items():
        if not re.fullmatch(r'[0-9a-fA-F]{%d}' % width, fields.get(name, '')):
            raise ValueError(f'efuse-data: missing or invalid {name}')
    if fields['AES_KEY'].upper() != secret.upper():
        raise ValueError('efuse-data: AES_KEY does not match secret_key.txt')
    for name in REVOKE_ROWS:
        if not re.fullmatch(r'-|0|[0-9a-fA-F]{8}', fields.get(name, '')):
            raise ValueError(f'efuse-data: missing or invalid {name}')


def efuse_data_read(source):
    """Read exactly one modern or legacy efuse-data; never update its files."""
    root = Path(source).resolve(strict=True)
    _efuse_validate_keys(root)
    metadata = root / EFUSE_DATA_METADATA
    if metadata.exists():
        _efuse_regular_tree(metadata)
        info = json.loads(metadata.read_text())
        if not isinstance(info, dict) or info.get('format') != EFUSE_DATA_FORMAT:
            raise ValueError('efuse-data: unsupported metadata format')
    else:
        legacy = root / 'workspace.txt'
        _efuse_regular_tree(legacy)
        fields = {}
        for line in legacy.read_text().splitlines():
            if not line.strip() or line.lstrip().startswith('#'):
                continue
            match = LINE_RE.fullmatch(line.strip())
            if not match or match[1] in fields:
                raise ValueError('efuse-data: malformed legacy metadata')
            fields[match[1]] = match[2].strip()
        if fields.get('FORMAT') != 'mango-key-manager-workspace/2':
            raise ValueError('efuse-data: unsupported legacy metadata format')
        info = {'format': fields['FORMAT']}
    return root, info


def _efuse_publish(stage, out):
    """Linux renameat2 publishes a whole directory atomically without replacement."""
    libc = ctypes.CDLL(None, use_errno=True)
    rename = libc.renameat2
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                       ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(stage), -100, os.fsencode(out), 1):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(out))


@contextmanager
def publish_stage(target):
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix='.efuse-data-', dir=target.parent) as tmp:
        stage = Path(tmp)
        yield stage
        _efuse_publish(stage, target)


def efuse_data_create(*, out, operation, material, build, validate, source=None):
    """Build and validate stage via callbacks that raise on failure, then publish.
    source=None reserves init keys; build must create keys and a signed result."""
    source_root, source_info = efuse_data_read(source) if source is not None else (None, None)
    raw_out = Path(out).absolute()
    target = raw_out.resolve()
    if os.path.lexists(raw_out) or target.exists():
        raise ValueError('efuse-data: out already exists')
    if source_root and (target == source_root or source_root in target.parents
                        or target in source_root.parents):
        raise ValueError('efuse-data: source and out overlap')
    if not re.fullmatch(r'[a-z][a-z0-9-]*', operation):
        raise ValueError('efuse-data: invalid operation name')
    digest = hashlib.sha256()
    with open(material, 'rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    with publish_stage(target) as stage:
        if source_root:
            shutil.copytree(source_root / 'keys', stage / 'keys')
        else:
            (stage / 'keys').mkdir(mode=0o700)
        build(stage)
        validate(stage)
        _efuse_regular_tree(stage)
        _efuse_validate_keys(stage)
        from _material import NAME_SUFFIX
        signed = stage / (Path(material).name[:-len(NAME_SUFFIX)] + '-signed')
        if not signed.is_dir() or not (signed / 'SHA256SUMS').is_file():
            raise ValueError('efuse-data: build did not produce signed result')
        info = {'format': EFUSE_DATA_FORMAT, 'operation': operation,
                'source': str(source_root) if source_root else None,
                'source_format': source_info['format'] if source_info else None,
                'material_sha256': digest.hexdigest()}
        release_info = json.loads((stage / 'release-info.json').read_text())
        if (release_info.get('material_sha256') != digest.hexdigest() or
                release_info.get('material_name') != Path(material).name):
            raise ValueError('efuse-data: signing materials changed during generation')
        for name in ('signing_slot', 'security_change', 'current_burn_request', 'iv_safety', 'ppk_slots'):
            if name in release_info:
                info[name] = release_info[name]
        if operation == 'init':
            info['confidential'] = release_info['confidential']
            info['init_plan'] = release_info['init_plan']
        (stage / EFUSE_DATA_METADATA).write_text(json.dumps(info, indent=2) + '\n')
        for path in stage.rglob('*'):
            path.chmod(0o700 if path.is_dir() else 0o600)
    return target


def secure_image(argv):
    """Parse the public generation interface before touching any output."""
    ap = argparse.ArgumentParser(prog='key_manager.sh', allow_abbrev=False)
    for name in ('material', 'from', 'out'):
        ap.add_argument('--' + name, dest='source' if name == 'from' else name)
    ap.add_argument('--init', action='store_true')
    ap.add_argument('--add', nargs=2, metavar=('TYPE', 'N'))
    ap.add_argument('--revoke', nargs=2, metavar=('TYPE', 'N'))
    seen = set()
    for arg in argv:
        if arg.startswith('--'):
            option = arg.split('=', 1)[0]
            if option in seen:
                ap.error(f'duplicate option: {option}')
            seen.add(option)
    a = ap.parse_args(argv)
    if not a.out:
        ap.error('--out is required (a new directory)')
    if not a.material or a.init == bool(a.source):
        ap.error('--material and exactly one of --init or --from are required')
    if (a.add or a.revoke) and not a.source:
        ap.error('security changes require --from')
    if a.add and a.revoke:
        ap.error('select only one security change')
    operation = 'init' if a.init else 'image-update'
    change = a.add or a.revoke
    if change:
        kind, number = change
        limit = 2 if kind == 'ppk' else 254
        if (kind not in ('id', 'ppk') or (a.add and kind != 'ppk')
                or not re.fullmatch(r'[0-9]+', number) or int(number) > limit):
            ap.error('use --add ppk 0..2, --revoke ppk 0..2 or --revoke id 0..254')
        operation = f"{kind}-{'add' if a.add else 'revoke'}"
    try:
        from _material import check_name, validate_material
        check_name(a.material)
        validate_material(a.material)

        if operation == 'init':
            from _initial_release import InitialRelease
            initial = InitialRelease(a.material)
            build, validate = initial.build, initial.validate
        else:
            from _image_update import ImageUpdate
            update = ImageUpdate(a.source, a.material,
                                 revoke_upto=int(a.revoke[1]) if operation == 'id-revoke' else None,
                                 ppk_operation=operation if operation.startswith('ppk-') else None,
                                 ppk_target=int(change[1]) if operation.startswith('ppk-') else None)
            build, validate = update.build, update.validate
        target = efuse_data_create(out=a.out, source=a.source, material=a.material,
                                   operation=operation, build=build, validate=validate)
        from _material import NAME_SUFFIX
        signed = target / (Path(a.material).name[:-len(NAME_SUFFIX)] + '-signed')
        digest = json.loads((target / 'release-info.json').read_text())['material_sha256']
    except (OSError, ValueError) as exc:
        die(f'secure-image not published: {exc}')
    print(f'result directory: {target}')
    print(f'package SHA256: {digest}')
    print(f'signed result created: {signed}')
    if operation == 'init':
        print('CONFIDENTIAL: init/INIT_PROVISION.BIN contains AES provisioning material; keep access restricted. wrap-package.sh creates the init tar.')
    if operation in ('image-update', 'id-revoke', 'ppk-add', 'ppk-revoke'):
        from _image_update import IV_NOTICE
        print(IV_NOTICE)
    print('SECURE_IMAGE_RESULT ' + json.dumps({
        'format': 'mango-secure-image-result/1', 'operation': operation,
        'out': str(target), 'signed': str(signed), 'sha256': digest}, separators=(',', ':')))
    print(f'next: wrap-package.sh --secured --materials {a.material} --signed {signed}')


# -------------------------------------------------------------------- main
def main():
    if sys.argv[1:2] == ['secure-image']:
        secure_image(sys.argv[2:])
        return
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest='cmd', required=True)

    p = sp.add_parser('plan')
    for k in ('before-key', 'after-key', 'ppk-before', 'ppk-after', 'iv-meta', 'iv-plm', 'before-efuse', 'after-efuse'):
        p.add_argument('--' + k, required=True)
    p.set_defaults(fn=cmd_plan)

    p = sp.add_parser('mkinit')
    for k in ('template', 'out', 'key', 'ppk', 'iv-meta', 'iv-plm'):
        p.add_argument('--' + k, required=True)
    p.set_defaults(fn=cmd_mkinit)

    p = sp.add_parser('mkrun1')
    for k in ('template', 'out', 'before-key', 'after-key', 'ppk-before', 'iv-meta', 'iv-plm'):
        p.add_argument('--' + k, required=True)
    p.add_argument('--revoke', default='')
    p.set_defaults(fn=cmd_mkrun1)

    p = sp.add_parser('mkrun2')
    p.add_argument('--src', required=True)
    p.add_argument('--out', required=True)
    p.set_defaults(fn=cmd_mkrun2)

    p = sp.add_parser('expected-arm')
    for k in ('fwtool', 'arm'):
        p.add_argument('--' + k, required=True)
    p.set_defaults(fn=cmd_expected_arm)

    p = sp.add_parser('blobcheck')
    for k in ('fwtool', 'elf', 'request', 'arm', 'after-key'):
        p.add_argument('--' + k, required=True)
    p.add_argument('--aes-slot', default='')
    for k in ('ppk-slot', 'ppk-after'):
        p.add_argument('--' + k, default='')
    p.set_defaults(fn=cmd_blobcheck)

    p = sp.add_parser('imgcheck')
    p.add_argument('kind', choices=('before', 'prov', 'unsigned'))
    p.add_argument('bin')
    p.add_argument('--expect-ppk', default='')
    p.add_argument('--images', type=int)
    p.add_argument('--revoke-id', type=int, default=0)
    p.set_defaults(fn=cmd_imgcheck)

    p = sp.add_parser('setrid')
    p.add_argument('--src', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--id', type=int, required=True)
    p.set_defaults(fn=cmd_setrid)

    p = sp.add_parser('jtagcheck')
    p.add_argument('bin')
    p.add_argument('--expect-ppk', required=True)
    p.add_argument('--revoke-id', type=int, required=True)
    p.set_defaults(fn=cmd_jtagcheck)

    p = sp.add_parser('revoke')
    p.add_argument('--file', required=True)
    p.add_argument('--upto', type=int, required=True)
    p.set_defaults(fn=cmd_revoke)

    p = sp.add_parser('scan')
    p.add_argument('path', nargs='+')
    p.add_argument('--key', action='append', default=[])
    p.add_argument('--pem', action='append', default=[])
    p.add_argument('--allow', action='append')
    p.add_argument('--list')
    p.set_defaults(fn=cmd_scan)

    a = ap.parse_args()
    a.fn(a)


if __name__ == '__main__':
    main()
