# Security Policy

## Supported Versions

This repository currently tracks the latest `main` branch only.

## Reporting a Vulnerability

Please do not open public issues for sensitive security problems. Report vulnerabilities privately to the repository owner through GitHub contact channels.

Include:

- Affected feature or endpoint
- Reproduction steps
- Expected and actual behavior
- Impact assessment
- Suggested mitigation, if available

## Sensitive Data Guidelines

- Never commit API keys, `.env` files, private documents, generated outputs, or runtime databases.
- Treat uploaded documents as sensitive by default.
- Review screenshots and demo videos before publishing them to avoid leaking private content.
- For production deployments, restrict CORS, configure file upload limits, and store credentials outside the repository.
