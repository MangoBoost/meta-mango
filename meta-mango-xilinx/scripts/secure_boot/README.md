# Versal Secure Boot

Key generation, signing, eFUSE provisioning and secure `BOOT.BIN` generation for
the Versal board.

---

## Roles

| Role | Tools | Scope |
| :--- | :--- | :--- |
| **Developer** | bitbake, XSA | build the sources, produce the unsigned package |
| **Key Manager** | bootgen, openssl | own the keys, sign/encrypt, build the burn images |

The Developer never sees a key. The Key Manager never runs bitbake. Key
generation is independent of a build; signing uses the Developer's materials.

---

## Quick start

### 1. Developer — build machine

```bash
petalinux-build   # with MB_FIELD_NVM_WRITE_ALL=1 (IPI4): the one field PLM variant
# common/files/plm.elf boots both images;
# the shipped PLM can program eFuses over IPI4 agent 6 only. See
# recipes-bsp/plm/plm-firmware/README.md

cd meta-mango
./meta-mango-xilinx/scripts/secure_boot/collect-signing-materials.sh -p ..
#  -> deliverable/<date>_<machine>-signing-materials.tgz   hand this to the Key Manager
```

### 2. Key Manager — key machine

Use the explicit customer contract:

```bash
cd /path/to/meta-mango/meta-mango-xilinx/scripts/secure_boot
M=/path/261123_mango-versal-lp-signing-materials.tgz
./key_manager.sh --material "$M" --init --out /path/new-data
../wrap-package.sh --secured --materials "$M" \
  --signed /path/new-data/261123_mango-versal-lp-signed -o /path/release
./key_manager.sh --material "$M" --from /path/new-data --out /path/next-data
../wrap-package.sh --secured --materials "$M" \
  --signed /path/next-data/261123_mango-versal-lp-signed -o /path/next-release
```

Generation validates and atomically publishes `<out>/<T>-signed/`, where `<T>`
is the materials basename without `-signing-materials.tgz`; ID/PPK changes are
supported. Pass that directory to `wrap-package.sh --secured --materials <tgz>
--signed <out>/<T>-signed`; it only reads that directory. Init leaves
`init/INIT_PROVISION.BIN` in the signed result. The wrapper creates a separate
`<T>-init.tar` (`INIT_PROVISION.BIN`, `SECURED_GOLDEN.BIN`,
`SECURED_PRIMARY.BIN`) beside the secured package for `mango-ctl -s init`.
Keep it confidential: INIT contains AES provisioning material;
private RSA keys remain in the local `keys/` tree.
The host confirms Golden boot, writes the secured Primary, erases the plaintext
tail and confirms Primary boot. Materials require current product init/policy
capabilities. See the validation and IV rules below: offline checks do not
establish card boot or readback, and S-HWRoT is unsupported.

The workspace commands below are the legacy interface; the `--material` path above
publishes a signed directory for the wrapper instead of a `flash-*.tar` in `out/`.

Legacy `--gen-keys <archive> --from <project>` creates `material-<sha256-prefix>`
states, adding a counter on collision. An existing project requires explicit
`--keys-from <current-data>/keys`; no latest state is selected automatically.
The archive is copied without renaming the input. Legacy standalone provisioning firmware is excluded from these materials.
The product init artifact accepts only blank security and the exact init mask;
legacy arbitrary-mask burn recipes are unsupported with new materials.

