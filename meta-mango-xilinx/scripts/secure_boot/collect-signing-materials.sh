#!/bin/bash -e
######################################################################
# @brief   Collect the secure boot signing materials into deliverable/
# Copyright (c) 2026 MangoBoost, Inc.
######################################################################
#
# The key-less half of secure boot: deliverable/<yymmdd>_<machine>-signing-materials/
# and its .tgz and .txt, for the Key Manager to sign (secure_boot/key_manager.sh).
# Like wrap-package.sh, deliverable/ is relative to the current directory;
# build-all.sh runs this from the project.

BUILD_DIR="deliverable"
SCRIPT_DIR=$(dirname "$(readlink -f "$0")")
SCRIPTS_DIR=$(dirname "$SCRIPT_DIR")

# Empty: _make_zip.sh's own committed minimum mango-bsp release.
BSP_MIN=""
# Product SMC clock (MHz), forwarded to _make_zip.sh --clk. Empty: the ELF's own.
CLK_FREQ=""
# Firmware files to stage in place of the installed mango-bsp ones (a locally
# built SMC under test), and the version string the manifest records for them.
# Forwarded to _make_zip.sh as --smc / --fw-tool and SB_BSP_VER.
SMC_OVERRIDE=""
FWTOOL_OVERRIDE=""
BSP_VER_OVERRIDE=""
# It owns the whole secure-boot flow; this script only adds the README
# and the usual deliverable/ wrapping.
SECURE_MK="$SCRIPT_DIR/files/_make_zip.sh"

usage() {
    echo "collect-signing-materials.sh - collect the built binaries, render the BIFs"
    echo "and prove with unsigned bootgen runs that nothing is missing."
    echo
    echo "Usage: $0 --proj-path <dir> [--clk <MHz>] [--smc <elf>] [--fw-tool <py>]"
    echo "          [--bsp-ver <s>] [--bsp-min <d>]"
    echo "--proj-path|-p  : Path of the PetaLinux project."
    echo "                  Writes deliverable/<yymmdd>_<machine>-signing-materials.tgz"
    echo "                  under the current directory, with no key material and no"
    echo "                  BOOT.BIN. Needs bootgen in PATH and takes minutes."
    echo "--clk <MHz>     : Product SMC clock to set in the staged mblp.elf"
    echo "                  (_make_zip.sh --clk); read back before packaging."
    echo "--smc <elf>     : Production SMC ELF instead of mblp.elf."
    echo "--fw-tool <py>  : fw-tool.py paired with that ELF."
    echo "--bsp-ver <s>   : The mango-bsp version string the manifest records for"
    echo "                  those files, e.g. local-g<sha>-261007."
    echo "                  The last '-' field must be the YYMMDD date."
    echo "--bsp-min <d>   : Oldest mango-bsp release date (YYMMDD) preflight"
    echo "                  accepts; 0 skips the check."
    echo "--help|-h       : Show this help message."
}

# get_target_name's errors go to stderr, as its caller captures stdout.
extract_project() {
    local proj_path=$1
    local tgt_name=$2
    local hw_path bsp_ver

    if [ -f "$proj_path/.petalinux/metadata" ]; then
        hw_path=$(grep "^HARDWARE_PATH=" "$proj_path/.petalinux/metadata" | cut -d'=' -f2)
        if [ -n "$hw_path" ]; then
            printf "%-12s : %s\n" "Hardware" "$(basename "$hw_path")" > "$BUILD_DIR/$tgt_name.txt"

            if [ -f VERSION ]; then
                printf "%-12s : %s\n" "meta-mango" "$(cat VERSION)" >> "$BUILD_DIR/$tgt_name.txt"
            fi

            if dpkg -s mango-bsp > /dev/null 2>&1; then
                bsp_ver=$(dpkg -s mango-bsp | grep "^Version:" | awk '{print $2}')
                printf "%-12s : %s\n" "mango-bsp" "$bsp_ver" >> "$BUILD_DIR/$tgt_name.txt"
            fi
        fi
    fi
}

check_proj_path() {
    if ! (cd "$1") > /dev/null 2>&1; then
        echo "ERROR: $1 does not exist"
        exit 1
    fi
}

get_target_name() {
    local proj_path config_file tgt_name
    proj_path=$(cd "$1" && pwd)
    config_file="$proj_path/project-spec/configs/config"

    if [ ! -f "$config_file" ]; then
        echo "ERROR: Configuration file not found at $config_file" >&2
        exit 1
    fi

    tgt_name=$(grep "^CONFIG_YOCTO_MACHINE_NAME=" "$config_file" | cut -d'=' -f2 | tr -d '"')

    if [ -z "$tgt_name" ]; then
        echo "ERROR: Could not find CONFIG_YOCTO_MACHINE_NAME in $config_file" >&2
        exit 1
    fi
    echo "$tgt_name"
}

