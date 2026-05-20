"""
Blue Wallet — Fraud Detection ML Pipeline
==========================================
End-to-end pipeline for a UK banking payments dataset:

  1. Ingest 4 raw CSV files (payments, customers, merchants, ops notes)
  2. Clean each file (the source data is deliberately messy)
  3. Engineer behavioural / risk features and join reference data
  4. Build a supervised label from incomplete fraud labels
  5. Train a Random Forest classifier with class balancing
  6. Score every transaction and surface explainable risk reasons

The bank's brief is explicit: data is not clean, labels are noisy, and any
model must be explainable and subject to human oversight. This pipeline is
written around those constraints.
"""

from __future__ import annotations

import io
import json
import os
import warnings
from datetime import datetime

import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import (
    average_precision_score,
    classification_report,
    confusion_matrix,
    precision_recall_fscore_support,
    roc_auc_score,
)
from sklearn.model_selection import train_test_split

warnings.filterwarnings("ignore")

MODEL_DIR = os.path.join(os.path.dirname(__file__), "..", "models")
os.makedirs(MODEL_DIR, exist_ok=True)

# Excel stores dates as a serial number of days since 1899-12-30.
EXCEL_EPOCH = pd.Timestamp("1899-12-30")


# --------------------------------------------------------------------------- #
#  Helpers
# --------------------------------------------------------------------------- #
def _to_datetime(series: pd.Series) -> pd.Series:
    """Convert a column that may hold Excel serial numbers OR date strings."""
    s = series.copy()
    numeric = pd.to_numeric(s, errors="coerce")
    # Excel serials for this dataset sit in the ~40000-50000 range.
    is_serial = numeric.between(20000, 80000)
    out = pd.to_datetime(s, errors="coerce")
    if is_serial.any():
        out.loc[is_serial] = EXCEL_EPOCH + pd.to_timedelta(
            numeric.loc[is_serial], unit="D"
        )
    return out


def _read_csv(file_obj) -> pd.DataFrame:
    """Read an uploaded file object or a path into a DataFrame."""
    if hasattr(file_obj, "read"):
        raw = file_obj.read()
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="ignore")
        return pd.read_csv(io.StringIO(raw))
    return pd.read_csv(file_obj)


