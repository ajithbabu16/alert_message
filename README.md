# Game Stability Alert (Play Console + Firebase Crashlytics -> Slack)

Automated multi-game stability tracker that fetches **Current Build** and **Overall** crash & ANR metrics from **Google Play Console** and **Firebase Crashlytics** and posts a summary to Slack (`#Game_stability_alert`).

## What It Tracks

For every game in `games.json`:
- **Google Play Console** (via Play Developer Reporting API):
  - **Current Build** (`versionCode` auto-detected or pinned): Crash %, User-Perceived Crash %, ANR %, User-Perceived ANR %, Distinct Users.
  - **Overall**: Same metrics aggregated across all versions over `LOOKBACK_DAYS`.
- **Firebase Crashlytics** (via BigQuery Export):
  - **Current Build** & **Overall**: Fatal crashes, ANR events, Affected users.
- **Slack Alerting**:
  - Highlights breaches against Play Console bad-behavior thresholds (default: Crash `1.09%`, ANR `0.47%`).

---

## Setup Guide

### 1. Google Cloud & Service Account
1. Open [Google Cloud Console](https://console.cloud.google.com/) for project `jumbo-tileblast` (or your Play Console linked GCP project).
2. Enable these APIs:
   - **Google Play Developer Reporting API** (`playdeveloperreporting.googleapis.com`)
   - **BigQuery API** (`bigquery.googleapis.com`) *(if using Firebase Crashlytics export)*
3. Create a **Service Account** and download its JSON key as `service-account.json` in this folder.
   - If using BigQuery, grant the service account **BigQuery Data Viewer** and **BigQuery Job User** roles.

### 2. Google Play Console Permissions
1. Open **Google Play Console → Users and permissions → Invite new users**.
2. Paste the Service Account email (`...@...iam.gserviceaccount.com`).
3. Grant **View app information and download bulk reports (read-only)** for all games you want to track.

### 3. Firebase Crashlytics BigQuery Export (`jumbo-tileblast`)
1. Open [Firebase Console (`jumbo-tileblast`)](https://console.firebase.google.com/project/jumbo-tileblast) → **Project Settings → Integrations → BigQuery**.
2. Enable **Crashlytics** export (creates dataset `firebase_crashlytics`).

### 4. Configure `games.json` and `.env`
1. Edit `games.json` with each game's real Android `package_name` (e.g., `com.yourstudio.jumbotileblast`). Leave `current_version_code` as `null` to auto-detect the latest active build.
2. Copy `.env.example` to `.env` and set `SLACK_WEBHOOK_URL` and `GOOGLE_APPLICATION_CREDENTIALS`.

---

## Running Locally

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# Test Slack formatting without live Google credentials:
python main.py --mock --dry-run

# Run live (requires .env and service-account.json):
python main.py
```

## Automated Daily Schedule (GitHub Actions)

`.github/workflows/stability_alert.yml` runs daily at `09:00 UTC`. Add two repository secrets in GitHub:
- `SLACK_WEBHOOK_URL`
- `GCP_SA_KEY` (full contents of `service-account.json`)