Each legacy provisioning tar holds `SECURED_GOLDEN.BIN` (golden) and
`INIT_PROVISION.BIN` (temporary primary). Field tar files use the two SECURED names. See
[Provision](#provision-the-two-images-a-card-is-flashed-with) below for what each mode
burns and how to flash it.

Each run also leaves `<state>/<package>-signed/` (`<package>` = `<date>_<machine>`),
which `wrap-package.sh --secured` packs with the state's package into the flashable
secured package (`../README_secured_pkg.md`). The run's last line is that command:

```bash
../wrap-package.sh --secured --materials files/workspaces/boostx/material-<digest>/261001_mango-versal-lp-boostx-base-signing-materials.tgz
#  -> 261001_mango-versal-lp-boostx-base-secured/ and -secured.tar beside that package
```

```
files/workspaces/<project>/<state>/            <state> = material-<digest>[-counter]
├── <original-archive-name>    the Developer's package, copied in
├── keys/                      the key set. THE ONLY COPY - back it up off this checkout
├── out/                       flash-*.tar, and <time>/FLASH_NOTES.md per run
├── .work/                     work trees; key copies are shredded on exit, the rest is kept
├── workspace.txt              FORMAT, PROJECT, STATE, PACKAGE, CREATED, FROM/KEYS_FROM, PSK_FPR
└── history.log                one line per action
```

**Revoking is cumulative.** `--revoke N` (on `--gen-keys`, or `./key_manager.sh --revoke N
<state>` on an existing state) sets every `REVOKE_ID` bit for IDs `0..N`, keeping bits
already set, and the next images are signed above the highest revoked ID. A board that refuses ID N must not
accept an older image either, and a register of which lower IDs were skipped is exactly
what nobody keeps for boards in the field. A hand-edited mask with holes is accepted but
the before/after plan warns about it. `--revoke` is refused on a state that has already
produced a flash tar; make the next state instead.

**All IDs 0..255 are usable.** `--revoke id N` accepts 0..254, preserves every
source bit and signs both roles with `target_mask.bit_length()`. ID 255 already
revoked means exhaustion. A request adding no bits fails; use image-update instead.
The signed IdRevoke policy uses `N+1` as `belowId`, independently of the new
signing ID. Existing higher revoked IDs remain set, while unrequested holes
above N remain usable. For example, source {9} with N=4 yields {0..4,9},
policy belowId=5 and signing ID=10.
The generator reuses the image-update signing/provenance path and atomic
publication. Only target revoke rows change in copied keys/settings; no key blob
or AES payload enters either SECURED image. Generation is not card application.

`workspace.txt` keeps `STATE` and `PACKAGE` separately, and `FROM` names the state the
keys were copied from. `--gen-keys` never hands an existing `keys/` to the generator and
never copies over one; on a provisioned board's tree `efuse_keys.txt` *is* the board
state. Initial provisioning chooses its write plan internally; `--efuse-write` is removed.
A before/after run refuses two states from different projects and signs with the
**after** state's package; the before state's package stays as the record of how that
state was made.

A bare key tree (`secret_key.txt` at its top) still works wherever a workspace does,
with `--tgz` naming the package; the tar then lands in the current directory.

**Importing a key set that predates state directories** (a board already provisioned
from a bare tree): make the project's first state from that tree with `--keys-from`, as a
`.tar` of the tree or the tree itself. It is taken as the card's state: `efuse_keys.txt`
is not regenerated. Later imports must also select their source explicitly with `--keys-from`.

```bash
./key_manager.sh --gen-keys <path>/<date>_<machine>-signing-materials.tgz --from <project> --keys-from <old-tree.tar>
```

| Script | Options |
| :--- | :--- |
| `key_manager.sh` | `--material <tgz> (--init \| --from <data>) --out <dir> [--revoke id N \| --add ppk N \| --revoke ppk N]` |
| `key_manager.sh` (legacy) | `--gen-keys <tgz> --from <project-dir> [--keys-from <tar\|dir>] [--revoke <N>]` · `--revoke <N> <state>` · `--init <state\|dir>` · `<before-state> <after-state>` · `--dry-run` · `--tgz <path>` · `--proj/--work/--out` · `--keep-work` · `-v` |

`key_manager.sh` is the only script a Key Manager runs. It hands key generation to
`files/_gen_keys.sh` and signing to `files/_sign_secure_boot.sh` (unpack, verify, sign,
inject, build). Both are internal; run them by hand only to debug one step.

Legacy initial provisioning uses `AES_KEY`, the PPK0 hash, `METAHEADER_IV`, `PLM_IV`
and the requested revoke rows. The serializer couples each AES/PPK write to its
write lock. Firmware writes and verifies that value, sets its lock, and checks
lock readback before continuing. Failed verification or locking stops provisioning.
AES verification uses the hardware CRC path; AES is not readable as plaintext.

Customer lock controls, `--efuse-write`, `--user-slot`, USER_KEY fields, BLACK_IV,
DATA_PARTITION_IV and DEC_ONLY are rejected. This is the red-key A-HWRoT flow;
PUF/black-key provisioning is outside its scope. Already locked AES cannot be
verified for an armed retry through the current client API, so that retry is refused.

The legacy command must print `RESULT: PASS` before anything reaches a board.

### 3. Board — irreversible from here

> **eFUSE is one-time programmable.** Verify the target and requested settings
> before applying an initial package. AES and PPK writes lock automatically after
> verification. A failed run requires checking the failure stage and actual fuse
> state; generation success alone does not establish that a card is recoverable.

For the current `--material --init` flow, run `wrap-package.sh --secured` first.
Use its separate `<T>-init.tar` with `mango-ctl -s init`, following
`<T>-signed/init/FLASH_NOTES.md`. The tar includes the temporary
`INIT_PROVISION.BIN` and final `SECURED_PRIMARY.BIN`; the host verifies Golden
boot, installs the final Primary and verifies its boot.

The manual sequence below applies to legacy `flash-init-<time>.tar` only:

```bash
tar xf flash-init-<time>.tar            # SECURED_GOLDEN.BIN, INIT_PROVISION.BIN

# 1. golden slot first
#    It is encrypted with the eFUSE red key, so on a blank part it does not boot
#    until step 2's burn has written AES_KEY.
mango-ctl mgmt flash <dev> SECURED_GOLDEN.BIN golden

# 2. provisioning image to the primary slot (the default - no slot argument), boot
mango-ctl mgmt flash <dev> INIT_PROVISION.BIN
mango-ctl dev reset <dev>
#    The provisioning app burns, copies golden to primary and resets. Keep power until
#    the UART shows, in order:
#      key blob: valid
#      burn stage 'values': programmed
#      OSPI GOLDEN COPY: P.1 (golden) -> P.0 (primary)
#    After the reset both slots hold SECURED_GOLDEN.BIN. Linux up = done.
```

Never have both slots unsigned at burn time. After the burn the only update path
is in-band flash.

---

## Layout

This workspace layout describes the legacy interface. Current `--material`
generation publishes under the requested `--out` directory.

```
key_manager.sh           Key Manager: workspaces, --gen-keys, and the two flash images (first burn or re-provision)
files/
├── workspaces/<project>/<state>/   Key Manager state dirs (git-ignored): package, keys/, out/, .work/
├── _gen_keys.sh         key generator key_manager.sh --gen-keys runs: keys, ppk0_hash, efuse_keys.txt
├── _sign_secure_boot.sh signing engine key_manager.sh runs: unpack, sign, inject, verify
├── _key_manager_lib.py  key_manager.sh's planner, image checks and secure-image entry/publish
├── _material.py         signing-materials name and content checks
├── _initial_release.py  secure-image --init build
├── _image_update.py     secure-image update, ID revoke and PPK change build
├── _secure_release.py   signed-result packaging and checks
├── _ppk_state.py        PPK slot state
├── _field_policy.py     signed field policy record
├── _make_zip.sh         Developer's package builder (collect-signing-materials.sh calls it)
├── _steplib.sh          shared PASS/FAIL step runner
├── _efuse_iv.sh         the two pinned IVs. One copy, two readers
├── _pkg_xsa_bif.py      XSA BIF parser
├── bifs/                BIF templates + the AUTH_JTAG BIF
└── xsa_files/           XSA hardware files
```

The top level is what a human types. Everything else lives under `files/` with a
leading `_`, including `_make_zip.sh` - the Developer's entry point is
`collect-signing-materials.sh`, beside `key_manager.sh`, which calls it.

Each wrapper holds its own steps as `sb_step_*` functions, run in subshells by
`_steplib.sh`, with per-step logs under `files/logs/<timestamp>/` whether or not
`-v` is given.

---

## Outputs

The following is output from the legacy signer
`files/_sign_secure_boot.sh` in its package directory.
`key_manager.sh` runs it inside `<workspace>/.work/`, keeps only the two images it verified,
renames them `SECURED_GOLDEN.BIN` / `INIT_PROVISION.BIN` and packs them into the
`flash-*.tar` described under [Provision](#provision-the-two-images-a-card-is-flashed-with).

| File | What it is |
| :--- | :--- |
| `sign/BOOT_SECURED.BIN` | production image, signed + encrypted. **No key inside** (`keysrc = efuse_red_key`) |
| `sign/BOOT_PROVISION.BIN` | unsigned burn image, for a board whose PPK0 is not burned yet |
| `sign/BOOT_PROVISION_SECURED.BIN` | signed burn image, for eFUSE work *after* the burn |
| `<proj>/<date>_<machine>-secured-boot.tgz` | the flashing half, packed by step 7 |
| `authenticatedJtagImage-rsa.bin` | JTAG unlock for a provisioned board. Never ship it |

Step 7 packs `BOOT_SECURED.BIN`, `BOOT_PROVISION_SECURED.BIN` and a
`flash_notes.txt` — board, `psk_fpr`, the sha256s and the slot order. Handing
over images without that order is how a board gets bricked.

**Deliver as two packages, never one.** The production image carries no key and can
go through normal channels. Both burn images carry the red key when `AES_KEY` is
armed — controlled path, once per board family, destroyed after the burn.

`--first-burn` packs `BOOT_PROVISION.BIN` into the tgz as well, for the early
stage where the flashing operator also burns the eFUSEs. That collapses the
two-package rule into one: with `AES_KEY` armed the whole tgz is key material,
so it takes the controlled path end to end. Drop the flag once flashing and
burning become separate roles.

`--pure` packs `BOOT_PROVISION.BIN` **instead of** `BOOT_PROVISION_SECURED.BIN`, so
the tgz is the product image plus the unsigned burn image and nothing else. Use it
for a board whose PPK0 is not burned yet — that board refuses the signed burn image,
so shipping it is noise the flashing operator has to reason about. Same red-key
handling as `--first-burn`: with `AES_KEY` armed the whole tgz is key material. The
two flags are exclusive.

Keep `sign/BOOT_PROVISION_SECURED.BIN` out of band when you use `--pure`: after the
burn it is the only provisioning image the board still boots, and it cannot be
rebuilt from a later package.

The signed burn image cannot be made later: it needs this package and this key set,
and the package is replaced every build.

---

## Keys

`files/workspaces/<project>/<state>/keys/` — `secret_key.txt`, `RSA/psk1_rsa.pem`,
`RSA/ssk1_rsa.pem`, `ppk0_hash.txt`, `efuse_keys.txt`, `AES/`. Git-ignored. A bare tree
anywhere else (`--gen-keys <dir>`) has the same layout.

- **Back up the whole tree together, off this checkout.** It sits inside the repo
  working tree, so `git clean -xfd` or a fresh clone takes it with everything else.
  `psk1_rsa.pem` cannot be regenerated: lose it and every board burned with its
  PPK0 hash is permanently unbootable.
- **The tree is complete or empty.** `files/_gen_keys.sh` refuses a partial one rather
  than regenerating a missing key beside the survivors — that pairing signs for a
  key no board was burned with, and nothing downstream can tell.
- To make a *different* set, move the tree aside first. Never for a board family
  whose PPK0 hash is already burned.
- `efuse_keys.txt` holds the red key in the clear (mode `600`). Do not copy it out
  of the key tree.
- Record `psk_fpr` from `files/_gen_keys.sh` in the board-family register and compare it
  on every signing run. `files/_sign_secure_boot.sh` prints it in preflight.

---

## Provision: the two images a card is flashed with

This section describes legacy workspace commands. Current `--material`
generation uses the signed directory and `wrap-package.sh` described above.

```
./key_manager.sh --init <state>                       # blank card, first provisioning
./key_manager.sh <before-state> <after-state>         # provisioned card, move to the after state
./key_manager.sh --init <keys-dir> --tgz <pkg>                       # the same, bare key trees
./key_manager.sh <before-keys-dir> <after-keys-dir> --tgz <pkg>
```

Both produce `flash-init-<time>.tar` (`--init`, blank card) or `flash-update-<time>.tar`
(already provisioned card) in the (after) state's `out/` (bare trees: the directory it was
run from), holding `SECURED_GOLDEN.BIN` (golden) and `INIT_PROVISION.BIN` (primary), and
both flash the same way: golden first, then primary, boot; the provisioning app burns,
copies golden to primary and resets.

**First provisioning (`--init`).** The key set is the state's `keys/`, fresh from
`--gen-keys`. The burn uses the selected red key, PPK hashes and IVs with automatic key locks.
`INIT_PROVISION.BIN` is unsigned and plaintext, because a blank card has no PPK hash to
check a signature against; its key blob holds the red key in the clear, so it takes the
controlled path and is destroyed after the burn. The production image is `efuse_red_key`
throughout and does not boot until the burn lands.

**Re-provision (`<before-state> <after-state>`).** The before state's `keys/` is the tree
the cards were provisioned with. The after state is made with `--gen-keys <pkg> --from
<project> --keys-from <current-data>/keys`, which copies the explicitly selected tree, and then given the revoke bits
to add. Nothing is promoted or moved: once the burn is confirmed on the card,
the after state is simply the card's current state. With bare trees the two are
`<before-keys-dir> <after-keys-dir>`.

| change in the after tree | what is burned | production image |
|---|---|---|
| `REVOKE_ID_<n>` filled in `efuse_keys.txt` | that row | `efuse_red_key`, signed with the highest revoked ID + 1 |
| a different `secret_key.txt` (AES key) | nothing: the run fails with `FAIL: the AES key differs` | the red key is burned once and never changes |

The build does not know which card it is for. It assumes the state the before tree
describes: its provisioning (red key, its PSK in PPK0, the IVs) plus any `REVOKE_ID` rows its
`efuse_keys.txt` carries. Refused, because a fuse only goes 0 -> 1:

- a different AES key, RSA pair or IV in the after tree (the AES row, PPK0 and the IVs are burned);
- a revoke row that clears a bit the before tree has; adding bits to a nonempty row
  requires provisioning firmware dated 261007 or later;
- an after tree identical to the before tree.

The package to sign is the **after** state's `*-signing-materials.tgz` (bare trees: the one in
the project root of this clone or of the clone the key trees live in; `--tgz` to name
another).

