#!/usr/bin/env python3
"""Stav riek zo SHMÚ a exploračná súvislosť so zrážkami a odparovaním.

Zdroje
------
* Vodné stavy: oficiálne stránky SHMÚ pre vodomerné stanice
  (``?page=765&station_id=...``). Detail stanice obsahuje operatívne,
  nekorigované 15-minútové merania približne za posledných 10 dní,
  hranice stupňov povodňovej aktivity a teplotu vody.
* Prietok: ranné hydrologické spravodajstvo SHMÚ (``?page=110``),
  spravidla raz denne o 06:00 lokálneho času; nie všetky stanice majú Q.
* Súradnice a aktuálny stupeň PA: GeoJSON SHMÚ pre mapu vodomerných staníc.
* Zrážky: existujúci hodinový zber tohto repozitára z SHMÚ page=838.
* Meteorologické vstupy pre PET: SHMÚ open data AWS (CC BY 4.0),
  agregované v ``aws_opendata.py`` do ``data/rivers/met_hourly``.

Web SHMÚ uvádza, že jeho informácie sú duševným vlastníctvom SHMÚ a bez
súhlasu sa nemajú reprodukovať inak než pre vlastnú potrebu. Tento modul
preto ukladá len odvodené hodinové hodnoty vybraných staníc, vždy uvádza
zdroj a odkaz na pôvodnú stanicu; nejde o náhradu oficiálneho spravodajstva.

História a retencia
-------------------
* ``data/rivers/hourly/YYYY-MM.csv`` – vodný stav o celej hodine (UTC),
  24 staníc = 576 riadkov/deň. Pôvodné 15-minútové hodnoty sa dlhodobo
  neukladajú; detail SHMÚ ich pri každom behu poskytne spätne ~10 dní,
  takže výpadok behu do 10 dní sa sám doplní.
* ``data/rivers/daily/YYYY.csv`` – denný priemer/min/max/posledný stav.
* ``data/rivers/morning_daily.csv`` – ranné H, ΔH a Q (ak SHMÚ uvedie).
* ``data/rivers/met_hourly/YYYY-MM.csv`` – hodinové priemery vybraných
  AWS staníc pre výpočet PET (nie minútové dáta).
* ``data/rivers/latest.json`` a ``analysis.json`` – posledný stav a analýza.

PET je modelový odhad potenciálnej evapotranspirácie referenčného porastu
podľa FAO-56 Penman-Monteith v hodinovej forme, nie priame meranie
skutočného odparovania z povodia.
"""
from __future__ import annotations

import html
import json
import math
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
RIVERS_DIR = DATA / "rivers"
HOURLY_DIR = RIVERS_DIR / "hourly"
DAILY_DIR = RIVERS_DIR / "daily"
MET_DIR = RIVERS_DIR / "met_hourly"
TZ = ZoneInfo("Europe/Bratislava")
UA = "shmu-uhrnzrazok/1.0 (github.com/lalasonycierny/shmu-uhrnzrazok)"
DETAIL_URL = "https://www.shmu.sk/sk/?page=765&station_id={sid}"
MORNING_URL = "https://www.shmu.sk/sk/?page=110"
GEOJSON_URL = "https://www.shmu.sk/popups/hydro/vodne_toky/hydro_stations_geojson.php?ac="

# Reprezentatívny výber naprieč povodiami. pet_ind je najbližšia AWS
# stanica, ktorá v open dátach poskytuje aj globálne žiarenie (zglo);
# vzdialenosť sa počíta a zobrazuje pri analýze. basin je názov povodia
# používaný v data/stations.csv pre párovanie zrážkomerných staníc.
STATIONS = [
    # sid, názov, tok, povodie zrážok, lat, lon, AWS pre PET
    ("5140", "Bratislava", "Dunaj", "Dunaj", 48.13971, 17.10819, 11813),
    ("6849", "Komárno", "Dunaj", "Dunaj", 47.75426, 18.12775, 11858),
    ("5085", "Záhorská Ves", "Morava", "Morava", 48.38219, 16.84625, 11812),
    ("5550", "Liptovský Mikuláš", "Váh", "Horný Váh", 49.08637, 19.60351, 11878),
    ("5848", "Oravský Podzámok", "Orava", "Horný Váh", 49.26026, 19.36137, 11868),
    ("6180", "Čadca", "Kysuca", "Horný Váh", 49.43904, 18.79498, 11857),
    ("6480", "Šaľa", "Váh", "Dolný Váh", 48.15961, 17.88520, 11855),
    ("6772", "Nové Zámky", "Nitra", "Nitra", 47.97855, 18.17431, 11858),
    ("7160", "Banská Bystrica", "Hron", "Hron", 48.73109, 19.14037, 11898),
    ("7335", "Kamenín", "Hron", "Hron", 47.88162, 18.65983, 11883),
    ("7540", "Slovenské Ďarmoty", "Ipeľ", "Ipeľ", 48.08716, 19.29762, 11880),
    ("7752", "Bretka", "Slaná", "Slaná", 48.48859, 20.34966, 11944),
    ("8065", "Poprad – Matejovce I", "Poprad", "Poprad", 49.08135, 20.33346, 11934),
    ("8510", "Margecany", "Hornád", "Hornád", 48.90984, 20.97211, 11958),
    ("8705", "Košice", "Hornád", "Hornád", 48.73895, 21.26183, 11968),
    ("9020", "Turňa nad Bodvou", "Bodva", "Bodva", 48.59338, 20.89307, 11958),
    ("9230", "Humenné", "Laborec", "Bodrog", 48.92831, 21.91248, 11993),
    ("9410", "Veľké Kapušany", "Latorica", "Bodrog", 48.50043, 22.05162, 11978),
    ("9580", "Svidník", "Ondava", "Bodrog", 49.30279, 21.56857, 11976),
    ("9600", "Stropkov", "Ondava", "Bodrog", 49.20805, 21.64295, 11976),
    ("9603", "Miňovce", "Ondava", "Bodrog", 49.14387, 21.65129, 11976),
    ("9633", "Hencovce", "Ondava", "Bodrog", 48.88798, 21.73898, 11993),
    ("9650", "Horovce", "Ondava", "Bodrog", 48.70193, 21.77694, 11978),
    ("9670", "Streda nad Bodrogom", "Bodrog", "Bodrog", 48.39582, 21.75003, 11978),
]
STATION_IDS = [s[0] for s in STATIONS]
PRECIP_WINDOWS = (1, 3, 6, 12, 24, 48, 72)
RESPONSE_WINDOWS = (3, 6, 12, 24)
API_HALF_LIFE_H = 72.0  # polčas útlmu predchádzajúceho nasýtenia: 3 dni


def _clean(txt: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(txt or "")).strip()


def _num(txt) -> float | None:
    if txt is None:
        return None
    t = _clean(str(txt)).replace("\xa0", " ").replace(",", ".")
    if t in ("", "-", "–", "—"):
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", t)
    return float(m.group()) if m else None


def _local_naive_to_utc(ts: pd.Timestamp) -> pd.Timestamp:
    """Lokálny čas SHMÚ -> UTC; pri prechode času zvolí skorší variant,
    ak by neskorší bol v budúcnosti voči súčasnosti."""
    now = pd.Timestamp.now(tz="UTC")
    cands = []
    for amb in (True, False):
        try:
            cands.append(ts.tz_localize(TZ, ambiguous=amb,
                                        nonexistent="shift_forward").tz_convert("UTC"))
        except Exception:
            pass
    ok = [c for c in cands if c <= now + pd.Timedelta(minutes=20)]
    return max(ok) if ok else min(cands)


