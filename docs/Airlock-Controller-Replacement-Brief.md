# Airlock Controller Replacement: Moving from a PLC to a Card-Access System

**Date:** December 14, 2026  
**Scope:** 42 Doors / 15 Emergency Releases  
**Subject:** What we confirmed on site, the issues the change creates, and what we need from Security and the installer

---

### 1. Summary
Airlock door control has moved from the Allen-Bradley RSLogix 5000 (v17) PLC to an HID Mercury card-access system. **The PLC is still installed in its original cabinet but is powered off.** A separate new cabinet holds Mercury I/O boards that report to, and take commands from, an upstream Mercury controller; that controller is not in the new cabinet and has not been located. **Every airlock function the PLC performed (interlocks, the 30-second door-ajar lockout, alarm latching, emergency release, and reset) now depends on access-control configuration we have not seen, and we have no documentation or test records for any of it.**

---

### 2. What We Confirmed
- **PLC cabinet:** the Allen-Bradley PLC is still installed but powered off (site check, 14 DEC). Sentinel has had no network link to it since 02 DEC (status check, 10 DEC), which is consistent with that.
- **New cabinet** (photos, 14 DEC): two HID Mercury `MR16IN-S3` input modules (16 inputs + 2 relays each), two `MR16OUT-S3` relay modules (16 relays each), an Altronix ACM4 access power controller, Altronix PD8UL power distribution, and eFlow104NB power supplies. The boards are powered (status LEDs lit).
- **No controller or network port in it:** none of the boards is a Mercury intelligent controller or has an Ethernet port. Per Mercury, MR16 boards are expansion I/O for an intelligent controller, connected over 2-wire RS-485 with AES encryption support.
- **Point count:** the new cabinet has 32 inputs; the PLC design has 42 door switches and 15 emergency-release stations, so they cannot all have their own input there. Where the rest are wired is not yet known.

---

### 3. Issues in Moving from a PLC to a Card-Access System
| Function | With the PLC (as documented) | With the card-access system (known so far) | Issue to resolve |
| :--- | :--- | :--- | :--- |
| **Interlocks** | Ladder logic in the PLC, on its own local I/O: a door releases only with master permissive, E-release latch clear, opposing doors closed, and zone clear. | I/O boards report to and take commands from an upstream controller; interlock rules live there or in the host software. Not documented. | Get the interlock matrix per airlock. Confirm interlocks run in controller firmware and work with the host server or network down, and what each lock does on loss of controller, RS-485, or power (MR16OUT relays can be set fail-safe or fail-secure). |
| **30 s door-ajar lockout & alarms** | Per-door 30,000 ms `TON` timer; when it finishes, the airlock latches and drives local horn/strobe and MDI beacon outputs. | No held-open timers, latching, or alarm outputs documented. | Confirm the held-open time per door, whether violations latch, and what drives the horns, strobes, and beacons. |
| **Emergency release (15 stations)** | Station input sets a latch; release rungs drop lock power (fail-safe unlocked) until reset. | Wiring and logic not documented. An Altronix ACM4 access power controller is in the new cabinet. | Confirm each station removes lock power (directly or through the controller), and how it alarms and resets. Test all 15. |
| **Reset & recovery** | One common reset input (`Local:8:I.Data.15`) unlatches airlock and E-release latches. | Reset method not documented. | A written reset and recovery procedure for the new system. |
| **Monitoring data (GMP, BMS)** | Open EtherNet/IP. Sentinel is configured to read 42 doors, 42 ajar timers, and 15 E-release latches every 500 ms, read-only. | Data only through the upstream controller (BACnet/IP on models such as the `LP4502` and `MP4502`) or the access-control software. | Read-only point access for Sentinel's GMP door logs and BMS feed. Until then, Sentinel has no door data. |
| **Documentation & change control** | Control narrative, I/O map, ladder snapshot, and a step-by-step troubleshooting procedure. | No point map, configuration, or test records provided yet. | As-built point map and configuration; change-control and functional test records for the switchover. |

---

### 4. Cautions
- **Do not power the PLC back on** (for example, to restore Sentinel data) until the installer confirms what is still wired to it. Its outputs drove lock releases and alarm devices.
- **Do not tap the `MR16IN-S3` input terminals.** Mercury inputs can be set up as supervised loops with end-of-line resistors; an added input card can cause trouble or tamper alarms.
- **Stop troubleshooting from the PLC documents.** The control narrative and its reset procedure no longer describe how the doors are controlled.

---

### 5. Information Needed from Security / the Installer
1. Model and location of the upstream Mercury controller, and the access-control software in use.
2. As-built point map: every door switch, lock output, and E-release station by board, address, and channel, including points outside the new cabinet (the drawing stored in that cabinet may be a starting point).
3. Configuration of interlocks, held-open times, latching, alarm outputs, emergency release, reset, and fail-safe/fail-secure settings, and confirmation that interlocks work with the host offline.
4. Change-control and functional test records for the switchover.
5. Read-only point access (BACnet/IP or software API) for Sentinel's GMP logging and BMS feed.

---

*Sources: site check and cabinet photos, 14 DEC 2026; as-found [Cleanroom Airlock Interlock Control Narrative](../airlock_interlock_control_narrative.pdf) (Rev 0, 13 OCT 2026); Sentinel configuration and [10 DEC 2026 status check](../SENTINEL-STATUS-10DEC2026.txt); HID Mercury MR16IN-S3, MR16OUT-S3, LP4502, and MP4502 datasheets. Summary for wider circulation: [Airlock-Capability-Downgrade-One-Pager](Airlock-Capability-Downgrade-One-Pager.md).*
