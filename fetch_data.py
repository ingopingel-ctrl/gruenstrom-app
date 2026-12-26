#!/usr/bin/env python3
"""
Hourly Data Updater for the Grünstrom Monitor iPhone PWA.
Uses Python standard library only: fetches Fraunhofer ISE 15-minute renewable share
(/ren_share_forecast), Strom-Ampel (/signal with postal_code), EPEX Spot prices
(/price and /v2/price_next_day) from Energy-Charts API, and Corrently GrünstromIndex
(/v2.0/gsi/prediction) and writes data/latest.json.
"""

import os
import json
import time
import sqlite3
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

API_BASE = "https://api.energy-charts.info"
CORRENTLY_API_BASE = "https://api.corrently.io/v2.0/gsi/prediction"
CORRENTLY_TOKEN = os.getenv("CORRENTLY_TOKEN", "").strip()
COUNTRY = os.getenv("COUNTRY", "de")
POSTAL_CODE = os.getenv("POSTAL_CODE", "20253")
BIDDING_ZONE = os.getenv("BIDDING_ZONE", "DE-LU")
OUTPUT_PATH = os.getenv("OUTPUT_PATH", "data/latest.json")
DB_PATH = os.getenv("DB_PATH", "data/gruenstrom.db").strip()
DB_SNAPSHOT_HOUR = int(os.getenv("DB_SNAPSHOT_HOUR", "23"))
FORCE_DB_SAVE = os.getenv("FORCE_DB_SAVE", "").strip().lower() in ("1", "true", "yes")
BERLIN_TZ = ZoneInfo("Europe/Berlin")

GERMAN_WEEKDAYS = [
    "Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"
]
GERMAN_WEEKDAYS_SHORT = ["Mo.", "Di.", "Mi.", "Do.", "Fr.", "Sa.", "So."]
GERMAN_MONTHS = [
    "", "Januar", "Februar", "März", "April", "Mai", "Juni",
    "Juli", "August", "September", "Oktober", "November", "Dezember"
]


def _format_german_date(d) -> str:
    return f"{GERMAN_WEEKDAYS[d.weekday()]}, {d.day}. {GERMAN_MONTHS[d.month]} {d.year}"


def _format_german_short(d) -> str:
    return f"{GERMAN_WEEKDAYS_SHORT[d.weekday()]} {d.day:02d}.{d.month:02d}."


def _fetch_json(url: str, headers: dict, retries: int = 2) -> dict:
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as err:
            last_err = err
            if attempt + 1 < retries:
                time.sleep(2)
    raise last_err


