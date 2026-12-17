@echo off
rem FEAR's built-in performance test runner. The binary is expected at bench\fear\FEAR.exe on
rem the driver volume, placed there by the image step, which stops for dc's word. Until it is
rem installed the runner records the benchmark as missing rather than leaving silence.
set VOL=%~1
set OUT=%~2
set LOGS=%~3
set EXE=%VOL%\bench\fear\FEAR.exe
if exist %EXE% goto run
echo benchmark=fear status=missing >> %OUT%
goto :eof
:run
call %EXE% > %LOGS%\fear.log 2>&1
echo benchmark=fear status=ran rc=%ERRORLEVEL% log=fear.log >> %OUT%
