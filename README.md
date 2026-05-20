# Blue Wallet

**An explainable AI fraud-detection prototype for retail payments.**
Built for the MSc AI Project Management workshop (Project Falcon).

Blue Wallet ingests a UK bank's messy payments data, cleans it, trains a
Random Forest, ranks suspicious payments with plain-English reasons, and
puts a Gemini-Flash analyst chatbot beside the dashboard. Everything runs
locally so the data never leaves the bank.

---

## What it does

1. **Upload** four CSVs (payments, customers, merchants, ops-review notes).
   File roles are detected automatically — order doesn't matter.
2. **Clean** — deduplication, currency normalisation, negative-amount
   removal, FX-to-GBP placeholder, dangling-ID quarantine. Every action is
   logged.
3. **Analyse** — fraud rate, exposure value, breakdowns by channel /
   category / currency / hour / amount band.
4. **Train** — Random Forest with class-weighting and an F1-tuned
   operating threshold. Only rows labelled *confirmed fraud* or
   *legitimate* are used; ambiguous labels are excluded.
5. **Triage** — top-40 ranked queue with risk band (High / Medium / Low)
   derived from the model's tuned threshold, plus a reason list for each
   payment. This is the human-oversight surface.
6. **Simulate** — score a single hypothetical payment to stress-test
   policy choices before deploying them.
7. **Chat** — Gemini Flash answers fraud-ops questions in context. Falls
   back gracefully with a warning if no API key is set.

---

## Quick start

```bash
# 1. install
pip install -r requirements.txt

# 2. (optional) enable the Gemini assistant
export GEMINI_API_KEY="AIzaSyDkxanLG7tjr7-53MNWRonXbOXesgj2eRs"
# export GEMINI_MODEL="gemini-2.5-flash"   # default; override if needed

# 3. run
python backend/app.py

# 4. open http://localhost:5000
```

In the UI, click **Use sample dataset** to load the workshop CSVs without
uploading anything.

---

## Deploying to the public web

The project is set up for a **Netlify (frontend) + Render (backend)**
split deployment. Both halves run on free tiers.

See **`DEPLOY.md`** for the step-by-step guide. TL;DR:

1. Push the repo to GitHub.
2. On Render, **New → Blueprint** → pick this repo. `render.yaml`
   provisions the backend.
3. On Netlify, **Add new site → Import existing project**. `netlify.toml`
   handles the frontend config.
4. Paste the Render URL into `frontend/config.js` and push.

---

## Project layout

```
blue-wallet/
├── backend/
│   ├── app.py                Flask server + REST API (with CORS)
│   └── ml_pipeline.py        cleaning, features, RF training, explanations
├── frontend/
│   ├── index.html            single-page UI
│   ├── app.js                controller
│   ├── config.js             ← edit this with your backend URL before Netlify deploy
│   └── sample_data/          four CSVs served by the "sample dataset" button
├── sample_data/              same four CSVs (canonical copies)
├── models/                   rf_model.joblib written on training
├── requirements.txt
├── render.yaml               Render blueprint for the backend
├── netlify.toml              Netlify build config for the frontend
├── Procfile                  fallback for Railway / Heroku-style hosts
├── DEPLOY.md                 step-by-step Netlify + Render guide
└── README.md
```

---

## ML approach

**Model.** `RandomForestClassifier(n_estimators=400, max_depth=10,
min_samples_leaf=2, max_features='sqrt', class_weight='balanced_subsample',
random_state=42)`.

**Features (23).** Temporal (hour, night flag), amount (raw, log, z-score,
high-value flag), country mismatch between IP and merchant, velocity
(1h, 24h), historical chargebacks, account age & new-account flag,
channel risk, merchant risk + watchlist flag, customer vulnerability flag,
ops escalation flag, prior disputes, joined merchant historic fraud rate
and merchant status. Categorical fields are encoded as ordinal risk
levels rather than one-hot to keep the tree splits interpretable.