def _fetch_all_sources(country: str, postal_code: str, bzn: str) -> tuple[dict, dict, dict, bool]:
    headers = {"User-Agent": "Gruenstrom-PWA-Updater/1.0"}
    pc = (postal_code or "").strip()
    postal_code_applied = False

    # 1. Strom-Ampel (/signal)
    sig_raw = None
    if pc:
        try:
            cand = _fetch_json(f"{API_BASE}/signal?country={country}&postal_code={pc}", headers)
            if cand.get("unix_seconds") and cand.get("signal"):
                sig_raw = cand
                postal_code_applied = True
        except Exception as e:
            print(f"[Warn] /signal mit PLZ {pc} fehlgeschlagen ({e}), Fallback auf country={country}...")

    if sig_raw is None:
        try:
            sig_raw = _fetch_json(f"{API_BASE}/signal?country={country}", headers)
        except Exception as e:
            print(f"[Warn] /signal nicht abrufbar ({e}).")

    sig_by_slot = {}
    if sig_raw:
        sig_ts = sig_raw.get("unix_seconds", [])
        sig_shares = sig_raw.get("share", [])
        sig_vals = sig_raw.get("signal", [])
        for idx, ts in enumerate(sig_ts):
            if ts is None:
                continue
            dt = datetime.fromtimestamp(int(ts), tz=BERLIN_TZ)
            key = (dt.date(), dt.hour, dt.minute // 15)
            share_val = float(sig_shares[idx]) if idx < len(sig_shares) and sig_shares[idx] is not None else None
            sig_val = int(sig_vals[idx]) if idx < len(sig_vals) and sig_vals[idx] is not None else None
            if share_val is not None or sig_val is not None:
                sig_by_slot[key] = (share_val, sig_val)

    # 2. Renewable share forecast (/ren_share_forecast)
    fc_by_slot = {}
    try:
        fc_raw = _fetch_json(f"{API_BASE}/ren_share_forecast?country={country}", headers)
        for ts, val in zip(fc_raw.get("unix_seconds", []), fc_raw.get("ren_share", [])):
            if ts is None or val is None:
                continue
            dt = datetime.fromtimestamp(int(ts), tz=BERLIN_TZ)
            fc_by_slot[(dt.date(), dt.hour, dt.minute // 15)] = float(val)
    except Exception as e:
        print(f"[Warn] /ren_share_forecast nicht abrufbar ({e}).")

    # 3. EPEX Day-Ahead spot prices (/price + /v2/price_next_day)
    price_by_slot = {}
    try:
        p1_raw = _fetch_json(f"{API_BASE}/price?bzn={bzn}", headers)
        for ts, p in zip(p1_raw.get("unix_seconds", []), p1_raw.get("price", [])):
            if ts is None or p is None:
                continue
            dt = datetime.fromtimestamp(int(ts), tz=BERLIN_TZ)
            price_by_slot[(dt.date(), dt.hour, dt.minute // 15)] = round(float(p) / 10.0, 2)
    except Exception as e:
        print(f"[Warn] /price ({bzn}) nicht abrufbar ({e}).")

    try:
        p2_raw = _fetch_json(f"{API_BASE}/v2/price_next_day?bzn={bzn}", headers)
        for item in p2_raw.get("data", []):
            ts_str = item.get("timestamp")
            p_val = item.get("values", {}).get("day_ahead_price")
            if not ts_str or p_val is None:
                continue
            dt = datetime.fromisoformat(ts_str).astimezone(BERLIN_TZ)
            price_by_slot[(dt.date(), dt.hour, dt.minute // 15)] = round(float(p_val) / 10.0, 2)
    except Exception as e:
        print(f"[Info] /v2/price_next_day ({bzn}) noch nicht verfügbar ({e}).")

    return sig_by_slot, fc_by_slot, price_by_slot, postal_code_applied


def _build_day_payload(target_date, sig_by_slot: dict, fc_by_slot: dict, price_by_slot: dict) -> dict:
    sig_has_q = any(k[0] == target_date and k[2] > 0 for k in sig_by_slot)
    fc_has_q = any(k[0] == target_date and k[2] > 0 for k in fc_by_slot)
    p_has_q = any(k[0] == target_date and k[2] > 0 for k in price_by_slot)

    slots = []
    valid_green = 0
    valid_prices = 0

    for idx in range(96):
        hour = idx // 4
        quarter = idx % 4

        sig_pair = sig_by_slot.get((target_date, hour, quarter))
        if sig_pair is None and not sig_has_q:
            sig_pair = sig_by_slot.get((target_date, hour, 0))

        fc_val = fc_by_slot.get((target_date, hour, quarter))
        if fc_val is None and not fc_has_q:
            fc_val = fc_by_slot.get((target_date, hour, 0))

        p_val = price_by_slot.get((target_date, hour, quarter))
        if p_val is None and not p_has_q:
            p_val = price_by_slot.get((target_date, hour, 0))

        sig_share = sig_pair[0] if sig_pair else None
        sig_num = sig_pair[1] if sig_pair else None
        raw_ren = sig_share if sig_share is not None else fc_val
        ren_share = round(raw_ren, 1) if raw_ren is not None else None

        if ren_share is not None:
            valid_green += 1
        if p_val is not None:
            valid_prices += 1

        slots.append([ren_share, sig_num, p_val])

    return {
        "iso_date": target_date.isoformat(),
        "label": _format_german_date(target_date),
        "short_label": _format_german_short(target_date),
        "has_green": valid_green >= 16,
        "has_prices": valid_prices >= 16,
        "slots": slots,
    }


def _round_int(val):
    return int(round(float(val))) if val is not None else None


def _load_existing_payload(output_path: str) -> dict | None:
    if not output_path or not os.path.exists(output_path):
        return None
    try:
        with open(output_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _extract_cached_corrently(prev: dict | None) -> dict | None:
    if not prev:
        return None
    cor = prev.get("corrently")
    if isinstance(cor, dict) and cor.get("has_data") and cor.get("slots"):
        cor_copy = dict(cor)
        cor_copy["stale"] = True
        return cor_copy
    return None


def _fetch_corrently_gsi(postal_code: str, now_berlin: datetime, prev_payload: dict | None) -> dict:
    """Fetch 100h hourly Corrently GrünstromIndex prediction for a German postal code."""
    pc = (postal_code or "20253").strip() or "20253"
    params = {"zip": pc}
    if CORRENTLY_TOKEN:
        params["token"] = CORRENTLY_TOKEN
    url = f"{CORRENTLY_API_BASE}?{urllib.parse.urlencode(params)}"
    headers = {"User-Agent": "Gruenstrom-PWA-Updater/1.0"}

    try:
        raw = _fetch_json(url, headers)
        forecast = raw.get("forecast")
        if not isinstance(forecast, list) or not forecast:
            err_msg = raw.get("err") or "Keine Prognosedaten"
            raise ValueError(err_msg)

        by_epoch = {}
        for item in forecast:
            ep = item.get("epochtime")
            gsi = item.get("gsi")
            if ep is None or gsi is None:
                continue
            ep_int = int(ep)
            by_epoch[ep_int] = [
                ep_int,
                round(float(gsi), 1),
                _round_int(item.get("eevalue")),
                _round_int(item.get("ewind")),
                _round_int(item.get("esolar")),
                _round_int(item.get("co2_g_standard")),
                _round_int(item.get("co2_g_oekostrom")),
            ]

        slots = [by_epoch[k] for k in sorted(by_epoch)]
        if not slots:
            raise ValueError("Leere Corrently-Slotliste")

        loc = raw.get("location") or {}
        return {
            "has_data": True,
            "stale": False,
            "zip": str(loc.get("zip") or pc),
            "city": str(loc.get("city") or ""),
            "fetched_at_iso": now_berlin.isoformat(timespec="seconds"),
            "fetched_at_label": now_berlin.strftime("%d.%m.%Y, %H:%M Uhr"),
            "slots": slots,
        }
    except Exception as e:
        print(f"[Warn] Corrently GSI (PLZ {pc}) fehlgeschlagen ({e}).")
        cached = _extract_cached_corrently(prev_payload)
        if cached:
            print("[Info] Verwende letzten zwischengespeicherten Corrently-Stand.")
            return cached
        return {
            "has_data": False,
            "stale": False,
            "zip": pc,
            "city": "",
            "fetched_at_iso": None,
            "fetched_at_label": None,
            "slots": [],
        }


def _signal_label(sig) -> str | None:
    return {-1: "Engpass", 0: "Rot", 1: "Gelb", 2: "Grün"}.get(sig)


def _save_day_to_sqlite(db_path: str, day_payload: dict, postal_code: str, saved_at_iso: str) -> int:
    """Persist the 96 quarter-hour Energy-Charts values of one day into SQLite."""
    db_dir = os.path.dirname(db_path)
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)

    iso_date = day_payload["iso_date"]
    target_date = datetime.fromisoformat(iso_date).date()
    slots = day_payload.get("slots", [])

    rows = []
    ren_vals = []
    price_vals = []
    counts = {2: 0, 1: 0, 0: 0, -1: 0}

    for idx, entry in enumerate(slots):
        h = idx // 4
        m = (idx % 4) * 15
        ren_share, sig_num, price_ct = entry[0], entry[1], entry[2]
        slot_dt = datetime(target_date.year, target_date.month, target_date.day, h, m, tzinfo=BERLIN_TZ)
        rows.append((
            iso_date,
            idx,
            f"{h:02d}:{m:02d}",
            slot_dt.isoformat(timespec="seconds"),
            ren_share,
            sig_num,
            _signal_label(sig_num),
            price_ct,
            postal_code,
            saved_at_iso,
        ))
        if ren_share is not None:
            ren_vals.append(float(ren_share))
        if price_ct is not None:
            price_vals.append(float(price_ct))
        if sig_num in counts:
            counts[sig_num] += 1

    avg_ren = round(sum(ren_vals) / len(ren_vals), 2) if ren_vals else None
    min_ren = min(ren_vals) if ren_vals else None
    max_ren = max(ren_vals) if ren_vals else None
    avg_price = round(sum(price_vals) / len(price_vals), 2) if price_vals else None
    min_price = min(price_vals) if price_vals else None
    max_price = max(price_vals) if price_vals else None

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode=DELETE;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ampel_slots (
                iso_date TEXT NOT NULL,
                slot_idx INTEGER NOT NULL,
                time_local TEXT NOT NULL,
                timestamp_iso TEXT NOT NULL,
                ren_share REAL,
                signal INTEGER,
                signal_label TEXT,
                price_ct REAL,
                postal_code TEXT,
                saved_at_iso TEXT NOT NULL,
                PRIMARY KEY (iso_date, slot_idx)
            );
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ampel_date ON ampel_slots (iso_date);")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_summary (
                iso_date TEXT PRIMARY KEY,
                postal_code TEXT,
                slots_count INTEGER NOT NULL,
                avg_ren_share REAL,
                min_ren_share REAL,
                max_ren_share REAL,
                green_slots INTEGER NOT NULL,
                yellow_slots INTEGER NOT NULL,
                red_slots INTEGER NOT NULL,
                congestion_slots INTEGER NOT NULL,
                avg_price_ct REAL,
                min_price_ct REAL,
                max_price_ct REAL,
                saved_at_iso TEXT NOT NULL
            );
            """
        )
        conn.executemany(
            """
            INSERT INTO ampel_slots (
                iso_date, slot_idx, time_local, timestamp_iso,
                ren_share, signal, signal_label, price_ct, postal_code, saved_at_iso
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(iso_date, slot_idx) DO UPDATE SET
                time_local = excluded.time_local,
                timestamp_iso = excluded.timestamp_iso,
                ren_share = excluded.ren_share,
                signal = excluded.signal,
                signal_label = excluded.signal_label,
                price_ct = excluded.price_ct,
                postal_code = excluded.postal_code,
                saved_at_iso = excluded.saved_at_iso
            """,
            rows,
        )
        conn.execute(
            """
            INSERT INTO daily_summary (
                iso_date, postal_code, slots_count,
                avg_ren_share, min_ren_share, max_ren_share,
                green_slots, yellow_slots, red_slots, congestion_slots,
                avg_price_ct, min_price_ct, max_price_ct, saved_at_iso
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(iso_date) DO UPDATE SET
                postal_code = excluded.postal_code,
                slots_count = excluded.slots_count,
                avg_ren_share = excluded.avg_ren_share,
                min_ren_share = excluded.min_ren_share,
                max_ren_share = excluded.max_ren_share,
                green_slots = excluded.green_slots,
                yellow_slots = excluded.yellow_slots,
                red_slots = excluded.red_slots,
                congestion_slots = excluded.congestion_slots,
                avg_price_ct = excluded.avg_price_ct,
                min_price_ct = excluded.min_price_ct,
                max_price_ct = excluded.max_price_ct,
                saved_at_iso = excluded.saved_at_iso
            """,
            (
                iso_date,
                postal_code,
                len(rows),
                avg_ren,
                min_ren,
                max_ren,
                counts[2],
                counts[1],
                counts[0],
                counts[-1],
                avg_price,
                min_price,
                max_price,
                saved_at_iso,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    return len(ren_vals)


def _write_payload(output_path: str, payload: dict) -> None:
    out_dir = os.path.dirname(output_path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))


def main():
    now_berlin = datetime.now(BERLIN_TZ)
    today_date = now_berlin.date()
    tomorrow_date = today_date + timedelta(days=1)
    prev_payload = _load_existing_payload(OUTPUT_PATH)

    print(f"[{now_berlin.strftime('%Y-%m-%d %H:%M:%S %Z')}] Fetching Energy-Charts data...")
    sig_by_slot, fc_by_slot, price_by_slot, pc_applied = _fetch_all_sources(COUNTRY, POSTAL_CODE, BIDDING_ZONE)

    print(f"[{now_berlin.strftime('%Y-%m-%d %H:%M:%S %Z')}] Fetching Corrently GSI data (PLZ {POSTAL_CODE})...")
    corrently_payload = _fetch_corrently_gsi(POSTAL_CODE, now_berlin, prev_payload)

    today_payload = _build_day_payload(today_date, sig_by_slot, fc_by_slot, price_by_slot)
    tomorrow_payload = _build_day_payload(tomorrow_date, sig_by_slot, fc_by_slot, price_by_slot)

    if not today_payload["has_green"]:
        has_valid_prev = (
            prev_payload is not None
            and isinstance(prev_payload.get("today"), dict)
            and prev_payload["today"].get("has_green")
        )
        if not has_valid_prev:
            raise RuntimeError(
                f"Keine ausreichenden Ökostrom-Daten für {today_date} verfügbar — und kein vorheriger Stand in {OUTPUT_PATH}."
            )

        fallback_payload = {
            "schema_version": prev_payload.get("schema_version", 1),
            "energy_charts_stale": True,
            "updated_at_iso": prev_payload.get("updated_at_iso"),
            "updated_at_label": prev_payload.get("updated_at_label"),
            "updated_time_short": prev_payload.get("updated_time_short"),
            "postal_code": prev_payload.get("postal_code", ""),
            "postal_code_applied": prev_payload.get("postal_code_applied", False),
            "bidding_zone": prev_payload.get("bidding_zone", BIDDING_ZONE),
            "today": prev_payload["today"],
            "tomorrow": prev_payload.get("tomorrow", tomorrow_payload),
            "corrently": corrently_payload,
        }
        _write_payload(OUTPUT_PATH, fallback_payload)
        print(
            f"[Warn] Energy-Charts derzeit nicht verfügbar für {today_date} — "
            f"behalte letzten Stand ({prev_payload.get('updated_at_label')}), "
            f"corrently={corrently_payload['has_data']} (slots={len(corrently_payload['slots'])}). "
            f"SQLite-Snapshot übersprungen."
        )
        return

    payload = {
        "schema_version": 1,
        "energy_charts_stale": False,
        "updated_at_iso": now_berlin.isoformat(timespec="seconds"),
        "updated_at_label": now_berlin.strftime("%d.%m.%Y, %H:%M Uhr"),
        "updated_time_short": now_berlin.strftime("%H:%M"),
        "postal_code": POSTAL_CODE if pc_applied else "",
        "postal_code_applied": pc_applied,
        "bidding_zone": BIDDING_ZONE,
        "today": today_payload,
        "tomorrow": tomorrow_payload,
        "corrently": corrently_payload,
    }

    _write_payload(OUTPUT_PATH, payload)

    print(
        f"[Success] Wrote {OUTPUT_PATH} | today={today_payload['iso_date']} "
        f"(green={today_payload['has_green']}, price={today_payload['has_prices']}) | "
        f"tomorrow={tomorrow_payload['iso_date']} "
        f"(green={tomorrow_payload['has_green']}, price={tomorrow_payload['has_prices']}) | "
        f"corrently={corrently_payload['has_data']} (slots={len(corrently_payload['slots'])})"
    )

    if DB_PATH:
        db_missing = not os.path.exists(DB_PATH)
        if db_missing or now_berlin.hour == DB_SNAPSHOT_HOUR or FORCE_DB_SAVE:
            saved_n = _save_day_to_sqlite(
                DB_PATH,
                today_payload,
                POSTAL_CODE if pc_applied else "",
                payload["updated_at_iso"],
            )
            reason = "initial" if db_missing else ("forced" if FORCE_DB_SAVE else f"{DB_SNAPSHOT_HOUR}:xx-Snapshot")
            print(f"[DB] Saved {today_payload['iso_date']} ({saved_n}/96 Slots, {reason}) -> {DB_PATH}")
        else:
            print(f"[DB] Übersprungen (tägliche Speicherung erfolgt um {DB_SNAPSHOT_HOUR:02d}:19 Uhr).")


if __name__ == "__main__":
    main()
