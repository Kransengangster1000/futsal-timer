#!/usr/bin/env python3
"""
Hämtar löpbandspass från Garmin Connect och sparar garmin_data.json
i exakt det format som index.html i futsal-timer förväntar sig.

Fungerar både i:
  - Pydroid 3 på mobilen (fyll i GITHUB_TOKEN nedan och tryck Play)
  - Lokalt på datorn (sätt ev. miljövariabeln GITHUB_TOKEN)
  - GitHub Actions (kör med --output garmin_data.json --no-upload)
"""

from __future__ import annotations

import argparse
import base64
import csv
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from garminconnect import Garmin

# --- GITHUB-INSTÄLLNINGAR ---
# I Pydroid 3: klistra in din Fine-grained token (börjar med github_pat_...) nedan.
# OBS: Ladda ALDRIG upp filen till GitHub med din riktiga token ifylld!
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "KLISTRA_IN_DIN_TOKEN_HÄR")
GITHUB_USER = os.environ.get("GITHUB_USER", "Kransengangster1000")
GITHUB_REPO = os.environ.get("GITHUB_REPO", "futsal-timer")
GITHUB_BRANCH = os.environ.get("GITHUB_BRANCH", "main")

# --- LOKALA SÖKVÄGAR ---
TOKEN_DIR = Path(os.environ.get("GARMIN_TOKEN_DIR", str(Path.home() / ".garmin_tokens")))
DOWNLOAD_DIR = Path("/storage/emulated/0/Download")
DEFAULT_OUT_DIR = DOWNLOAD_DIR if DOWNLOAD_DIR.exists() else Path(".")

SV_MANADER = {
    1: "Jan", 2: "Feb", 3: "Mar", 4: "Apr", 5: "Maj", 6: "Jun",
    7: "Jul", 8: "Aug", 9: "Sep", 10: "Okt", 11: "Nov", 12: "Dec",
}
SV_DAGAR = {0: "Mån", 1: "Tis", 2: "Ons", 3: "Tor", 4: "Fre", 5: "Lör", 6: "Sön"}


def formatera_tid(sekunder: float | None) -> str:
    sek = int(round(sekunder or 0))
    if sek >= 3600:
        h, rem = divmod(sek, 3600)
        m, s = divmod(rem, 60)
        return f"{h}:{m:02d}:{s:02d}"
    m, s = divmod(sek, 60)
    return f"{m:02d}:{s:02d}"


def formatera_takt(distans_m: float | None, sekunder: float | None) -> str:
    if not distans_m or distans_m <= 0 or not sekunder or sekunder <= 0:
        return ""
    sek_per_km = sekunder / (distans_m / 1000.0)
    m, s = divmod(int(round(sek_per_km)), 60)
    return f"{m:02d}:{s:02d}"


def bestam_typ(dur_s: float) -> str:
    mins = int(round((dur_s or 0) / 60.0))
    if 19 <= mins <= 27:
        return "Löpband"
    return f"Löpband {mins}m"


def rund_int(val: Any) -> int | str:
    if val is None or val == "":
        return ""
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return ""


def rund_float(val: Any, decimals: int = 1) -> float | str:
    if val is None or val == "":
        return ""
    try:
        return round(float(val), decimals)
    except (TypeError, ValueError):
        return ""


def logga_in() -> Garmin:
    """
    Loggar in mot Garmin Connect.
    Kompatibel med både nyare garminconnect (>= 0.3.0 utan garth)
    och äldre versioner (< 0.3.0 med garth).
    """
    TOKEN_DIR.mkdir(parents=True, exist_ok=True)

    # Om en base64-kodad garmin_tokens.json skickas via miljövariabel (GitHub Actions)
    tokens_b64 = os.environ.get("GARMIN_TOKENS_B64", "").strip()
    if tokens_b64:
        try:
            raw = base64.b64decode(tokens_b64)
            (TOKEN_DIR / "garmin_tokens.json").write_bytes(raw)
        except Exception as e:
            print(f"Varning: kunde inte avkoda GARMIN_TOKENS_B64 ({e})")

    # 1. Försök återanvända sparade tokens
    has_saved_tokens = any(TOKEN_DIR.iterdir())
    if has_saved_tokens:
        try:
            api = Garmin()
            api.login(str(TOKEN_DIR))
            print("Inloggad via sparad Garmin-token.")
            return api
        except Exception as e:
            print(f"Sparad token fungerade inte ({e}), loggar in med e-post/lösenord...")

    # 2. Logga in med miljövariabler eller interaktiv inmatning
    email = os.environ.get("GARMIN_EMAIL", "").strip()
    password = os.environ.get("GARMIN_PASSWORD", "").strip()
    if not email:
        email = input("Garmin e-post: ").strip()
    if not password:
        password = input("Garmin lösenord: ").strip()

    def prompt_mfa() -> str:
        return input("Garmin 2FA-kod (från mejl/SMS): ").strip()

    try:
        api = Garmin(email, password, prompt_mfa=prompt_mfa)
    except TypeError:
        api = Garmin(email, password)

    try:
        # garminconnect >= 0.3.0 sparar tokens direkt i tokenstore vid login(str(TOKEN_DIR))
        api.login(str(TOKEN_DIR))
    except Exception:
        # Fallback för äldre garminconnect (< 0.3.0)
        api.login()

    # Spara via garth om äldre version av garminconnect används
    if hasattr(api, "garth") and api.garth is not None:
        try:
            api.garth.dump(str(TOKEN_DIR))
        except Exception:
            pass

    print(f"Inloggad! Token sparad i {TOKEN_DIR}")
    return api


