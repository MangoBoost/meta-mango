#!/bin/bash -e
######################################################################
# @brief   Script to wrap package
# Copyright (c) 2025 MangoBoost, Inc.
######################################################################

IMG_DIR="./images/linux" # Path of resources of image
SCRIPT_DIR=$(dirname "$(readlink -f "$0")")

SECURED=0
# --secured only: the signing materials, their signed result (empty: <T>-signed/
# beside the materials) and where the package goes (empty: beside the materials).
MATERIALS=""
SIGNED=""
OUT_DIR=""
# What the secured package takes from the signing materials: the flash files
# the signer's package_sha256 covers (boot.scr and fpt.bin are mango-bsp's) and
# the materials' own account of their inputs and of the image.
FROM_MATERIALS=(images/linux/boot.scr images/linux/image.ub images/linux/fpt.bin images/linux/flash_map.txt
    manifest.txt)
# The signed images by slot. They need not be the same bytes, but must carry the
# same key set: PPK hash, revoke IDs and encryption key source (key_check).
GOLDEN_IMG=SECURED_GOLDEN.BIN
PRIMARY_IMG=SECURED_PRIMARY.BIN
PROV_IMG=INIT_PROVISION.BIN
# --secured: temporary paths removed on any exit.
TEMPS=()
INIT_INPUT=0
MODERN_SIGNED=0

usage() {
    echo "Usage: $0 --secured --materials <tgz> [--signed <path>] [-o <dir>]"
    echo "--secured       : Build the flashable secured package from the signing"
    echo "                  materials and their signed result, reading"
    echo "                  no project: <yymmdd>_<machine>-secured/, .tar and .txt."
    echo "--materials <f> : With --secured, the signing materials,"
    echo "                  <yymmdd>_<machine>-signing-materials.tgz"
    echo "                  (secure_boot/collect-signing-materials.sh)."
    echo "--signed <dir>  : With --secured, the signed result <T>-signed/ when it is"
    echo "                  kept somewhere else. Default: <T>-signed/ beside the"
    echo "                  materials, where secure_boot/key_manager.sh writes it."
    echo "                  Read only: it stays as the Key Manager left it."
    echo "-o <dir>        : With --secured, where the package goes. Default: beside"
    echo "                  the materials."
    echo "                  Each tar has a .sha256 beside it; init also writes <T>-init.tar."
    echo "--help|-h       : Show this help message."
}

#---------------------------------------------------------------------#
#  --secured                                                          #
#---------------------------------------------------------------------#
# Two inputs only: the signing materials (T from their name) and the signed
# result the signer writes beside them:
#   <T>-signed/SECURED_GOLDEN.BIN       the field image, golden
#             SECURED_PRIMARY.BIN       the same image, primary
#             FLASH_NOTES.md            the signer's notes
#             SHA256SUMS                every file (modern init includes init/)
#             signing/signer            line 1 key_manager
#             signing/package_sha256    sha256 of the materials signed
#             signing/<records>
#             init/INIT_PROVISION.BIN  optional: blank-card burn image
# The signed result is only read. release.tar holds the two secured BINs at
# its root for mango-ctl flash -s on|off. The init image is packed separately
# from the flashable secured package because it contains the red key in the clear.

die() {
    echo "wrap-package.sh: $*" >&2
    exit 1
}

cleanup() {
    [ ${#TEMPS[@]} -eq 0 ] || rm -rf -- "${TEMPS[@]}"
}

sha256_of() {
    local h
    read -r h _ < <(sha256sum -- "$1")
    printf '%s' "$h"
}

# show_dir <dir>: how the summary names it, ./<dir>/ when relative
show_dir() {
    case $1 in
        .) printf './' ;;
        /* | ./* | ../*) printf '%s/' "${1%/}" ;;
        *) printf './%s/' "${1%/}" ;;
    esac
}

# find_materials: T and MAT_DIR of MATERIALS
find_materials() {
    local name
    [ -f "$MATERIALS" ] || die "$MATERIALS: no such file"
    name=${MATERIALS##*/}
    [[ $name =~ ^([0-9]{6}_.+)-signing-materials\.tgz$ ]] \
        || die "$MATERIALS is not named <yymmdd>_<machine>-signing-materials.tgz"
    T=${BASH_REMATCH[1]}
    MAT_DIR=$(dirname "$MATERIALS")
}

# sums_check <dir> <file>...: SHA256SUMS in <dir> holds and lists each file
sums_check() {
    local dir=$1 f
    shift
    if ! (cd "$dir" && sha256sum -c --strict --quiet SHA256SUMS) > /dev/null 2>&1; then
        die "$dir: its files do not match its SHA256SUMS; nothing written"
    fi
    for f in "$@"; do
        awk -v f="$f" '$2 == f || $2 == "*" f { found = 1 } END { exit !found }' "$dir/SHA256SUMS" \
            || die "$dir: SHA256SUMS does not list $f; nothing written"
    done
}

