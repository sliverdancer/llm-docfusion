@echo off
setlocal
cd /d "%~dp0"

echo [DocFusion Demo] Preparing startup...

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python was not found. Please install Python 3.10 or newer.
  pause
  exit /b 1
)

where npm >nul 2>nul
if errorlevel 1 (
  echo [ERROR] npm was not found. Please install Node.js 18 or newer.
  pause
  exit /b 1
)

if "%LLM_API_KEY%"=="" (
  echo [INFO] LLM_API_KEY is not set.
  echo [INFO] You can enter a key now for this session only.
  echo [INFO] Press Enter to continue in limited mode.
  set /p INPUT_LLM_API_KEY=Enter LLM API key: 
  if not "%INPUT_LLM_API_KEY%"=="" (
    set "LLM_API_KEY=%INPUT_LLM_API_KEY%"
    echo [INFO] Temporary API key loaded for this session.
  ) else (
    echo [WARN] Continuing in limited mode.
    echo [WARN] To save the key permanently, run:
    echo        setx LLM_API_KEY "your_api_key"
  )
) else (
  echo [INFO] LLM_API_KEY detected in environment.
)

set "FORCE_FRONTEND_REBUILD=N"
set /p FORCE_FRONTEND_REBUILD=Force rebuild frontend before startup? [y/N]: 
if /I "%FORCE_FRONTEND_REBUILD%"=="Y" set "FORCE_FRONTEND_REBUILD=Y"
if /I "%FORCE_FRONTEND_REBUILD%"=="YES" set "FORCE_FRONTEND_REBUILD=Y"

if not exist "frontend\node_modules" (
  echo [1/4] Installing frontend dependencies...
  pushd frontend
  call npm install
  if errorlevel 1 (
    popd
    echo [ERROR] Frontend dependency installation failed.
    pause
    exit /b 1
  )
  popd
)

if /I "%FORCE_FRONTEND_REBUILD%"=="Y" goto build_frontend
if not exist "frontend\dist\index.html" goto build_frontend

echo [2/4] Frontend build output detected. Skipping build.
goto after_frontend_build

:build_frontend
echo [2/4] Building frontend...
pushd frontend
call npm run build
if errorlevel 1 (
  popd
  echo [ERROR] Frontend build failed.
  pause
  exit /b 1
)
popd

:after_frontend_build
for /f "delims=" %%F in ('dir /b /a-d "frontend\dist\assets\index-*.js" 2^>nul') do set "DOCFUSION_BUNDLE=%%F"
if defined DOCFUSION_BUNDLE (
  echo [INFO] Frontend bundle: %DOCFUSION_BUNDLE%
) else (
  echo [WARN] Frontend bundle file was not found under frontend\dist\assets.
)

echo [3/4] Checking backend dependencies...
python -c "import fastapi, uvicorn, sqlalchemy, docx, openpyxl" >nul 2>nul
if errorlevel 1 (
  echo [3/4] Installing backend dependencies...
  python -m pip install -r backend\requirements.txt
  if errorlevel 1 (
    echo [ERROR] Backend dependency installation failed.
    pause
    exit /b 1
  )
) else (
  echo [3/4] Backend core dependencies are available.
)

set "DOCFUSION_PORT=8000"
python -c "import socket; s=socket.socket(); code=s.connect_ex(('127.0.0.1', 8000)); s.close(); raise SystemExit(0 if code!=0 else 1)" >nul 2>nul
if errorlevel 1 (
  set "DOCFUSION_PORT=8001"
  echo [WARN] Port 8000 is already in use.
  echo [WARN] Falling back to port 8001 for this session.
)

echo [4/4] Starting DocFusion Demo...
echo [URL] http://localhost:%DOCFUSION_PORT%
echo [HEALTH] http://localhost:%DOCFUSION_PORT%/api/health
cd backend
python -m uvicorn main:app --host 0.0.0.0 --port %DOCFUSION_PORT%

endlocal