Output: `flash-update-<time>.tar` in `<after-state>/out/`, written only when every check passes:

| file | slot |
|---|---|
| `SECURED_GOLDEN.BIN` | golden |
| `INIT_PROVISION.BIN` | primary, signed with the before key set: burns the change, copies golden to primary, resets |

Flash golden first, then primary, boot, and keep power until `burn stage 'values':
programmed` and the golden copy finish. After the reset both slots hold the production image.
The golden image boots before and after the burn (same AES key, its revoke ID not yet
revoked). If the production image fails after the burn, recovery is over
JTAG. `--dry-run` prints what would be burned. Notes and checks stay in
`<after-state>/out/<time>/` (bare trees: `<project>/.provision-work/`).

Limits: the AES key never changes (the plan step refuses it). This legacy flow does not
invalidate PPKs; use `--material … --revoke ppk N`.

Known behaviour:
- With `--init` the key blob holds the red key, so `mblp-prov.elf` and the unsigned
  `BOOT_PROVISION.BIN` carry it in plaintext. A re-provision arms no `AES_KEY`. `key_manager.sh`
  shreds every key copy in its work tree on exit unless `--keep-work`.
- Run 2 uses `files/_sign_secure_boot.sh --product-only`. Without it, "build burn images" fails
  with `Key0 must be same across the BIF`: the unedited provisioning BIF makes new random
  `.nky` files next to ones already set to the after key.
