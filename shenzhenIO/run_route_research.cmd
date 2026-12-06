@echo off
setlocal
pushd "%~dp0" || exit /b 1
python -m cppSolver.benchmarks.route_research run --hours 8 --seconds 60 %*
set "result=%errorlevel%"
popd
exit /b %result%
