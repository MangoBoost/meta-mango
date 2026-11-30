/* SPDX-License-Identifier: MIT */
/**
 * @file plm_ipi_config.h
 * @date 2026-10-23
 * @brief Shared SMC/PLM field channel selection
 * Copyright (c) 2026 MangoBoost, Inc. All rights reserved.
 */
#ifndef MANGO_PLM_IPI_CONFIG_H
#define MANGO_PLM_IPI_CONFIG_H

/* The product PLM recipe consumes this same header; SPDM remains on IPI4.
 * Channel selection enables neither DMA storage, mailbox arbitration nor OTP. */
#ifndef MANGO_FIELD_NVM_USE_IPI5
  #define MANGO_FIELD_NVM_USE_IPI5 0 /* the BSP exposes IPI3/IPI4 only */
#endif

#define MANGO_SPDM_BASEADDR 0xFF370000U
#define MANGO_SPDM_AGENT_ID 6U

#if MANGO_FIELD_NVM_USE_IPI5 == 0
  #define MANGO_FIELD_NVM_BASEADDR    MANGO_SPDM_BASEADDR
  #define MANGO_FIELD_NVM_AGENT_ID    MANGO_SPDM_AGENT_ID
  #define MANGO_FIELD_NVM_SHARES_SPDM 1
#elif MANGO_FIELD_NVM_USE_IPI5 == 1
  #define MANGO_FIELD_NVM_BASEADDR    0xFF380000U
  #define MANGO_FIELD_NVM_AGENT_ID    7U
  #define MANGO_FIELD_NVM_SHARES_SPDM 0
#else
  #error "MANGO_FIELD_NVM_USE_IPI5 must be 0 or 1"
#endif

#endif /* MANGO_PLM_IPI_CONFIG_H */
