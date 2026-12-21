from __future__ import annotations

from pathlib import Path

import pandas as pd
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.preprocessing import LabelEncoder
import joblib

from db.database import fetch_all, upsert_date_booking_prediction

MODEL_PATH = Path("db/booking_model.pkl")
MODEL_VERSION = "gbc_v1"

FEATURE_COLS = [
    "pct_blocked", "num_snapshots", "recent_booked_30d",
    "nightly_price", "room_type", "bedrooms",
    "review_count", "review_score", "superhost", "reviews_per_day",
    "day_of_week", "month", "is_weekend",
]


def _build_features(city: str) -> pd.DataFrame:
    # 1. Calendar snapshot stats per (listing_id, date)
    snap_rows = fetch_all(
        """
        SELECT cs.listing_id, cs.date,
               SUM(CASE WHEN cs.status = 'blocked' THEN 1 ELSE 0 END)::float / COUNT(*) AS pct_blocked,
               COUNT(*) AS num_snapshots
        FROM calendar_snapshots cs
        JOIN listings l ON l.id = cs.listing_id
        WHERE l.city = %s
        GROUP BY cs.listing_id, cs.date
        """,
        (city,),
    )
    if not snap_rows:
        return pd.DataFrame()
    df = pd.DataFrame([dict(r) for r in snap_rows])

    # 2. Label: is_booked = 1 if a 'booked' event exists for (listing_id, date)
    event_rows = fetch_all(
        """
        SELECT be.listing_id, be.date
        FROM booking_events be
        JOIN listings l ON l.id = be.listing_id
        WHERE l.city = %s AND be.event_type = 'booked'
        GROUP BY be.listing_id, be.date
        """,
        (city,),
    )
    if event_rows:
        event_df = pd.DataFrame([dict(r) for r in event_rows])
        event_df["is_booked"] = 1
        df = df.merge(event_df, on=["listing_id", "date"], how="left")
    else:
        df["is_booked"] = 0
    df["is_booked"] = df["is_booked"].fillna(0).astype(int)

    # 3. recent_booked_30d: booked events in 30 days prior to each date (per listing)
    all_event_rows = fetch_all(
        """
        SELECT be.listing_id, be.date AS event_date
        FROM booking_events be
        JOIN listings l ON l.id = be.listing_id
        WHERE l.city = %s AND be.event_type = 'booked'
        """,
        (city,),
    )
    if all_event_rows:
        ev = pd.DataFrame([dict(r) for r in all_event_rows])
        ev["event_date"] = pd.to_datetime(ev["event_date"])
        merged = df[["listing_id", "date"]].copy()
        merged["target_date"] = pd.to_datetime(merged["date"])
        merged = merged.merge(ev, on="listing_id")
        delta = merged["target_date"] - merged["event_date"]
        in_window = (delta > pd.Timedelta(0)) & (delta <= pd.Timedelta(days=30))
        counts = (
            merged[in_window]
            .groupby(["listing_id", "date"])
            .size()
            .reset_index(name="recent_booked_30d")
        )
        df = df.merge(counts, on=["listing_id", "date"], how="left")
    else:
        df["recent_booked_30d"] = 0
    df["recent_booked_30d"] = df["recent_booked_30d"].fillna(0).astype(int)

    # 4. Listing features
    listing_rows = fetch_all(
        """
        SELECT l.id AS listing_id, l.nightly_price, l.room_type, l.bedrooms,
               l.neighbourhood, ld.review_count, ld.review_score, ld.superhost,
               ld.host_since
        FROM listings l
        LEFT JOIN listing_details ld ON ld.listing_id = l.id
        WHERE l.city = %s
        """,
        (city,),
    )
    listing_df = pd.DataFrame([dict(r) for r in listing_rows])
    listing_df["host_since"] = pd.to_datetime(listing_df["host_since"], errors="coerce")
    today = pd.Timestamp.now()
    days_active = (today - listing_df["host_since"]).dt.days.clip(lower=1)
    listing_df["reviews_per_day"] = listing_df["review_count"].fillna(0) / days_active
    listing_df = listing_df.drop(columns=["host_since", "neighbourhood"])
    df = df.merge(listing_df, on="listing_id", how="left")

    # 5. Temporal features
    dt = pd.to_datetime(df["date"])
    df["day_of_week"] = dt.dt.dayofweek
    df["month"] = dt.dt.month
    df["is_weekend"] = (df["day_of_week"] >= 5).astype(int)

    return df


def _encode_features(df: pd.DataFrame) -> pd.DataFrame:
    for col in ["room_type"]:
        if col in df.columns:
            le = LabelEncoder()
            df[col] = le.fit_transform(df[col].fillna("unknown").astype(str))
    return df


def train_booking_model():
    cities_rows = fetch_all("SELECT DISTINCT city FROM listings")
    cities = [r["city"] for r in cities_rows]

    all_dfs = []
    for city in cities:
        city_df = _build_features(city)
        if not city_df.empty:
            all_dfs.append(city_df)

    if not all_dfs:
        print("[booking_model] No data available for training.")
        return None

    df = pd.concat(all_dfs, ignore_index=True)
    df = df[df["num_snapshots"] >= 2]
    df = df.dropna(subset=FEATURE_COLS)

    if len(df) < 10:
        print(f"[booking_model] Insufficient labelled rows ({len(df)}) for training.")
        return None

    df = _encode_features(df)
    X = df[FEATURE_COLS].fillna(0)
    y = df["is_booked"]

    model = GradientBoostingClassifier(n_estimators=100, max_depth=4, random_state=42)
    model.fit(X, y)

    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump({"model": model, "feature_cols": FEATURE_COLS}, MODEL_PATH)
    print(f"[booking_model] Trained on {len(df)} rows, saved to {MODEL_PATH}")
    return model


def run_booking_predictions(city: str) -> int:
    if not MODEL_PATH.exists():
        print("[booking_model] No model found. Training now...")
        if train_booking_model() is None:
            return 0

    bundle = joblib.load(MODEL_PATH)
    model = bundle["model"]
    feature_cols = bundle["feature_cols"]

    df = _build_features(city)
    if df.empty:
        print(f"[booking_model] No calendar data for {city}.")
        return 0

    df = _encode_features(df)
    df_valid = df.dropna(subset=feature_cols).reset_index(drop=True)

    if df_valid.empty:
        print(f"[booking_model] No valid rows for {city}.")
        return 0

    X = df_valid[feature_cols].fillna(0)
    proba = model.predict_proba(X)[:, 1]

    count = 0
    for i, row in df_valid.iterrows():
        confidence = float(proba[i])
        upsert_date_booking_prediction(
            listing_id=row["listing_id"],
            date=row["date"],
            predicted_booked=1 if confidence >= 0.5 else 0,
            confidence_score=round(confidence, 4),
            model_version=MODEL_VERSION,
        )
        count += 1

    print(f"[booking_model] {count} predictions written for {city}")
    return count
