@echo off
rem Start Home Assistant in WSL: start-ha.cmd <distro> <folder>. The logon task passes both.
rem A file of its own because run-hidden.vbs quotes every argument and wsl.exe does not accept a quoted "-d".
wsl.exe -d %~1 --cd ~ bash %~2/start.sh
exit /b %ERRORLEVEL%
