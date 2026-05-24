# API Key Setup

This project reads LLM credentials from environment variables. Do not hard-code API keys in source files, scripts, commits, screenshots, or issue reports.

## Recommended Startup Flow

Run `start_demo.bat` directly:

1. If `LLM_API_KEY` is already configured in your environment, the script uses it automatically.
2. If it is not configured, the script prompts for an API key.
3. A key entered through the prompt is valid only for the current terminal session and is not written to the system environment.

## Temporary Configuration

PowerShell:

```powershell
$env:LLM_API_KEY="your_api_key"
```

CMD:

```bat
set LLM_API_KEY=your_api_key
```

## Persistent Configuration

CMD or PowerShell:

```bat
setx LLM_API_KEY "your_api_key"
```

Close and reopen the terminal after running `setx`, then start the application again.

## Optional Extraction Model Configuration

The extraction workflow can use a separate fast model:

```env
LLM_EXTRACT_API_KEY=
LLM_EXTRACT_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_EXTRACT_MODEL=qwen3.5-flash
```

If no extraction-specific key is configured, related features may fall back to the primary model configuration depending on the backend workflow.
