@echo off
rem Backup of the local database and attachments of the desktop application. See docs\OPERATIONS.md.
if not defined OPENSOLID_DATA_DIR set "OPENSOLID_DATA_DIR=%LOCALAPPDATA%\OpenSolid"
rem Never beside the program: the folder is not writable and goes away with it
if not defined BACKUP_DIR set "BACKUP_DIR=%OPENSOLID_DATA_DIR%\backups"
"%~dp0python\python.exe" -I -B "%~dp0ops\backup_tool.py" backup
exit /b %errorlevel%
