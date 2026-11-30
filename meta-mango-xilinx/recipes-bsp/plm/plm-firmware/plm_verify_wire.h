/* SPDX-License-Identifier: MIT */
/**
 * @file plm_verify_wire.h
 * @date 2026-11-02
 * @brief Plm verify wire.
 * Copyright (c) 2026 MangoBoost, Inc. All rights reserved.
 */
/* One combined RSA/AES partition check. Canonical PLM wire. */
#ifndef MANGO_PLM_VERIFY_WIRE_H
#define MANGO_PLM_VERIFY_WIRE_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
  #define MANGO_PLMV_ASSERT(c, m) static_assert(c, m)
#else
  #define MANGO_PLMV_ASSERT(c, m) _Static_assert(c, m)
#endif
#define MANGO_PLMV_MODULE_ID            0x81u
#define MANGO_PLMV_USER_MODULE_SLOT     1u
#define MANGO_PLMV_USER_MODULES_MIN     2u
#define MANGO_PLMV_API_FEATURES         0u
#define MANGO_PLMV_API_PARTITION_VERIFY 1u
#define MANGO_PLMV_API_INIT_VERIFY      2u
#define MANGO_PLMV_API_MAX              3u
#define MANGO_PLMV_IPI_HDR(api, words) \
  ((uint32_t)((((uint32_t)(words) & 0xffu) << 16) | (MANGO_PLMV_MODULE_ID << 8) | ((uint32_t)(api) & 0xffu)))
#define MANGO_PLMV_IPI_REQ_LEN           2u /* 32-bit arguments after the IPI header, not an IPI number */
#define MANGO_PLMV_IPI_W_SEQ             0u
#define MANGO_PLMV_IPI_W_LEN             1u
#define MANGO_PLMV_IPI_R_STATUS          0u
#define MANGO_PLMV_IPI_R_RESULT          1u
#define MANGO_PLMV_IPI_R_VENDOR_STATUS   2u
#define MANGO_PLMV_IPI_R_SEQ             3u
#define MANGO_PLMV_IPI_R_PLM_GEN         4u
#define MANGO_PLMV_IPI_RESP_WORDS        5u
#define MANGO_PLMV_IPI_OK                0u
#define MANGO_PLMV_IPI_E_ARGS            0x4D500001u
#define MANGO_PLMV_IPI_E_REQUESTER       0x4D500002u
#define MANGO_PLMV_IPI_E_WINDOW          0x4D500003u
#define MANGO_PLMV_WINDOW_BASE           0x605FF000u /* fixed RPU shared-memory address */
#define MANGO_PLMV_WINDOW_BYTES          2048u       /* whole field-NVM window */
#define MANGO_PLMV_MBOX_SHM_BYTES        160u        /* mailbox registration at window start */
#define MANGO_PLMV_REQ_OFF               0x0C0u      /* fragment starts after mailbox area */
#define MANGO_PLMV_REQ_BYTES             3232u
#define MANGO_PLMV_FRAGMENT_DATA_BYTES   1792u
#define MANGO_PLMV_FRAGMENT_HEADER_BYTES 16u
#define MANGO_PLMV_FRAME_MAX_BYTES       1808u /* 16-byte fragment header + 1792-byte data */
#define MANGO_PLMV_MAX_PARTITIONS        20u
#define MANGO_PLMV_REVOKE_ID_MAX         255u
#define MANGO_PLMV_REQ_ADDR              (MANGO_PLMV_WINDOW_BASE + MANGO_PLMV_REQ_OFF)
#define MANGO_PLMV_SPDM_BASE             0x605FF800u
#define MANGO_PLMV_KEY_EFUSE_USER0       0x5C3CA5A3u
#define MANGO_PLMV_KEY_EFUSE_AES         0xA5C3C5A3u
/* Separate API and capability: legacy INIT-over-key_source used bit 3. */
#define MANGO_PLMV_CAP_INIT_VERIFY       16u
#define MANGO_PLMV_INIT_REQ_BYTES        (MANGO_PLMV_REQ_BYTES + 32u)
#define MANGO_PLMV_INIT_RECORD_MAGIC     0x4356504du /* "MPVC" */
#define MANGO_PLMV_INIT_RECORD_VERSION   1u
struct mango_plmv_init_capability {
  uint32_t magic;
  uint16_t version;
  uint16_t api;
};
#define MANGO_PLMV_FLAG_DPA_CM          1u
#define MANGO_PLMV_CAP_KEYCHECK         1u /* Legacy AES-only. */
#define MANGO_PLMV_CAP_PARTITION_VERIFY 2u
#define MANGO_PLMV_CAP_AUTH_ONLY        4u
/* Complete logical request, assembled in TMR. Scalars are little-endian. */
struct mango_plmv_request {
  uint32_t partition_index;
  uint32_t data_offset;
  uint32_t key_source;
  uint32_t flags;
  uint8_t  iv[12];
  uint8_t  secure_header[48];
  uint8_t  gcm_tag[16];
  uint32_t ph_revoke_id; /* PH +0x54; partition Revoke ID. */
  uint32_t auth_header;
  uint32_t ac_revoke_id; /* AC +0x04; SPK Revoke ID, covered by the SPK signature. */
  uint8_t  ppk[1028];
  uint8_t  spk[1028];
  uint8_t  spk_signature[512];
  uint8_t  partition_signature[512];
  uint8_t  partition_digest[48];
};
/* INIT verifies signatures under a proposed hash. Only the SMC handles the
 * proposed AES key. Field PartitionVerify retains its original wire layout. */
