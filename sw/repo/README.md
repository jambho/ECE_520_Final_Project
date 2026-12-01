# Local Vitis software repository

`sw_services/lwip213_v1_1/` is a copy of the lwIP library from
`C:\Xilinx\Vitis\2023.2\data\embeddedsw\ThirdParty\sw_services\lwip213_v1_1`
with one patch, so the BSP gets it every time it is regenerated.

## Patch

`src/contrib/ports/xilinx/netif/xemacpsif_physpeed.c`, `get_Realtek_phy_speed()`
(search for `ECE520 PATCH`).

The Zybo Z7-10 uses a Realtek RTL8211F PHY. The stock driver reads the
RTL8211E status register (reg 17, link = bit 10), which reads `0x0000` on the
RTL8211F, so every link attempt ends in `Phy setup error`. The patch reads
the RTL8211F PHYSR instead (page 0xA43, reg 0x1A: link = bit 2, speed = bits 5:4)
and polls it for up to ~3 s.

## Setup (once per workspace; the setting lives in the ignored `sw/.metadata/`)

1. Vitis: Window -> Preferences -> Xilinx -> Software Repositories ->
   Local Repositories -> New -> select this `sw/repo` folder -> Apply.
2. Open `system_wrapper` -> `platform.spr` -> standalone domain ->
   Board Support Package -> Reset BSP Sources. Build the platform, then
   clean and rebuild `hft_app`.
3. Check: the regenerated
   `sw/system_wrapper/.../libsrc/lwip213_v1_1/src/contrib/ports/xilinx/netif/xemacpsif_physpeed.c`
   should contain `ECE520 PATCH`. If it does not, Vitis picked the installed copy:
   rename this folder to `lwip213_v1_2`, set `OPTION VERSION = 1.2;` in
   `data/lwip213.mld`, and select lwip213 version 1.2 in the BSP settings.

Expected UART output once working:

```
PHY ID2=0xC916 (RTL8211F=0xC916, RTL8211E=0xC915)
PHYSR(0xA43/0x1A)=0x....
link speed for phy address 1: 1000
Ethernet Link up
```