# key_check <golden> <primary>: the two slots carry the same key set. Read from
# the image headers (secure_boot/files/_secure_release.py facts), no key needed.
key_check() {
    python3 -I - "$SCRIPT_DIR/secure_boot/files" "$1" "$2" << 'PY'
import sys
sys.path.insert(0, sys.argv[1])
from _secure_release import facts
try:
    golden, primary = (facts(p) for p in sys.argv[2:4])
except ValueError as exc:
    sys.exit(f'not a signed image: {exc}')
for key, what in (('ppk', 'PPK hash'), ('ids', 'revoke IDs'), ('encryption', 'encryption key source')):
    if golden[key] != primary[key]:
        sys.exit(f'golden and primary differ in {what}: {golden[key]} vs {primary[key]}')
PY
}

# check_signed: SIGNED is a signed result of MATERIALS -> SIGNED_BY.
# Reads only; every failure stops before anything is written.
check_signed() {
    local dir=$SIGNED f signer want got operation listed=()
    [ -d "$dir" ] || die "no signed result $dir/: sign the materials with secure_boot/key_manager.sh first, or give --signed <dir>"
    for f in "$GOLDEN_IMG" "$PRIMARY_IMG" FLASH_NOTES.md SHA256SUMS signing/signer signing/package_sha256; do
        [ -f "$dir/$f" ] && [ ! -L "$dir/$f" ] || die "$dir has no $f: not a signed result; nothing written"
    done
    key_check "$dir/$GOLDEN_IMG" "$dir/$PRIMARY_IMG" \
        || die "$dir: $GOLDEN_IMG and $PRIMARY_IMG are not signed with the same key set; nothing written"
    if [ -f "$dir/signing/release-info.json" ]; then
        MODERN_SIGNED=1
        operation=$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get("operation", ""))' \
            "$dir/signing/release-info.json") \
            || die "$dir/signing/release-info.json is invalid; nothing written"
        if [ "$operation" = init ]; then
            [ -d "$dir/init" ] && [ ! -L "$dir/init" ] \
                && [ -f "$dir/init/$PROV_IMG" ] && [ ! -L "$dir/init/$PROV_IMG" ] \
                && [ -f "$dir/init/FLASH_NOTES.md" ] && [ ! -L "$dir/init/FLASH_NOTES.md" ] \
                || die "$dir/init: invalid provisioning input; nothing written"
            INIT_INPUT=1
        elif [ -e "$dir/init/$PROV_IMG" ] || [ -L "$dir/init/$PROV_IMG" ]; then
            die "$dir: $PROV_IMG is not part of $operation; nothing written"
        fi
    fi
    if [ "$INIT_INPUT" -eq 1 ]; then
        f=$(find "$dir" ! -type f ! -type d -print -quit)
    else
        f=$(find "$dir" -path "$dir/init" -prune -o ! -type f ! -type d -print -quit)
    fi
    [ -z "$f" ] || die "$f is neither a file nor a directory; nothing written"

    read -r signer < "$dir/signing/signer" || true
    case $signer in
        key_manager) SIGNED_BY="key_manager.sh" ;;
        *) die "$dir/signing/signer does not start with key_manager; nothing written" ;;
    esac
    read -r want < "$dir/signing/package_sha256" || true
    [[ $want =~ ^[0-9a-f]{64}$ ]] || die "$dir/signing/package_sha256 is not a sha256; nothing written"
    got=$(sha256_of "$MATERIALS")
    if [ "$got" != "$want" ]; then
        die "$dir belongs to another package: it was signed from sha256 ${want:0:16}, $MATERIALS is ${got:0:16}; nothing written"
    fi
    # Modern init also covers its provisioning image and notes in SHA256SUMS.
    if [ "$INIT_INPUT" -eq 1 ]; then
        mapfile -t listed < <(cd "$dir" && find . -type f ! -path ./SHA256SUMS -printf '%P\n')
    else
        mapfile -t listed < <(cd "$dir" && find . -path ./init -prune -o -type f ! -path ./SHA256SUMS -printf '%P\n')
    fi
    sums_check "$dir" "${listed[@]}"
    if [ -f "$dir/signing/FLASH_NOTES.md" ] && ! cmp -s "$dir/FLASH_NOTES.md" "$dir/signing/FLASH_NOTES.md"; then
        die "$dir/signing/FLASH_NOTES.md is not $dir/FLASH_NOTES.md, which the package keeps under that name; nothing written"
    fi
}

