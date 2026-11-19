# ThrottleStop setup (recommended long-term method)

ThrottleStop is better than the RW-Everything scripts because it **keeps re-applying**
the power limits (survives sleep/wake and firmware trying to rewrite them), and it can
lock the MMIO limits with a checkbox.

Download: https://www.techpowerup.com/download/techpowerup-throttlestop/
Current stable: 9.7 (9.7.3 beta also exists). It is a ZIP — extract it, no installer.
Run `ThrottleStop.exe` **as Administrator**.

## Step 1 — baseline (before changing anything)

1. Open ThrottleStop. In the main window note: **Temp**, **Package Power**, and the
   **Limits / Limit Reasons** box.
2. Click **TS Bench**, set Size = 1024M, Start it.
3. Watch the Limits window. If `PL1` lights up while temps are below ~85 C, you are
   power-limit throttling — exactly what we want to fix.
4. Stop the bench.

## Step 2 — TPL (power limits)

1. Click **TPL**.
2. Under *Turbo Boost Power Limits*:
   - **Long Power PL1**: set to `9` (start here). After testing, try `10`.
   - Leave **Clamp** enabled.
   - **Short Power PL2**: `15` (factory PL2 for this chip).
   - **Turbo Time Limit**: leave default, or 8-28 s.
3. Tick **MMIO Lock**. This is important — ASUS firmware/EC can rewrite the MSR value,
   and MMIO Lock stops that. If PL1 still resets, also tick **Sync MMIO**.
4. Click **OK** / **Apply**.

## Step 3 — main window

1. Tick **Speed Shift** and set **EPP** low for performance:
   - `0` = maximum performance (more heat/noise)
   - `32-64` = performance with some restraint (good daily setting)
2. Leave **BD PROCHOT** ON. It is a safety signal — do not disable it.
3. Leave **Disable Turbo** OFF.
4. Click **Save** so the profile persists in `ThrottleStop.ini`.

## Step 4 — FIVR (probably locked on this chip)

1. Click **FIVR**. Check whether "CPU Core" / "CPU Cache" offset sliders are
   adjustable or greyed out / marked **Locked**.
2. Gemini Lake Celerons generally have **no usable undervolt** — if it is locked,
   just close it. Do not try to bypass the lock or disable security features.
3. If it *is* adjustable, test conservatively: -10 mV on core, -10 mV on cache,
   run TS Bench, then increase in small steps only while remaining stable.

## Step 5 — verify

Open HWiNFO64 alongside ThrottleStop and run Cinebench R23:

- CPU Package Power should now reach ~9-10 W instead of sitting at ~6 W.
- Clocks should sustain higher.
- Max temp should stay under ~85-90 C.
- Re-run the same benchmark you measured at baseline and compare scores.

Expected (based on a nearly identical Celeron laptop in PC Watch's test):
CPU-bound scores +15-30%, GPU-bound scores +20-40%, temperatures +5-12 C.

## Step 6 — auto-start

Use Task Scheduler (or the included `install_autostart.ps1` pattern) to run
`ThrottleStop.exe` at logon with highest privileges. ThrottleStop also re-applies
settings after sleep/wake, which the one-shot RW-Everything scripts do not.

## Troubleshooting

- **PL1 shows 9 W but package power stays at 6 W**: firmware/EC is overriding.
  Make sure MMIO Lock is ticked; try Sync MMIO; try disabling `ASUSSwitch` temporarily.
- **Temps climb past 90 C**: lower PL1 to 8 W, clean the fan/vents, lift the rear of
  the laptop, or use a cooling pad. Do not raise PL1 further.
- **System freezes / crashes**: revert to stock (close ThrottleStop, reboot).
- **GPU still limited**: some Gemini Lake systems need the PP0/IGPU current limit
  raised in FIVR to let UHD 600 climb past ~500 MHz. Only try this after CPU settings
  are proven stable, and watch temps.