def extrahera_pulszoner(api: Garmin, akt: dict[str, Any], activity_id: int) -> dict[str, int]:
    zoner: dict[str, int] = {}
    for z in range(1, 6):
        val = akt.get(f"hrTimeInZone_{z}")
        if val is not None:
            zoner[f"Z{z}"] = int(round(float(val)))

    if zoner and sum(zoner.values()) > 0:
        for z in range(1, 6):
            zoner.setdefault(f"Z{z}", 0)
        return zoner

    # Fallback: hämta via separat API-anrop
    try:
        raw_zones = api.get_activity_hr_in_timezones(activity_id)
        if isinstance(raw_zones, list):
            res = {f"Z{z}": 0 for z in range(1, 6)}
            for entry in raw_zones:
                znum = entry.get("zoneNumber")
                secs = entry.get("secsInZone")
                if znum in (1, 2, 3, 4, 5) and secs is not None:
                    res[f"Z{znum}"] = int(round(float(secs)))
            if sum(res.values()) > 0:
                return res
    except Exception as e:
        print(f"  Kunde inte hämta pulszoner för {activity_id}: {e}")

    return {"Z1": 0, "Z2": 0, "Z3": 0, "Z4": 0, "Z5": 0}


def extrahera_splits(api: Garmin, activity_id: int) -> list[dict[str, Any]]:
    splits: list[dict[str, Any]] = []
    try:
        data = api.get_activity_splits(activity_id)
        laps = data.get("lapDTOs", []) if isinstance(data, dict) else []
        for idx, lap in enumerate(laps, start=1):
            dist_m = lap.get("distance") or 0.0
            dur_s = lap.get("duration") or 0.0
            splits.append({
                "Varv": idx,
                "Distans_km": round(dist_m / 1000.0, 2),
                "Tid": formatera_tid(dur_s),
                "Takt": formatera_takt(dist_m, dur_s),
                "Medelpuls": rund_int(lap.get("averageHR")),
                "Maxpuls": rund_int(lap.get("maxHR")),
            })
    except Exception as e:
        print(f"  Kunde inte hämta splits för {activity_id}: {e}")
    return splits


