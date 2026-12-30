@echo off
rem 3DMark06 at the peer's settings: 1280x1024, no anti-aliasing, the four graphics and two CPU
rem tests the score needs. The program folder sits beside this file, on the benchmark disk or on
rem the driver volume, and it runs without being installed. Its licence value comes from a .reg
rem file in the same place, which only the disk image carries. Results and the verbose log go to
rem the driver volume, because writes to the benchmark disk are thrown away.
set VOL=%~1
set OUT=%~2
set LOGS=%~3
set EXE=%~dp03dmark06\3DMark06.exe
if exist %EXE% goto run
echo benchmark=3dmark06 status=missing >> %OUT%
goto :eof
:run
if exist %~dp03dmark06.reg %SystemRoot%\regedit.exe /s %~dp03dmark06.reg
cd /d %~dp03dmark06
echo benchmark=3dmark06 status=started >> %LOGS%\3dmark06.times
echo %date% %time% >> %LOGS%\3dmark06.times
rem This edition is run from its window, so drive-3dmark06.exe presses its buttons and copies the scores.
%~dp0drive-3dmark06.exe %LOGS%\3dmark06.log 1200 %EXE% -nosplash -nosysteminfo -verbose -res=1280x1024 -gtall -cpuall
set RC=%ERRORLEVEL%
echo %date% %time% >> %LOGS%\3dmark06.times
copy /y log_*.html %LOGS%\ > nul 2>&1
echo benchmark=3dmark06 status=ran rc=%RC% log=3dmark06.log >> %OUT%
