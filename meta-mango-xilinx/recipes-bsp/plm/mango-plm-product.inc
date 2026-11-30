# Copyright (c) 2026 MangoBoost, Inc.
# SPDX-License-Identifier: MIT
# Shared product PLM features, also included by plm-firmware-spdm.
# Feature switches stay opt-in; the SPDM recipe uses the product's settings.
MB_FIELD_PLM_SPDM ?= "0"
MB_PLM_BOOT_TRIM ?= ""
MB_FIELD_NVM_WRITE_ALL ?= "0"
MB_FIELD_NVM_PATCH = "0002-xilnvm-product-field-write-all.patch"
MB_FIELD_NVM_MARKER = "MB_FIELD_NVM_SMC_FULL_ACCESS"
# Product-selected exclusions; 1 restores the corresponding vendor NVM service.
# All other NVM operations and the native PLM debug configuration stay intact.
MB_FIELD_NVM_PUF ?= "0"
MB_FIELD_NVM_BBRAM ?= "0"
MB_FIELD_NVM_OPTIONS_PATCH = "0004-xilnvm-optional-puf-bbram.patch"
# Trimmed so the NVM handlers fit PMC RAM (tmr_ram_cntlr_Mem overflowed by 4288 B).
# Boot is OSPI and OCP is unused; SEM and ECDSA (SPDM signing) stay.
MB_FIELD_NVM_TRIM ?= "plm_qspi_en plm_sd_en plm_usb_en plm_ocp_en"
MB_FIELD_NVM_FILES := "${THISDIR}/plm-firmware"
# RSA/AES partition verifier (module 0x81, IPI4/agent 6), opt-in on the write-all PLM;
# trims nothing (README).
# plm_ipi_config.h and plm_verify_wire.h mirror the SMC firmware contract
# headers: the SMC and the PLM must compile the same definitions.
MB_FIELD_PLM_VERIFIER ?= "0"
MB_FIELD_PLM_VERIFIER_PATCH = "0003-versal_plm-pdi-verifier-user-module-0x81.patch"
MB_FIELD_PLM_USER_MODULES = "${@'2' if d.getVar('MB_FIELD_PLM_VERIFIER') == '1' else ('1' if d.getVar('MB_FIELD_PLM_SPDM') == '1' else '0')}"
MB_FIELD_PLM_USER_MODULE_PATCH = "0001-xilplmi-user-module-definitions.patch"
# Deferred until the product's feature settings have been resolved below.
FILESEXTRAPATHS:prepend = "${@'${MB_FIELD_NVM_FILES}:' if d.getVar('MB_FIELD_NVM_WRITE_ALL') == '1' or d.getVar('MB_FIELD_PLM_SPDM') == '1' else ''}"
SRC_URI:append = "${@' file://${MB_FIELD_PLM_USER_MODULE_PATCH};apply=no' if d.getVar('MB_FIELD_PLM_USER_MODULES') != '0' else ''}"
SRC_URI:append = "${@' file://${MB_FIELD_NVM_PATCH};apply=no file://${MB_FIELD_NVM_OPTIONS_PATCH};apply=no file://plm_ipi_config.h' if d.getVar('MB_FIELD_NVM_WRITE_ALL') == '1' else ''}"
SRC_URI:append = "${@' file://${MB_FIELD_PLM_VERIFIER_PATCH};apply=no file://plm_verify_wire.h' if d.getVar('MB_FIELD_PLM_VERIFIER') == '1' else ''}"

python __anonymous() {
    if d.getVar('MB_FIELD_PLM_SPDM') == '1':
        # Read only the feature knobs as the product PN; adding it to OVERRIDES could also
        # change this recipe's deploy name, dependencies or provider selection.
        product = d.createCopy()
        product.setVar('OVERRIDES', ':'.join(
            'pn-plm-firmware' if item == 'pn-plm-firmware-spdm' else item
            for item in d.getVar('OVERRIDES').split(':')))
        product.setVar('PN', 'plm-firmware')
        product.setVar('BPN', 'plm-firmware')
        for setting in ('MB_FIELD_NVM_WRITE_ALL', 'MB_FIELD_NVM_TRIM',
                        'MB_FIELD_NVM_PUF', 'MB_FIELD_NVM_BBRAM',
                        'MB_FIELD_PLM_VERIFIER'):
            value = product.getVar(setting)
            if value is None:
                d.delVar(setting)
            else:
                d.setVar(setting, value)

    writeall = d.getVar('MB_FIELD_NVM_WRITE_ALL')
    if writeall not in ('0', '1'):
        bb.fatal('MB_FIELD_NVM_WRITE_ALL must be 0 or 1')
    for setting in ('MB_FIELD_NVM_PUF', 'MB_FIELD_NVM_BBRAM'):
        if d.getVar(setting) not in ('0', '1'):
            bb.fatal(setting + ' must be 0 or 1')
    if writeall == '1':
        if not d.getVar('PV').startswith('2025.2') or d.getVar('XILINX_WITH_ESW') != 'xsct':
            bb.fatal('Field NVM currently requires the inspected 2025.2 XSCT PLM')
    verifier = d.getVar('MB_FIELD_PLM_VERIFIER') or '0'
    if verifier not in ('0', '1'):
        bb.fatal('MB_FIELD_PLM_VERIFIER must be 0 or 1')
    if verifier == '1' and writeall != '1':
        bb.fatal('MB_FIELD_PLM_VERIFIER needs MB_FIELD_NVM_WRITE_ALL = "1" (same IPI4/agent 6 channel)')
}

