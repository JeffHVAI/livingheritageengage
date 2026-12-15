# Wix Refactor & Deployment Guide (Wix CMS + Wix Automations + Velo)

This folder contains the Wix-native refactored code for **Living Heritage Solutions** (`index.html` + `feedback.html`) using **Wix CMS** and **Wix Automations** instead of `server.py` and Power Automate.

## 1. Create the Wix CMS Collection
1. Enable **Dev Mode (Velo)** in your Wix Editor / Wix Studio.
2. Go to **CMS** → **Create Collection** named **`LivingHeritageFeedback`**.
3. Set **Permissions** to **Site Content** / **Admin-only** (visitors do not need direct read/write permissions because `backend/feedback.jsw` uses `suppressAuth: true`).
4. Add these fields (exact Field IDs):
   - `submissionId` (Text)
   - `status` (Text)
   - `vote` (Text)
   - `npsSignal` (Number)
   - `usefulness` (Number)
   - `recommendToMuseums` (Text)
   - `tags` (Tags / Array)
   - `comment` (Text)
   - `page` (Text)
   - `createdAt` (Date and Time)
   - `updatedAt` (Date and Time)

## 2. Add the Backend Velo Module
1. In the Velo sidebar under **Backend**, create `feedback.jsw`.
2. Paste the contents of `wix/backend/feedback.jsw`.

## 3. Upload Assets to Wix Media Manager
Upload the 7 files from `assets/` to Wix Media Manager, copy their `https://static.wixstatic.com/...` URLs, and replace the `assets/...` `src` attributes in `wix/embeds/landing-embed.html` and `wix/embeds/feedback-embed.html`:
- `assets/HV_Logomark_Horizontal_Dark.svg`
- `assets/HV_Logomark_Horizontal_Light.svg`
- `assets/HV_Glyph_Light.svg`
- `assets/gallery-engage-pedestal.jpg`
- `assets/gesture-interaction-dark.jpg`
- `assets/gallery-guide-wall.jpg`
- `assets/lobby-concept.jpg`

## 4. Set Up the Two Wix Pages
1. **Landing Page (`/livingheritageengage`)**:
   - Add a full-width **Embed HTML** (`HtmlComponent`) element, set its Velo ID to **`#htmlLanding`**, and paste `wix/embeds/landing-embed.html`.
   - Open **Page Code** for this page and paste `wix/pages/livingheritageengage.page.js`.
2. **Feedback Page (`/feedback`)**:
   - Add a full-width **Embed HTML** (`HtmlComponent`) element, set its Velo ID to **`#htmlFeedback`**, and paste `wix/embeds/feedback-embed.html`.
   - Open **Page Code** for this page and paste `wix/pages/feedback.page.js`.

## 5. Configure Wix Automations (Replaces Power Automate)
1. In **Wix Dashboard → Automations → New Automation**:
   - **Trigger**: *CMS → Item Created or Updated* in `LivingHeritageFeedback`.
   - *(Optional filter)*: Condition `status` equals `completed` (so you only get notified when a visitor finishes the survey, while partial `vote_only` clicks are still saved in CMS).
   - **Action(s)**:
     - **Send email** to your team with the `vote`, `usefulness`, `recommendToMuseums`, `tags`, and `comment` fields.
     - *(Optional)* **Google Sheets → Add row** if you want a live spreadsheet alongside the Wix CMS table.

## 6. Add Microsoft Clarity Analytics
1. Go to **Wix Dashboard → Settings → Custom Code → Add Custom Code** (Head, All Pages).
2. Paste your Clarity snippet (`zcl1e0s19d`) so it tracks the top-level Wix pages directly (not inside the sandboxed embed iframe).
