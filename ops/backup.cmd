@echo off
rem Backup of the local database and attachments of the desktop application. See docs\OPERATIONS.md.
if not defined OPENSOLID_DATA_DIR set "OPENSOLID_DATA_DIR=%LOCALAPPDATA%\OpenSolid"
"%~dp0python\python.exe" -I -B "%~dp0ops\backup_tool.py" backup
exit /b %errorlevel%