mango_patch() {
    patch -p1 -t -d "${S}" --no-backup-if-mismatch < "$1" || bbfatal "$2"
}

# Replace instead of writing through the do_copy_shared_src hardlink.
mango_install() {
    install -m 0644 "$1" "$2.new"
    mv "$2.new" "$2"
}

mango_plm_configure_product() {
    if [ "${MB_FIELD_PLM_USER_MODULES}" != "0" ]; then
        cmd="lib/sw_services/xilplmi/src/common/server/xplmi_cmd.h"
        if ! grep -q '^#define XPLMI_USER_MODULE_START_INDEX' "${S}/$cmd"; then
            mango_patch "${WORKDIR}/${MB_FIELD_PLM_USER_MODULE_PATCH}" "PLM user-module definitions patch did not apply"
        fi
        if grep -q '^#define XPLMI_USER_MODULE_START_INDEX' "${SHARED_S}/$cmd"; then
            bbfatal "PLM user-module patch leaked into shared embeddedsw"
        fi
    fi
    if [ "${MB_FIELD_NVM_WRITE_ALL}" = "1" ]; then
        # do_copy_shared_src runs after do_patch. Apply to the private copy,
        # breaking hardlinks by replacement; never change the shared tree.
        nvm="lib/sw_services/xilnvm/src/versal_gen/versal/server"
        if ! grep -q '${MB_FIELD_NVM_MARKER}' "${S}/$nvm/xnvm_cmd.c"; then
            mango_patch "${WORKDIR}/${MB_FIELD_NVM_PATCH}" "product field NVM patch did not apply"
        fi
        mango_install "${WORKDIR}/plm_ipi_config.h" "${S}/$nvm/plm_ipi_config.h"
        if ! grep -q '#include "mango_nvm_config.h"' "${S}/$nvm/xnvm_cmd.c"; then
            mango_patch "${WORKDIR}/${MB_FIELD_NVM_OPTIONS_PATCH}" "product PUF/BBRAM options patch did not apply"
        fi
        cat > "${S}/$nvm/mango_nvm_config.h.new" <<'EOF'
/* SPDX-License-Identifier: MIT */
/* Generated by mango-plm-product.inc; separate from the SMC wire contract. */
#ifndef MB_FIELD_NVM_CONFIG_H
#define MB_FIELD_NVM_CONFIG_H
#define MB_FIELD_NVM_PUF ${MB_FIELD_NVM_PUF}
#define MB_FIELD_NVM_BBRAM ${MB_FIELD_NVM_BBRAM}
#endif
EOF
        mv "${S}/$nvm/mango_nvm_config.h.new" "${S}/$nvm/mango_nvm_config.h"
        if grep -q '${MB_FIELD_NVM_MARKER}' "${SHARED_S}/$nvm/xnvm_cmd.c"; then
            bbfatal "field NVM patch leaked into shared embeddedsw"
        fi
        if [ "${MB_FIELD_PLM_VERIFIER}" = "1" ]; then
            app="lib/sw_apps/versal_plm/src/versal"
            if [ ! -e "${S}/$app/xplm_verify.c" ]; then
                mango_patch "${WORKDIR}/${MB_FIELD_PLM_VERIFIER_PATCH}" "PLM verifier patch did not apply"
            fi
            for h in plm_ipi_config.h plm_verify_wire.h; do
                mango_install "${WORKDIR}/$h" "${S}/$app/$h"
            done
            if [ -e "${SHARED_S}/$app/xplm_verify.c" ] || \
                grep -q XLoader_RsaPssSignVerifyWithWorkspace "${SHARED_S}/lib/sw_services/xilloader/src/common/server/xloader_auth_enc.c"; then
                bbfatal "PLM verifier patch leaked into shared embeddedsw"
            fi
        fi
        bbnote "field NVM config SHA256: $(sha256sum "${WORKDIR}/plm_ipi_config.h")"
    fi

    if [ "${MB_FIELD_NVM_WRITE_ALL}" = "1" ] || [ "${MB_FIELD_PLM_USER_MODULES}" != "0" ]; then
        mango_plm_configure_mss
    fi
}