def extrahera_hr_serie(api: Garmin, activity_id: int, step_sec: int = 5) -> list[list[int]]:
    """
    Hämtar pulskurva (sekund -> bpm) nedsamplad till var 5:e sekund: [[sek, bpm], ...]
    så att index.html kan visa medel- och maxpuls per intervallblock.
    """
    try:
        details = api.get_activity_details(activity_id)
        if not isinstance(details, dict):
            return []
        descriptors = details.get("metricDescriptors") or []
        rows = details.get("activityDetailMetrics") or []
        if not descriptors or not rows:
            return []

        idx_map = {d.get("key"): d.get("metricsIndex") for d in descriptors if d.get("key") is not None}
        hr_idx = idx_map.get("directHeartRate")
        if hr_idx is None:
            return []

        time_key = None
        for candidate in ("sumElapsedDuration", "sumDuration", "directTimestamp"):
            if candidate in idx_map:
                time_key = candidate
                break
        if time_key is None:
            return []
        t_idx = idx_map[time_key]

        raw_points: list[tuple[float, int]] = []
        t0: float | None = None
        for row in rows:
            metrics = row.get("metrics") if isinstance(row, dict) else None
            if not metrics or hr_idx >= len(metrics) or t_idx >= len(metrics):
                continue
            hr_val = metrics[hr_idx]
            t_val = metrics[t_idx]
            if hr_val is None or t_val is None:
                continue
            hr_i = int(round(float(hr_val)))
            if hr_i <= 0:
                continue
            t_f = float(t_val)
            if time_key == "directTimestamp":
                # Millisekunder -> sekunder
                if t_f > 1e11:
                    t_f /= 1000.0
                if t0 is None:
                    t0 = t_f
                rel_s = max(0.0, t_f - t0)
            else:
                rel_s = max(0.0, t_f)
            raw_points.append((rel_s, hr_i))

        if not raw_points:
            return []

        # Nedsampla till jämna step_sec-intervall (medelvärde per bucket)
        buckets: dict[int, list[int]] = {}
        for rel_s, hr_i in raw_points:
            b = int(rel_s // step_sec) * step_sec
            buckets.setdefault(b, []).append(hr_i)

        return [[b, int(round(sum(vals) / len(vals)))] for b, vals in sorted(buckets.items())]
    except Exception as e:
        print(f"  Kunde inte hämta pulskurva för {activity_id}: {e}")
        return []


def las_befintlig_cache(json_path: Path) -> dict[int, dict[str, Any]]:
    """Läser befintlig garmin_data.json för att slippa hämta splits/zoner igen för gamla pass."""
    cache: dict[int, dict[str, Any]] = {}
    if not json_path.exists():
        return cache
    try:
        raw = json.loads(json_path.read_text(encoding="utf-8"))
        sessions = raw.get("sessions", []) if isinstance(raw, dict) else []
        for s in sessions:
            aid = s.get("activity_id")
            if aid is not None:
                cache[int(aid)] = s
    except Exception:
        pass
    return cache


def hamta_lopbandspass(
    api: Garmin,
    max_antal: int = 100,
    cache: dict[int, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    cache = cache or {}
    aktiviteter = api.get_activities(0, max_antal)
    print("Senaste 5 aktiviteter i Garmin Connect:")
    for a in aktiviteter[:5]:
        tkey = (a.get("activityType") or {}).get("typeKey", "?")
        print(f"  - {a.get('startTimeLocal', '?')} | {tkey} | {a.get('activityName', '?')}")

    sessions: list[dict[str, Any]] = []

    for akt in aktiviteter:
        typ_key = (akt.get("activityType") or {}).get("typeKey", "")
        if typ_key not in ("treadmill_running", "indoor_running"):
            continue

        activity_id = akt.get("activityId")
        start_str = akt.get("startTimeLocal") or ""
        if len(start_str) < 16:
            continue

        dt = datetime.strptime(start_str[:19], "%Y-%m-%d %H:%M:%S")
        datum_sv = f"{dt.day} {SV_MANADER[dt.month]} ({SV_DAGAR[dt.weekday()]})"

        dist_m = float(akt.get("distance") or 0.0)
        dur_s = float(akt.get("duration") or 0.0)
        max_speed_ms = akt.get("maxSpeed")
        max_fart_kmh = round(float(max_speed_ms) * 3.6, 1) if max_speed_ms else ""

        stride_raw = akt.get("avgStrideLength")
        if stride_raw is not None and stride_raw != "":
            stride_f = float(stride_raw)
            # Garmin returnerar ibland meter (< 5) och ibland cm
            steglangd_cm: float | str = round(stride_f * 100.0 if stride_f < 5.0 else stride_f, 1)
        else:
            steglangd_cm = ""

        cached = cache.get(int(activity_id)) if activity_id is not None else None
        if cached and cached.get("Pulszoner") and cached.get("Splits") is not None:
            pulszoner = cached["Pulszoner"]
            splits = cached["Splits"]
        else:
            pulszoner = extrahera_pulszoner(api, akt, int(activity_id))
            splits = extrahera_splits(api, int(activity_id))

        # Hämta pulskurva (för block-för-block-puls) för de 15 senaste passen
        if cached and cached.get("HR_serie"):
            hr_serie = cached["HR_serie"]
        elif len(sessions) < 15 and activity_id is not None:
            hr_serie = extrahera_hr_serie(api, int(activity_id))
        else:
            hr_serie = []

        sessions.append({
            "activity_id": activity_id,
            "Datum": datum_sv,
            "Start": start_str[:16],
            "Typ": bestam_typ(dur_s),
            "Distans_km": round(dist_m / 1000.0, 2),
            "Tid": formatera_tid(dur_s),
            "Takt_klocka": formatera_takt(dist_m, dur_s),
            "Kcal_klocka": rund_int(akt.get("calories")),
            "Medelpuls": rund_int(akt.get("averageHR")),
            "Maxpuls": rund_int(akt.get("maxHR")),
            "Namn": akt.get("activityName") or "Löpband",
            "Aerob_TE": rund_float(akt.get("aerobicTrainingEffect"), 1),
            "Anaerob_TE": rund_float(akt.get("anaerobicTrainingEffect"), 1),
            "Traning_Load": rund_int(akt.get("activityTrainingLoad")),
            "Medelkadens": rund_int(akt.get("averageRunningCadenceInStepsPerMinute")),
            "Maxkadens": rund_int(akt.get("maxRunningCadenceInStepsPerMinute")),
            "Steglangd_cm": steglangd_cm,
            "Maxfart_kmh": max_fart_kmh,
            "Body_Battery_diff": rund_int(akt.get("differenceBodyBattery")),
            "Vatskeforlust_ml": rund_int(akt.get("waterEstimated")),
            "Pulszoner": pulszoner,
            "Splits": splits,
            "HR_serie": hr_serie,
        })

    # Nyast först (index.html förväntar sig sessions[0] som senaste passet)
    sessions.sort(key=lambda s: s.get("Start", ""), reverse=True)
    return sessions


def spara_csv(sessions: list[dict[str, Any]], csv_path: Path) -> None:
    if not sessions:
        return
    platta_falt = [k for k in sessions[0].keys() if k not in ("Pulszoner", "Splits", "HR_serie")]
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=platta_falt)
        writer.writeheader()
        for s in sessions:
            writer.writerow({k: s.get(k, "") for k in platta_falt})


def ladda_upp_till_github(filsokvag: Path, mal_filnamn: str = "garmin_data.json") -> bool:
    if not GITHUB_TOKEN or "KLISTRA_IN" in GITHUB_TOKEN:
        print("Hoppar över GitHub-uppladdning (fyll i GITHUB_TOKEN först).")
        return False

    url = f"https://api.github.com/repos/{GITHUB_USER}/{GITHUB_REPO}/contents/{mal_filnamn}"
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    sha = None
    resp_get = requests.get(url, headers=headers, params={"ref": GITHUB_BRANCH}, timeout=20)
    if resp_get.status_code == 200:
        sha = resp_get.json().get("sha")
    elif resp_get.status_code == 401:
        print("FEL (401): Din GITHUB_TOKEN är ogiltig eller har gått ut! Skapa en ny token på GitHub.")
        return False
    elif resp_get.status_code == 403:
        print("FEL (403): Token saknar behörighet. Kontrollera att 'Contents: Read and write' är valt.")
        return False
    elif resp_get.status_code != 404:
        print(f"Varning vid läsning från GitHub ({resp_get.status_code}): {resp_get.text}")

    innehall_b64 = base64.b64encode(filsokvag.read_bytes()).decode("utf-8")
    nu_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    payload: dict[str, Any] = {
        "message": f"Uppdatera {mal_filnamn} ({nu_str})",
        "content": innehall_b64,
        "branch": GITHUB_BRANCH,
    }
    if sha:
        payload["sha"] = sha

    resp_put = requests.put(url, headers=headers, json=payload, timeout=30)
    if resp_put.status_code in (200, 201):
        print(f"Uppladdad till GitHub: {GITHUB_USER}/{GITHUB_REPO}/{mal_filnamn}!")
        return True

    print(f"Fel vid uppladdning ({resp_put.status_code}): {resp_put.text}")
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Synka Garmin-löpbandspass till futsal-timer")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUT_DIR / "garmin_data.json", help="Sökväg till garmin_data.json")
    parser.add_argument("--csv", type=Path, default=DEFAULT_OUT_DIR / "garmin_senaste.csv", help="Sökväg till CSV-export")
    parser.add_argument("--max", type=int, default=100, help="Max antal Garmin-aktiviteter att skanna")
    parser.add_argument("--no-upload", action="store_true", help="Hoppa över uppladdning via GitHub API")
    args = parser.parse_args()

    api = logga_in()
    cache = las_befintlig_cache(args.output)
    sessions = hamta_lopbandspass(api, max_antal=args.max, cache=cache)

    payload = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "sessions": sessions,
    }

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    spara_csv(sessions, args.csv)

    print(f"Sparade {len(sessions)} löpbandspass:")
    print(f" - {args.output}")
    print(f" - {args.csv}")

    if not args.no_upload:
        ok = ladda_upp_till_github(args.output, "garmin_data.json")
        if not ok and os.environ.get("CI"):
            sys.exit(1)


if __name__ == "__main__":
    main()
