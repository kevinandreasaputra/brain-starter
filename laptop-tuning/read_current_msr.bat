@echo off
setlocal
REM Read-only dump of MSR 0x610 (package power limit).
REM Layout: bits 14:0 = PL1 raw (x 1/256 W), bits 46:32 = PL2 raw.

set "RW=C:\Program Files\RW-Everything\Rw.exe"
if not exist "%RW%" set "RW=C:\RW\Rw.exe"
if not exist "%RW%" (
  echo ERROR: Rw.exe not found. Edit the RW variable in this file.
  pause
  exit /b 1
)

"%RW%" /Min /Nologo /Stdout /Command="RDMSR 0x610 0"

echo.
echo Typical values:
echo   0x00008F0000DD8600 = PL1 6 W / PL2 15 W (stock)
echo   0x0000000000DD8900 = PL1 9 W
echo   0x0000000000DD8A00 = PL1 10 W
pause