- The provisioning app's payload is not decrypted; the notes mark that check PARTIAL.
- The AUTH_JTAG messages in `out/<time>/` carry a revoke ID (the PLM checks it against the
  `REVOKE_ID` rows before the signature): `.before.bin` the provision image's ID, `.after.bin`
  the production image's. Keep the one that matches the card's state; a message whose ID
  the card has revoked is refused however good its PPK.
- Do not run `files/_sign_secure_boot.sh` in the same clone while `key_manager.sh` runs: both write
  `files/logs/<second>/` and `authenticatedJtagImage-rsa.bin` (key_manager.sh restores the latter).

---

## Open item

The word order inside a key-blob slot is **not confirmed against silicon**. The
injector and the firmware agree with each other; whether that matches what XilNvm
expects is unverified — mango-bsp `mb1-efuse-implementation.md` §10.6 owns the
question. A reversed PPK0 hash is a board that boots nothing.

Settle it non-destructively before the first burn: the provisioning app has a
read-only eFUSE mode, so a board already holding a known PPK0 can be read back.

Validate the hardware byte order before provisioning. PPK writes automatically
lock after readback; customer arm lists cannot disable these locks.

## Single-call secure-image interface

```sh
M=/path/261123_mango-versal-lp-signing-materials.tgz
./key_manager.sh --material "$M" --init --out project/initial
./key_manager.sh --material "$M" --from project/initial --out project/update
./key_manager.sh --material "$M" --from project/initial --revoke id 4 --out project/revoked
./key_manager.sh --material "$M" --from project/initial --add ppk 1 --out project/registered
./key_manager.sh --material "$M" --from project/registered --revoke ppk 0 --out project/rotated
```