def parse_detail(page: bytes | str, sid: str) -> dict:
    """Parsuje detail vodomernej stanice SHMÚ (page=765)."""
    soup = BeautifulSoup(page, "lxml")
    meta: dict[str, str] = {}
    for tr in soup.find_all("tr"):
        cells = [_clean(c.get_text(" ", strip=True)) for c in tr.find_all(["td", "th"])]
        if len(cells) >= 2 and cells[0].endswith(":"):
            meta[cells[0].rstrip(":")] = cells[1]
    thresholds = []
    for i in (1, 2, 3):
        v = _num(meta.get(f"Hranica pre {i}. stupeň PA"))
        thresholds.append(v)
    text = page.decode("utf-8", "replace") if isinstance(page, bytes) else page
    m = re.search(r"name:'Meraný vodný stav'.*?data:\[(.*?)\]\}", text, re.S)
    points: list[tuple[pd.Timestamp, float]] = []
    if m:
        for epoch_ms, val in re.findall(r"\[(\d+),(-?[\d.]+)\]", m.group(1)):
            # Highcharts má useUTC=true, ale epoch nesie lokálny čas ako UTC.
            naive = pd.Timestamp(int(epoch_ms), unit="ms")
            points.append((_local_naive_to_utc(naive), float(val)))
    points = sorted(dict(points).items())
    # Teplota vody z tabuľky meraných hodnôt (15-minútové riadky).
    temps: dict[pd.Timestamp, float] = {}
    for tr in soup.find_all("tr"):
        cells = [_clean(c.get_text(" ", strip=True)) for c in tr.find_all("td")]
        if len(cells) >= 3:
            try:
                naive = pd.to_datetime(cells[0], format="%d.%m.%Y %H:%M")
            except Exception:
                continue
            tv = _num(cells[2])
            if tv is not None:
                temps[_local_naive_to_utc(naive)] = tv
    notes = []
    plain = _clean(soup.get_text(" ", strip=True))
    for phrase in ("Priebeh vodnej hladiny je ovplyvňovaný manipuláciou na VD.",
                   "Ľadové úkazy", "ľadové úkazy", "ovplyvnené ľadom"):
        if phrase.lower() in plain.lower():
            notes.append(phrase.rstrip("."))
    return {
        "station_id": sid,
        "name": meta.get("Názov stanice"),
        "river": meta.get("Tok"),
        "region": meta.get("Región"),
        "area": meta.get("Oblasť"),
        "thresholds_cm": thresholds,
        "points": points,
        "water_temp": temps,
        "notes": sorted(set(notes)),
    }


def parse_morning(page: bytes | str) -> tuple[pd.Timestamp | None, dict[str, dict]]:
    """Parsuje ranné spravodajstvo (page=110): H, ΔH, Q, teploty, PA."""
    soup = BeautifulSoup(page, "lxml")
    plain = _clean(soup.get_text(" ", strip=True))
    when = None
    m = re.search(r"Situácia na slovenských tokoch dňa\s+(\d{2}\.\d{2}\.\d{4})\s+o\s+(\d{1,2}:\d{2})", plain)
    if m:
        when = _local_naive_to_utc(pd.to_datetime(f"{m.group(1)} {m.group(2)}",
                                                  format="%d.%m.%Y %H:%M"))
    out: dict[str, dict] = {}
    for tr in soup.find_all("tr"):
        a = tr.find("a", href=re.compile(r"station_id=\d+"))
        if not a:
            continue
        sid = re.search(r"station_id=(\d+)", a["href"]).group(1)
        cells = [_clean(c.get_text(" ", strip=True)) for c in tr.find_all("td")]
        # Stanica, H, ΔH, Q, Tvo, Tvz, Z, Q_MN, počasie, PA
        if len(cells) < 10:
            continue
        out[sid] = {
            "level_cm": _num(cells[1]), "delta_h_cm": _num(cells[2]),
            "flow_m3s": _num(cells[3]), "water_temp_c": _num(cells[4]),
            "air_temp_c": _num(cells[5]), "precip_mm": _num(cells[6]),
            "pa": int(_num(cells[9])) if _num(cells[9]) is not None else None,
        }
    return when, out


def _fetch(url: str, timeout: int = 60) -> bytes:
    r = requests.get(url, headers={"User-Agent": UA}, timeout=timeout)
    r.raise_for_status()
    return r.content


def _merge_csv(path: Path, new: pd.DataFrame, keys: list[str],
               sort: list[str]) -> pd.DataFrame:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size:
        old = pd.read_csv(path, dtype={"station_id": str})
        merged = pd.concat([old, new], ignore_index=True)
    else:
        merged = new.copy()
    merged = (merged.drop_duplicates(keys, keep="last")
              .sort_values(sort).reset_index(drop=True))
    merged.to_csv(path, index=False)
    return merged


def _pa_degree(level: float | None, thresholds: list) -> int | None:
    if level is None or not any(t is not None for t in thresholds):
        return None
    deg = 0
    for i, t in enumerate(thresholds, 1):
        if t is not None and level >= t:
            deg = i
    return deg


def collect_rivers() -> dict:
    """Stiahne vybrané stanice, doplní históriu a zapíše latest/analysis."""
    details: dict[str, dict] = {}
    errors: dict[str, str] = {}

    def one(sid: str):
        try:
            return sid, parse_detail(_fetch(DETAIL_URL.format(sid=sid)), sid), None
        except Exception as e:  # jedna stanica nesmie zhodiť ostatné
            return sid, None, str(e)

    with ThreadPoolExecutor(max_workers=6) as ex:
        for sid, det, err in ex.map(one, STATION_IDS):
            if det and det["points"]:
                details[sid] = det
            else:
                errors[sid] = err or "bez meraní"
    if not details:
        raise RuntimeError(f"SHMÚ rieky: nepodarilo sa stiahnuť žiadnu stanicu {errors}")

    geo: dict[str, dict] = {}
    try:
        gj = json.loads(_fetch(GEOJSON_URL, timeout=30))
        for f in gj.get("features", []):
            if str(f.get("id")) in STATION_IDS:
                lon, lat = f["geometry"]["coordinates"]
                geo[str(f["id"])] = {"lat": lat, "lon": lon, **f.get("properties", {})}
    except Exception as e:
        print(f"::warning::GeoJSON SHMÚ sa nepodarilo stiahnuť: {e}", file=sys.stderr)

    morning_when, morning = None, {}
    try:
        morning_when, morning = parse_morning(_fetch(MORNING_URL))
    except Exception as e:
        print(f"::warning::ranné spravodajstvo SHMÚ zlyhalo: {e}", file=sys.stderr)

    # Hodinová história: len hodnoty o celej hodine (kompaktná retencia).
    hourly_rows = []
    for sid, det in details.items():
        for ts, level in det["points"]:
            if ts.minute == 0:
                hourly_rows.append({
                    "ts_utc": ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "station_id": sid, "level_cm": level,
                    "water_temp_c": det["water_temp"].get(ts),
                })
    hourly_new = pd.DataFrame(hourly_rows)
    for month, grp in hourly_new.groupby(hourly_new.ts_utc.str[:7]):
        _merge_csv(HOURLY_DIR / f"{month}.csv", grp,
                   ["ts_utc", "station_id"], ["ts_utc", "station_id"])

    if morning_when is not None:
        rows = []
        for sid in STATION_IDS:
            if sid in morning:
                rows.append({"date_local": morning_when.tz_convert(TZ).strftime("%Y-%m-%d"),
                             "time_local": morning_when.tz_convert(TZ).strftime("%H:%M"),
                             "station_id": sid, **morning[sid]})
        if rows:
            _merge_csv(RIVERS_DIR / "morning_daily.csv", pd.DataFrame(rows),
                       ["date_local", "station_id"], ["date_local", "station_id"])

    history = load_river_history(days=400)
    _write_daily(history)
    latest = build_latest(details, geo, morning_when, morning, history, errors)
    RIVERS_DIR.mkdir(parents=True, exist_ok=True)
    (RIVERS_DIR / "latest.json").write_text(
        json.dumps(latest, ensure_ascii=False, indent=1), encoding="utf-8")
    analysis = analyse(history)
    (RIVERS_DIR / "analysis.json").write_text(
        json.dumps(analysis, ensure_ascii=False, indent=1), encoding="utf-8")
    _write_stations_csv(latest)
    print(f"[rieky] staníc OK: {len(details)}/{len(STATION_IDS)}, "
          f"hodinových riadkov v dávke: {len(hourly_new)}, "
          f"analýza: {analysis.get('status')}")
    return latest


