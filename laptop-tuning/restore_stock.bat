@echo off
setlocal
REM ============================================================
REM  Restore typical Gemini Lake factory power limits:
REM  PL1 = 6 W, PL2 = 15 W  (MSR 0x610 = 0x00008F0000DD8600)
REM  Note: a reboot restores everything anyway. If the MSR is
REM  locked (locked variant was used), reboot instead.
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

echo Restoring MSR 0x610 to ~stock 6 W / 15 W...
"%RW%" /Min /Nologo /Stdout /Command="WRMSR 0x610 0x00008F00 0x00DD8600 0"

echo.
echo Done. Reboot to fully restore all MMIO values.
timeout /t 5 >nul
exit /b 0
