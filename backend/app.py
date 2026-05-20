"""
Blue Wallet — Flask API
=======================
Serves the frontend and exposes the fraud-detection pipeline:

  POST /api/upload   -> ingest + clean the 4 CSV files
  GET  /api/analyze  -> exploratory analysis of the cleaned data
  POST /api/train    -> train the Random Forest, return metrics
  GET  /api/score    -> ranked, explained risk scores per payment
  POST /api/simulate -> score a single hypothetical payment
  POST /api/chat     -> Google Gemini Flash assistant (grounded in this data)

State is held in memory for a single analyst session. For a real banking
rollout this would sit behind authentication and a governed datastore — see
README "Production & safety".
"""

import json
import os
import urllib.request

import numpy as np
import pandas as pd
from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS

from ml_pipeline import (
    FEATURE_COLS,
    build_features,
    build_label,
    clean_customers,
    clean_merchants,
    clean_ops,
    clean_payments,
    explain_row,
    train_model,
    _classify_uploads,
    _read_csv,
)

FRONTEND_DIR = os.path.join(os.path.dirname(__file__), "..", "frontend")
app = Flask(__name__, static_folder=FRONTEND_DIR, static_url_path="")

# Allow the Netlify-hosted frontend to call this API.
# To lock this down to a single origin in production, set
#   ALLOWED_ORIGIN=https://your-site.netlify.app
_allowed = os.environ.get("ALLOWED_ORIGIN", "*")
CORS(app, resources={r"/api/*": {"origins": _allowed}})

# --- model name is configurable; defaults to a Gemini Flash model ---
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "")

STATE: dict = {}


# --------------------------------------------------------------------------- #
#  Frontend
# --------------------------------------------------------------------------- #
@app.route("/")
def index():
    return send_from_directory(FRONTEND_DIR, "index.html")


# --------------------------------------------------------------------------- #
#  1.  Upload + clean
# --------------------------------------------------------------------------- #
@app.route("/api/upload", methods=["POST"])
def upload():
    files = request.files
    if not files:
        return jsonify({"error": "No files received."}), 400

    frames = {}
    for key in files:
        for f in files.getlist(key):
            try:
                frames[f.filename] = _read_csv(f)
            except Exception as e:
                return jsonify({"error": f"Could not read {f.filename}: {e}"}), 400

    roles = _classify_uploads(frames)
    if "payments" not in roles:
        return jsonify({"error": "Could not find a payments file (needs Payment_ID / Amount_GBP)."}), 400

    payments, clean_log = clean_payments(roles["payments"])
    customers = clean_customers(roles["customers"]) if "customers" in roles else pd.DataFrame()
    merchants = clean_merchants(roles["merchants"]) if "merchants" in roles else pd.DataFrame()
    ops = clean_ops(roles["ops"]) if "ops" in roles else pd.DataFrame()

    STATE["payments"] = payments
    STATE["customers"] = customers
    STATE["merchants"] = merchants
    STATE["ops"] = ops

    detected = {
        "payments": int(len(payments)),
        "customers": int(len(customers)),
        "merchants": int(len(merchants)),
        "ops_notes": int(len(ops)),
    }

    quality = {
        "missing_customer": int((payments["Customer_ID"] == "UNKNOWN").sum()),
        "missing_merchant": int((payments["Merchant_ID"] == "UNKNOWN").sum()),
        "unknown_currency": int((payments["Currency"] == "UNKNOWN").sum()),
        "unparsed_timestamps": int(payments["Payment_Timestamp"].isna().sum()),
        "labelled": int(build_label(payments).notna().sum()),
        "unlabelled": int(build_label(payments).isna().sum()),
    }

    preview = (
        payments.head(8)
        .assign(Payment_Timestamp=lambda d: d["Payment_Timestamp"].astype(str))
        .replace({np.nan: None})
        .to_dict(orient="records")
    )

    return jsonify(
        {
            "ok": True,
            "detected": detected,
            "clean_log": clean_log,
            "quality": quality,
            "preview": preview,
            "columns": list(payments.columns),
        }
    )


