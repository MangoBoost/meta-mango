# Product field NVM PLM

`../mango-plm-product.inc` applies these product features and checks to
`plm-firmware`. Configure the product PN as shown below. See the
[overview](../README.md).

There is one field NVM PLM variant, write-all (patch 0002). It is opt-in, uses
this directory's copy of the SMC's `plm_ipi_config.h`, and is the PLM of both the shipped product image
and the provisioning image. The default recipe is unchanged when the flag is 0:

```bitbake
MB_FIELD_NVM_WRITE_ALL:pn-plm-firmware = "1"
```

There is no read-only variant: shipped boards must burn eFuses (e.g.
revocation IDs).
Security: the shipped PLM can program eFuses, but only for the selected SMC requester
(IPI4/agent 6 by default).

The vendor API list is retained, with permissions restricted to the selected
SMC requester: IPI4/agent 6 or IPI5/agent 7. Other requesters, mixed requester
masks, CDO and unknown command forwarding are rejected. All three vendor
eFuse write categories are enabled. FEATURES retains the vendor compile-time
write guards, PUF-mode selection and unsupported-command diagnostic, and also
advertises FEATURES itself for the command-entry feature check.

PUF and BBRAM services are disabled by default (patch 0004). Their
implementations remain in the vendor source; `#if` guards
remove permissions, feature advertisements and dispatch references so the
linker can discard the unused code. The default table grants **26 of 37**
operations. Re-enable either service in the product configuration:

```bitbake
MB_FIELD_NVM_PUF:pn-plm-firmware = "1"
MB_FIELD_NVM_BBRAM:pn-plm-firmware = "1"
```

Both options apply equally to the normal and SPDM PLMs. Both enabled restores
the 37-operation table; PUF only grants 32, BBRAM only grants 31. All other NVM
functionality remains, including bulk `EFUSE_WRITE` (API 6), used by the current
SMC's revocation-write wrapper and factory provisioning. The vendor reads for
off-chip revocation ID, user fuses, boot environment and cache are available to
the selected SMC requester. Native PLM debug settings and memory allocation
are unchanged.

When PUF is enabled, the vendor PUF mode remains mutually exclusive. Both PUF-mode read and mutation IDs appear in the
permission table, but FEATURES and execution admit only the operation compiled
by `XNVM_ACCESS_PUF_USER_DATA`: PUF helper data by default, or PUF-as-user fuses
in the alternate native configuration. This patch does not change that mode.

The recipe checks that the IPI header copied into the PLM source matches the
SMC build input, and records the built ELF's SHA256. It does not inspect the
linked NVM permission table.

This is also the only provisioning PLM. Match `MANGO_FIELD_NVM_USE_IPI5` to
the product SMC requester. Material collection stages the
project's `images/linux/plm.elf` once as `common/files/plm.elf` for both images:

```bash
./meta-mango-xilinx/scripts/secure_boot/collect-signing-materials.sh -p <project> \
    --smc <next-smc.elf> \
    --bsp-ver <release-version>
```

The material manifest records the chosen PLM's actual SHA256 and source path.
The filename is a label, not proof of the permissions. Packaging builds only
unsigned material self-tests.

## PartitionVerify (opt-in)

```bitbake
MB_FIELD_NVM_WRITE_ALL:pn-plm-firmware = "1"
MB_FIELD_PLM_VERIFIER:pn-plm-firmware = "1"
```

Module 0x81 provides Features, field PartitionVerify (API 1), and INIT verification (API 2) for IPI4 / agent 6
only; CDO and mixed requester masks fail. Slot 0x80 is reserved for SPDM.
Request and response layouts come from `plm_verify_wire.h`. It and
`plm_ipi_config.h` mirror the SMC firmware's contract headers: when that
contract changes, update both in the same change as the patch that follows
it. Fragmented requests are assembled
in bounded TMR workspace. Verification alone does not authorize flash.

Before the first burn, the INIT SMC asks the verifier to check each Golden signature
against the proposed PPK hash using API 2. The SMC also authenticates each encrypted
partition’s complete AES-GCM stream, including the separate bootloader and PMC CDO
streams. This INIT profile uses the proposed red AES key with DPA-CM disabled.
The AES key remains in the SMC. The PLM signature check requires blank PPK rows
and returns a distinct INIT result. It establishes consistency with the proposed
key. Once provisioned, partition verification uses the active eFuse PPK.

AES follows vendor DecryptInit, CfgKupKeyNIv(TRUE), DecryptUpdate(NO_CFG_DST_DMA),
and DecryptFinal ordering. Plaintext enters KUP registers, never loader/output
buffers. Cleanup disables KUP, zeroizes key/IV, restores the AES instance and
releases ownership on every acquired path; busy leaves other callers untouched.
Missing AES/DPA KATs run vendor tests and report SelfTestFailed on failure.

Shared patch 0001 defines user modules; the verifier adds its boot hook.
Generation, fragment assembly and RSA workspaces use TMR, not PMC scratch.
Authenticated JTAG stays enabled; no extra boot features are trimmed.
Disabling the verifier retains write-all behavior. The recipe checks that the
verifier wire header copied into the PLM source matches the SMC build input.
Clean the recipe before rebuilding changed private sources.
