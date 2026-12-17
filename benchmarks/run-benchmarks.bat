@echo off
rem Unattended benchmark runner, started by the startup hook with the driver volume it found.
rem
rem The hook passes the volume letter with its colon (for example d:), so no letter is named
rem here and no drive letter but the system drive appears in this file. Results go to the
rem channel in the fixed format benchmarks/bench-judge.py reads; the raw benchmark output is
rem kept beside it in bench-logs so the judge can extract the figures. A benchmark whose
rem binary is not installed is recorded as missing rather than silently skipped.
rem
rem The nonce comes from the run, the same way the capture hook reads it: a result series that
rem names another run's nonce grades as nothing.
setlocal
set VOL=%~1
if "%VOL%"=="" set VOL=%~d0
set OUT=%VOL%\bench-results.txt
set LOGS=%VOL%\bench-logs
set RUNID=no-runid-file
set /p RUNID=<%SystemRoot%\runid.txt
echo bench-format=1 > %OUT%
echo bench-run-id=%RUNID% >> %OUT%
if exist %LOGS%\*.* goto logs-there
mkdir %LOGS%
:logs-there
call %~dp0run-3dmark06.bat %VOL% %OUT% %LOGS%
call %~dp0run-fear.bat %VOL% %OUT% %LOGS%
call %~dp0run-gdi2d.bat %VOL% %OUT% %LOGS%
echo bench-done >> %OUT%
endlocal
