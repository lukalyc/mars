# Team 118 MARS Web Portal — Setup & Deployment Guide

This guide describes how to build the **Team 118 MARS (Match Archive & Robot Sync) Match Portal**, connect it read-only to your team's **Google Shared Drive**, deploy it to **Cloudflare Pages**, and attach it to a subdomain of your **Wix** website.

---

## 1. Prerequisites

Ensure the following tools and accounts are available before starting:

- **Node.js 20+** and **npm 10+** (`node --version`, `npm --version`)
- **Git** (`git --version`)
- **Cloudflare account** (Free tier is sufficient for Cloudflare Pages and Pages Functions)
- **Google Cloud project** (with permission to create a Service Account and enable the Google Drive API)
- **Team Google Shared Drive** access (Manager or Content Manager permission to add a read-only Viewer)
- **Wix Domain Admin** access (to add one DNS `CNAME` record and a navigation link on the Wix site)

---

## 2. Google Cloud Service Account Setup (Read-Only Shared Drive Access)

The Cloudflare Pages backend reads `.wpilog` files, `manifest.json` metadata, and match videos directly from Google Shared Drive using a read-only Service Account.

1. Open the [Google Cloud Console](https://console.cloud.google.com/) and create (or select) a project (for example, `team-match-portal`).
2. Navigate to **APIs & Services → Library**, search for **Google Drive API**, and click **Enable**.
3. Navigate to **IAM & Admin → Service Accounts** and click **Create Service Account**:
   - Name: `advantagescope-portal-reader`
   - No project-level IAM roles are required; click **Done**.
4. Open the created Service Account, select the **Keys** tab, click **Add Key → Create new key → JSON**, and download the JSON key file.
   - Note the `client_email` field (used for `GOOGLE_SERVICE_ACCOUNT_EMAIL`).
   - Note the `private_key` field (used for `GOOGLE_PRIVATE_KEY`).
5. Open **Google Drive** in your browser and navigate to your team's **Google Shared Drive**:
   - Click **Manage members** and add the Service Account `client_email` with role **Viewer** (read-only).
   - Copy the Shared Drive ID from the browser URL (`https://drive.google.com/drive/folders/<GOOGLE_SHARED_DRIVE_ID>`).
6. Ensure the top-level match archive folder inside the Shared Drive matches `GOOGLE_ROOT_FOLDER_NAME` (default: `FRC_MatchData`).

---

## 3. Build the Match Portal (DogLog Studio Embed)

The portal embeds **DogLog Studio** via `@team581/doglog-studio-embed` (`https://doglog.studio/embed/` by default). `.wpilog` and `.wpilogxz` files are fetched on the same origin through `/api/logs/...` using the `HttpOnly` session cookie and passed into the iframe as an `ArrayBuffer`, while Field and Limelight `.mp4` videos sync with the telemetry cursor in **Split view**.

Run these commands from inside the `web-portal/` directory:

```bash
cd web-portal
npm ci
```

### 3.1 Run the Portal API Verification Suite
```bash
npm run test:api
```

### 3.2 Build the Match Portal Frontend
```bash
npm run build
```

Verify that `web-portal/dist/index.html` exists.

> **Optional self-hosted embed:** To point the iframe at a self-hosted DogLog Studio embed build instead of `https://doglog.studio/embed/`, set `VITE_DOGLOG_EMBED_URL` before running `npm run build` (and update `frame-src` in `web-portal/public/_headers` to match that origin).

---

## 4. Deploy to Cloudflare Pages

### 4.1 Authenticate Wrangler
```bash
npx wrangler login
```

### 4.2 Create the Cloudflare Pages Project
*(The default project `name` in `web-portal/wrangler.toml` is `team118-mars`; replace `<your-pages-project>` below with your chosen Cloudflare Pages project name.)*

```bash
npx wrangler pages project create <your-pages-project> --production-branch=main
```

### 4.3 Configure Environment Secrets
Set the Google Shared Drive secrets in Cloudflare Pages (replace placeholder values with values from your Service Account JSON key):

```bash
npx wrangler pages secret put GOOGLE_SERVICE_ACCOUNT_EMAIL --project-name=<your-pages-project>
npx wrangler pages secret put GOOGLE_PRIVATE_KEY --project-name=<your-pages-project>
npx wrangler pages secret put GOOGLE_SHARED_DRIVE_ID --project-name=<your-pages-project>
```

**Required:** set the team access code. The portal fails closed: without `PORTAL_ACCESS_CODE` every API call returns `401` and no match data is served. Use a long random code (16+ characters), not a team number or a word.

```bash
npx wrangler pages secret put PORTAL_ACCESS_CODE --project-name=<your-pages-project>
```

Signing in sets an `HttpOnly` session cookie derived from the code (the code itself is never stored in the browser). Changing `PORTAL_ACCESS_CODE` signs everyone out. The code is no longer accepted in the URL (`?code=`).

> Publishing match data to everyone is possible but must be deliberate: leave `PORTAL_ACCESS_CODE` unset **and** set the variable `PORTAL_PUBLIC=true`.

**Rate-limit sign-in attempts.** In the Cloudflare Dashboard open **Security → WAF → Rate limiting rules** for the domain and add a rule: *URI Path equals `/api/auth`* and *Method equals `POST`*, **5 requests per 1 minute per IP**, action **Block** for 10 minutes. (Free plans include one rate-limiting rule.) For named per-person access instead of a shared code, put the site behind **Cloudflare Access** (Zero Trust, free for up to 50 users) with Google sign-in.

> **Note on `GOOGLE_PRIVATE_KEY`:** Paste the full PEM block including `-----BEGIN PRIVATE KEY-----` and `-----END PRIVATE KEY-----`. Both literal newline format and escaped `\n` format are supported automatically.

> **Optional Folder Name Override:** If your Shared Drive uses a folder name other than `FRC_MatchData`, update `GOOGLE_ROOT_FOLDER_NAME` in `web-portal/wrangler.toml` (or set it in the Cloudflare Pages Dashboard under **Settings → Environment variables**).

### 4.4 Deploy Production Assets and Functions
```bash
npx wrangler pages deploy dist --project-name=<your-pages-project>
```

Wrangler outputs the live deployment URL (for example, `https://<your-pages-project>.pages.dev`).

---

## 5. Connect to the Wix Domain (`logs.<your-team-domain>`)

Because Wix hosts its primary site pages on Wix infrastructure, the cleanest integration attaches this Cloudflare Pages application to a dedicated subdomain using a DNS `CNAME` record.

1. In the **Cloudflare Dashboard**, open **Workers & Pages → `<your-pages-project>` → Custom domains**.
2. Click **Set up a custom domain** and enter your desired subdomain (for example, `logs.<your-team-domain>`).
3. Cloudflare displays the target CNAME value (`<your-pages-project>.pages.dev`).
4. Log in to **Wix → Domains → Manage DNS Records** for your team domain:
   - Add a **CNAME** record:
     - **Host Name:** `logs`
     - **Value / Points To:** `<your-pages-project>.pages.dev`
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
   Confirm HTTP `401` with `{"error":"Access code required","authRequired":true}` when not signed in. After signing in through the browser, `/api/events` returns your event folders. If it returns `500 Failed to list events`, check the Pages function logs: the most common cause is `GOOGLE_ROOT_FOLDER_NAME` not matching a folder in the Shared Drive (the portal never falls back to publishing the whole drive).

2. **Match Listing:**
   ```bash
   curl -s -c portal.cookies -H "Content-Type: application/json" -d "{\"code\":\"$PORTAL_CODE\"}" "https://logs.<your-team-domain>/api/auth"
   curl -i -b portal.cookies "https://logs.<your-team-domain>/api/matches?event=<EVENT_DIR>"
   ```
   Confirm match bundles and file entries return as JSON.

3. **Byte-Range Video Streaming:**
   ```bash
   curl -I -b portal.cookies -H "Range: bytes=0-1023" "https://logs.<your-team-domain>/api/media/<EVENT_DIR>/<MATCH_DIR>/video/<VIDEO_FILE>"
   ```
   Confirm HTTP `206 Partial Content` and `Accept-Ranges: bytes`.
   Delete `portal.cookies` when you're done; it holds a valid session.

4. **Desktop & Mobile Browser Walkthrough:**
   - Open `https://logs.<your-team-domain>` on a desktop browser and on a mobile phone.
   - Select a match and confirm the `.wpilog` / `.wpilogxz` loads inside the **Telemetry (DogLog)** tab (and verify **Split view** video ↔ telemetry sync).
   - Open **Field Video** and **Limelight** tabs and verify playback and timeline scrubbing work cleanly.