# check_output: what the package is about to replace
check_output() {
    local signed out
    # The signed result is the Key Manager's record and is only read: the
    # package must not be written into it.
    signed=$(readlink -f "$SIGNED")
    out=$(readlink -m "$OUT_DIR")
    case $out/ in
        "$signed"/*) die "-o $OUT_DIR is inside $SIGNED, the Key Manager's signed result; write the package elsewhere" ;;
    esac
}

# from_materials <tgz> <dst>: FROM_MATERIALS out of the signing materials
from_materials() {
    local tgz=$1 dst=$2 f err
    local members=()
    for f in "${FROM_MATERIALS[@]}"; do
        members+=("./$f")
    done
    if ! err=$(tar -xzf "$tgz" -C "$dst" -- "${members[@]}" 2>&1); then
        die "cannot take ${FROM_MATERIALS[*]} from $tgz: ${err//$'\n'/; }"
    fi
    for f in "${FROM_MATERIALS[@]}"; do
        if [ ! -f "$dst/$f" ] || [ -L "$dst/$f" ]; then
            die "$tgz: $f is not a regular file"
        fi
    done
}

# secured_txt <package dir>: the .txt's lines, from the materials' manifest.
secured_txt() {
    local dir=$1 hw mm bsp
    hw=$(sed -n 's/^board_xsa *: \([^ ]*\).*$/\1/p' "$dir/manifest.txt" | head -n 1)
    mm=$(sed -n 's/^meta-mango *: \(.*\)$/\1/p' "$dir/manifest.txt" | head -n 1)
    bsp=$(sed -n 's/^mango-bsp *: \(.*\)$/\1/p' "$dir/manifest.txt" | head -n 1)
    if [ -n "$hw" ] && [ "$hw" != unknown ]; then
        printf "%-12s : %s\n" "Hardware" "$hw"
    fi
    if [ -n "$mm" ] && [ "$mm" != unknown ]; then
        printf "%-12s : %s\n" "meta-mango" "$mm"
    fi
    if [ -n "$bsp" ] && [ "$bsp" != unknown ]; then
        printf "%-12s : %s\n" "mango-bsp" "$bsp"
    fi
}

# pack_secured: SIGNED and MATERIALS -> <OUT_DIR>/<T>-secured/, its .tar and
# .txt. SIGNED is only read.
pack_secured() {
    local out archive part archive_part archive_sum archive_sum_part
    local init_tar init_part init_sum init_sum_part signed_abs
    local release_tar release_part release_sum release_sum_part
    out="$OUT_DIR/$tgt"
    archive="$out.tar"
    part="$OUT_DIR/.$tgt.partial.$$"
    archive_part="$OUT_DIR/.$tgt.tar.partial.$$"
    archive_sum="$archive.sha256"
    archive_sum_part="$OUT_DIR/.$tgt.tar.sha256.partial.$$"

    mkdir -p "$OUT_DIR"
    TEMPS+=("$part" "$archive_part" "$archive_sum_part")
    rm -rf "$part"
    mkdir -p "$part/$IMG_DIR"
    cp "$SCRIPT_DIR/README_secured_pkg.md" "$part/README.md"
    cp "$SIGNED/$GOLDEN_IMG" "$SIGNED/$PRIMARY_IMG" "$part/$IMG_DIR/"
    from_materials "$MATERIALS" "$part"
    cp -r "$SIGNED/signing" "$part/signing"
    cp "$SIGNED/FLASH_NOTES.md" "$part/signing/"
    (cd "$part" && find . -type f ! -path ./SHA256SUMS -printf '%P\n' | LC_ALL=C sort \
        | xargs -d '\n' sha256sum --) > "$part/SHA256SUMS"

    (
        umask 077
        tar --format=ustar --owner=0 --group=0 --numeric-owner \
            --mode='u+rwX,go-rwx' --mtime='UTC 1970-01-01' -cf "$archive_part" -C "$part" .
    ) \
        || die "cannot create $archive; nothing published"
    printf '%s  %s\n' "$(sha256_of "$archive_part")" "$(basename "$archive")" > "$archive_sum_part"
    chmod 600 "$archive_part" "$archive_sum_part"

    # mango-ctl flash -s on|off reads only root regular files, so the card gets
    # release.tar: the two secured images at the root and nothing else.
    signed_abs=$(readlink -f "$SIGNED")
    release_tar="$OUT_DIR/release.tar"
    release_part="$OUT_DIR/.release.tar.partial.$$"
    release_sum="$release_tar.sha256"
    release_sum_part="$OUT_DIR/.release.tar.sha256.partial.$$"
    TEMPS+=("$release_part" "$release_sum_part")
    (
        umask 077
        tar --format=ustar --owner=0 --group=0 --numeric-owner \
            --mode=600 --mtime='UTC 1970-01-01' -cf "$release_part" \
            -C "$signed_abs" "$GOLDEN_IMG" "$PRIMARY_IMG"
    ) \
        || die "cannot create $release_tar; nothing published"
    printf '%s  %s\n' "$(sha256_of "$release_part")" "$(basename "$release_tar")" > "$release_sum_part"
    chmod 600 "$release_part" "$release_sum_part"

    if [ "$INIT_INPUT" -eq 1 ]; then
        init_tar="$OUT_DIR/$T-init.tar"
        init_part="$OUT_DIR/.$T-init.tar.partial.$$"
        init_sum="$init_tar.sha256"
        init_sum_part="$OUT_DIR/.$T-init.tar.sha256.partial.$$"
        TEMPS+=("$init_part" "$init_sum_part")
        (
            umask 077
            tar --format=ustar --owner=0 --group=0 --numeric-owner \
                --mode=600 --mtime='UTC 1970-01-01' -cf "$init_part" \
                -C "$signed_abs/init" "$PROV_IMG" \
                -C "$signed_abs" "$GOLDEN_IMG" "$PRIMARY_IMG"
        ) \
            || die "cannot create $init_tar; nothing published"
        printf '%s  %s\n' "$(sha256_of "$init_part")" "$(basename "$init_tar")" > "$init_sum_part"
        chmod 600 "$init_part" "$init_sum_part"
    fi

    # Everything in the old directory is made again from SIGNED, which stays.
    rm -rf "$out"
    mv -T "$part" "$out"
    mv -f "$archive_part" "$archive"
    mv -f "$archive_sum_part" "$archive_sum"
    mv -f "$release_part" "$release_tar"
    mv -f "$release_sum_part" "$release_sum"
    rm -f -- "$out.tgz"
    if [ "$INIT_INPUT" -eq 1 ]; then
        mv -f "$init_part" "$init_tar"
        mv -f "$init_sum_part" "$init_sum"
    elif [ "$MODERN_SIGNED" -eq 1 ]; then
        # A later image-update with the same materials must not leave an old init bundle.
        rm -f -- "$OUT_DIR/$T-init.tar" "$OUT_DIR/$T-init.tar.sha256"
    fi

    secured_txt "$out" > "$OUT_DIR/$tgt.txt"
    cat "$OUT_DIR/$tgt.txt"
}

#-------------------#
#  Main Logic       #
#-------------------#

while [ "$#" -gt 0 ]; do
    case "$1" in
        help | -h | --help)
            usage
            exit 0
            ;;
        --secured)
            SECURED=1
            ;;
        --materials | --signed | -o)
            if [ "$#" -lt 2 ]; then
                echo "wrap-package.sh: $1 needs a path" >&2
                exit 2
            fi
            case $1 in
                --materials) MATERIALS=$2 ;;
                --signed) SIGNED=$2 ;;
                -o) OUT_DIR=$2 ;;
            esac
            shift
            ;;
        *)
            usage
            exit 1
            ;;
    esac
    shift
done

if [ "$SECURED" -eq 0 ]; then
    echo "ERROR: only the secured package is supported; pass --secured" >&2
    exit 1
fi
if [ -z "$MATERIALS" ]; then
    echo "wrap-package.sh: --secured takes --materials <tgz>" >&2
    exit 2
fi

trap cleanup EXIT
find_materials
OUT_DIR=${OUT_DIR:-$MAT_DIR}
SIGNED=${SIGNED:-$MAT_DIR/$T-signed}
SIGNED=${SIGNED%/}
check_signed
# Named like the materials it was signed from: their date, not today's.
tgt="$T-secured"
base_tgt=${T#*_}
check_output

echo
echo "----------------------------------------------------------------------"
echo "                       Package Generation Summary"
echo "----------------------------------------------------------------------"
printf "%-12s : %s\n" "Detected Target" "$base_tgt"
printf "%-12s : %s\n" "Mode" "secured (signed by $SIGNED_BY, flashable)"

# Generate Package
pack_secured

echo
echo "[Deliverables]"
printf "  %-12s : %s\n" "Directory" "$(show_dir "$OUT_DIR")"
printf "  %-12s : %s\n" "Package" "$tgt.tar"
if [ "$INIT_INPUT" -eq 1 ]; then
    printf "  %-12s : %s\n" "Init" "$T-init.tar"
fi
printf "  %-12s : %s\n" "Metadata" "$tgt.txt"
echo "----------------------------------------------------------------------"