def load_river_history(days: int = 90) -> pd.DataFrame:
    files = sorted(HOURLY_DIR.glob("*.csv")) if HOURLY_DIR.exists() else []
    if not files:
        return pd.DataFrame(columns=["ts_utc", "station_id", "level_cm", "water_temp_c"])
    # Mesačné súbory: pre 90 dní stačia posledné 4, pre 400 dní posledných 14.
    keep = max(2, math.ceil(days / 30) + 1)
    frames = [pd.read_csv(p, dtype={"station_id": str}) for p in files[-keep:]]
    df = pd.concat(frames, ignore_index=True)
    df["ts"] = pd.to_datetime(df.ts_utc, utc=True)
    cutoff = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=days)
    return df[df.ts >= cutoff].sort_values(["station_id", "ts"]).reset_index(drop=True)


def _write_daily(history: pd.DataFrame) -> None:
    if history.empty:
        return
    h = history.copy()
    h["date_local"] = h.ts.dt.tz_convert(TZ).dt.strftime("%Y-%m-%d")
    g = h.groupby(["date_local", "station_id"]).level_cm
    daily = pd.DataFrame({
        "level_mean_cm": g.mean().round(1), "level_min_cm": g.min(),
        "level_max_cm": g.max(), "level_last_cm": g.last(),
        "n_hours": g.count(),
    }).reset_index()
    for year, grp in daily.groupby(daily.date_local.str[:4]):
        _merge_csv(DAILY_DIR / f"{year}.csv", grp,
                   ["date_local", "station_id"], ["date_local", "station_id"])


def _write_stations_csv(latest: dict) -> None:
    rows = []
    for s in latest["stanice"]:
        rows.append({k: s.get(k) for k in
                     ("station_id", "stanica", "tok", "oblast", "lat", "lon",
                      "pa1_cm", "pa2_cm", "pa3_cm", "url")})
    pd.DataFrame(rows).to_csv(RIVERS_DIR / "stations.csv", index=False)


def build_latest(details, geo, morning_when, morning, history, errors) -> dict:
    now = pd.Timestamp.now(tz="UTC")
    out = []
    hist = {sid: g.set_index("ts").level_cm.sort_index()
            for sid, g in history.groupby("station_id")} if not history.empty else {}
    for sid, name, river, basin, lat, lon, pet_ind in STATIONS:
        det = details.get(sid)
        base = {
            "station_id": sid, "stanica": name, "tok": river, "povodie": basin,
            "lat": geo.get(sid, {}).get("lat", lat),
            "lon": geo.get(sid, {}).get("lon", lon),
            "url": DETAIL_URL.format(sid=sid), "pet_aws_ind": pet_ind,
        }
        if not det:
            out.append({**base, "stav": "nedostupné", "chyba": errors.get(sid)})
            continue
        ts, level = det["points"][-1]
        series = hist.get(sid, pd.Series(dtype=float))
        changes = {}
        for hrs in (1, 3, 6, 12, 24, 72):
            past = series.get(ts.floor("h") - pd.Timedelta(hours=hrs))
            changes[f"zmena_{hrs}h_cm"] = (round(level - float(past), 1)
                                          if past is not None and pd.notna(past) else None)
        thr = det["thresholds_cm"]
        mrow = morning.get(sid, {})
        age_min = (now - ts).total_seconds() / 60
        out.append({
            **base, "oblast": det.get("area"), "region": det.get("region"),
            "cas_utc": ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "cas": ts.tz_convert(TZ).strftime("%d.%m.%Y %H:%M"),
            "vek_min": round(age_min), "aktualne": bool(age_min <= 60),
            "hladina_cm": level,
            "teplota_vody_c": (det["water_temp"].get(ts) or mrow.get("water_temp_c")),
            "pa1_cm": thr[0], "pa2_cm": thr[1], "pa3_cm": thr[2],
            "stupen_pa_podla_hladiny": _pa_degree(level, thr),
            "stupen_pa_shmu": geo.get(sid, {}).get("pa"),
            "trend_shmu": geo.get(sid, {}).get("stav"),
            "prietok_m3s_ranne": mrow.get("flow_m3s"),
            "prietok_cas": (morning_when.tz_convert(TZ).strftime("%d.%m.%Y %H:%M")
                            if morning_when is not None and mrow else None),
            "poznamky": det.get("notes", []), **changes,
        })
    return {
        "aktualizovane_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "aktualizovane": now.tz_convert(TZ).strftime("%d.%m.%Y %H:%M"),
        "zdroj": "SHMÚ – vodomerné stanice (operatívne, nekorigované údaje)",
        "zdroj_url": "https://www.shmu.sk/sk/?page=1&id=hydro_vod_all",
        "poznamka": ("Prekročenie hranice stupňa povodňovej aktivity neznamená, "
                     "že stupeň bol vyhlásený. Prietok je z ranného spravodajstva "
                     "SHMÚ, nie 15-minútové meranie."),
        "stanice": out,
    }


# ───────────────────────── zrážky, PET, API ─────────────────────────

def haversine_km(lat1, lon1, lat2, lon2) -> float:
    p = math.radians
    x = p(lon2 - lon1) * math.cos(p((lat1 + lat2) / 2))
    y = p(lat2 - lat1)
    return 6371.0 * math.hypot(x, y)


PRECIP_STATION_TYPES = ("APS2", "AWS2")
# Minimálny podiel celkovej váhy spárovaných zrážkomerov, ktorý musí byť
# v snímke skutočne dostupný. Pod touto hranicou by vážený priemer stál
# na príliš malej časti povodia, preto sa vzorka zahodí (NaN).
MIN_PRECIP_WEIGHT_COVERAGE = 0.5


