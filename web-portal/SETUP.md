# Team 118 AdvantageScope Web Portal — Setup & Deployment Guide

This guide describes how to build the **Team 118 AdvantageScope Match Portal**, connect it read-only to Team 118's **Google Shared Drive**, deploy it to **Cloudflare Pages**, and attach it to a subdomain of the team's **Wix** website.

---

## 1. Prerequisites

Ensure the following tools and accounts are available before starting:

- **Node.js 20+** and **npm 10+** (`node --version`, `npm --version`)
- **Git** (`git --version`)
- **Cloudflare account** (Free tier is sufficient for Cloudflare Pages and Pages Functions)
- **Google Cloud project** (with permission to create a Service Account and enable the Google Drive API)
- **Team 118 Google Shared Drive** access (Manager or Content Manager permission to add a read-only Viewer)
- **Wix Domain Admin** access (to add one DNS `CNAME` record and a navigation link on the Wix site)

---

## 2. Google Cloud Service Account Setup (Read-Only Shared Drive Access)

The Cloudflare Pages backend reads `.wpilog` files, `manifest.json` metadata, and match videos directly from Google Shared Drive using a read-only Service Account.

1. Open the [Google Cloud Console](https://console.cloud.google.com/) and create (or select) a project (for example, `team118-match-portal`).
2. Navigate to **APIs & Services → Library**, search for **Google Drive API**, and click **Enable**.
3. Navigate to **IAM & Admin → Service Accounts** and click **Create Service Account**:
   - Name: `advantagescope-portal-reader`
   - No project-level IAM roles are required; click **Done**.
4. Open the created Service Account, select the **Keys** tab, click **Add Key → Create new key → JSON**, and download the JSON key file.
   - Note the `client_email` field (used for `GOOGLE_SERVICE_ACCOUNT_EMAIL`).
   - Note the `private_key` field (used for `GOOGLE_PRIVATE_KEY`).
5. Open **Google Drive** in your browser and navigate to Team 118's **Google Shared Drive**:
   - Click **Manage members** and add the Service Account `client_email` with role **Viewer** (read-only).
   - Copy the Shared Drive ID from the browser URL (`https://drive.google.com/drive/folders/<GOOGLE_SHARED_DRIVE_ID>`).
6. Ensure the top-level match archive folder inside the Shared Drive matches `GOOGLE_ROOT_FOLDER_NAME` (default: `FRC_MatchData`).

---

## 3. Build AdvantageScope Lite and the Match Portal

Run these commands from inside the `web-portal/` directory:

```bash
cd web-portal
npm install
```

### 3.1 Validate the AdvantageScope Lite Patch Script
```bash
npm run test:patch
```

### 3.2 Compile AdvantageScope Lite (Web Bundle)
This clones `Mechanical-Advantage/AdvantageScope`, patches `src/main/lite/main.ts` for mobile viewport compatibility and `/api/logs` integration, compiles the WebAssembly and JavaScript bundles with `ASCOPE_DISTRIBUTION=LITE`, and outputs static assets into `web-portal/public/ascope/`:

```bash
npm run build:ascope
```

### 3.3 Build the Match Portal Frontend
```bash
npm run build
```

Verify that `web-portal/dist/index.html` and `web-portal/public/ascope/index.html` both exist.

---

## 4. Deploy to Cloudflare Pages

### 4.1 Authenticate Wrangler
```bash
npx wrangler login
```

### 4.2 Create the Cloudflare Pages Project
```bash
npx wrangler pages project create team118-pit-advantagescope --production-branch=main
```

### 4.3 Configure Environment Secrets
Set the Google Shared Drive secrets in Cloudflare Pages (replace placeholder values with values from your Service Account JSON key):

```bash
npx wrangler pages secret put GOOGLE_SERVICE_ACCOUNT_EMAIL --project-name=team118-pit-advantagescope
npx wrangler pages secret put GOOGLE_PRIVATE_KEY --project-name=team118-pit-advantagescope
npx wrangler pages secret put GOOGLE_SHARED_DRIVE_ID --project-name=team118-pit-advantagescope
```

Optional: set a shared team passcode if you want to restrict portal access:

```bash
npx wrangler pages secret put PORTAL_ACCESS_CODE --project-name=team118-pit-advantagescope
```

> **Note on `GOOGLE_PRIVATE_KEY`:** Paste the full PEM block including `-----BEGIN PRIVATE KEY-----` and `-----END PRIVATE KEY-----`. Both literal newline format and escaped `\n` format are supported automatically.

> **Optional Folder Name Override:** If your Shared Drive uses a folder name other than `FRC_MatchData`, update `GOOGLE_ROOT_FOLDER_NAME` in `web-portal/wrangler.toml` (or set it in the Cloudflare Pages Dashboard under **Settings → Environment variables**).

### 4.4 Deploy Production Assets and Functions
```bash
npx wrangler pages deploy dist --project-name=team118-pit-advantagescope
```

Wrangler outputs the live deployment URL (for example, `https://team118-pit-advantagescope.pages.dev`).

---

## 5. Connect to the Wix Domain (`logs.<team-domain>`)

Because Wix hosts its primary site pages on Wix infrastructure, the cleanest integration attaches this Cloudflare Pages application to a dedicated subdomain using a DNS `CNAME` record.

1. In the **Cloudflare Dashboard**, open **Workers & Pages → `team118-pit-advantagescope` → Custom domains**.
2. Click **Set up a custom domain** and enter your desired subdomain (for example, `logs.robonauts118.org`).
3. Cloudflare displays the target CNAME value (`team118-pit-advantagescope.pages.dev`).
4. Log in to **Wix → Domains → Manage DNS Records** for your team domain:
   - Add a **CNAME** record:
     - **Host Name:** `logs`
     - **Value / Points To:** `team118-pit-advantagescope.pages.dev`
     - **TTL:** Default (1 Hour)
5. Wait for DNS propagation and automatic SSL certificate issuance in Cloudflare (typically 2–10 minutes).
6. In the **Wix Editor**, add a navigation menu item or button (for example, **Match Logs**) linking to `https://logs.<your-team-domain>`.

---

## 6. Post-Deployment Verification Checklist

Run these checks after deployment and DNS propagation:

1. **API Health & Event Listing:**
   ```bash
   curl -i "https://logs.<your-team-domain>/api/events"
   ```
   Confirm HTTP `200 OK` and a JSON list containing your event folders (or `{"error":"Access code required","authRequired":true}` HTTP `401` if `PORTAL_ACCESS_CODE` is configured).

2. **Match Listing:**
   ```bash
   curl -i "https://logs.<your-team-domain>/api/matches?event=<EVENT_DIR>"
   ```
   Confirm match bundles and file entries return as JSON.

3. **Byte-Range Video Streaming:**
   ```bash
   curl -I -H "Range: bytes=0-1023" "https://logs.<your-team-domain>/api/media/<EVENT_DIR>/<MATCH_DIR>/video/<VIDEO_FILE>"
   ```
   Confirm HTTP `206 Partial Content` and `Accept-Ranges: bytes`.

4. **Desktop & Mobile Browser Walkthrough:**
   - Open `https://logs.<your-team-domain>` on a desktop browser and on a mobile phone.
   - Select a match and confirm the `.wpilog` loads inside the **Telemetry (AS Lite)** tab with no small-screen blocking overlay.
   - Open **Field Video** and **Limelight** tabs and verify playback and timeline scrubbing work cleanly.