**Labels.** Built only from `Fraud_Label`. *Confirmed fraud* → 1,
*Legitimate* → 0, everything else → unlabelled and excluded from the fit.
This is deliberate: the workshop brief flags noisy/incomplete labels, and
inferring positives from "Suspected" would bake in the bias we are trying
to measure.

**Operating threshold.** Sweep 0.05–0.95 on the held-out set, pick the
F1-maximiser with a floor at 0.20. The floor prevents the degenerate
"flag everything" point that single-threshold tuning is biased toward on
small, imbalanced samples.

**Triage bands.**
- **High** ≥ 2 × threshold (capped at 0.85)
- **Medium** ≥ threshold
- **Low** below threshold

Bands are derived at request time from the saved threshold, so the
triage queue and the simulator always agree with the trained model.

**Explanations.** Each scored payment gets a short reason list assembled
from the features that fired most strongly for that row, weighted by the
global feature importances. Designed so an analyst can dismiss or escalate
without rerunning the model.

---

## Honest finding from the workshop data

On the provided synthetic dataset, the model lands at roughly
**precision 0.33, recall 0.75, F1 0.46, ROC-AUC 0.58**. That's a
deliberately uncomfortable result. The data has weak signal and noisy
labels — and the model says so loudly rather than overfitting a
prettier number.

The takeaway for the bank is *not* "ship this." It's:

- the current labelling pipeline does not yet support a high-precision
  model;
- before scaling, invest in better label collection (analyst
  disposition codes, chargeback reason joins, post-hoc reconciliation);
- run the model in **shadow mode** alongside the existing rules first,
  compare disagreements, then graduate to assisted decisioning.

This is the recommendation Blue Wallet's UI presents in the *Safety,
governance & responsible AI* section.

---

## Safety, governance & responsible AI

The prototype is built around six concrete commitments:

1. **Human-in-the-loop by default.** No payment is auto-blocked. High
   band → analyst review; Medium → step-up authentication (customer
   confirms); Low → auto-approve. The analyst always overrides.
2. **Explainability is a first-class output.** Every score ships with
   reasons. A decision without a reason cannot be actioned.
3. **Data residency.** The pipeline runs on-premise. No payments data
   leaves the bank's environment. Only anonymised, non-identifying text
   prompts go to Gemini, and only for the assistant pane.
4. **Honest labelling.** Ambiguous labels are excluded, not inferred.
   Metrics are computed on held-out data and shown to the user verbatim.
5. **Bias checks.** Vulnerable-customer and account-age features are
   monitored on output; the dashboard surfaces channel- and
   category-level fraud rates so analysts can spot disparate flagging.
6. **Pilot before scale.** Shadow-mode evaluation against the existing
   rules engine is the recommended deployment path. Performance gates
   (precision ≥ X, false-positive rate ≤ Y for vulnerable cohort) must
   pass before any payment is held on the model's say-so.

---

## API surface

| Method | Path             | Purpose                                  |
|--------|------------------|------------------------------------------|
| GET    | `/`              | Serve the frontend                       |
| POST   | `/api/upload`    | Classify and clean uploaded CSVs         |
| GET    | `/api/analyze`   | Summary stats and breakdowns             |
| POST   | `/api/train`     | Train RF and persist `rf_model.joblib`   |
| GET    | `/api/score`     | Ranked triage queue with bands & reasons |
| POST   | `/api/simulate`  | Score a single hypothetical payment      |
| POST   | `/api/chat`      | Gemini Flash assistant (optional)        |

---

## Requirements

- Python 3.10+
- See `requirements.txt` for pinned versions (Flask 3, pandas 2.2, NumPy
  1.26, scikit-learn 1.4, joblib 1.4).

---

## Limitations

- Single-session in-memory state. Restarting the server forgets uploaded
  data; the trained model on disk survives.
- Currency conversion is a placeholder — non-GBP amounts are flagged but
  not FX-converted. A real deployment would join a daily rates table.
- Gemini calls are best-effort; the app degrades to a clear warning if
  the key is missing or the call fails.
- No authentication on the API. This is a workshop prototype, not a
  production service.