Generation accepts one security change, only with `--from`: ID 0..254 or PPK 0..2.
Init, image-update, ID revoke and PPK add/revoke callbacks are implemented.
Parent directories are created as needed. Existing destinations and outputs
overlapping the source are rejected. The source is unchanged.

Success prints the out and signed directories, the materials SHA-256, the
init or IV notice, the result record and, last, `next: wrap-package.sh … --signed
<out>/<T>-signed`. The signed result contains both secured BINs,
`FLASH_NOTES.md`, `SHA256SUMS`, `signing/signer`,
`signing/package_sha256`, and `signing/release-info.json`; init also contains
`init/INIT_PROVISION.BIN` and notes. The wrapper writes `release.tar` (the two secured BINs at the root, the input
of `mango-ctl mgmt flash -s on|off`) and, for init, `<T>-init.tar` beside
`<T>-secured.tar`. Each has a `.sha256`. All tar files are uncompressed USTAR
archives. Golden and Primary need
not be the same bytes; `wrap-package.sh` checks they carry the same PPK hash,
revoke IDs and encryption key source.
The result line is
`SECURE_IMAGE_RESULT {"format":"mango-secure-image-result/1","operation":"init","out":"/absolute/out","signed":"/absolute/out/<T>-signed","sha256":"..."}`.
Operation names are `init`, `image-update`, `id-revoke`, `ppk-add`, `ppk-revoke`.
No result record is emitted on failure.