def precip_pairing(stations: pd.DataFrame) -> dict[str, list[dict]]:
    """Pre každú riečnu stanicu 8 najbližších zrážkomerných staníc
    z toho istého povodia (max 75 km), váhy 1/(d+5 km)^2.

    Párujú sa len skutočné zrážkomery APS2/AWS2. Vodomerné AHS stanice
    v stations.csv síce majú súradnice, ale v novších raw snímkach
    zrážky nehlásia – keby sa zahrnuli, ich váha by vzorky zbytočne
    zhadzovala pod prah pokrytia (napr. Miňovce mali n = 0).

    Súradnice zrážkomerných staníc v stations.csv sú približné (podľa obce),
    preto sa nepoužíva len jedna najbližšia stanica. Povodie je hrubé
    (napr. celé povodie Bodrogu), nie presné prispievajúce povodie nad
    profilom – metóda je exploračná a zobrazuje sa pri výsledkoch.
    """
    st = stations[stations.type.isin(PRECIP_STATION_TYPES)] \
        .dropna(subset=["lat", "lon"]).copy()
    result = {}
    for sid, name, river, basin, lat, lon, pet_ind in STATIONS:
        cand = st[st.basin == basin].copy()
        cand["d_km"] = [haversine_km(lat, lon, r.lat, r.lon) for r in cand.itertuples()]
        cand = cand[cand.d_km <= 75].nsmallest(8, "d_km")
        if len(cand) < 3:  # záloha: najbližšie bez ohľadu na povodie
            cand = st.copy()
            cand["d_km"] = [haversine_km(lat, lon, r.lat, r.lon) for r in cand.itertuples()]
            cand = cand.nsmallest(8, "d_km")
        weights = 1.0 / (cand.d_km + 5.0) ** 2
        weights = weights / weights.sum()
        result[sid] = [{
            "station_id": r.station_id, "name": r.name, "type": r.type,
            "basin": r.basin,
            "distance_km": round(float(r.d_km), 1), "weight": round(float(w), 4),
        } for r, w in zip(cand.itertuples(), weights)]
    return result


def weighted_precip(frame: pd.DataFrame, cols: list[str],
                    weights: np.ndarray) -> pd.Series:
    """Vážený priemer úhrnov zo spárovaných zrážkomerov.

    Váhy sa renormalizujú podľa staníc, ktoré v danej snímke hodnotu
    skutočne hlásia (inak by chýbajúca stanica priemer systematicky
    znižovala). Vzorka sa zahodí, ak dostupná váha klesne pod
    MIN_PRECIP_WEIGHT_COVERAGE celkovej váhy.
    """
    sub = frame.reindex(columns=cols)
    avail_w = sub.notna().to_numpy(dtype=float) @ weights
    with np.errstate(invalid="ignore", divide="ignore"):
        vals = (sub.fillna(0).to_numpy(dtype=float) @ weights) / avail_w
    vals[avail_w < MIN_PRECIP_WEIGHT_COVERAGE] = np.nan
    return pd.Series(vals, index=sub.index)


def load_precip_snapshots(days: int = 60) -> dict[int, pd.DataFrame]:
    """Nahlásené úhrny z data/raw podľa okien 1/3/6/12/24 h.

    GitHub Actions behy sú v praxi redšie než plánovaných 15 minút, takže
    hodinové p1 snímky majú diery. Každá snímka však nesie SHMÚ úhrny
    p1/p3/p6/p12/p24, preto analýza používa priamo nahlásené okná
    v časoch snímok namiesto súčtu chýbajúcich hodinových hodnôt.
    Index = čas merania (UTC, koniec okna), stĺpce = stanice.
    """
    raw = DATA / "raw"
    out: dict[int, pd.DataFrame] = {w: pd.DataFrame() for w in (1, 3, 6, 12, 24)}
    if not raw.exists():
        return out
    cutoff = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=days)
    frames = []
    for path in sorted(raw.glob("*/*/*/*.csv")):
        try:
            h = pd.Timestamp(f"{path.parts[-4]}-{path.parts[-3]}-{path.parts[-2]} {path.stem}:00", tz="UTC")
        except Exception:
            continue
        if h < cutoff:
            continue
        try:
            f = pd.read_csv(path, dtype={"station_id": str},
                            usecols=["station_id", "p1", "p3", "p6", "p12", "p24"])
        except Exception:
            continue
        f["ts"] = h
        frames.append(f)
    if not frames:
        return out
    x = pd.concat(frames, ignore_index=True)
    for w in out:
        out[w] = x.pivot_table(index="ts", columns="station_id",
                               values=f"p{w}", aggfunc="first").sort_index()
    return out


def _api_from_cumulative(cum: dict[int, float]) -> float:
    """API z kumulatívnych úhrnov 1/3/6/12/24 h (binová aproximácia).

    Zrážky v intervaloch veku 0–1, 1–3, 3–6, 6–12, 12–24 h sa vážia
    útlmom v strede intervalu. Chvost starší než 24 h sa odhadne za
    predpokladu rovnakej priemernej hodinovej intenzity ako za
    posledných 24 h; bez tohto člena by API pri polčase 3 dni
    systematicky podhodnocovalo predchádzajúce nasýtenie.
    """
    if any(pd.isna(cum.get(w)) for w in (1, 3, 6, 12, 24)):
        return float("nan")
    edges = [(0, 1), (1, 3), (3, 6), (6, 12), (12, 24)]
    vals = [max(cum[b] - (cum[a] if a else 0.0), 0.0) for a, b in edges]
    k = math.exp(-math.log(2) / API_HALF_LIFE_H)
    total = sum(v * k ** ((a + b) / 2) for v, (a, b) in zip(vals, edges))
    total += (max(cum[24], 0.0) / 24) * k ** 24 / (1 - k)
    return total


def load_met_hourly(days: int = 60) -> pd.DataFrame:
    files = sorted(MET_DIR.glob("*.csv")) if MET_DIR.exists() else []
    if not files:
        return pd.DataFrame()
    keep = max(2, math.ceil(days / 30) + 1)
    df = pd.concat([pd.read_csv(p) for p in files[-keep:]], ignore_index=True)
    df["hour"] = pd.to_datetime(df.hour_utc, utc=True)
    cutoff = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=days)
    return df[df.hour >= cutoff].sort_values(["ind_kli", "hour"]).reset_index(drop=True)


def _solar_ra_hourly(ts_end: pd.Timestamp, lat: float, lon: float) -> tuple[float, float]:
    """Extraterestrické žiarenie Ra [MJ/m2/h] a dĺžka dňa [h] (FAO-56)."""
    local_mid = (ts_end - pd.Timedelta(minutes=30)).tz_convert(TZ)
    doy = local_mid.timetuple().tm_yday
    phi = math.radians(lat)
    dr = 1 + 0.033 * math.cos(2 * math.pi * doy / 365)
    decl = 0.409 * math.sin(2 * math.pi * doy / 365 - 1.39)
    ws = math.acos(max(-1.0, min(1.0, -math.tan(phi) * math.tan(decl))))
    daylight = 24 / math.pi * ws
    # Solárny čas: korekcia dĺžky voči poludníku 15°E + rovnica času (approx).
    b = 2 * math.pi * (doy - 81) / 364
    eot_min = 9.87 * math.sin(2 * b) - 7.53 * math.cos(b) - 1.5 * math.sin(b)
    solar_hour = local_mid.hour + local_mid.minute / 60 + (lon - 15) * 4 / 60 + eot_min / 60
    omega = math.pi / 12 * (solar_hour - 12)
    omega1, omega2 = omega - math.pi / 24, omega + math.pi / 24
    ra = (12 * 60 / math.pi) * 0.0820 * dr * (
        (omega2 - omega1) * math.sin(phi) * math.sin(decl)
        + math.cos(phi) * math.cos(decl) * (math.sin(omega2) - math.sin(omega1)))
    return max(ra, 0.0), daylight


