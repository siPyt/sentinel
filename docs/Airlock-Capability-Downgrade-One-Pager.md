# Airlock Controls Downgrade: PLC to Badge-Access I/O

**Date:** December 14, 2026  
**Scope:** 42 Doors / 15 Emergency Releases  
**Subject:** What the cleanroom lost when the Allen-Bradley PLC was replaced with HID / Mercury access-control I/O, and how *Sentinel* can close the gap

---

### 1. Bottom Line
From a cleanroom controls and BMS standpoint, replacing the Allen-Bradley RSLogix 5000 (v17) airlock PLC with HID / Mercury Series 3 badge-access I/O (`MR16IN-S3` / `MR16OUT-S3`) is **a downgrade in almost every engineering dimension we can assess**: interlock transparency, open data access, local diagnostics, and GMP/BMS visibility. We traded an open, documented controller that Controls could read and troubleshoot directly for security I/O we can't read without the security team: no Ethernet at the panel, an RS-485 link to a master controller not yet located, and logic in a platform not yet identified. **Before, we could see how the airlock doors were controlled. Now we can't, and no one has shown us how the new system does it.**

---

### 2. What We Gave Up
| Capability | Before: Allen-Bradley PLC (v17) | After: Mercury MR16 I/O boards | What we lost |
| :--- | :--- | :--- | :--- |
| **Interlock logic** | PLC ladder logic, documented in the control narrative: full permissive chain (master permissive, opposing doors, zone, E-release latch). | RS-485 I/O expansion modules, not standalone controllers; any interlock logic runs upstream on the Mercury master or security server (unconfirmed which). | **Self-contained, documented interlocks.** If they now run as server rules, a server or network outage takes them down. |
| **30 s door-ajar lockout** | Per-door `TON` timer (30,000 ms preset) latches the airlock; Sentinel was built to log its `.DN` bit. | No door-ajar timer, setting, or readable point identified yet. | **The PLC's 30 s lockout** (replacement unconfirmed) and the source of Sentinel's `LEFT OPEN - TIMED OUT` rows. |
| **Alarms & reset** | Latched violations drive local horn/strobe and MDI outputs; documented common reset input (`Local:8:I.Data.15`). | MR16OUT relays are driven by the upstream controller; any latch/reset logic lives in security-system configuration we haven't seen. | **A documented violation and reset sequence.** No replacement documented yet. |
| **Data access** | Open EtherNet/IP (CIP) port; Sentinel was built to read 42 doors + 15 E-releases every 500 ms. Direct, read-only, no license. | No Ethernet at the panel; RS-485 to the master (Mercury lists AES encryption). Software access only via the master (BACnet/IP on models such as the `LP4502`) or the head-end API. | **Direct access.** Reading a door switch now takes Security/IT/vendor sign-off (and possibly licensing). |
| **Troubleshooting** | Documented I/O map, plus a troubleshooting procedure built on reading live PLC door bits, timers, and latches. | Live status only through the security system; our I/O map and control narrative no longer describe how the doors are controlled. | **First-line diagnosis** by Facilities/Controls, until we get a new point map and read access. |
| **GMP & BMS visibility** | Sentinel was built on these PLC tags: GMP Excel logs, 30 s ajar tracking, interlock/chatter alarms, ML drift checks, and a Siemens BMS bridge. | No equivalent of any of these identified in the new system, and Sentinel has no driver for it yet. | **Sentinel's data source.** As of 10 DEC: 42 doors `UNKNOWN`, no door events since 02 DEC; BMS link not yet installed. |

---

### 3. New Risks to Close Out
- **Interlock resilience is unverified:** confirm the installer programmed the airlock interlocks as local logic in the Mercury master's firmware, not head-end server rules.
- **No hardware shortcut:** `MR16IN-S3` inputs can be configured as supervised loops with end-of-line resistors; paralleling a 24 V input card onto one alters the loop the board measures and can trip tamper/trouble alarms.
- **Vendor dependency:** point access, point changes, and timer settings now go through the security installer and system owner.

---

### 4. Silver Lining: Sentinel Can Close the Gap
Nothing identified so far in the new system replaces Sentinel's GMP reporting or BMS bridge, so **Sentinel becomes more valuable, not less.** Everything downstream is already built: GMP daily Excel logs and tamper-evident ledger, interlock/chatter alarms, ML drift checks, the live cockpit, and pulse-stretched BACnet/IP points for the Siemens BMS. Connecting it takes a driver for a read-only source (BACnet/IP on the master or the head-end's API), a verified point map and state mapping, a 30 s ajar timer source, and commissioning, including the BMS-side network (not yet installed as of 10 DEC).

**Next step:** trace where the MR16 boards' RS-485 bus lands (the master controller's location and model) and confirm the head-end platform (LenelS2, Genetec, CCURE, Avigilon, etc.); those two facts let us map the cleanest read-only hook.

---

*Sources: field inspection, 14 DEC 2026; as-found Cleanroom Airlock Interlock Control Narrative (Rev 0, 13 OCT 2026); Sentinel source, configuration, and 10 DEC 2026 status check; HID Mercury MR16IN-S3, MR16OUT-S3, and LP4502 datasheets. Companion to [Airlock-Controller-Replacement-Brief](Airlock-Controller-Replacement-Brief.md).*
