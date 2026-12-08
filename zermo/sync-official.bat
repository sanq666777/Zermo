@echo off
rem Zermo: one click to merge the latest official Hermes Agent, then build and install.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0app\zermo\sync-official.ps1" -Build
