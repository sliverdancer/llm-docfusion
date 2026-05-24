# Contributing

Contributions are welcome. This project is currently structured as a local demo application, so changes should keep setup and usage simple.

## Development Setup

1. Install Python 3.10 or newer.
2. Install Node.js 18 or newer.
3. Install backend dependencies:

```powershell
cd backend
python -m pip install -r requirements.txt
```

4. Install frontend dependencies:

```powershell
cd frontend
npm install
```

## Before Opening a Pull Request

- Keep generated files out of Git, including `frontend/dist/`, `frontend/node_modules/`, `backend/data.db`, runtime uploads, and runtime outputs.
- Do not commit real API keys, private documents, user uploads, generated outputs, or competition archives.
- Run a backend syntax check:

```powershell
cd backend
python -m compileall .
```

- Run a frontend build when your local environment permits it:

```powershell
cd frontend
npm run build
```

## Commit Style

Use short, action-oriented commit messages, for example:

```text
Improve table fill progress handling
Add API key setup documentation
```
