# ASUS X415MA / Celeron N4020 — performance toolkit

Generated for the machine detected in this workspace:

| Item | Value |
|---|---|
| Model | ASUS VivoBook X415MA / A416MA |
| CPU | Intel Celeron N4020 (Gemini Lake Refresh), 2C/2T, 1.1-2.8 GHz, **6 W PL1 / 15 W PL2**, Tjmax 105 C |
| iGPU | Intel UHD Graphics 600 (12 EU, up to 650 MHz, shared RAM) |
| RAM | 4 GB DDR4-2400, single SO-DIMM slot |
| OS | Windows 10 Pro 22H2 (build 19045) |
| RW-Everything | `C:\Program Files\RW-Everything\Rw.exe` (auto-detected by scripts) |

## What these scripts do

They write the Intel package power-limit register (`MSR 0x610`) and clear the secondary
MMIO limit (`0xFED170A8`) so the CPU can use more than the BIOS-default 6 W.

Encoding verified locally: `PL1_watts x 256 = raw value`.

| Desired PL1 | EAX value | Script |
|---|---|---|
| 9 W (recommended first step) | `0x00DD8900` | `set_pl1_9w.bat` |
| 10 W (community sweet spot) | `0x00DD8A00` | `set_pl1_10w.bat` |
| 10 W + lock bit 63 (advanced) | `0x00DD8A00`, EDX `0x80000000` | `set_pl1_10w_locked.bat` |
| Restore ~stock 6 W / 15 W | EDX `0x00008F00`, EAX `0x00DD8600` | `restore_stock.bat` |

## SAFETY — read before running

- These are **not permanent**: a reboot, sleep, or hibernate resets them. Re-apply after
  wake, or use Task Scheduler / ThrottleStop to re-apply automatically.
- Everything here is **at your own risk**. More watts = more heat = shorter battery life.
- **Monitor temperatures** with HWiNFO64 or Core Temp. Keep CPU package under ~85-90 C.
  Back off immediately if you see thermal throttling, instability, or shutting down.
- Do **not** run the "unlimited" command (`0x00000000`) on this laptop. Forum reports on
  the same chip family show >19 W and dangerous temperature spikes within a minute.
- Do **not** run 15 W as a sustained daily setting on this thin single-heatpipe chassis.
- Locked variant sets MSR bit 63: once locked, you cannot change PL1 again until reboot.
  Test the non-locked script first.
- All `.bat` files use **plain ASCII quotes**. If you edit them, do not paste smart
  quotes from a website — that is the #1 cause of "command error" reports.
- On Windows 11 these scripts may need Core Isolation / Memory Integrity and the
  Vulnerable Driver Blocklist disabled. You are on Windows 10 22H2, so this should not apply.

## Quick start

1. **Baseline first.** Run HWiNFO64 + Cinebench R23 at stock and record scores, package
   watts, clocks, and max temp. Without this you cannot measure the gain.
2. Right-click `set_pl1_9w.bat` -> **Run as administrator**.
3. Re-run your benchmark. Check HWiNFO: package power should reach ~9 W and clocks should
   sustain higher. Temps should stay under ~85-90 C.
4. If stable and cool, try `set_pl1_10w.bat`. If hot or unstable, go back to 9 W.
5. Only after 9/10 W is proven stable, consider `set_pl1_10w_locked.bat`.

## Files

| File | Purpose |
|---|---|
| `set_pl1_9w.bat` | PL1 9 W — recommended starting point |
| `set_pl1_10w.bat` | PL1 10 W — community sweet spot |
| `set_pl1_10w_locked.bat` | PL1 10 W + MSR lock bit (advanced) |
| `restore_stock.bat` | Restore typical factory 6 W / 15 W values |
| `read_current_msr.bat` | Dump current `MSR 0x610` read-only |
| `fix_power_plan.ps1` | Change custom plan min CPU state 100% -> 5% (reduces idle heat) |
| `install_autostart.ps1` | Register logon Task Scheduler task for the chosen script |
| `uninstall_autostart.ps1` | Remove that task |
| `ThrottleStop_setup.md` | Click-by-click ThrottleStop alternative (recommended long-term) |

## Auto-apply at logon (optional)

PowerShell, **as Administrator**, from this folder:

```powershell
.\install_autostart.ps1 -Script set_pl1_9w.bat
```

To remove it: `.\uninstall_autostart.ps1`

Note: logon tasks do not re-apply after sleep/wake. ThrottleStop does, which is why it is
the better long-term solution. Also stop disabling/enabling the ASUS services blindly —
`ASUSSwitch` can rewrite power limits, so test with it both enabled and disabled.

## Verify it actually worked

In HWiNFO64, watch these sensors under a Cinebench load:

- **CPU Package Power** — should rise to roughly the PL1 you set.
- **Core clocks** — should hold higher for longer.
- **Thermal throttling / Power limit flags** — should not coincide with your slowdown.

If package power stays at ~6 W after running a script, your firmware/EC is overriding it
(a known issue on some Gemini Lake boards). In that case use ThrottleStop with **MMIO Lock**
instead — see `ThrottleStop_setup.md`.

## Rollback

- Run `restore_stock.bat`, or simply **reboot** (all changes are volatile).
- Undo the power-plan change by setting "Minimum processor state" back to 100% in
  Control Panel -> Power Options -> Change plan settings -> Change advanced power settings.
