# Secure boot with the product PLM

The provisioning and product boot images both use `plm.elf`. Before the first
eFuse burn, the SMC asks the PLM verifier to check the Golden image's partition
signatures against the PPK hash in the INIT blob using verifier API 2. The SMC
authenticates every encrypted partition with the proposed AES key before applying power to the eFuse rail. Once provisioned, the PLM
checks signatures against an active eFuse PPK. For an encrypted partition, it
also checks the AES-GCM secure header and authentication tag.

## Build the product PLM

Enable field NVM access and the partition verifier in `petalinuxbsp.conf`:

```bitbake
MB_FIELD_NVM_WRITE_ALL:pn-plm-firmware = "1"
MB_FIELD_PLM_VERIFIER:pn-plm-firmware = "1"
```

With the PetaLinux environment loaded, run this from the project directory
containing `project-spec/`:

```sh
petalinux-build -c plm-firmware
```

The build deploys `images/linux/plm.elf` and
`images/linux/plm.field-nvm-init-verifier.sha256`. Signing-material collection
checks this digest against the staged ELF, and the INIT package builder checks
it again against the bootloader its BIF loads. See the [product PLM
documentation](plm-firmware/README.md) for NVM permissions and verifier details.

## Contract files

`plm-firmware/` holds the two headers the product PLM shares with the SMC
firmware. Both sides must be built from the same version of them.

| File | Holds |
| --- | --- |
| `plm_ipi_config.h` | the IPI channel of the SMC requester |
| `plm_verify_wire.h` | the request and response layouts of the partition verifier |

## Switches

All switches are off by default, so a normal build gets the vendor `plm.elf`.

| Switch | Adds to `plm.elf` |
| --- | --- |
| `MB_FIELD_NVM_WRITE_ALL` | eFuse writes, for the SMC requester only |
| `MB_FIELD_PLM_VERIFIER` | the partition verifier (user module `0x81`) |
| `MB_FIELD_NVM_PUF` | the PUF services |
| `MB_FIELD_NVM_BBRAM` | the BBRAM services |

## User module slots

The common recipe reserves user module slot `0x80` and puts the verifier at
`0x81`.
