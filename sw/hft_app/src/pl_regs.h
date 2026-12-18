#ifndef PL_REGS_H
#define PL_REGS_H

#include "xparameters.h"

/* HFT_BASE is defined only if the BSP knows the hft_engine base address. */
#if defined(XPAR_HFT_ENGINE_0_S00_AXI_BASEADDR)
#define HFT_BASE XPAR_HFT_ENGINE_0_S00_AXI_BASEADDR
#elif defined(XPAR_HFT_ENGINE_0_BASEADDR)
#define HFT_BASE XPAR_HFT_ENGINE_0_BASEADDR
#endif

#ifdef HFT_BASE
#include "xil_io.h"

enum { R_CTRL=0x00, R_STATUS=0x04, R_TS=0x08, R_BIDPX=0x0C, R_BIDSZ=0x10, R_ASKPX=0x14,
       R_ASKSZ=0x18, R_THRESH=0x1C, R_MAXSPR=0x20, R_OQTY=0x24, R_MAXOSZ=0x28, R_MAXPOS=0x2C,
       R_RMAX=0x30, R_RWIN=0x34, R_DACT=0x38, R_DPX=0x3C, R_DQTY=0x40, R_POS=0x44,
       R_CYC=0x48, R_VER=0x4C, R_SCRATCH=0x50 };
#define WR(o,v) Xil_Out32(HFT_BASE + (o), (v))
#define RD(o)   Xil_In32 (HFT_BASE + (o))
#endif

#endif
