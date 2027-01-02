@echo off
rem FEAR's built-in performance test. Its disk holds bench\fear (the game), bench\disc (the ISO, and the play
rem disc's MDS pair) and bench\daemon (the emulator's installers). XP needs a restart between the steps, so
rem each boot does the next one. A step's boot is kept as the disk the next boot starts from:
rem   1. no Pro:            install the adapted DT 5.2 repack (its own SPTD 1.83 and dtsoftbus01 included)
rem   2. Pro present:       add the IDE device, mount the disc and start the game
rem The Lite path below is kept for the older goldens; it is not the campaign route any more (dc, 2027-01-01).
rem winlog.exe writes every window it sees to the log, because nobody sits in front of this.
set VOL=%~1
set OUT=%~2
set LOGS=%~3
set HERE=%~dp0
set EXE=%HERE%fear\FEAR.exe
set DT=%ProgramFiles(x86)%\DAEMON Tools Lite\daemon.exe
set PRO=%ProgramFiles(x86)%\DAEMON Tools Pro\DTPro.exe
set AGENT=%ProgramFiles(x86)%\DAEMON Tools Pro\DTAgent.exe
set SETUP52=%HERE%daemon\DAEMONToolsPro520-0348-Adapted-Setup.exe
set DTT=DAEMON Tools Lite
set DISC=%HERE%disc\fear.iso
if exist %HERE%disc\use-mds.txt set DISC=%HERE%disc\disc5.mds
if exist %HERE%disc\FEAR.mds set DISC=%HERE%disc\FEAR.mds
if exist %EXE% goto run
echo benchmark=fear status=missing >> %OUT%
goto :eof
:run
start "" /b cmd /c "%HERE%winlog.exe watch 3000 > %LOGS%\fear-windows.log 2>&1"
rem dc, 2027-01-01: the adapted DT 5.2 repack (PROVENANCE item 11) is the install route; it brings its own
rem SPTD 1.83 and dtsoftbus01, so it runs before the sptd and Lite steps, and the mount speaks the 5.2 form
if exist "%SETUP52%" if not exist "%PRO%" goto adapt52
rem sc sets no error for a missing service on this XP (boot 134), so the registry is asked
reg query HKLM\SYSTEM\CurrentControlSet\Services\sptd > %LOGS%\fear-sptd.log 2>&1
if errorlevel 1 goto sptd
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
rem the Pro's own CLI (DTAgent.exe); the 5.2 binary's usage text is the unspaced form:
rem   -add <type> / -get_letter <type>,<n> / -mount <type>,<n>,<path>
rem the agent path has spaces, so every call is quoted (boot 150: 'C:\Program' is not recognized)
rem XP sends a new device through the hardware wizard to Windows Update (boot 149): suppress both, then add
reg add "HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\DriverSearching" /v SearchOrderConfig /t REG_DWORD /d 0 /f >> %LOGS%\fear-setup.log 2>&1
reg add "HKLM\SOFTWARE\Policies\Microsoft\Windows\DeviceInstall\Settings" /v SuppressNewHWUI /t REG_DWORD /d 1 /f >> %LOGS%\fear-setup.log 2>&1
call "%AGENT%" -add ide >> %LOGS%\fear-setup.log 2>&1
echo benchmark=fear status=setup step=add-ide rc=%ERRORLEVEL% >> %OUT%
ping -n 8 127.0.0.1 > nul
call "%AGENT%" -get_letter ide,0 > %LOGS%\fear-letter.txt 2>&1
type %LOGS%\fear-letter.txt >> %LOGS%\fear-setup.log 2>&1
echo benchmark=fear status=setup step=get-letter rc=%ERRORLEVEL% >> %OUT%
call "%AGENT%" -mount ide,0,"%DISC%" >> %LOGS%\fear-setup.log 2>&1
echo benchmark=fear status=setup step=mount-ide rc=%ERRORLEVEL% >> %OUT%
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
:adapt52
rem dc, 2027-01-01: the adapted DT 5.2.0.0348 repack is the install route (PROVENANCE item 11): the payload
rem is the adapted file set, the licence state is forced by binary patch on dc's word, and the setup brings
rem its own SPTD 1.83 and dtsoftbus01. One boot installs it; the next mounts through it. The 5.5 branch (the
rem Inno repack, its stripping and its direct SPTD call) is retired with the route.
start "" /wait "%SETUP52%" /S
echo benchmark=fear status=setup step=adapt52 rc=%ERRORLEVEL% >> %OUT%
if exist "%PRO%" echo benchmark=fear pro=installed >> %OUT%
goto :eof
:sptd
%HERE%daemon\SPTDinst-x64.exe add /q
echo benchmark=fear status=setup step=sptd rc=%ERRORLEVEL% >> %OUT%
goto :eof
:emulator
%HERE%daemon\daemon4304-lite.exe /S
echo benchmark=fear status=setup step=emulator rc=%ERRORLEVEL% >> %OUT%
if exist "%DT%" echo benchmark=fear emulator=installed >> %OUT%