# --------------------------------------------------------------------------- #
#  2.  Analyse
# --------------------------------------------------------------------------- #
@app.route("/api/analyze")
def analyze():
    if "payments" not in STATE:
        return jsonify({"error": "Upload data first."}), 400
    df = STATE["payments"].copy()
    lab = build_label(df)
    df["_fraud"] = lab

    def grp(col):
        g = (
            df.dropna(subset=["_fraud"])
            .groupby(col)["_fraud"]
            .agg(["count", "mean"])
            .sort_values("mean", ascending=False)
        )
        return [
            {"label": str(i), "count": int(r["count"]), "fraud_rate": round(float(r["mean"]) * 100, 1)}
            for i, r in g.iterrows()
        ]

    hours = (
        df.dropna(subset=["_fraud"])
        .assign(h=df["Payment_Timestamp"].dt.hour)
        .groupby("h")["_fraud"]
        .mean()
        .reindex(range(24))
        .fillna(0)
    )

    confirmed = int((lab == 1).sum())
    legit = int((lab == 0).sum())
    return jsonify(
        {
            "summary": {
                "total_payments": int(len(df)),
                "total_value": round(float(df["Amount_GBP"].sum()), 2),
                "confirmed_fraud": confirmed,
                "legitimate": legit,
                "fraud_rate": round(confirmed / max(confirmed + legit, 1) * 100, 1),
                "median_amount": round(float(df["Amount_GBP"].median()), 2),
            },
            "by_channel": grp("Payment_Channel"),
            "by_category": grp("Merchant_Category"),
            "by_currency": grp("Currency"),
            "hourly_fraud": [round(float(v) * 100, 1) for v in hours.values],
            "amount_buckets": _amount_buckets(df),
        }
    )


def _amount_buckets(df):
    bins = [0, 50, 100, 250, 500, 1000, 5000, 1e9]
    labels = ["<50", "50-100", "100-250", "250-500", "500-1k", "1k-5k", "5k+"]
    df = df.dropna(subset=["_fraud"]).copy()
    df["b"] = pd.cut(df["Amount_GBP"], bins=bins, labels=labels)
    g = df.groupby("b", observed=False)["_fraud"].agg(["count", "mean"])
    return [
        {"label": str(i), "count": int(r["count"]), "fraud_rate": round(float(r["mean"] or 0) * 100, 1)}
        for i, r in g.iterrows()
    ]


# --------------------------------------------------------------------------- #
#  3.  Train
# --------------------------------------------------------------------------- #
@app.route("/api/train", methods=["POST"])
def train():
    if "payments" not in STATE:
        return jsonify({"error": "Upload data first."}), 400
    feats = build_features(
        STATE["payments"], STATE["customers"], STATE["merchants"], STATE.get("ops")
    )
    label = build_label(STATE["payments"])
    try:
        result = train_model(feats, label)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    feats["_score"] = result["scores"]
    STATE["features"] = feats
    STATE["importances"] = result["feature_importance"]
    result.pop("scores", None)
    return jsonify({"ok": True, **result})


# --------------------------------------------------------------------------- #
#  4.  Score / triage queue
# --------------------------------------------------------------------------- #
def _load_threshold(default: float = 0.26) -> float:
    """Read the F1-tuned operating threshold from the saved model bundle."""
    import joblib
    p = os.path.join(os.path.dirname(__file__), "..", "models", "rf_model.joblib")
    if os.path.exists(p):
        try:
            return float(joblib.load(p).get("threshold", default))
        except Exception:
            return default
    return default


@app.route("/api/score")
def score():
    if "features" not in STATE:
        return jsonify({"error": "Train the model first."}), 400
    thr = _load_threshold()
    hi = min(thr * 2, 0.85)
    feats = STATE["features"].copy()
    imp = STATE.get("importances", [])
    feats = feats.sort_values("_score", ascending=False)
    rows = []
    for _, r in feats.head(40).iterrows():
        s = float(r["_score"])
        rows.append(
            {
                "payment_id": r["Payment_ID"],
                "customer_id": r["Customer_ID"],
                "amount": round(float(r["feat_amount"]), 2),
                "channel": r["Payment_Channel"],
                "merchant": r["Merchant_ID"],
                "score": round(s * 100, 1),
                "band": "High" if s >= hi else ("Medium" if s >= thr else "Low"),
                "reasons": explain_row(r, imp),
                "current_status": r.get("Manual_Review_Status", ""),
                "label": r.get("Fraud_Label", ""),
            }
        )
    band_counts = {
        "High": int((feats["_score"] >= hi).sum()),
        "Medium": int(((feats["_score"] >= thr) & (feats["_score"] < hi)).sum()),
        "Low": int((feats["_score"] < thr).sum()),
    }
    return jsonify({
        "queue": rows,
        "bands": band_counts,
        "thresholds": {"medium": round(thr, 3), "high": round(hi, 3)},
    })