def pet_hourly(met: pd.DataFrame, lat: float, lon: float) -> pd.Series:
    """FAO-56 Penman-Monteith ET0 [mm/h] z hodinových priemerov AWS.

    Vstupy: t [°C], vlh_rel [%], vietor [m/s], tlak [hPa],
    zglo [W/m2] alebo slnečný svit [s/h]. Predpoklady: vietor vo výške
    10 m (prepočet na 2 m faktorom 0,748), albedo 0,23, pôdny tok tepla
    G = 0,1·Rn cez deň a 0,5·Rn v noci, nadmorská výška odhadnutá
    z tlaku (ak tlak chýba, 300 m). Záporné ET0 (rosa/kondenzácia)
    sa pre vodnú bilanciu oreže na 0.
    Index série = koniec hodiny UTC, hodnota = PET za túto hodinu.
    """
    if met.empty:
        return pd.Series(dtype=float)
    m = met.set_index("hour").sort_index()
    # Krátke výpadky (<=3 h) interpolovať, dlhšie nechať ako NaN.
    for col in ("t_c", "rh_pct", "wind_ms", "pressure_hpa", "zglo_wm2", "sunshine_s"):
        if col in m:
            m[col] = m[col].interpolate(limit=3, limit_direction="both")
    out: dict[pd.Timestamp, float] = {}
    last_ratio = 0.5
    for hour, r in m.iterrows():
        ts_end = hour + pd.Timedelta(hours=1)
        t, rh, wind = r.get("t_c"), r.get("rh_pct"), r.get("wind_ms")
        if pd.isna(t) or pd.isna(rh) or pd.isna(wind):
            continue
        rh = min(max(float(rh), 1.0), 100.0)
        pressure = r.get("pressure_hpa")
        pressure_kpa = float(pressure) / 10 if pd.notna(pressure) and 800 < pressure < 1080 else None
        if pressure_kpa:
            elev = max(0.0, min(1800.0, 44330 * (1 - (pressure_kpa / 101.325) ** 0.1903)))
        else:
            pressure_kpa, elev = 97.7, 300.0
        ra, daylight = _solar_ra_hourly(ts_end, lat, lon)
        zglo = r.get("zglo_wm2")
        if pd.notna(zglo):
            rs = max(float(zglo), 0.0) * 0.0036  # W/m2 -> MJ/m2/h
        elif pd.notna(r.get("sunshine_s")) and daylight > 0:
            frac = min(max(float(r["sunshine_s"]) / 3600 / daylight, 0.0), 1.0)
            rs = (0.25 + 0.50 * frac) * ra
        elif ra <= 0:
            rs = 0.0
        else:
            continue  # bez žiarenia ani svitu PET nepočítame
        rso = (0.75 + 2e-5 * elev) * ra
        if rso > 0.01:
            last_ratio = min(max(rs / rso, 0.0), 1.0)
        es = 0.6108 * math.exp(17.27 * t / (t + 237.3))
        ea = es * rh / 100
        delta = 4098 * es / (t + 237.3) ** 2
        gamma = 0.000665 * pressure_kpa
        rns = 0.77 * rs
        sigma = 4.903e-9 / 24  # MJ/K4/m2/h
        cloud = min(max(1.35 * last_ratio - 0.35, 0.05), 1.0)
        rnl = sigma * (t + 273.16) ** 4 * (0.34 - 0.14 * math.sqrt(max(ea, 0))) * cloud
        rn = rns - rnl
        g = 0.1 * rn if rn > 0 else 0.5 * rn
        u2 = max(float(wind), 0.0) * 0.748
        et0 = (0.408 * delta * (rn - g)
               + gamma * 37.0 / (t + 273.0) * u2 * max(es - ea, 0.0)) \
            / (delta + gamma * (1 + 0.34 * u2))
        out[ts_end] = max(et0, 0.0)
    return pd.Series(out, dtype=float).sort_index()


def api_series(effective_mm: pd.Series, half_life_h: float = API_HALF_LIFE_H) -> pd.Series:
    """Antecedent Precipitation Index s exponenciálnym útlmom.

    API_t = P_t + k·API_{t-1}, k = exp(-ln2 / polčas). Chýbajúce hodiny
    sa berú ako 0 len po reindexácii na súvislú hodinovú os volajúcim.
    """
    k = math.exp(-math.log(2) / half_life_h)
    vals = effective_mm.fillna(0.0).to_numpy(dtype=float)
    out = np.empty(len(vals))
    acc = 0.0
    for i, v in enumerate(vals):
        acc = v + k * acc
        out[i] = acc
    return pd.Series(out, index=effective_mm.index)


def _corr(x: pd.Series, y: pd.Series) -> dict:
    pair = pd.concat([x, y], axis=1).dropna()
    n = len(pair)
    if n < 30 or pair.iloc[:, 0].std() == 0 or pair.iloc[:, 1].std() == 0:
        return {"n": int(n), "pearson": None, "spearman": None}
    # Spearman bez scipy: Pearsonova korelácia poradí (priemerné poradia pri zhode).
    ranks = pair.rank(method="average")
    return {
        "n": int(n),
        "pearson": round(float(pair.iloc[:, 0].corr(pair.iloc[:, 1], method="pearson")), 3),
        "spearman": round(float(ranks.iloc[:, 0].corr(ranks.iloc[:, 1], method="pearson")), 3),
    }


