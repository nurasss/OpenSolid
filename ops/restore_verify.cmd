@echo off
rem Checks that an archive of backup.cmd can be restored. Usage: restore_verify.cmd [archive]
if not defined OPENSOLID_DATA_DIR set "OPENSOLID_DATA_DIR=%LOCALAPPDATA%\OpenSolid"
rem Never beside the program: the folder is not writable and goes away with it
if not defined BACKUP_DIR set "BACKUP_DIR=%OPENSOLID_DATA_DIR%\backups"
"%~dp0python\python.exe" -I -B "%~dp0ops\backup_tool.py" verify %*
exit /b %errorlevel%
