@echo off
setlocal
REM ============================================================
REM  Celeron N4020 - set PL1 (long power limit) to 10 W
REM  Community "sweet spot" for Gemini/Apollo Lake.
REM  Run as Administrator. Resets on reboot / sleep.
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

echo Clearing secondary MMIO power limit...
"%RW%" /Min /Nologo /Stdout /Command="W16 0xFED170A8 0000"

echo Setting MSR 0x610 PL1 = 10 W...
"%RW%" /Min /Nologo /Stdout /Command="WRMSR 0x610 0x0 0x00DD8A00 0"

echo.
echo Done. PL1 is now 10 W until reboot/sleep.
echo Verify with HWiNFO: CPU Package Power should reach ~10 W under load.
echo Keep temperatures below ~85-90 C.
timeout /t 5 >nul
exit /b 0
