@echo off
rem GDI 2D benchmark runner. The binary is built by the rig from benchmarks/gdi2d-bench.c and
rem is expected at bench\gdi2d\gdi2d-bench.exe on the driver volume, placed there by the image
rem step, which stops for dc's word. Until it is installed the runner records it as missing.
set VOL=%~1
set OUT=%~2
set LOGS=%~3
set EXE=%VOL%\bench\gdi2d\gdi2d-bench.exe
if exist %EXE% goto run
echo benchmark=gdi2d status=missing >> %OUT%
goto :eof
:run
call %EXE% > %LOGS%\gdi2d.log 2>&1
echo benchmark=gdi2d status=ran rc=%ERRORLEVEL% log=gdi2d.log >> %OUT%