collect_materials() {
    local proj_path tgt_dir tgt_pkg
    proj_path=$(cd "$1" && pwd)
    tgt_dir="$BUILD_DIR/$2"
    tgt_pkg="$tgt_dir.tgz"
    # The old .tgz is kept until tar replaces it: the secure flow can fail before
    # it stages anything, and the previous package is still the only valid one.
    rm -rf "$tgt_dir"
    mkdir -p "$tgt_dir"

    if [ ! -x "$SECURE_MK" ]; then
        echo "ERROR: $SECURE_MK not found - run this from the meta-mango root."
        exit 1
    fi

    # _make_zip.sh stages, renders the BIFs, proves the materials by building both
    # images without keys, and writes manifest.txt. --no-zip stops it before the
    # archive so this script can wrap the tree; it reads no key and ships none.
    local mk_args=(--stage "$(cd "$tgt_dir" && pwd)" --no-zip)
    [ -n "$BSP_MIN" ] && mk_args+=(--bsp-min "$BSP_MIN")
    [ -n "$CLK_FREQ" ] && mk_args+=(--clk "$CLK_FREQ")
    [ -n "$SMC_OVERRIDE" ] && mk_args+=(--smc "$(readlink -f "$SMC_OVERRIDE")")
    [ -n "$FWTOOL_OVERRIDE" ] && mk_args+=(--fw-tool "$(readlink -f "$FWTOOL_OVERRIDE")")
    [ -n "$BSP_VER_OVERRIDE" ] && export SB_BSP_VER_OVERRIDE="$BSP_VER_OVERRIDE"

    # rmdir only removes it if nothing was staged; a partial tree is left to look
    # at. An empty deliverable/<name>/ would read as a finished package.
    if ! PLNX_PROJ="$proj_path" "$SECURE_MK" "${mk_args[@]}"; then
        rmdir "$tgt_dir" 2> /dev/null || true
        exit 1
    fi

    # No flashing tools: this package is signing materials plus the four files
    # that go to flash. wrap-package.sh --secured packs a flashable package from
    # the signed result.
    cp "$SCRIPTS_DIR/README_signing_materials.md" "$tgt_dir/README.md"

    extract_project "$proj_path" "$2"

    if [ -f "$BUILD_DIR/$2.txt" ]; then
        cat "$BUILD_DIR/$2.txt"
    fi

    # .pkg_sources is _make_zip.sh's own scratch note, already folded into
    # manifest.txt. It stays on disk so the manifest step can be re-run against
    # an existing stage, but it is not part of the package.
    tar czf "$tgt_pkg" --exclude=.pkg_sources -C "$tgt_dir" .
    echo "Product SMC (packaged SHA256):"
    grep '^mblp.elf ' "$tgt_dir/manifest.txt"
}

#-------------------#
#  Main Logic       #
#-------------------#

proj_path=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        help | -h | --help)
            usage
            exit 0
            ;;
        --proj-path | -p)
            shift
            proj_path=$1
            check_proj_path "$proj_path"
            ;;
        --bsp-min)
            shift
            BSP_MIN=$1
            ;;
        --clk)
            shift
            CLK_FREQ=$1
            ;;
        --smc)
            shift
            SMC_OVERRIDE=$1
            ;;
        --fw-tool)
            shift
            FWTOOL_OVERRIDE=$1
            ;;
        --bsp-ver)
            shift
            BSP_VER_OVERRIDE=$1
            ;;
        *)
            usage
            exit 1
            ;;
    esac
    shift
done

if [ -z "$proj_path" ]; then
    usage
    # meta-mango normally sits inside the project it belongs to, so the path is
    # almost always '..' - say so rather than leave it to the usage block.
    if [ -d "../project-spec" ]; then
        echo
        echo "This looks like a layer inside a PetaLinux project. You probably want:"
        echo "  $0 -p .."
    fi
    exit 1
fi

# _make_zip.sh stages through files/: one collection at a time per checkout.
exec 9> "$SCRIPT_DIR/files/.package.lock"
flock -n 9 || {
    echo "ERROR: secure packaging already running for this backend" >&2
    exit 1
}

base_tgt=$(get_target_name "$proj_path")
tgt="$(date +%y%m%d)_$base_tgt-signing-materials"

echo
echo "----------------------------------------------------------------------"
echo "                       Package Generation Summary"
echo "----------------------------------------------------------------------"
printf "%-12s : %s\n" "Detected Target" "$base_tgt"
printf "%-12s : %s\n" "Mode" "signing materials (no key material, no BOOT.BIN)"

collect_materials "$proj_path" "$tgt"

echo
echo "[Deliverables]"
printf "  %-12s : %s\n" "Directory" "./$BUILD_DIR/"
printf "  %-12s : %s\n" "Package" "$(readlink -f "$BUILD_DIR")/$tgt.tgz"
printf "  %-12s : %s\n" "Metadata" "$tgt.txt"
echo "----------------------------------------------------------------------"
