# Mango-versal secure boot signing materials

Everything needed to sign a secure boot image for this board. Built by
`meta-mango-xilinx/scripts/secure_boot/collect-signing-materials.sh` as
`<yymmdd>_<machine>-signing-materials.tgz`; the Key Manager's
`secure_boot/key_manager.sh` takes its exact path (`--material <that tgz>`).
The input is never renamed, and a name other than `*-signing-materials.tgz` is refused.

`key_manager.sh --material <that tgz> (--init | --from <data>) --out <data>`
leaves the signed result in `<data>/<T>-signed/` (`<T>` = the tgz name without
`-signing-materials.tgz`), and
`wrap-package.sh --secured --materials <that tgz> --signed <data>/<T>-signed`
packs the two into the flashable secured package.

**This package contains no key material.** It is the Developer half of the flow:
the person who builds never sees a key, and the person who holds the keys never
runs a build.

## Layout

```
bifs/              rendered BIFs, package-relative paths
  bootgen_secured.bif              golden image, authenticated + encrypted
  bootgen_provision.bif           init (provisioning) image, unsigned
  bootgen_provision_secured.bif   provisioning image, signed - legacy re-burn only
  _selftest.bif                    golden with the key lines removed
common/            read by both boot images
  pdi_files/       PL partitions: cdo, rnpi, rcdo
  files/           plm.elf psmfw.elf
  fw-tool.py       the .efuse_keys injector - you run it, bootgen never sees it
mblp/files/        bl31.elf u-boot.elf u-boot.dtb mblp.elf
                   mblp.elf (the product SMC) is loaded by both images; its
                   .efuse_keys slot is unprogrammed here.
                   common/files/plm.elf is the one write-all plm-firmware
                   variant from images/linux/plm.elf used by both images. The shipped PLM can
                   program eFuses over IPI4 agent 6 only.
nonsecured/        BOOT_PROVISION.BIN - the unsigned provisioning image
images/linux/      what gets flashed: boot.scr, image.ub, fpt.bin, flash_map.txt
                   boot.scr and fpt.bin are mango-bsp's, not build output
manifest.txt       every file's sha256, plus where the inputs came from
```

No flashing tool ships here - the four files under `images/linux/` are the
content, and the deployer writes them with whatever they already use.

`nonsecured/BOOT_PROVISION.BIN` is not `INIT_PROVISION.BIN`. It is bootgen's
unsigned build of `bifs/bootgen_provision.bif`, with `mblp.elf`'s key slot
still empty, kept as the proof that the materials build; it is never flashed.
The provisioning image that is flashed comes from the signer as
`INIT_PROVISION.BIN`, with `SECURED_GOLDEN.BIN` in golden. Key Manager leaves the
image in `<T>-signed/init/`; `wrap-package.sh` creates `<T>-init.tar` separately.
It exists only for a blank card's first burn: it
is unsigned and carries the red key in the clear. Later eFUSE changes (revoke
IDs, PPK add or invalidate) use no provisioning image: the product image carries
a signed field-policy record and the card applies it on request.

## Key Manager: signing

Create your key tree at the package root - the BIFs reference `keys/AES/*.nky`
and `keys/RSA/*.pem` relative to it. A symlink works:

```bash
ln -s ~/secure_boot_keys keys
```

Then run bootgen from the package root, because bootgen resolves BIF paths
against its own working directory and not against the BIF's location:

```bash
cd <this directory>
bootgen -arch versal -image bifs/bootgen_secured.bif -w -o BOOT_SECURED.BIN -p xcvp1202
```

The golden image needs the two-pass key procedure that
`meta-mango/meta-mango-xilinx/scripts/secure_boot/files/_sign_secure_boot.sh` runs as its build step:
delete the old `.nky` files, build once to generate them, patch Key 0 and the
two pinned IVs, then build again. Skipping the delete fails with *"AES Key file
has less keys than the number of blocks"* whenever the ELFs have changed size.

Before signing, check `manifest.txt` against what you were told to expect -
`board_xsa` in particular. Signing the wrong XSA produces an image that builds
clean and does not boot.

## Key Manager: injecting the eFUSE keys

`key_manager.sh --init` does this itself; there is no manual step.

`mblp/files/mblp.elf` ships with its `.efuse_keys` slot unprogrammed
(328 bytes of `0xff`) - the ELF is linked without key material so the build never
holds a key. For `--init` the Key Manager unpacks the materials into a private
work tree, builds the product image first from a field-policy copy
(`mblp-policy.elf`, slot still empty), then writes the key blob into the work
tree's `mblp.elf` with `common/fw-tool.py` and builds `INIT_PROVISION.BIN` from
it. The package's own `mblp.elf` is never modified.

The blob is fixed, not chosen per run: the values `AES_KEY`, `PPK0_HASH`,
`METAHEADER_IV` and `PLM_IV`, plus the automatic `AES_WR_LK` and `PPK0_WR_LK`
locks. Anything else in the request is refused. The values are raw bytes in a
binary slot, not text, so `strings` shows nothing; this reads the slot back:

```bash
python3 common/fw-tool.py mblp/files/mblp.elf get efuse_keys
```

Only `INIT_PROVISION.BIN` carries the blob. Field operations (`--from`) write no
key blob; they inject a field-policy record instead.

`manifest.txt` pins both this tool's sha256 and the slot's contents at handover,
because a mismatched pair burns values at the wrong offset.

## Verifying the materials without keys

`bifs/_selftest.bif` is the golden BIF with the authentication, encryption and
key lines removed. Building it needs no keys, and it exercises the same
partition set the signed image will:

```bash
bootgen -arch versal -image bifs/_selftest.bif -w -o /tmp/selftest.bin -p xcvp1202
```

That is how to tell "my keys are wrong" from "the materials are wrong". The
packaging step already ran exactly this and checked every partition came back;
its output is not shipped, because a 22MB image that cannot be signed and only
boots an unprovisioned board is not worth carrying.

## Flashing

`images/linux/flash_map.txt` has the partition table, the offsets, the size
limits and which slot each image belongs in - four regions make a bootable
device, and this package carries three of them:

| offset | file | from |
| --- | --- | --- |
| `0x0` | `fpt.bin` | `images/linux/` |
| `0x20000` | `boot.scr` | `images/linux/` |
| `0x60000` | `BOOT.BIN` | **not here** - see below |
| `0x06000000` | `image.ub` | `images/linux/` |

There is deliberately no `BOOT.BIN`, because which one you mean is the whole
question: the provisioning image before the eFUSEs are burned, and the image
you signed afterwards.

The two boot slots are separate writes. `0x60000` is the **primary** slot;
`0x03000000` is **golden** and takes the signed image on its own:

```bash
mango-ctl mgmt flash <dev> BOOT_SECURED.BIN golden
```

## Order

Get a signed image booting from the golden slot first, then burn the eFUSEs,
then move the board fully to the secure image. eFUSE is one-time programmable: a
wrong burn bricks the board, and once PPK0 is burned JTAG boot mode is refused
(`0x203`), so there is no recovery path.
