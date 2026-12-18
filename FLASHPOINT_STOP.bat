@echo off
title FLASHPOINT Shutdown
cd /d "C:\Users\timot\Downloads\FLASHPOINT"
powershell.exe -ExecutionPolicy Bypass -File "C:\Users\timot\Downloads\FLASHPOINT\stop_flashpoint.ps1"
exit
