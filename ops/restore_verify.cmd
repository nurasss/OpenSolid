@echo off
rem Checks that an archive of backup.cmd can be restored. Usage: restore_verify.cmd [archive]
if not defined OPENSOLID_DATA_DIR set "OPENSOLID_DATA_DIR=%LOCALAPPDATA%\OpenSolid"
"%~dp0python\python.exe" -I -B "%~dp0ops\backup_tool.py" verify %*
exit /b %errorlevel%
