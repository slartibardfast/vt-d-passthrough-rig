@echo off
rem FEAR's built-in performance test. Its disk holds bench\fear (the game), bench\disc (the ISO, and the play
rem disc's MDS pair) and bench\daemon (the emulator's two installers). XP needs a restart between the steps, so
rem each boot does the next one. A step's boot is kept as the disk the next boot starts from:
rem   1. no sptd service: install the emulator's storage driver
rem   2. no emulator:     install it
rem   3. both there:      mount the disc and start the game
rem winlog.exe writes every window it sees to the log, because nobody sits in front of this.
set VOL=%~1
set OUT=%~2
set LOGS=%~3
set HERE=%~dp0
set EXE=%HERE%fear\FEAR.exe
set DT=%ProgramFiles(x86)%\DAEMON Tools Lite\daemon.exe
set PRO=%ProgramFiles(x86)%\DAEMON Tools Pro\DTPro.exe
set AGENT=%ProgramFiles(x86)%\DAEMON Tools Pro\DTAgent.exe
set DTT=DAEMON Tools Lite
set DISC=%HERE%disc\fear.iso
if exist %HERE%disc\use-mds.txt set DISC=%HERE%disc\disc5.mds
if exist %HERE%disc\FEAR.mds set DISC=%HERE%disc\FEAR.mds
if exist %EXE% goto run
echo benchmark=fear status=missing >> %OUT%
goto :eof
:run
start "" /b cmd /c "%HERE%winlog.exe watch 3000 > %LOGS%\fear-windows.log 2>&1"
rem sc sets no error for a missing service on this XP (boot 134), so the registry is asked
reg query HKLM\SYSTEM\CurrentControlSet\Services\sptd > %LOGS%\fear-sptd.log 2>&1
if errorlevel 1 goto sptd
if exist %HERE%fear-DTPro.exe if not exist "%PRO%" goto upgrade
if exist "%PRO%" set DT=%PRO%
if exist "%PRO%" set DTT=DAEMON Tools Pro
if not exist "%DT%" goto emulator
echo benchmark=fear status=started >> %OUT%
reg import %HERE%fear.reg >> %LOGS%\fear-setup.log 2>&1
reg add "HKLM\Software\Wow6432Node\Monolith Productions\FEAR\1.00.0000" /v InstallDir /d "%HERE%fear\\" /f >> %LOGS%\fear-setup.log 2>&1
if exist "%PRO%" goto promount
start "" "%DT%" -mount 0,%DISC%
rem the emulator asks before it obeys a command line, and FEAR looks for drives once only (boot 137)
%HERE%winlog.exe press "%DTT%" Yes 120 >> %LOGS%\fear-setup.log 2>&1
goto waitdisc
:promount
rem the Pro's own CLI (DTAgent.exe -add ide, -mount ide, 0, <path>): the IDE drive is the Advanced device
rem XP sends a new device through the hardware wizard to Windows Update (boot 149): suppress both, then add
reg add "HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\DriverSearching" /v SearchOrderConfig /t REG_DWORD /d 0 /f >> %LOGS%\fear-setup.log 2>&1
reg add "HKLM\SOFTWARE\Policies\Microsoft\Windows\DeviceInstall\Settings" /v SuppressNewHWUI /t REG_DWORD /d 1 /f >> %LOGS%\fear-setup.log 2>&1
%AGENT% -add ide >> %LOGS%\fear-setup.log 2>&1
ping -n 8 127.0.0.1 > nul
%AGENT% -mount ide, 0, %DISC% >> %LOGS%\fear-setup.log 2>&1
:waitdisc
for /l %%n in (1,1,12) do (
  wmic logicaldisk where "drivetype=5 and size>0" get name 2>nul | find ":" > nul && goto disc
  ping -n 6 127.0.0.1 > nul
)
echo benchmark=fear disc=absent >> %OUT%
:disc
cd /d %HERE%fear
%EXE% > %LOGS%\fear.log 2>&1
echo benchmark=fear status=ran rc=%ERRORLEVEL% log=fear.log >> %OUT%
goto :eof
:upgrade
rem dc, 2026-12-31: the full edition at the end of its XP line (5.5) replaces the Lite, since the Lite refused the disc
rem with its SecuROM emulation on. dc ruled on the repack after a backdoor review: use it stripped. Its installer is
rem Inno Setup and is used once for the install logic; its modified uninstaller (a Yandex bundle), its modified gadget
rem DLLs and the Sidebar gadget come out, no patched loader goes in (dc's goal is an authentic license pass), and
rem SPTD 1.89 is called directly. The next boot loads SPTD and mounts through the Pro.
taskkill /f /im daemon.exe > nul 2>&1
start "" /wait "%ProgramFiles(x86)%\DAEMON Tools Lite\uninst.exe" /S
%HERE%fear-DTPro.exe /VERYSILENT /NORESTART
echo benchmark=fear status=setup step=pro rc=%ERRORLEVEL% >> %OUT%
if exist "%PRO%" echo benchmark=fear pro=installed >> %OUT%
del "%ProgramFiles(x86)%\DAEMON Tools Pro\uninstalldt.exe" > nul 2>&1
del "%ProgramFiles(x86)%\DAEMON Tools Pro\DTGadget32.dll" > nul 2>&1
del "%ProgramFiles(x86)%\DAEMON Tools Pro\DTGadget64.dll" > nul 2>&1
rmdir /s /q "%ProgramFiles%\Windows Sidebar\Shared Gadgets\DT.gadget" > nul 2>&1
rmdir /s /q "%ProgramFiles(x86)%\Windows Sidebar\Shared Gadgets\DT.gadget" > nul 2>&1
call "%ProgramFiles(x86)%\DAEMON Tools Pro\SPTDinst-x64.exe" add /q
echo benchmark=fear status=setup step=sptd rc=%ERRORLEVEL% >> %OUT%
goto :eof
:sptd
%HERE%daemon\SPTDinst-x64.exe add /q
echo benchmark=fear status=setup step=sptd rc=%ERRORLEVEL% >> %OUT%
goto :eof
:emulator
%HERE%daemon\daemon4304-lite.exe /S
echo benchmark=fear status=setup step=emulator rc=%ERRORLEVEL% >> %OUT%
if exist "%DT%" echo benchmark=fear emulator=installed >> %OUT%
