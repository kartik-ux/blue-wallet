# Deploying Blue Wallet (Netlify + Render)

Blue Wallet has two halves:

- **Frontend** (HTML + JS) → Netlify
- **Backend** (Flask + scikit-learn) → Render (or any Python host)

This guide is the full path from "zip on my machine" to "public URL." It
takes about 15 minutes and costs £0.

---

## 0 · Prerequisites

- A GitHub account (Render and Netlify both deploy from a repo).
- Free accounts on [render.com](https://render.com) and
  [netlify.com](https://netlify.com).
- (Optional) A Google AI Studio API key for the Gemini chat assistant.
  The app works fine without it — the assistant just shows a friendly
  "configure me" message.

---

## 1 · Push the repo to GitHub

From the project root:

```bash
git init
git add .
git commit -m "Blue Wallet — initial commit"
git branch -M main
git remote add origin git@github.com:YOUR_USER/blue-wallet.git
git push -u origin main
```

---

## 2 · Deploy the backend to Render

Render reads `render.yaml` and provisions everything automatically.

1. In Render, click **New +** → **Blueprint**.
2. Connect your GitHub repo and pick `blue-wallet`.
3. Render shows the planned service (`blue-wallet-api`, free plan).
   Click **Apply**.
4. Wait for the build to finish (≈3 minutes for the first deploy —
   scikit-learn is chunky).
5. Copy the public URL Render assigns, e.g.
   `https://blue-wallet-api.onrender.com`.

### Set environment variables

In the service's **Environment** tab:

| Key                | Value                                                    | Required |
|--------------------|----------------------------------------------------------|----------|
| `ALLOWED_ORIGIN`   | Your Netlify URL (set in step 4) — e.g. `https://blue-wallet.netlify.app` | recommended |
| `GEMINI_API_KEY`   | Your Google AI Studio key                                | optional |
| `GEMINI_MODEL`     | `gemini-2.5-flash` (already set in `render.yaml`)        | optional |

`ALLOWED_ORIGIN` defaults to `*` for first-deploy convenience. Lock it
to your Netlify URL once you know what it is.

### Smoke-test the backend

```bash
curl https://blue-wallet-api.onrender.com/api/score
# expected: {"error":"Train the model first."}  ← good, it's alive
```

---

## 3 · Point the frontend at the backend

Edit **`frontend/config.js`**:

```js
window.BLUE_WALLET_BACKEND = "https://blue-wallet-api.onrender.com";
```

Commit and push:

```bash
git add frontend/config.js
git commit -m "Wire frontend to deployed backend"
git push
```

---

## 4 · Deploy the frontend to Netlify

1. In Netlify, click **Add new site** → **Import an existing project** →
   connect the same GitHub repo.
2. Netlify reads `netlify.toml` and pre-fills:
   - Base directory: `frontend`
   - Publish directory: `frontend`
   - Build command: (no-op)
3. Click **Deploy site**.
4. After the deploy finishes, copy the assigned URL
   (e.g. `https://playful-fox-123abc.netlify.app`). You can rename it
   under **Site settings** → **Change site name**.
5. Go back to Render and set `ALLOWED_ORIGIN` to this exact URL. Render
   will redeploy automatically.

---

## 5 · Verify it works end-to-end

Open your Netlify URL:

1. Scroll to **Upload & clean** and click **Use sample dataset**. The
   four CSVs should download from Netlify and POST to the Render backend.
2. The clean log appears with the dedup / currency / missing-ID entries.
3. Click **Run analysis** → charts populate.
4. Click **Train Random Forest** → metrics appear (~10s).
5. Click **Build triage queue** → list of payments with bands and reasons.
6. Try the simulator at the bottom — drag the sliders, click
   **Score this payment**.
7. (Optional) Click the chat bubble bottom-right.

If you see network errors in the browser console:

- 404 on `/api/...` → `config.js` still has `""`. Re-edit, push, and
  Netlify will redeploy in seconds.
- CORS error → `ALLOWED_ORIGIN` on Render doesn't match your Netlify
  URL exactly. Make sure both use `https://` and there's no trailing `/`.
- 502 / "service unavailable" → Render free tier spun down. The next
  request will wake it (≈30s). Subsequent requests are instant.

---

## Cost & limits

| Service | Free tier behaviour                                        |
|---------|------------------------------------------------------------|
| Netlify | 100 GB bandwidth/month, unlimited static sites             |
| Render  | 750 instance-hours/month; sleeps after 15 min idle (~30s cold start) |

Plenty for a workshop demo.

---

## Running locally after deployment

`frontend/config.js` should be set to `""` (empty string) when running
locally — that way the frontend uses same-origin and is served by Flask
at `http://localhost:5000`. Easiest workflow: keep two short-lived
branches, or simply revert `config.js` while developing.

Alternative: leave `config.js` pointing at the deployed backend and run
only the frontend locally with `python -m http.server 8000 -d frontend`.
It'll hit the Render backend with CORS — which works because
`ALLOWED_ORIGIN` accepts the Netlify URL (you may need to also allow
`http://localhost:8000` if you want this).