# --------------------------------------------------------------------------- #
#  5.  Simulate a single payment
# --------------------------------------------------------------------------- #
@app.route("/api/simulate", methods=["POST"])
def simulate():
    import joblib

    path = os.path.join(os.path.dirname(__file__), "..", "models", "rf_model.joblib")
    if not os.path.exists(path):
        return jsonify({"error": "Train the model first."}), 400
    bundle = joblib.load(path)
    rf = bundle["model"]
    p = request.get_json(force=True)

    row = {c: 0 for c in FEATURE_COLS}
    amount = float(p.get("amount", 100))
    row["feat_log_amount"] = np.log1p(amount)
    row["feat_amount"] = amount
    row["feat_amount_z"] = (amount - 200) / 400
    row["feat_high_value"] = 1 if amount > 1000 else 0
    row["feat_hour"] = int(p.get("hour", 12))
    row["feat_is_night"] = 1 if (row["feat_hour"] < 6 or row["feat_hour"] >= 22) else 0
    row["feat_country_mismatch"] = 1 if p.get("country_mismatch") else 0
    row["feat_velocity_1h"] = float(p.get("velocity_1h", 1))
    row["feat_velocity_24h"] = float(p.get("velocity_24h", 5))
    row["feat_chargebacks"] = float(p.get("chargebacks", 0))
    row["feat_account_age"] = float(p.get("account_age", 365))
    row["feat_new_account"] = 1 if row["feat_account_age"] < 90 else 0
    row["feat_channel_risk"] = int(p.get("channel_risk", 1))
    row["feat_merchant_risk"] = int(p.get("merchant_risk", 1))
    row["feat_merchant_watchlist"] = 1 if p.get("watchlist") else 0

    X = pd.DataFrame([row])[FEATURE_COLS].astype(float)
    prob = float(rf.predict_proba(X)[:, 1][0])
    thr = float(bundle.get("threshold", 0.26))
    hi = min(thr * 2, 0.85)
    reasons = explain_row(pd.Series(row), STATE.get("importances", []))
    return jsonify(
        {
            "score": round(prob * 100, 1),
            "band": "High" if prob >= hi else ("Medium" if prob >= thr else "Low"),
            "decision": "Hold for analyst review" if prob >= hi else (
                "Step-up authentication" if prob >= thr else "Auto-approve"
            ),
            "thresholds": {"medium": round(thr, 3), "high": round(hi, 3)},
            "reasons": reasons,
        }
    )


# --------------------------------------------------------------------------- #
#  6.  Gemini Flash assistant
# --------------------------------------------------------------------------- #
def _gemini(prompt: str) -> str:
    if not GEMINI_KEY:
        return (
            "⚠️ Gemini is not configured. Set the GEMINI_API_KEY environment "
            "variable to enable the AI assistant. Everything else in Blue "
            "Wallet works without it."
        )
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={GEMINI_KEY}"
    )
    body = json.dumps(
        {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.4, "maxOutputTokens": 700},
        }
    ).encode()
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read())
        return data["candidates"][0]["content"]["parts"][0]["text"]
    except Exception as e:
        return f"Gemini request failed: {e}"


@app.route("/api/chat", methods=["POST"])
def chat():
    q = request.get_json(force=True).get("message", "").strip()
    if not q:
        return jsonify({"error": "Empty message."}), 400

    ctx = "No dataset has been uploaded yet."
    if "payments" in STATE:
        df = STATE["payments"]
        lab = build_label(df)
        ctx = (
            f"The analyst has loaded {len(df)} payments. "
            f"{int((lab==1).sum())} are confirmed fraud, {int((lab==0).sum())} "
            f"legitimate, {int(lab.isna().sum())} unresolved. "
            f"Median payment £{df['Amount_GBP'].median():.0f}."
        )
        if "importances" in STATE:
            top = ", ".join(i["feature"] for i in STATE["importances"][:5])
            ctx += f" Random Forest trained; top risk drivers: {top}."

    prompt = (
        "You are the Blue Wallet fraud assistant for a UK bank. Be concise, "
        "practical and explainable. You support — never replace — a human fraud "
        "analyst, and you must flag uncertainty. Context: " + ctx +
        "\n\nAnalyst question: " + q
    )
    return jsonify({"reply": _gemini(prompt)})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    print(f"Blue Wallet running on http://localhost:{port}")
    app.run(host="0.0.0.0", port=port, debug=False)