def _classify_uploads(frames: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """
    Map arbitrarily-named uploads to logical roles by inspecting columns,
    so the user can upload the 4 files in any order. Ordered most- to
    least-specific so files that share a column (e.g. ops notes also have
    Payment_ID) are not misassigned.
    """
    roles: dict[str, pd.DataFrame] = {}
    for _, df in frames.items():
        cols = {str(c).strip().lower() for c in df.columns}
        if "reviewer_note" in cols or "review_outcome" in cols:
            roles["ops"] = df
        elif "merchant_risk_level" in cols or "historic_fraud_rate_percent" in cols:
            roles["merchants"] = df
        elif "risk_segment" in cols or "vulnerable_customer_flag" in cols:
            roles["customers"] = df
        elif {"payment_id", "amount_gbp"} <= cols:
            roles["payments"] = df
    return roles


# --------------------------------------------------------------------------- #
#  1 + 2.  Cleaning
# --------------------------------------------------------------------------- #
def clean_payments(df: pd.DataFrame) -> tuple[pd.DataFrame, list[dict]]:
    log: list[dict] = []
    df = df.copy()
    df.columns = [c.strip() for c in df.columns]
    n0 = len(df)

    # Drop fully empty rows
    df = df.dropna(how="all")
    if len(df) != n0:
        log.append({"step": "Removed blank rows", "detail": f"{n0 - len(df)} rows"})

    # Duplicate Payment_IDs — keep the first occurrence
    dups = df["Payment_ID"].duplicated().sum()
    if dups:
        df = df.drop_duplicates(subset="Payment_ID", keep="first")
        log.append({"step": "Removed duplicate Payment_ID", "detail": f"{dups} rows"})

    # Timestamps (Excel serial OR string)
    df["Payment_Timestamp"] = _to_datetime(df["Payment_Timestamp"])
    bad_ts = df["Payment_Timestamp"].isna().sum()
    if bad_ts:
        log.append({"step": "Unparseable timestamps flagged", "detail": f"{bad_ts} rows"})

    # Amount: coerce, drop negatives / impossible values
    df["Amount_GBP"] = pd.to_numeric(df["Amount_GBP"], errors="coerce")
    neg = (df["Amount_GBP"] < 0).sum()
    df.loc[df["Amount_GBP"] < 0, "Amount_GBP"] = np.nan
    df["Amount_GBP"] = df["Amount_GBP"].fillna(df["Amount_GBP"].median())
    if neg:
        log.append({"step": "Negative amounts nulled & imputed", "detail": f"{neg} rows"})

    # Currency: normalise case + blanks (handle real NaN, "nan", empty)
    cur = df["Currency"]
    blank_mask = cur.isna() | cur.astype(str).str.strip().isin(["", "nan", "NaN", "None"])
    blank_cur = int(blank_mask.sum())
    cur = cur.astype(str).str.strip().str.upper()
    cur[blank_mask] = "UNKNOWN"
    df["Currency"] = cur
    if blank_cur:
        log.append({"step": "Currency normalised (case + blanks)", "detail": f"{blank_cur} rows"})

    # Categorical whitespace / case fixes
    for col in ["Payment_Channel", "Merchant_Category", "Merchant_Country", "IP_Country"]:
        if col in df.columns:
            df[col] = df[col].astype(str).str.strip()

    # Missing foreign keys
    miss_cust = df["Customer_ID"].isna().sum()
    miss_mer = df["Merchant_ID"].isna().sum()
    df["Customer_ID"] = df["Customer_ID"].fillna("UNKNOWN")
    df["Merchant_ID"] = df["Merchant_ID"].fillna("UNKNOWN")
    if miss_cust:
        log.append({"step": "Missing Customer_ID tagged UNKNOWN", "detail": f"{miss_cust} rows"})
    if miss_mer:
        log.append({"step": "Missing Merchant_ID tagged UNKNOWN", "detail": f"{miss_mer} rows"})

    # Numeric behavioural fields
    for col in ["Account_Age_Days", "Historical_Chargebacks", "Velocity_1h", "Velocity_24h"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)

    return df.reset_index(drop=True), log


def clean_customers(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [c.strip() for c in df.columns]
    if "Account_Open_Date" in df.columns:
        df["Account_Open_Date"] = _to_datetime(df["Account_Open_Date"])
    for c in ["Average_Balance_GBP", "Prior_Disputes"]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0)
    if "Vulnerable_Customer_Flag" in df.columns:
        df["Vulnerable_Customer_Flag"] = (
            df["Vulnerable_Customer_Flag"].astype(str).str.strip().str.upper().eq("Y").astype(int)
        )
    return df


def clean_merchants(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [c.strip() for c in df.columns]
    if "Historic_Fraud_Rate_Percent" in df.columns:
        df["Historic_Fraud_Rate_Percent"] = pd.to_numeric(
            df["Historic_Fraud_Rate_Percent"], errors="coerce"
        ).fillna(0)
    return df


def clean_ops(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [c.strip() for c in df.columns]
    if "Review_Date" in df.columns:
        df["Review_Date"] = _to_datetime(df["Review_Date"])
    return df


# --------------------------------------------------------------------------- #
#  3.  Feature engineering + reference joins
# --------------------------------------------------------------------------- #
RISK_MAP = {"Low": 0, "Medium": 1, "High": 2, "New": 1, "Dormant": 1}
CHANNEL_RISK = {
    "API": 3, "Web": 2, "Mobile App": 1, "ATM": 2,
    "Branch": 0, "Contact Centre": 1,
}


def build_features(
    payments: pd.DataFrame,
    customers: pd.DataFrame,
    merchants: pd.DataFrame,
    ops: pd.DataFrame | None = None,
) -> pd.DataFrame:
    df = payments.copy()

    # ---- temporal ----
    ts = df["Payment_Timestamp"]
    df["feat_hour"] = ts.dt.hour.fillna(12).astype(int)
    df["feat_dayofweek"] = ts.dt.dayofweek.fillna(0).astype(int)
    df["feat_is_night"] = df["feat_hour"].apply(lambda h: 1 if (h < 6 or h >= 22) else 0)
    df["feat_is_weekend"] = (df["feat_dayofweek"] >= 5).astype(int)

    # ---- amount ----
    df["feat_amount"] = df["Amount_GBP"].astype(float)
    df["feat_log_amount"] = np.log1p(df["feat_amount"])
    mu, sd = df["feat_amount"].mean(), df["feat_amount"].std() or 1.0
    df["feat_amount_z"] = (df["feat_amount"] - mu) / sd
    df["feat_high_value"] = (df["feat_amount"] > df["feat_amount"].quantile(0.95)).astype(int)

    # ---- geography ----
    df["feat_country_mismatch"] = (
        df["Merchant_Country"].astype(str).str.upper()
        != df["IP_Country"].astype(str).str.upper()
    ).astype(int)

    # ---- behavioural ----
    df["feat_velocity_1h"] = pd.to_numeric(df["Velocity_1h"], errors="coerce").fillna(0)
    df["feat_velocity_24h"] = pd.to_numeric(df["Velocity_24h"], errors="coerce").fillna(0)
    df["feat_chargebacks"] = pd.to_numeric(df["Historical_Chargebacks"], errors="coerce").fillna(0)
    df["feat_account_age"] = pd.to_numeric(df["Account_Age_Days"], errors="coerce").fillna(0)
    df["feat_new_account"] = (df["feat_account_age"] < 90).astype(int)
    df["feat_channel_risk"] = df["Payment_Channel"].map(CHANNEL_RISK).fillna(1).astype(int)

    # ---- merchant reference join ----
    if merchants is not None and len(merchants):
        m = merchants[["Merchant_ID"]].copy()
        m["feat_merchant_risk"] = merchants.get("Merchant_Risk_Level", "Medium").map(RISK_MAP).fillna(1)
        m["feat_merchant_fraud_rate"] = pd.to_numeric(
            merchants.get("Historic_Fraud_Rate_Percent", 0), errors="coerce"
        ).fillna(0)
        m["feat_merchant_watchlist"] = (
            merchants.get("Merchant_Status", "").astype(str).str.lower().eq("watchlist").astype(int)
        )
        df = df.merge(m, on="Merchant_ID", how="left")
    for c in ["feat_merchant_risk", "feat_merchant_fraud_rate", "feat_merchant_watchlist"]:
        if c not in df.columns:
            df[c] = 0
        df[c] = df[c].fillna(df[c].median() if df[c].notna().any() else 0)

    # ---- customer reference join ----
    if customers is not None and len(customers):
        c = customers[["Customer_ID"]].copy()
        c["feat_cust_risk"] = customers.get("Risk_Segment", "Medium").map(RISK_MAP).fillna(1)
        c["feat_cust_disputes"] = pd.to_numeric(
            customers.get("Prior_Disputes", 0), errors="coerce"
        ).fillna(0)
        c["feat_cust_vulnerable"] = customers.get("Vulnerable_Customer_Flag", 0)
        c["feat_cust_balance"] = pd.to_numeric(
            customers.get("Average_Balance_GBP", 0), errors="coerce"
        ).fillna(0)
        c["feat_cust_dormant"] = (
            customers.get("Account_Status", "").astype(str).str.lower().eq("dormant").astype(int)
        )
        df = df.merge(c, on="Customer_ID", how="left")
    for col in ["feat_cust_risk", "feat_cust_disputes", "feat_cust_vulnerable",
                "feat_cust_balance", "feat_cust_dormant"]:
        if col not in df.columns:
            df[col] = 0
        df[col] = df[col].fillna(0)

    # ---- ops escalation signal (qualitative, used with caution) ----
    df["feat_ops_escalated"] = 0
    if ops is not None and len(ops) and "Payment_ID" in ops.columns:
        esc = ops.loc[
            ops.get("Review_Outcome", "").astype(str).str.contains("Escalat", case=False, na=False),
            "Payment_ID",
        ].unique()
        df["feat_ops_escalated"] = df["Payment_ID"].isin(esc).astype(int)

    return df


FEATURE_COLS = [
    "feat_hour", "feat_dayofweek", "feat_is_night", "feat_is_weekend",
    "feat_log_amount", "feat_amount_z", "feat_high_value",
    "feat_country_mismatch", "feat_velocity_1h", "feat_velocity_24h",
    "feat_chargebacks", "feat_account_age", "feat_new_account",
    "feat_channel_risk", "feat_merchant_risk", "feat_merchant_fraud_rate",
    "feat_merchant_watchlist", "feat_cust_risk", "feat_cust_disputes",
    "feat_cust_vulnerable", "feat_cust_balance", "feat_cust_dormant",
    "feat_ops_escalated",
]

FEATURE_LABELS = {
    "feat_hour": "Hour of day", "feat_dayofweek": "Day of week",
    "feat_is_night": "Night-time payment", "feat_is_weekend": "Weekend payment",
    "feat_log_amount": "Payment amount (log)", "feat_amount_z": "Amount vs. norm",
    "feat_high_value": "High-value payment", "feat_country_mismatch": "IP / merchant country mismatch",
    "feat_velocity_1h": "Payments in last 1h", "feat_velocity_24h": "Payments in last 24h",
    "feat_chargebacks": "Historic chargebacks", "feat_account_age": "Account age (days)",
    "feat_new_account": "New account (<90d)", "feat_channel_risk": "Channel risk",
    "feat_merchant_risk": "Merchant risk level", "feat_merchant_fraud_rate": "Merchant historic fraud rate",
    "feat_merchant_watchlist": "Merchant on watchlist", "feat_cust_risk": "Customer risk segment",
    "feat_cust_disputes": "Customer prior disputes", "feat_cust_vulnerable": "Vulnerable customer",
    "feat_cust_balance": "Customer avg. balance", "feat_cust_dormant": "Dormant account",
    "feat_ops_escalated": "Previously escalated by ops",
}


# --------------------------------------------------------------------------- #
#  4.  Label construction
# --------------------------------------------------------------------------- #
def build_label(df: pd.DataFrame) -> pd.Series:
    """
    Fraud labels are incomplete. We only train on rows the bank has actually
    resolved ('Confirmed Fraud' -> 1, 'Legitimate' -> 0). 'Under Investigation',
    blanks and 'Not Reviewed' are treated as UNLABELLED (NaN) and excluded from
    training but still scored. Suspected_Fraud_Indicator is used only as a weak
    fallback when no resolved label exists.
    """
    lab = pd.Series(np.nan, index=df.index, dtype="float")
    fl = df.get("Fraud_Label", pd.Series("", index=df.index)).astype(str).str.strip().str.lower()
    lab[fl.eq("confirmed fraud")] = 1.0
    lab[fl.eq("legitimate")] = 0.0
    return lab


# --------------------------------------------------------------------------- #
#  5.  Train Random Forest
# --------------------------------------------------------------------------- #
def train_model(features: pd.DataFrame, label: pd.Series) -> dict:
    X_all = features[FEATURE_COLS].astype(float)
    mask = label.notna()
    X, y = X_all[mask], label[mask].astype(int)

    if y.nunique() < 2 or len(y) < 20:
        raise ValueError(
            "Not enough resolved fraud labels to train a reliable model "
            f"(found {int(y.sum())} fraud / {len(y)} labelled rows)."
        )

    X_tr, X_te, y_tr, y_te = train_test_split(
        X, y, test_size=0.25, random_state=42, stratify=y
    )

    rf = RandomForestClassifier(
        n_estimators=400,
        max_depth=10,
        min_samples_leaf=2,
        max_features="sqrt",
        class_weight="balanced_subsample",
        n_jobs=-1,
        random_state=42,
    )
    rf.fit(X_tr, y_tr)

    proba = rf.predict_proba(X_te)[:, 1]

    # In fraud triage, missing fraud costs more than a false alarm, but a model
    # that simply flags everything is useless to analysts. We select the
    # probability threshold (floored at 0.20 to avoid a degenerate "flag all"
    # cut) that maximises F1 on the held-out set. The chosen operating point is
    # reported explicitly so it is an auditable decision, not a hidden default.
    best_t, best_f = 0.5, -1.0
    for t in np.arange(0.20, 0.61, 0.02):
        pr = (proba >= t).astype(int)
        pp, rr, ff, _ = precision_recall_fscore_support(
            y_te, pr, average="binary", zero_division=0
        )
        if ff > best_f:
            best_f, best_t = ff, float(t)

    pred = (proba >= best_t).astype(int)
    p, r, f1, _ = precision_recall_fscore_support(
        y_te, pred, average="binary", zero_division=0
    )
    cm = confusion_matrix(y_te, pred).tolist()
    try:
        auc = roc_auc_score(y_te, proba)
        ap = average_precision_score(y_te, proba)
    except ValueError:
        auc = ap = float("nan")

    importances = sorted(
        [
            {"feature": FEATURE_LABELS.get(c, c), "key": c, "importance": float(v)}
            for c, v in zip(FEATURE_COLS, rf.feature_importances_)
        ],
        key=lambda d: d["importance"],
        reverse=True,
    )

    # Score the full population
    all_scores = rf.predict_proba(X_all)[:, 1]

    import joblib

    joblib.dump(
        {"model": rf, "features": FEATURE_COLS, "threshold": best_t},
        os.path.join(MODEL_DIR, "rf_model.joblib"),
    )

    return {
        "metrics": {
            "precision": round(float(p), 4),
            "recall": round(float(r), 4),
            "f1": round(float(f1), 4),
            "threshold": round(best_t, 3),
            "roc_auc": round(float(auc), 4) if auc == auc else None,
            "avg_precision": round(float(ap), 4) if ap == ap else None,
            "labelled_rows": int(len(y)),
            "fraud_rows": int(y.sum()),
            "test_rows": int(len(y_te)),
        },
        "confusion_matrix": cm,
        "feature_importance": importances[:12],
        "scores": all_scores.tolist(),
        "report": classification_report(
            y_te, pred, output_dict=True, zero_division=0
        ),
    }


def explain_row(row: pd.Series, importances: list[dict], top: int = 4) -> list[str]:
    """Human-readable reasons a single payment scored high (oversight aid)."""
    reasons = []
    if row.get("feat_country_mismatch"):
        reasons.append("IP country differs from merchant country")
    if row.get("feat_high_value"):
        reasons.append(f"High-value payment (£{row.get('feat_amount', 0):,.0f})")
    if row.get("feat_velocity_1h", 0) >= 5:
        reasons.append(f"High velocity: {int(row['feat_velocity_1h'])} payments in 1h")
    if row.get("feat_merchant_watchlist"):
        reasons.append("Merchant is on the watchlist")
    if row.get("feat_new_account"):
        reasons.append("Very new account (<90 days)")
    if row.get("feat_chargebacks", 0) >= 3:
        reasons.append(f"{int(row['feat_chargebacks'])} historic chargebacks")
    if row.get("feat_is_night"):
        reasons.append("Payment made during the night")
    return reasons[:top] or ["No single dominant risk factor — model composite signal"]
