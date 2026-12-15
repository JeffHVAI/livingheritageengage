# Living Heritage Solutions — HoverVerse

Landing page and visitor feedback app for **HoverVerse Living Heritage: Engage**, designed to run on **Kinsta Application Hosting** (deployed from GitHub) as well as locally.

## Files

- `index.html` — Main landing page with the hero thumbs-up / thumbs-down feedback invitation.
- `feedback.html` — Detailed feedback survey (checklist, 1–5 usefulness, museum recommendation, and comments).
- `server.py` — Zero-dependency Python HTTP server serving static files and `/api/feedback` persistence.
- `feedback-data.json` — Initial JSON data file structure (used locally when no `/data` persistent volume is mounted).
- `Dockerfile` — Container definition for Kinsta Application Hosting.

## Deploying to Kinsta from GitHub

1. **Push to GitHub**: Commit and push this folder to your GitHub repository.
2. **Create Application in MyKinsta**:
   - Go to **Applications** → **Add application** and connect your GitHub repository and branch.
   - Under **Build environment**, select **Use Dockerfile to set up container image** (path: `Dockerfile`).
   - Kinsta automatically injects `PORT` and routes HTTP traffic to the container (`server.py` listens on `0.0.0.0:$PORT`).
3. **Add Persistent Storage (recommended)**:
   - Without persistent storage, container files reset on redeploy.
   - In your Kinsta app under **Disks**, attach a persistent disk mounted at `/data`.
   - `server.py` automatically detects `/data` and saves submissions to `/data/feedback-data.json`.
4. **Live Spreadsheet Sync — Standard Power Automate (No Premium License Needed)**:
   Every submission sends a `[LH-FEEDBACK-ROW]` pure-JSON email to `EXCEL_SYNC_EMAIL`, which a Standard Power Automate flow parses and appends to `FeedbackTable` in SharePoint (`Documents/Analytics`):
   - Set `EXCEL_SYNC_EMAIL` (your M365 Outlook address), `DIGEST_FROM_EMAIL`, and `RESEND_API_KEY` *(or `SENDGRID_API_KEY`)* in MyKinsta.
   - *(Optional)* Set `SPREADSHEET_SYNC_MODE=completed` to sync only completed surveys, or `all` (default) to sync both initial votes and completed surveys.
   - *(Alternative)* If using Google Sheets or a Premium HTTP webhook instead, set `SPREADSHEET_WEBHOOK_URL` (and optional `SPREADSHEET_WEBHOOK_SECRET`).
5. **Midnight Daily Feedback Email (Kinsta Environment Variables)**:
   `server.py` automatically compiles new feedback since the previous digest at **midnight `America/Toronto`** and emails both **CSV** and **JSON** attachments plus a summary in the email body. Set these environment variables in MyKinsta:
   - `RESEND_API_KEY` *(or `SENDGRID_API_KEY`)* — API key for your transactional email provider.
   - `DIGEST_FROM_EMAIL` — Verified sender address (e.g., `Living Heritage <feedback@hoververse.ai>`).
   - `DIGEST_TO_EMAIL` — Recipient email(s), comma-separated for multiple recipients.
   - `DIGEST_SEND_IF_EMPTY` — Optional (`false` by default; set `true` to send an email even on days with 0 new submissions).
5. **Optional Environment Variables**:
   - `ADMIN_TOKEN` — If set, `GET /api/feedback`, `GET /api/feedback.csv`, and `POST /api/daily-digest` require `?token=<ADMIN_TOKEN>` or `Authorization: Bearer <ADMIN_TOKEN>`.
   - `DATA_DIR` / `FEEDBACK_FILE` — Optional custom storage path if you mount a disk somewhere other than `/data`.

## Accessing Collected Feedback & Digest

- **JSON summary & submissions**: `GET /api/feedback`
- **CSV export**: `GET /api/feedback.csv`
- **Trigger digest manually**: `POST /api/daily-digest` (add `?force=true` to test even if no new feedback arrived) or run `python server.py --send-digest`
- **Health check**: `GET /healthz`

## Running Locally

```powershell
python server.py
```

Then open `http://127.0.0.1:8080/index.html`.
