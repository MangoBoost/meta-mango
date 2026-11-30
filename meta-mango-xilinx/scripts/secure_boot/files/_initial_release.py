######################################################################
# @brief   Generate keys and sign the initial provisioning images
# Copyright (c) 2026 MangoBoost, Inc.
######################################################################
"""Initial key generation and separate plaintext provisioning release."""
from pathlib import Path
import hashlib
import re
import sys

from _image_update import ImageUpdate, inputs, payloads, run
from _secure_release import INIT, boundary, package_release

PLM_PATH = 'common/files/plm.elf'
PLM_RECEIPT = 'common/files/plm.field-nvm-init-verifier.sha256'


def check_plm(root, bif_text, loaded):
    """The PLM the BIF loads is the one the recipe built with the INIT verifier.
    What that PLM and the SMC can do is for mango-ctl and the card to judge."""
    partitions = re.findall(r'\bpartition\s*\{([^{}]*)\}', bif_text)
    loaders = [re.findall(r'\bfile\s*=\s*([^\s;}]+)', block) for block in partitions
               if re.search(r'\btype\s*=\s*bootloader\b', block)]
    if loaders != [[PLM_PATH]] or PLM_PATH not in loaded:
        raise ValueError('INIT BIF must load the product PLM as its only bootloader')
    elf = loaded[PLM_PATH]
    digest = hashlib.sha256(elf).hexdigest()
    if not elf.startswith(b'\x7fELF') or (root / PLM_RECEIPT).read_text().strip() != digest:
        raise ValueError('INIT requires the PLM built with the field NVM and INIT verifier')
    return digest


class InitialRelease(ImageUpdate):
    def __init__(self, material):
        self.material = Path(material).resolve(strict=True)
        self.source_info = {'signing_slot': 0}
        self.revoke_upto = None

    def build(self, stage):
        from _key_manager_lib import KeyFile, load_fwtool, private_exponent, requested_blob
        files = Path(__file__).parent
        keys = stage / 'keys'
        if keys.exists() and any(keys.iterdir()):
            raise ValueError('init requires an empty key tree; partial keys cannot be regenerated')
        run(['bash', str(files / '_gen_keys.sh'), '--keys', str(keys)], stage)
        request = keys / 'efuse_keys.txt'
        kf = KeyFile(request)
        helper = files / '_key_manager_lib.py'
        run([sys.executable, '-B', str(helper), 'mkinit', '--template', str(request),
             '--out', str(request), '--key', str(keys / 'secret_key.txt'),
             '--ppk', kf.value('PPK0_HASH'), '--iv-meta', kf.value('METAHEADER_IV'),
             '--iv-plm', kf.value('PLM_IV')], stage)
        # New AES per init; sign with the PLM IV in this key set's eFuse settings.
        self.source = stage
        super().build(stage)
        root = self.root
        tool = root / 'common/fw-tool.py'
        fw = load_fwtool(str(tool))
        # The product image was already built from mblp-policy.elf (a policy copy made
        # before this point), so the key blob goes into this private working copy of
        # mblp.elf only; the signing materials archive is never modified.
        elf = root / 'mblp/files/mblp.elf'
        if 'file = mblp/files/mblp-policy.elf' not in (root / self.bif).read_text():
            raise ValueError('product image must load the policy copy, not mblp.elf')
        with elf.open('rb') as stream:
            off, size = fw.find_section(stream, fw.EFUSE_KEYS_SECTION)
            stream.seek(off)
            if size != fw.EFUSE_BLOB_SIZE or stream.read(size) != b'\xff' * size:
                raise ValueError('provisioning key section must be an unprogrammed v1 placeholder')
        self.arm = KeyFile(request).armed()
        # The material carries the injector paired with its SMC; the first burn
        # has one plan, which that injector owns and the request must name.
        values, _ = fw.parse_efuse_key_file(request)
        self.blob = requested_blob(fw, values, self.arm)
        run([sys.executable, '-B', str(tool), str(elf), 'set', 'efuse_keys', str(request)], root)
        self.blobcheck = [sys.executable, '-B', str(helper), 'blobcheck', '--fwtool', str(tool),
                          '--elf', str(elf), '--request', str(request), '--arm', ' '.join(self.arm),
                          '--after-key', str(keys / 'secret_key.txt'), '--aes-slot', 'AES_KEY',
                          '--ppk-slot', 'PPK0_HASH', '--ppk-after', self.plan['signing_ppk']]
        run(self.blobcheck, root)
        self.prov_bif = Path('bifs/bootgen_provision.bif')
        bif_text = re.sub(r'//[^\n]*', '', (root / self.prov_bif).read_text())
        if re.search(r'\b(authentication|encryption|keysrc|aeskeyfile)\s*=', bif_text):
            raise ValueError('initial provisioning must be unsigned and plaintext')
        self.prov_inputs = inputs(root, self.prov_bif)
        plm_sha = check_plm(root, bif_text, self.prov_inputs)
        if elf.read_bytes() not in self.prov_inputs.values():
            raise ValueError('provisioning BIF does not load the injected FW')
        patterns = [private_exponent(str(p)) for p in keys.rglob('*.pem')]
        for data in self.prov_inputs.values():
            for plain in payloads(data):
                boundary(plain, provision=True)
                if any(p in plain or p[::-1] in plain for p in patterns):
                    raise ValueError('private RSA material in provisioning input')
        run(['bootgen', '-arch', 'versal', '-image', str(self.prov_bif), '-w',
             '-o', 'provision.bin', '-p', 'xcvp1202'], root)
        self.provision = (root / 'provision.bin').read_bytes()
        if self.provision.count(self.blob) != 1:
            raise ValueError('provisioning image must hold the injected key blob exactly once')
        self.plan.update(operation='init', security_change=True, confidential=True,
                         source_burn_request=[], current_burn_request=self.arm,
                         init_plan={'automatic_locks': ['AES_WR_LK', 'PPK0_WR_LK'],
                                    'application_verified': False, 'final_primary': 'host-finalize-secured-primary',
                                    'provisioning_fw_sha256': hashlib.sha256(elf.read_bytes()).hexdigest(),
                                    'plm_sha256': plm_sha})
        self.plan['roles'][INIT] = {}

    def package(self, stage, inspect):
        root = self.root
        if inputs(root, self.prov_bif) != self.prov_inputs:
            raise ValueError('provisioning inputs changed')
        run(self.blobcheck, root)
        run(['bootgen', '-arch', 'versal', '-image', str(self.prov_bif), '-w',
             '-o', 'provision-replay.bin', '-p', 'xcvp1202'], root)
        if (root / 'provision-replay.bin').read_bytes() != self.provision:
            raise ValueError('provisioning replay differs from inspected inputs')

        def verify(role, snapshot, verified):
            if role != INIT:
                return inspect(role, snapshot, verified)
            if snapshot.read_bytes() != self.provision:
                raise ValueError('provisioning snapshot differs')
            run([sys.executable, '-B', str(Path(__file__).with_name('_key_manager_lib.py')),
                 'imgcheck', 'unsigned', str(snapshot)], root)
            return True

        package_release(stage, {'SECURED_GOLDEN.BIN': self.data,
                                'SECURED_PRIMARY.BIN': self.data,
                                INIT: self.provision}, self.plan,
                        secrets=(self.plan['target_crypto']['AES_KEY'],), inspect_payload=verify,
                        material=self.material)
