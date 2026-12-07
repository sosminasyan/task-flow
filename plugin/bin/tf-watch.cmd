@echo off
rem Task-Flow watchdog check: one summary for every project, no model involved.
python "%~dp0..\lib\tf\watch.py" %*
