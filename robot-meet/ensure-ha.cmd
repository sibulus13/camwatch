@echo off
rem Make sure Home Assistant runs: ensure-ha.cmd <distro> <folder>. The wake task passes both.
rem Exit code 0 when it was started now or already runs; any other answer of start.sh keeps its own exit code.
setlocal
set "OUT=%TEMP%\robot-meet-%RANDOM%%RANDOM%.txt"
rem Start from a failing code: when the output file cannot be opened, the call below never runs.
cmd /c exit 9
call "%~dp0start-ha.cmd" "%~1" "%~2" > "%OUT%"
set "CODE=%ERRORLEVEL%"
if "%CODE%"=="1" findstr /b /c:"REFUSED: already running" "%OUT%" > nul && set "CODE=0"
type "%OUT%"
del "%OUT%"
exit /b %CODE%
