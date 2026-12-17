@echo off
rem 3DMark06 runner. The binary is expected at bench\3dmark06\3DMark06.exe on the driver
rem volume, placed there by the image step, which stops for dc's word. Until it is installed
rem the runner records the benchmark as missing; a series that silently skipped a benchmark
rem would grade as a benchmark that ran.
set VOL=%~1
set OUT=%~2
set LOGS=%~3
set EXE=%VOL%\bench\3dmark06\3DMark06.exe
if exist %EXE% goto run
echo benchmark=3dmark06 status=missing >> %OUT%
goto :eof
:run
call %EXE% > %LOGS%\3dmark06.log 2>&1
echo benchmark=3dmark06 status=ran rc=%ERRORLEVEL% log=3dmark06.log >> %OUT%