def analyse(history: pd.DataFrame, days: int = 60) -> dict:
    """Korelácie zrážky / zrážky−PET / API vs. následná zmena hladiny."""
    stations_path = DATA / "stations.csv"
    if history.empty or not stations_path.exists():
        return {"status": "nedostatok dát", "stanice": []}
    precip_st = pd.read_csv(stations_path, dtype={"station_id": str})
    pairing = precip_pairing(precip_st)
    precip = load_precip_snapshots(days=days)
    met = load_met_hourly(days=days)
    if precip[24].empty:
        return {"status": "chýbajú snímky zrážok", "stanice": []}
    pet_by_ind: dict[int, pd.Series] = {}
    aws_coords = {}
    for _, r in precip_st[precip_st.type == "AWS2"].iterrows():
        try:
            aws_coords[int(r.station_id[4:])] = (r["name"], r.lat, r.lon)
        except Exception:
            pass
    results = []
    for sid, name, river, basin, lat, lon, pet_ind in STATIONS:
        level = (history[history.station_id == sid]
                 .set_index("ts").level_cm.sort_index())
        if len(level) < 48:
            results.append({
                "station_id": sid, "stanica": name, "tok": river,
                "status": "krátka história hladiny", "n_hodin": int(len(level)),
                "dovod": (f"história hladiny má len {len(level)} hodín "
                          f"(minimum 48), korelácia sa nepočíta (n = 0)"),
                "najlepsia_kombinacia_uhrny_zrazok": None,
                "referencna_uhrn_24h_12h": None,
            })
            continue
        pair = pairing.get(sid, [])
        cols = [p["station_id"] for p in pair if p["station_id"] in precip[24].columns]
        if not cols:
            results.append({
                "station_id": sid, "stanica": name, "tok": river,
                "status": "bez spárovaných zrážok",
                "dovod": ("žiadna spárovaná zrážkomerná stanica APS2/AWS2 "
                          "sa nenachádza v snímkach zrážok (n = 0)"),
                "najlepsia_kombinacia_uhrny_zrazok": None,
                "referencna_uhrn_24h_12h": None,
            })
            continue
        weights = np.array([p["weight"] for p in pair if p["station_id"] in precip[24].columns])
        weights = weights / weights.sum()

        p_cum = {w: weighted_precip(precip[w], cols, weights)
                 for w in (1, 3, 6, 12, 24)}
        if pet_ind not in pet_by_ind:
            m = met[met.ind_kli == pet_ind] if not met.empty else pd.DataFrame()
            _, alat, alon = aws_coords.get(pet_ind, ("", lat, lon))
            pet_by_ind[pet_ind] = pet_hourly(m, float(alat), float(alon)) if pd.notna(alat) else pd.Series(dtype=float)
        pet = pet_by_ind[pet_ind]
        pet_cum = {w: pet.rolling(w, min_periods=max(1, int(0.9 * w))).sum()
                   for w in (1, 3, 6, 12, 24, 48, 72)}
        sample_idx = p_cum[24].index
        api_p = pd.Series({t: _api_from_cumulative({w: p_cum[w].get(t) for w in p_cum})
                           for t in sample_idx}, dtype=float)
        api_net = pd.Series({t: _api_from_cumulative(
            {w: max((p_cum[w].get(t) or 0) - (pet_cum[w].get(t) or 0), 0.0)
             if pd.notna(p_cum[w].get(t)) and pd.notna(pet_cum[w].get(t)) else np.nan
             for w in p_cum}) for t in sample_idx}, dtype=float)
        combos = []
        for w in PRECIP_WINDOWS:
            if w <= 24:
                p_w = p_cum[w]
            else:  # 48/72 h: reťaz nahlásených 24h úhrnov, ak snímky existujú
                parts = [p_cum[24].reindex(sample_idx - pd.Timedelta(hours=24 * i))
                         .set_axis(sample_idx) for i in range(w // 24)]
                p_w = pd.concat(parts, axis=1).sum(axis=1, min_count=w // 24)
            predictors = {
                "zrazky": p_w,
                "zrazky_minus_pet": p_w - pet_cum[w].reindex(sample_idx),
                "api_zrazky": api_p,
                "api_cista_bilancia": api_net,
            }
            for resp in RESPONSE_WINDOWS:
                delta = pd.Series({t: (level.get(t + pd.Timedelta(hours=resp), np.nan)
                                       - level.get(t, np.nan)) for t in sample_idx},
                                  dtype=float)
                for pred_name, pred in predictors.items():
                    if pred_name.startswith("api") and w != 24:
                        continue  # API už integruje minulosť; okno 24 h je referenčné
                    c = _corr(pred.reindex(sample_idx), delta)
                    combos.append({"prediktor": pred_name, "okno_zrazok_h": w,
                                   "odozva_h": resp, **c})
        valid = [c for c in combos if c["spearman"] is not None]
        best = max(valid, key=lambda c: abs(c["spearman"])) if valid else None
        # Samostatne: korelácia so samotnými úhrnmi zrážok (bez PET/API).
        precip_only = [c for c in valid if c["prediktor"] == "zrazky"]
        best_precip = (max(precip_only, key=lambda c: abs(c["spearman"]))
                       if precip_only else None)
        canonical = [c for c in combos if c["okno_zrazok_h"] == 24 and c["odozva_h"] == 12]
        ref_precip = next((c for c in canonical if c["prediktor"] == "zrazky"), None)
        max_n = max((c["n"] for c in combos), default=0)
        if valid:
            reason = None
        elif max_n == 0:
            reason = ("žiadna platná dvojica úhrn zrážok / zmena hladiny: "
                      "snímky zrážok alebo história hladiny sa v testovaných "
                      "oknách neprekrývajú (n = 0)")
        else:
            reason = (f"len {max_n} platných párov v najlepšej kombinácii "
                      f"(minimum 30), korelácia sa nepočíta")
        pet_name, alat, alon = aws_coords.get(pet_ind, ("", np.nan, np.nan))
        results.append({
            "station_id": sid, "stanica": name, "tok": river,
            "status": "ok" if valid else "nedostatok vzoriek",
            "dovod": reason,
            "max_n": int(max_n),
            "historia_od": level.index.min().strftime("%Y-%m-%d %H:%M UTC"),
            "historia_do": level.index.max().strftime("%Y-%m-%d %H:%M UTC"),
            "n_hodin_hladiny": int(level.notna().sum()),
            "zrazkove_stanice": pair,
            "pet_aws": {"ind_kli": pet_ind, "name": pet_name,
                        "distance_km": (round(haversine_km(lat, lon, alat, alon), 1)
                                        if pd.notna(alat) else None),
                        "n_hodin_pet": int(pet.notna().sum()),
                        "pet_priemer_mm_den": (round(float(pet.mean() * 24), 2)
                                               if pet.notna().any() else None)},
            "najlepsia_kombinacia": best,
            "najlepsia_kombinacia_uhrny_zrazok": best_precip,
            "referencna_uhrn_24h_12h": ref_precip,
            "referencna_24h_12h": canonical,
            "vsetky_kombinacie": combos,
        })
    # Medián Spearmanových korelácií naprieč stanicami pre referenčné okná.
    summary = {}
    for pred in ("zrazky", "zrazky_minus_pet", "api_zrazky", "api_cista_bilancia"):
        vals = []
        for r in results:
            for c in r.get("referencna_24h_12h", []):
                if c["prediktor"] == pred and c["spearman"] is not None:
                    vals.append(c["spearman"])
        summary[pred] = {
            "median_spearman": round(float(np.median(vals)), 3) if vals else None,
            "pocet_stanic": len(vals),
        }
    # Súhrn samotných úhrnov zrážok: referenčná kombinácia (porovnateľná
    # medzi stanicami) aj najlepšia kombinácia každej stanice (exploračná).
    def _precip_summary(key: str) -> dict:
        vals = [r[key]["spearman"] for r in results
                if r.get(key) and r[key].get("spearman") is not None]
        return {
            "median_spearman": round(float(np.median(vals)), 3) if vals else None,
            "pocet_stanic": len(vals),
            "pocet_spearman_nad_0_3": int(sum(1 for v in vals if v > 0.3)),
            "pocet_spearman_nad_0_5": int(sum(1 for v in vals if v > 0.5)),
        }

    precip_summary = {
        "referencna_uhrn_24h_12h": _precip_summary("referencna_uhrn_24h_12h"),
        "najlepsia_kombinacia": _precip_summary("najlepsia_kombinacia_uhrny_zrazok"),
        "pocet_stanic_s_platnou_korelaciou": int(sum(
            1 for r in results if r.get("najlepsia_kombinacia_uhrny_zrazok"))),
        "pocet_stanic_celkom": len(results),
    }
    return {
        "status": "ok",
        "aktualizovane": pd.Timestamp.now(tz=TZ).strftime("%d.%m.%Y %H:%M"),
        "metodika": {
            "zrazky": ("vážený priemer 8 najbližších zrážkomerných staníc APS2/AWS2 "
                       "z povodia (max 75 km; vodomerné AHS sa nepárujú, zrážky "
                       "nehlásia), váhy 1/(d+5)^2 renormalizované podľa dostupných "
                       f"staníc; vzorka sa zahodí pri dostupnej váhe pod "
                       f"{MIN_PRECIP_WEIGHT_COVERAGE:.0%}; súradnice staníc sú približné"),
            "pet": "FAO-56 Penman-Monteith (hodinová forma) z AWS open dát: teplota, vlhkosť, vietor, tlak, globálne žiarenie resp. slnečný svit; modelový odhad, nie meranie",
            "api": f"API_t = P_t + k·API_(t-1), polčas útlmu {API_HALF_LIFE_H:.0f} h; variant z čistej bilancie používa max(zrážky−PET, 0)",
            "korelacie": "Pearson aj Spearman; prediktor za okno 1–72 h (1–24 h priamo nahlásené SHMÚ úhrny v časoch snímok, 48/72 h reťaz 24h úhrnov), odozva = zmena hladiny za nasledujúcich 3–24 h; n sú snímky s prekrývajúcimi sa oknami, nie nezávislé udalosti",
            "obmedzenia": "exploračná súvislosť, nie kauzalita; regulované toky a manipulácia na VD, topiaci sa sneh a zamrznutá pôda, priestorové rozloženie zrážok mimo spárovaných staníc, veľké povodia (Dunaj) reagujú na zrážky ďaleko mimo Slovenska, krátka história",
        },
        "suhrn_referencne_24h_12h": summary,
        "suhrn_uhrny_zrazok": precip_summary,
        "stanice": results,
    }


# ───────────────────────── HTML ─────────────────────────

def _fmt(v, dec=0, suffix=""):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "–"
    return f"{v:,.{dec}f}".replace(",", " ").replace(".", ",") + suffix


def _arrow(v):
    if v is None:
        return "–"
    return ("▲ " if v > 0 else "▼ " if v < 0 else "■ ") + _fmt(abs(v), 0, " cm")


def html_section(site_dir: Path) -> str:
    """Sekcia na hlavnej stránke + samostatná stránka rieky.html."""
    latest_path = RIVERS_DIR / "latest.json"
    if not latest_path.exists():
        return ""
    latest = json.loads(latest_path.read_text(encoding="utf-8"))
    analysis = {}
    ap = RIVERS_DIR / "analysis.json"
    if ap.exists():
        analysis = json.loads(ap.read_text(encoding="utf-8"))
    site_dir.mkdir(parents=True, exist_ok=True)
    (site_dir / "data").mkdir(exist_ok=True)
    for name in ("latest.json", "analysis.json", "stations.csv", "morning_daily.csv"):
        src = RIVERS_DIR / name
        if src.exists():
            (site_dir / "data" / f"rivers_{name}").write_bytes(src.read_bytes())

    by_id = {s["station_id"]: s for s in latest["stanice"]}
    cards = []
    for sid in ("5140", "9603", "9633"):
        s = by_id.get(sid, {})
        cards.append(
            f'<div class="card"><div class="v">{_fmt(s.get("hladina_cm"), 0, " cm")}</div>'
            f'<div class="l">{html.escape(s.get("stanica", ""))} – {html.escape(s.get("tok", ""))}'
            f'<br>{html.escape(s.get("cas", "–"))} · 24 h: {_arrow(s.get("zmena_24h_cm"))}</div></div>')
    rows = []
    for s in latest["stanice"]:
        pa = s.get("stupen_pa_podla_hladiny")
        pa_txt = "–" if pa is None else (f"{pa}. stupeň" if pa else "pod 1. stupňom")
        stale = "" if s.get("aktualne") else ' <b title="údaj starší než 60 min">⚠ neaktuálne</b>'
        rows.append(
            "<tr>"
            f'<td><a href="{s["url"]}">{html.escape(s["stanica"])}</a>{stale}</td>'
            f'<td>{html.escape(s["tok"])}</td><td>{html.escape(s.get("cas", "–"))}</td>'
            f'<td><b>{_fmt(s.get("hladina_cm"), 0)}</b></td>'
            f'<td>{_arrow(s.get("zmena_6h_cm"))}</td><td>{_arrow(s.get("zmena_24h_cm"))}</td>'
            f'<td>{_fmt(s.get("prietok_m3s_ranne"), 2)}</td>'
            f'<td>{_fmt(s.get("teplota_vody_c"), 1)}</td>'
            f'<td>{pa_txt}<br><small>{_fmt(s.get("pa1_cm"))}/{_fmt(s.get("pa2_cm"))}/{_fmt(s.get("pa3_cm"))} cm</small></td>'
            "</tr>")
    table = ("<table><tr><th>Stanica</th><th>Tok</th><th>Čas merania</th>"
             "<th>Hladina [cm]</th><th>Δ 6 h</th><th>Δ 24 h</th>"
             "<th>Prietok ráno [m³/s]</th><th>Teplota vody [°C]</th>"
             "<th>Povodňová aktivita (hranice 1./2./3.)</th></tr>"
             + "".join(rows) + "</table>")

    labels = {"zrazky": "samotné úhrny zrážok",
              "zrazky_minus_pet": "zrážky − PET",
              "api_zrazky": "API zo zrážok",
              "api_cista_bilancia": "API z čistej bilancie"}

    def _reason(r: dict) -> str:
        return html.escape(r.get("dovod") or r.get("status", "nedostatok dát"))

    # Samostatná tabuľka: korelácia so samotnými úhrnmi zrážok.
    precip_rows = []
    for r in analysis.get("stanice", []):
        best_p = r.get("najlepsia_kombinacia_uhrny_zrazok")
        ref_p = r.get("referencna_uhrn_24h_12h") or {}
        if best_p:
            precip_rows.append(
                "<tr>"
                f'<td>{html.escape(r["stanica"])} – {html.escape(r["tok"])}</td>'
                f'<td>úhrn {best_p["okno_zrazok_h"]} h → Δ {best_p["odozva_h"]} h</td>'
                f'<td>{_fmt(best_p["spearman"], 2)}</td>'
                f'<td>{_fmt(best_p["pearson"], 2)}</td><td>{best_p["n"]}</td>'
                f'<td>{_fmt(ref_p.get("spearman"), 2)}</td>'
                f'<td>{_fmt(ref_p.get("pearson"), 2)}</td>'
                f'<td>{ref_p.get("n", "–")}</td></tr>')
        else:
            precip_rows.append(
                f'<tr><td>{html.escape(r["stanica"])} – {html.escape(r["tok"])}</td>'
                f'<td colspan="7">{_reason(r)}</td></tr>')
    ps = analysis.get("suhrn_uhrny_zrazok", {})
    ps_ref = ps.get("referencna_uhrn_24h_12h", {})
    ps_best = ps.get("najlepsia_kombinacia", {})
    precip_summary_txt = (
        f'Platnú koreláciu so samotnými úhrnmi má '
        f'{ps.get("pocet_stanic_s_platnou_korelaciou", "–")} z '
        f'{ps.get("pocet_stanic_celkom", "–")} staníc. '
        f'Referenčná kombinácia úhrn 24 h → Δ 12 h: medián Spearman '
        f'{_fmt(ps_ref.get("median_spearman"), 2)} '
        f'({ps_ref.get("pocet_stanic", "–")} staníc, '
        f'z toho {ps_ref.get("pocet_spearman_nad_0_3", "–")} nad 0,3 a '
        f'{ps_ref.get("pocet_spearman_nad_0_5", "–")} nad 0,5). '
        f'Najlepšia kombinácia každej stanice: medián Spearman '
        f'{_fmt(ps_best.get("median_spearman"), 2)} '
        f'({ps_best.get("pocet_stanic", "–")} staníc, '
        f'z toho {ps_best.get("pocet_spearman_nad_0_3", "–")} nad 0,3 a '
        f'{ps_best.get("pocet_spearman_nad_0_5", "–")} nad 0,5) – '
        f'táto hodnota je výberom najlepšieho okna nadhodnotená.')

    corr_rows = []
    for r in analysis.get("stanice", []):
        best = r.get("najlepsia_kombinacia")
        pet = r.get("pet_aws", {})
        if best:
            corr_rows.append(
                "<tr>"
                f'<td>{html.escape(r["stanica"])} – {html.escape(r["tok"])}</td>'
                f'<td>{html.escape(labels.get(best["prediktor"], best["prediktor"]))}</td>'
                f'<td>{best["okno_zrazok_h"]} h → Δ {best["odozva_h"]} h</td>'
                f'<td>{_fmt(best["spearman"], 2)}</td><td>{_fmt(best["pearson"], 2)}</td>'
                f'<td>{best["n"]}</td>'
                f'<td>{_fmt(pet.get("pet_priemer_mm_den"), 2)} mm/deň<br>'
                f'<small>{html.escape(str(pet.get("name", "")))} ({_fmt(pet.get("distance_km"), 1)} km)</small></td>'
                "</tr>")
        else:
            corr_rows.append(
                f'<tr><td>{html.escape(r["stanica"])} – {html.escape(r["tok"])}</td>'
                f'<td colspan="6">{_reason(r)}</td></tr>')
    summary = analysis.get("suhrn_referencne_24h_12h", {})
    summary_txt = "; ".join(
        f'{labels.get(k, k)}: medián Spearman {_fmt(v.get("median_spearman"), 2)} '
        f'({v.get("pocet_stanic")} staníc)' for k, v in summary.items())
    body = f"""
<h2>🌊 Stav riek (SHMÚ)</h2>
<p>Operatívne, nekorigované merania SHMÚ, aktualizované každých 15 minút
(posledná aktualizácia {html.escape(latest.get("aktualizovane", ""))}).
Prietok je z ranného spravodajstva SHMÚ o 06:00, nie z 15-minútových meraní.
Prekročenie hranice stupňa povodňovej aktivity neznamená, že stupeň bol vyhlásený.
Zdroj: <a href="{latest["zdroj_url"]}">SHMÚ – vodomerné stanice</a>.</p>
<div class="cards">{''.join(cards)}</div>
<div style="overflow-x:auto">{table}</div>
<p><a href="rieky.html">Detail: súvislosť so zrážkami a odparovaním (PET, API)</a> ·
<a href="data/rivers_latest.json">latest.json</a> ·
<a href="data/rivers_analysis.json">analysis.json</a> ·
<a href="data/rivers_morning_daily.csv">ranné prietoky CSV</a></p>
"""
    detail = f"""
<h1>🌊 Rieky, zrážky a odparovanie</h1>
<p><a href="index.html">← späť na zrážky</a></p>
{body}
<h2>Korelácia s úhrnmi zrážok</h2>
<p>Pre každú stanicu je uvedená najlepšia kombinácia <b>samotného úhrnu
zrážok</b> (okno 1/3/6/12/24/48/72 h) voči následnej zmene hladiny
(Δ 3/6/12/24 h) a zároveň rovnaká referenčná kombinácia
<b>úhrn 24 h → Δ 12 h</b> pre všetky stanice, aby sa dali porovnávať
bez výberu najpriaznivejšieho okna. Zrážky sú vážený priemer
8 najbližších zrážkomerných staníc APS2/AWS2 z povodia; váhy sa
renormalizujú podľa dostupných staníc a vzorka sa zahodí, ak dostupná
váha klesne pod 50 %.</p>
<p>{html.escape(precip_summary_txt)}</p>
<div style="overflow-x:auto"><table>
<tr><th>Stanica</th><th>Najlepší úhrn → odozva</th><th>Spearman</th>
<th>Pearson</th><th>n</th><th>Referenčný 24 h → Δ 12 h: Spearman</th>
<th>Pearson</th><th>n</th></tr>
{''.join(precip_rows)}</table></div>
<p>Ide o <b>exploračnú súvislosť, nie dôkaz kauzality</b>: okná sa
prekrývajú, n nie sú nezávislé povodňové udalosti, história je zatiaľ
krátka a zimná a vzťah prekrýva regulácia tokov, manipulácia na vodných
dielach, topiaci sa sneh a zamrznutá pôda. Veľké toky (Dunaj) reagujú
najmä na zrážky mimo Slovenska.</p>
<h2>Súvislosť so zrážkami a odparovaním</h2>
<p>Pre každú stanicu sa porovnáva následná zmena hladiny so štyrmi prediktormi:
samotné zrážky, čistá bilancia <b>zrážky − PET</b>, index predchádzajúceho
nasýtenia <b>API</b> zo zrážok a API z čistej bilancie. PET (potenciálna
evapotranspirácia) je <b>modelový odhad</b> podľa FAO-56 Penman-Monteith
z teploty, vlhkosti, vetra, tlaku a globálneho žiarenia AWS staníc SHMÚ
open dát (CC BY 4.0), nie priame meranie skutočného odparovania.
V zime, pri snehu a zamrznutej pôde môže byť skutočné odparovanie výrazne
nižšie než PET; regulované toky a manipulácia na vodných dielach súvislosť
so zrážkami prekrývajú.</p>
<p><b>Referenčné porovnanie (zrážky 24 h → zmena hladiny za ďalších 12 h):</b>
{html.escape(summary_txt)}</p>
<div style="overflow-x:auto"><table>
<tr><th>Stanica</th><th>Najlepší prediktor</th><th>Okno → odozva</th>
<th>Spearman</th><th>Pearson</th><th>n</th><th>PET (priemer)</th></tr>
{''.join(corr_rows)}</table></div>
<p>„Najlepší“ znamená najvyššiu absolútnu Spearmanovu koreláciu spomedzi
testovaných okien; pri mnohých kombináciách a krátkej histórii ide o
exploračný výsledok, nie dôkaz kauzality. n sú časy zrážkových snímok
s prekrývajúcimi sa oknami, nie nezávislé povodňové udalosti.
Zrážky sú vážený priemer 8 najbližších zrážkomerných staníc APS2/AWS2
z povodia (vodomerné AHS sa nepárujú, zrážky nehlásia);
veľké toky (Dunaj) reagujú najmä na zrážky mimo Slovenska.</p>
<p>Metodika a všetky kombinácie: <a href="data/rivers_analysis.json">analysis.json</a>.</p>
"""
    # CSS zdieľa hlavná stránka; samostatná stránka si ho prevezme z indexu,
    # ak existuje, inak použije minimálny štýl.
    css = ""
    index = site_dir / "index.html"
    if index.exists():
        m = re.search(r"<style>(.*?)</style>", index.read_text(encoding="utf-8"), re.S)
        css = m.group(1) if m else ""
    (site_dir / "rieky.html").write_text(
        '<!doctype html><html lang="sk"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>Rieky – SHMÚ</title><style>{css}</style>{detail}",
        encoding="utf-8")
    return body


if __name__ == "__main__":
    collect_rivers()