Legacy `--gen-keys`, `--init <state>` and `<before> <after>` remain available.
Key Manager never creates `release.tar`; `wrap-package.sh --secured` packages the signed result into it.

### Signing-material input contract

New secure build output is `*-signing-materials.tgz`.
KM `--material` and the internal signer `--material` (`--tgz` alias) take an exact path.
The old `*-secured-img.tgz` name is refused; rebuild the materials to get the new name.
Checks require OS/FW/BIF inputs, hardware partitions, manifest SHA-256 coverage,
matching BIF/manifest target (`xcvp1202`), unprogrammed provisioning slots, and no key files.
These are integrity/completeness checks, not authenticated FW-policy or board identity proof.
FW policy metadata and capability authentication remain follow-up work.

Deployment members use only the fixed names above, including legacy CLI output.
The host rejects old field names and mixed old/new packages; regenerate them.
The helper result JSON is an internal response, not a package member. Init uses
Golden and INIT before replacing Primary with the packaged secured Primary image.

### Validation and release metadata

Generation verifies signatures and authenticated policy on private snapshots.
Plaintext generation inputs are scanned for key/provisioning material.
Secured images require operational policy; INIT_PROVISION must not carry field
policy. Init results include Golden, INIT_PROVISION and the final secured Primary.

For `--material`, local `release-info.json` and
`<T>-signed/signing/release-info.json` record operation, source/target mask,
source/signing PPK, policy, role facts, image SHA-256, `material_name` and
`material_sha256`. No `release.tar` is created. The local record is retained for
generation provenance and inspection, never authorization to write eFuses.
Hosts must re-extract/authenticate the images and policy. All validation is
offline, not evidence of physical boot or card application.

