# Mango-versal secured package

A secure boot image for this board, ready to flash, with the files that go to
flash beside it. Built by `meta-mango-xilinx/scripts/wrap-package.sh --secured`
from the signing materials and the Key Manager's signed result.

The images are signed and encrypted with the key set named in
`signing/FLASH_NOTES.md`. They boot only on a card whose eFUSE already holds that
key set; any other card boots golden.

## Layout

```
images/linux/SECURED_GOLDEN.BIN   the signed image, for the golden slot
images/linux/SECURED_PRIMARY.BIN  the same image, for the primary slot
images/linux/boot.scr image.ub    the flash files of the signing materials;
             fpt.bin flash_map.txt  flash_map.txt has the offsets
manifest.txt                      the signing materials' record
signing/                          the Key Manager's notes and records
SHA256SUMS                        every file above but itself
```

## Flashing a card that holds that key set

Primary first; golden only after the new primary image has booted:

```bash
sha256sum -c SHA256SUMS
mango-ctl mgmt flash <bdf> images/linux/SECURED_PRIMARY.BIN boot
mango-ctl dev reset <bdf>
# Linux up on the new primary image, then:
mango-ctl mgmt flash <bdf> images/linux/SECURED_GOLDEN.BIN golden
```

Flash from the card's own Linux as above: on a card burned with AUTH_JTAG a JTAG
boot can be blocked.

For `mango-ctl mgmt flash -s on|off`, use `release.tar` from the wrapper's output
directory: it holds only the two secured BINs at its root.

A blank card is not flashed from this package: it takes `<T>-init.tar` from
the wrapper's output directory with `mango-ctl -s init`.
That tar holds the red key in the clear and is never part of this package.
