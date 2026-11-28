# Preview Engine

Preview Engine creates short-lived, owner-scoped live preview sessions from immutable Project & Workspace versions.

## What it previews

The current preview renderer is deliberately a **safe declarative design preview**, not an Android emulator. It renders \`appam.preview.json\` into a responsive HTML document inside the Studio device frame. The renderer does not execute workspace HTML, JavaScript, CSS, Gradle scripts, or APK code. Older workspaces without a preview manifest get a clear connected-workspace placeholder.

Supported manifest schema (version 1):

\`\`\`json
{
  "schema_version": 1,
  "app": {
    "name": "Expense Tracker",
    "theme": "light",
    "primary_color": "#526fe8",
    "background_color": "#f4f6fb",
    "text_color": "#18243a"
  },
  "screens": [
    {
      "id": "home",
      "title": "Overview",
      "components": [
        {"type": "heading", "text": "Your balance"},
        {"type": "text", "text": "Monthly spending at a glance"},
        {"type": "card", "text": "$1,250", "detail": "Available balance"},
        {"type": "input", "label": "Search", "placeholder": "Search transactions"},
        {"type": "button", "text": "View activity", "target": "activity"}
      ]
    },
    {
      "id": "activity",
      "title": "Activity",
      "components": [
        {"type": "list", "items": ["Groceries", "Transport", "Utilities"]},
        {"type": "button", "text": "Back to overview", "target": "home"}
      ]
    }
  ]
}
\`\`\`

Supported component types: \`heading\`, \`text\`, \`button\`, \`card\`, \`input\`, \`list\`, \`divider\`, \`spacer\`. Screen navigation uses safe in-document links. All text is HTML-escaped and all colors are validated. No user-provided markup, scripts, CSS, URLs, images or remote resources are rendered.

## API

- \`POST /v1/previews\` — create a preview for the latest workspace version or a specified version.
- \`GET /v1/previews\` — list active sessions owned by the caller.
- \`GET /v1/previews/{session_id}\` — inspect a session.
- \`GET /v1/previews/{session_id}/document\` — fetch the rendered HTML document (Bearer token required).
- \`POST /v1/previews/{session_id}/refresh\` — synchronize the session with the newest Project version.
- \`GET /v1/previews/{session_id}/events\` — authenticated Server-Sent Events stream. It polls Project metadata and publishes an update when a new immutable workspace version exists.
- \`DELETE /v1/previews/{session_id}\` — close the session.

Every endpoint is owner-scoped. Sessions expire after 30 minutes by default, and each user can keep at most three active sessions. The source snapshot hash and version ID are returned so Studio can display exactly which workspace revision is visible.

## Run locally

\`\`\`bash
pip install -r requirements.txt
APP_ENV=development IDENTITY_JWT_SECRET=local-development-only-change-this-secret-before-deploying PROJECTS_URL=http://localhost:8003 PREVIEW_DATABASE_PATH=./data/previews.sqlite3 uvicorn app:app --reload --port 8006
\`\`\`

Configure Studio with an API base (default local base: \`http://localhost:8006\`), an authenticated Identity access token in \`localStorage.appam.accessToken\`, and \`project_id\` in the Studio URL. The Studio requests an initial session, fetches the rendered document, and listens to the events stream; new workspace versions replace the iframe document automatically.

## Security and production boundary

The preview is rendered from a small validated JSON screen contract; it is not a native Android runtime. Actual emulator/ APK execution in-browser requires a separate Android emulator/streaming runtime and is not claimed by this phase. Preview HTML uses a restrictive CSP and nosniff/referrer headers, the iframe is sandboxed, and no source content is evaluated as code. Configure \`PREVIEW_ALLOWED_ORIGINS\` with explicit Studio origins in production. SQLite is the current single-instance session store; multi-replica deployment should move session state and notifications to shared PostgreSQL/Redis.