mango_plm_configure_mss() {
    mss="${S}/lib/sw_apps/versal_plm/data/versal_plm.mss"
    python3 - "$mss" "${MB_FIELD_NVM_WRITE_ALL}" "${MB_FIELD_PLM_USER_MODULES}" ${@d.getVar('MB_FIELD_NVM_TRIM') if d.getVar('MB_FIELD_NVM_WRITE_ALL') == '1' else d.getVar('MB_PLM_BOOT_TRIM')} <<'PY'
import os
import re
import sys
path = sys.argv[1]
text = open(path).read()
enabled = sys.argv[2] == '1'
modules = int(sys.argv[3])
settings = [
    ('xilplmi', 'plm_nvm_en', 'true'),
    ('xilnvm', 'xnvm_en_write_sec_crit_efuse', 'true'),
    ('xilnvm', 'xnvm_en_write_key_management_efuse', 'true'),
    ('xilnvm', 'xnvm_en_write_user_efuse', 'true'),
] if enabled else []
if modules:
    settings.append(('xilplmi', 'user_modules_count', str(modules)))
for trimmed in sys.argv[4:]:
    if not re.fullmatch(r'plm_(qspi|sd|usb|ocp|sem|ecdsa)_en', trimmed):
        raise SystemExit('PLM trim names a parameter outside the known PLM feature switches: ' + trimmed)
    settings.append(('xilplmi', trimmed, 'false'))
for library, parameter, value in settings:
    blocks = list(re.finditer(r'BEGIN LIBRARY\b.*?END\b', text, re.S))
    matching = [b for b in blocks if re.search(r'LIBRARY_NAME\s*=\s*' + library + r'\s*$', b.group(), re.M)]
    if len(matching) != 1:
        raise SystemExit('missing or ambiguous MSS library: ' + library)
    block = matching[0]
    entry = ' PARAMETER ' + parameter + ' = ' + value
    pattern = r'^\s*PARAMETER\s+' + parameter + r'\s*=.*$'
    body, count = re.subn(pattern, entry, block.group(), flags=re.M)
    if count > 1:
        raise SystemExit('duplicate MSS parameter: ' + parameter)
    if not count:
        body = body.replace('END', entry + '\nEND')
    text = text[:block.start()] + body + text[block.end():]
with open(path + '.new', 'w') as dest:
    dest.write(text)
os.replace(path + '.new', path)
PY
    [ $? -eq 0 ] || bbfatal "failed to configure the PLM MSS"
}

# Explicit order: product source/configuration, then the SPDM extension, all
# after do_copy_shared_src and before XSCT generates its BSP source copies.
do_configure[prefuncs] += "mango_plm_configure_product"

# Sets elf to the single built PLM ELF; $1 names the PLM in the failure.
mango_plm_elf() {
    elf=$(find "${B}" -name 'executable.elf')
    [ -n "$elf" ] && [ "$(printf '%s\n' "$elf" | wc -l)" -eq 1 ] \
        || bbfatal "expected exactly one built $1 PLM ELF"
}

mango_plm_check_product() {
    if [ "${MB_FIELD_NVM_WRITE_ALL}" = "1" ]; then
        cmp "${WORKDIR}/plm_ipi_config.h" "${S}/lib/sw_services/xilnvm/src/versal_gen/versal/server/plm_ipi_config.h" \
            || bbfatal "product field NVM channel header differs from the recipe's copy"
        cfg=$(find "${B}" -name 'xparameters.h' -o -name 'x*_bsp_config.h')
        [ -n "$cfg" ] || bbfatal "no generated product BSP configuration headers"
        if grep -lE '^[[:space:]]*#define[[:space:]]+PLM_NVM_EXCLUDE([[:space:]]|$)' $cfg >/dev/null; then
            bbfatal "product field config excludes NVM"
        fi
        mango_plm_elf product
        if [ "${MB_FIELD_PLM_VERIFIER}" = "1" ]; then
            cmp "${WORKDIR}/plm_verify_wire.h" "${S}/lib/sw_apps/versal_plm/src/versal/plm_verify_wire.h" \
                || bbfatal "PLM verifier wire header differs from the recipe's copy"
            "${XILINX_SDK_TOOLCHAIN}/gnu/microblaze/lin/bin/mb-nm" "$elf" | grep -Eq '[[:space:]]XPlm_VerifyInitial$' || bbfatal "linked PLM lacks the INIT verifier"
            "${XILINX_SDK_TOOLCHAIN}/gnu/microblaze/lin/bin/mb-nm" "$elf" | grep -Eq '[[:space:]]XPlm_InitCapability$' || bbfatal "linked PLM lacks INIT capability evidence"
            bbnote "PLM verifier patch SHA256: $(sha256sum "${WORKDIR}/${MB_FIELD_PLM_VERIFIER_PATCH}")"
            bbnote "PLM verifier wire SHA256: $(sha256sum "${WORKDIR}/plm_verify_wire.h")"
        fi
        bbnote "field product PLM SHA256: $(sha256sum "$elf")"
    fi
}

do_compile[postfuncs] += "mango_plm_check_product"
