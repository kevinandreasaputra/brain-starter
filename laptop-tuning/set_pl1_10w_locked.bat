@echo off
setlocal
REM ============================================================
REM  Celeron N4020 - PL1 = 10 W, MSR bit 63 LOCKED
REM  ADVANCED. Only use after plain 9 W / 10 W scripts are proven
REM  stable. Locking prevents PCODE/GPU activity from resetting
REM  the MSR, but also means you cannot change PL1 until reboot.
REM  Also clears MMIO 0x70AC ("GPU latch" per community reports).
REM ============================================================

set "RW=C:\Program Files\RW-Everything\Rw.exe"
if not exist "%RW%" set "RW=C:\RW\Rw.exe"
if not exist "%RW%" (
  echo ERROR: Rw.exe not found. Edit the RW variable in this file.
  pause
  exit /b 1
)

net session >nul 2>&1
if errorlevel 1 (
  echo ERROR: This script must be run as Administrator.
  pause
  exit /b 1
)

echo WARNING: This locks MSR 0x610 until reboot.
timeout /t 4 >nul

echo Clearing secondary MMIO power limits...
"%RW%" /Min /Nologo /Stdout /Command="W16 0xFED170A8 0000"
"%RW%" /Min /Nologo /Stdout /Command="W16 0xFED170AC 0000"

echo Setting MSR 0x610 PL1 = 10 W with LOCK bit (EDX=0x80000000)...
"%RW%" /Min /Nologo /Stdout /Command="WRMSR 0x610 0x80000000 0x00DD8A00 0"

echo.
echo Done. PL1 = 10 W, locked until reboot.
echo To undo: reboot, or run restore_stock.bat (only works if not yet locked).
echo Keep temperatures below ~85-90 C.
timeout /t 5 >nul
exit /b 0
