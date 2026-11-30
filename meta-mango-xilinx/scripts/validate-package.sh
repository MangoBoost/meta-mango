#!/bin/bash -e
######################################################################
# @brief   Validate contents of the secure boot packages
# Copyright (c) 2026 MangoBoost, Inc.
######################################################################

# The *-signing-materials.tgz contract (collect-signing-materials.sh): no
# BOOT.BIN (that is the Key Manager's output) and no kernel/rootfs (nothing in
# the signing flow reads them) - just the signing materials and a manifest
# listing them all with sha256.
MATERIALS_ARTIFACTS=(
    "images/linux/boot.scr"
    "images/linux/image.ub"
    "manifest.txt"
    "bifs/bootgen_secured.bif"
    "bifs/bootgen_provision.bif"
    "bifs/bootgen_provision_secured.bif"
    "bifs/_selftest.bif"
    "common/files/psmfw.elf"
    "common/files/plm.elf"
    "common/fw-tool.py"
    "mblp/files/bl31.elf"
    "mblp/files/u-boot.elf"
    "mblp/files/u-boot.dtb"
    "mblp/files/mblp.elf"
    "nonsecured/BOOT_PROVISION.BIN"
)

# The *-secured.tar contract (wrap-package.sh --secured): the signed image for
# each slot and the flash files, flashable as it is. signing/ may hold more of
# the signer's records.
SECURED_ARTIFACTS=(
    "images/linux/SECURED_GOLDEN.BIN"
    "images/linux/SECURED_PRIMARY.BIN"
    "images/linux/boot.scr"
    "images/linux/image.ub"
    "images/linux/fpt.bin"
    "images/linux/flash_map.txt"
    "manifest.txt"
    "signing/FLASH_NOTES.md"
    "signing/signer"
    "signing/package_sha256"
    "README.md"
    "SHA256SUMS"
)
INIT_ARTIFACTS=("INIT_PROVISION.BIN" "SECURED_GOLDEN.BIN" "SECURED_PRIMARY.BIN")
# release.tar: what mango-ctl flash -s on|off takes, the two images at the root.
RELEASE_ARTIFACTS=("SECURED_GOLDEN.BIN" "SECURED_PRIMARY.BIN")

BUILD_DIR="deliverable"

shopt -s nullglob
pkgs=("$BUILD_DIR"/*-signing-materials.tgz
    "$BUILD_DIR"/*-secured.tar "$BUILD_DIR"/*-init.tar)
if [ -f "$BUILD_DIR/release.tar" ]; then
    pkgs+=("$BUILD_DIR/release.tar")
fi
if [ ${#pkgs[@]} -eq 0 ]; then
    echo "ERROR: no signing-materials, secured, init or release package found under $BUILD_DIR/"
    exit 1
fi

overall=0
for pkg in "${pkgs[@]}"; do
    tmpdir=$(mktemp -d)
    if ! tar xf "$pkg" -C "$tmpdir"; then
        echo "  FAIL: cannot extract $(basename "$pkg")"
        overall=1
        rm -rf "$tmpdir"
        continue
    fi

    failed=0
    name=$(basename "$pkg")

    # Which contract this package is held to, by its name.
    kind=""
    case "$name" in
        *-signing-materials.tgz) kind=materials ;;
        *-secured.tar) kind=secured ;;
        *-init.tar) kind=init ;;
        release.tar) kind=release ;;
    esac
    case "$kind" in
        materials) required=("${MATERIALS_ARTIFACTS[@]}") ;;
        secured) required=("${SECURED_ARTIFACTS[@]}") ;;
        init) required=("${INIT_ARTIFACTS[@]}") ;;
        release) required=("${RELEASE_ARTIFACTS[@]}") ;;
        *) required=() ;;
    esac

    # The packages are held to their lists alone; the materials' contents and
    # manifest are checked by _material.py too.
    if [ "$kind" = materials ]; then
        if ! python3 "$(dirname "$(readlink -f "$0")")/secure_boot/files/_material.py" "$pkg"; then
            failed=1
        fi
    fi

    for f in "${required[@]}"; do
        if [ ! -s "$tmpdir/$f" ]; then
            echo "  FAIL: missing or empty — $f"
            failed=1
        fi
    done

    # A BOOT.BIN in either is a packaging bug, not a bonus: either a stale
    # artifact was staged, or someone put a signed image back into the tree
    # the Developer hands over (the secured package's are named by slot).
    if [ -e "$tmpdir/images/linux/BOOT.BIN" ]; then
        echo "  FAIL: $name must not carry images/linux/BOOT.BIN"
        failed=1
    fi

    if [ "$kind" = secured ]; then
        # The blank-card bundle is a separate tar and never part of secured.
        if [ -e "$tmpdir/init" ] || [ -n "$(find "$tmpdir" -name 'INIT_PROVISION.BIN' -print -quit)" ]; then
            echo "  FAIL: secured package must not carry init/ or INIT_PROVISION.BIN"
            failed=1
        fi
        if [ -s "$tmpdir/SHA256SUMS" ] && ! sums=$(cd "$tmpdir" && sha256sum -c --strict --quiet SHA256SUMS 2>&1); then
            echo "  FAIL: SHA256SUMS does not match the package"
            while IFS= read -r line; do
                echo "        $line"
            done <<< "$sums"
            failed=1
        fi
    fi

    if [ "$kind" = secured ] || [ "$kind" = init ]; then
        if [ ! -f "$pkg.sha256" ] || ! (cd "$(dirname "$pkg")" \
            && sha256sum -c --strict --quiet "$(basename "$pkg").sha256") > /dev/null 2>&1; then
            echo "  FAIL: $name has no matching SHA-256 sidecar"
            failed=1
        fi
    fi
    if [ "$kind" = init ]; then
        mapfile -t entries < <(tar tf "$pkg")
        if [ "${#entries[@]}" -ne "${#INIT_ARTIFACTS[@]}" ]; then
            echo "  FAIL: $name must contain only the three init images"
            failed=1
        else
            for i in "${!INIT_ARTIFACTS[@]}"; do
                if [ "${entries[i]}" != "${INIT_ARTIFACTS[i]}" ]; then
                    echo "  FAIL: $name has unexpected member ${entries[i]}"
                    failed=1
                fi
            done
        fi
    fi


    if [ $failed -eq 1 ]; then
        echo "  FAIL: $name"
        overall=1
    else
        echo "  OK: $name"
    fi

    rm -rf "$tmpdir"
done

exit $overall
