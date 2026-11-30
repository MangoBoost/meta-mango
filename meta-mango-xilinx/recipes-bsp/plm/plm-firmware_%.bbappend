# Copyright (c) 2026 MangoBoost, Inc.
# SPDX-License-Identifier: MIT
# Product PLM; SPDM uses this same product configuration in its own recipe.
MB_FIELD_PLM_SPDM = "0"
require mango-plm-product.inc

# Bind the build-time feature checks to the exact product ELF being deployed.
do_deploy:append() {
    if [ "${MB_FIELD_NVM_WRITE_ALL}" = "1" ] && [ "${MB_FIELD_PLM_VERIFIER}" = "1" ]; then
        cd "${DEPLOYDIR}"
        digest=$(sha256sum "${PLM_IMAGE_NAME}.elf") || bbfatal "cannot hash the deployed PLM"
        printf '%s\n' "${digest%% *}" > "${PLM_IMAGE_NAME}.field-nvm-init-verifier.sha256"
    fi
}

# plnx-deploy sets the plm-firmware file list itself. Extend it when the class
# copies the artifacts to images/linux, including after an sstate restore.
python plnx_deploy:prepend() {
    if d.getVar('MB_FIELD_NVM_WRITE_ALL') == '1' and d.getVar('MB_FIELD_PLM_VERIFIER') == '1':
        d.appendVarFlag('PACKAGES_LIST', 'plm-firmware',
                        ' %s.field-nvm-init-verifier.sha256:plm.field-nvm-init-verifier.sha256' % d.getVar('PLM_IMAGE_NAME'))
}