### Existing-key image update and IV safety

`--material new-signing-materials.tgz --from current-data --out new-data` creates
both secured roles from the same operational image. Keys, AES/eFuse IV settings,
signing slot and revoke mask are retained; missing keys fail without init fallback.
Key hashes validate explicit `signing_slot`/`ppk_slots` references, including legacy
RSA filenames. Historical ARMED values stay in configuration; metadata separates
`source_burn_request` from empty `current_burn_request` and `security_change=false`.
None policy introduces no provisioning blob or AUTH_JTAG. Apply with `-s off`.
Nested PDI, indirect/pre-signed/compressed BIF inputs are unsupported. Private
work is removed before atomic publication; persistent keys remain unchanged.

Only A-HWRoT is supported. Every image signed with a key set uses its eFuse
`PLM_IV` exactly as burned. The PLM IV is public in the boot header; RSA
authentication protects image integrity. Key rolling (`blocks = 1728(*)`) limits
the red-key/PLM-IV block to the first 1728 bytes. The metaheader is authenticated
plaintext, and Bootgen generates PMC IVs. Stored AES/eFuse IV settings remain
unchanged. Source images and prior IV metadata must agree with the eFuse PLM IV.
Source image IDs must agree and are preserved.

### PPK registration and transition

`--add ppk N` creates RSA4096 keys in `keys/ppk/slot-N/{psk,ssk}.pem` and records
three `ppk_slots` (`hash`, `psk`, `ssk`, `registration`, `invalid`) plus signing slot.
Registration is empty/pending/confirmed; invalidation none/pending/confirmed.
Add uses the current signer and PpkAdd; occupied, invalid or signing slots fail.
`--revoke ppk N` targets the current signer and requires exactly one other planned
or confirmed non-invalid slot with matching keys. Both images use that replacement
and PpkInvalidate. Pending state never becomes card-confirmed during generation.
AES/eFuse IVs and IDs stay unchanged; each image uses the eFuse PLM IV.
Later updates and ID revocations follow the new signer. No field operation has
a provisioning blob. After registration generate the transition using `--from`.
Apply must verify the replacement's actual hash/live/lock and both boot roles.
Install compatible SMC on both roles: Golden then Primary must actually boot;
verifying the other partition is not boot evidence. New requests, cancellation
and image mutation invalidate stored proof. Physical tampering/older firmware
remain outside that protection. All boot members receive the SHA footer.
Initial provisioning does not embed an AES key checksum in SMC or metadata.
The card verifies Golden with PLM AES-GCM after burn, then requires actual
authenticated Golden and Primary boots before completion.