struct mango_plmv_init_request {
  struct mango_plmv_request partition;
  uint8_t                   proposed_ppk_hash[32];
};
MANGO_PLMV_ASSERT(sizeof(struct mango_plmv_init_request) == MANGO_PLMV_INIT_REQ_BYTES, "INIT request size");
MANGO_PLMV_ASSERT(sizeof(struct mango_plmv_init_capability) == 8, "PLM INIT capability size");
struct mango_plmv_fragment {
  uint32_t transaction_id;
  uint32_t total_bytes;
  uint32_t offset;
  uint32_t data_bytes;
  uint8_t  data[MANGO_PLMV_FRAGMENT_DATA_BYTES];
};
enum mango_plmv_result {
  MangoPlmvResult_Pass                 = 0,
  MangoPlmvResult_TagMismatch          = 1,
  MangoPlmvResult_KeySourceUnsupported = 2,
  MangoPlmvResult_Busy                 = 3,
  MangoPlmvResult_SelfTestFailed       = 4,
  MangoPlmvResult_Internal             = 5,
  MangoPlmvResult_MoreData             = 6,
  MangoPlmvResult_PpkMismatch          = 7,
  MangoPlmvResult_Revoked              = 8,
  MangoPlmvResult_SpkSignature         = 9,
  MangoPlmvResult_PartitionSignature   = 10,
  MangoPlmvResult_InvalidInput         = 11,
  MangoPlmvResult_PassAuthOnly         = 12,
  MangoPlmvResult_InitSignature        = 13, /* signature under the proposed key only */
};
MANGO_PLMV_ASSERT(sizeof(struct mango_plmv_request) == 3232, "request 3232 bytes");
MANGO_PLMV_ASSERT(offsetof(struct mango_plmv_request, key_source) == 8, "key source");
MANGO_PLMV_ASSERT(offsetof(struct mango_plmv_request, iv) == 16, "IV");
MANGO_PLMV_ASSERT(offsetof(struct mango_plmv_request, secure_header) == 28, "secure header");
MANGO_PLMV_ASSERT(offsetof(struct mango_plmv_request, gcm_tag) == 76, "tag");
MANGO_PLMV_ASSERT(offsetof(struct mango_plmv_request, ph_revoke_id) == 92, "PH revoke_id");
MANGO_PLMV_ASSERT(offsetof(struct mango_plmv_request, ac_revoke_id) == 100, "AC revoke_id");
MANGO_PLMV_ASSERT(offsetof(struct mango_plmv_request, ppk) == 104, "PPK");
MANGO_PLMV_ASSERT(offsetof(struct mango_plmv_request, partition_digest) == 3184, "digest");
MANGO_PLMV_ASSERT(offsetof(struct mango_plmv_fragment, data) == 16, "fragment header");
MANGO_PLMV_ASSERT(sizeof(struct mango_plmv_fragment) == MANGO_PLMV_FRAME_MAX_BYTES, "frame size");
MANGO_PLMV_ASSERT(MANGO_PLMV_REQ_OFF >= MANGO_PLMV_MBOX_SHM_BYTES, "mailbox disjoint");
MANGO_PLMV_ASSERT(MANGO_PLMV_REQ_OFF + MANGO_PLMV_FRAME_MAX_BYTES <= MANGO_PLMV_WINDOW_BYTES, "window bounds");
#endif
