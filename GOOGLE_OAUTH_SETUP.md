# Google OAuth setup — Gmail & Google Calendar

JARVIS uses a Google OAuth desktop client JSON (not an API key). You create it in Google Cloud Console using your own Google account.

## 1. Create a Google Cloud project
1. Open https://console.cloud.google.com/ and sign in.
2. Use the project selector → New Project. Name it JARVIS and create it.
3. Select that project.

## 2. Enable APIs
Open APIs & Services → Library. Enable **Gmail API** and **Google Calendar API** in the same project.

## 3. Configure consent
Open Google Auth Platform (or OAuth consent screen in older console). Configure the app name, support email and developer contact email. For a personal account choose External if asked. If the app is in Testing, add the Google account you will connect under Audience → Test users. Configure Data Access if prompted. JARVIS requests Gmail read-only, Gmail send and Calendar events scopes. Testing mode may have restrictions and refresh tokens may expire; reconnect if required. Public distribution may require Google verification, particularly for Gmail scopes.

## 4. Download the JSON
1. Open Google Auth Platform → Clients (or APIs & Services → Credentials).
2. Create OAuth client ID; choose **Desktop app**, not Web application or service account.
3. Create it and download the JSON file.
4. Rename the downloaded file to `credentials.json`.

## 5. Connect JARVIS
Open JARVIS Settings and select the downloaded JSON using the Google credentials path setting. Alternatively place it in `%LOCALAPPDATA%\JARVIS_Assistant\credentials.json` on Windows (unless JARVIS_DATA_DIR is set; in that case use that directory). Open Settings → Connect Gmail & Calendar, or say “connect gmail”. A browser opens for Google sign-in and consent. Choose your test-user account and approve the requested permissions. Return to JARVIS after the browser reports completion. The desktop OAuth flow uses a local callback; no manual redirect URI is needed.

## Troubleshooting
- Access blocked / app not verified: check the consent screen, testing status and test-user email. Only authorize an app and project you trust.
- File not found: check the selected path and ensure the file is the downloaded desktop client JSON, not an API key or token.
- API disabled: enable both APIs in the same project as the OAuth client.
- Expired or revoked access: disconnect and reconnect in JARVIS.
- Browser callback fails: allow the local browser flow to complete and check local firewall restrictions.

## Security
Never commit or share credentials.json, tokens, API keys or screenshots containing secrets. Keep the client JSON outside the repository. JARVIS stores OAuth tokens in the OS keyring or in-memory session storage, not a plaintext token file. Revoke access in your Google Account security settings if needed.
