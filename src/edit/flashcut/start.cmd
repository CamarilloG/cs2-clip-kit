@echo off
setlocal
cd /d "%~dp0"
set PYTHONPATH=
set PYTHONDONTWRITEBYTECODE=1
set OMP_NUM_THREADS=1
set OPENBLAS_NUM_THREADS=1
pythonw.exe -B -X utf8 launch.pyw
