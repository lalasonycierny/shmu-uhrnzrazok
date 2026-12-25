#!/usr/bin/env python3
"""Hybridný zber zrážok z SHMÚ open dát (opendata.shmu.sk, CC BY 4.0).

Minútové dáta automatických staníc (AWS):
  meteorology/climate/now/data/YYYYMMDD/aws1min - YYYY-MM-DD HH-MM-00.json
Nový súbor každých 5 minút; názov súboru je v lokálnom čase
(Europe/Bratislava), pole `minuta` je v UTC (overené 24. 12. 2026
porovnaním 1 h úhrnu stanice Bratislava-Koliba s page=838:
open dáta 0,63 mm vs. stránka 0,6 mm pre tú istú hodinu; metadáta
uvádzajú SEC, hodnoty však sedia na UTC).

Ukladá sa zrážkový úhrn a trvanie za minútu:
  data/aws1min/YYYY-MM-DD.csv   minuta_utc,ind_kli,zra_uhrn,zra_trv
Pre vybrané AWS stanice pri riekach sa navyše ukladajú hodinové priemery
teploty, vlhkosti, vetra, tlaku, globálneho žiarenia, slnečného svitu,
snehu a pôdnej vlhkosti/teploty pre výpočet PET (FAO-56):
  data/rivers/met_hourly/YYYY-MM.csv
Existujúca história zo scrapovania page=838 sa nemení; hustá sieť
APS2/AHS na open data serveri nie je, preto scraping zostáva doplnkom.
"""
from __future__ import annotations

import html
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

BASE = "https://opendata.shmu.sk/meteorology/climate/now/data"
UA = "shmu-uhrnzrazok/1.0 (github.com/lalasonycierny/shmu-uhrnzrazok)"
TZ = ZoneInfo("Europe/Bratislava")
ROOT = Path(__file__).resolve().parent
AWS_DIR = ROOT / "data" / "aws1min"
COLS = ["minuta_utc", "ind_kli", "zra_uhrn", "zra_trv"]
WINDOWS_MIN = [10, 60, 180, 360, 720, 1440]
WINDOW_LABELS = {10: "10min", 60: "1h", 180: "3h", 360: "6h", 720: "12h", 1440: "24h"}
# AWS stanice párované k riečnym staniciam v rivers.py (najbližšie so
# žiarením zglo). Pri zmene výberu riek aktualizovať aj tento zoznam.
PET_MET_STATIONS = {11812, 11813, 11855, 11857, 11858, 11868, 11878, 11880,
                    11883, 11898, 11934, 11944, 11958, 11968, 11976, 11978,
                    11993}
MET_DIR = ROOT / "data" / "rivers" / "met_hourly"
MET_STATE = ROOT / "data" / "rivers" / "met_state.json"
MET_COLS = ["hour_utc", "ind_kli", "n_min", "t_c", "rh_pct", "wind_ms",
            "pressure_hpa", "zglo_wm2", "zglo_n", "sunshine_s", "snow_cm",
            "soil_moist10_pct", "soil_temp10_c"]


def _file_url(local_t: datetime) -> str:
    return f"{BASE}/{local_t:%Y%m%d}/aws1min - {local_t:%Y-%m-%d %H-%M}-00.json"


def _fetch_file(local_t: datetime) -> list[dict]:
    """Stiahne jeden 5-minútový súbor; pri 404/chybe vráti prázdny zoznam."""
    try:
        r = requests.get(_file_url(local_t), headers={"User-Agent": UA}, timeout=30)
        if r.status_code != 200:
            return []
        return r.json().get("data", [])
    except Exception:
        return []


def last_stored_minute() -> pd.Timestamp | None:
    if not AWS_DIR.exists():
        return None
    files = sorted(AWS_DIR.glob("*.csv"))
    if not files:
        return None
    try:
        df = pd.read_csv(files[-1], usecols=["minuta_utc"])
        if df.empty:
            return None
        return pd.Timestamp(df["minuta_utc"].max(), tz="UTC")
    except Exception:
        return None


def collect_aws(hours_back_first_run: int = 24, max_lookback_hours: int = 72) -> int:
    """Stiahne aws1min súbory od posledného uloženého záznamu po súčasnosť.

    Pri prvom behu posledných `hours_back_first_run` hodín. Vracia počet
    nových riadkov. Vyhodí výnimku, ak sa nepodarí stiahnuť nič a zároveň
    neexistujú žiadne uložené dáta (volajúci to má zachytiť ako varovanie).
    """
    now_utc = datetime.now(timezone.utc)
    last = last_stored_minute()
    if last is None:
        start_utc = now_utc - timedelta(hours=hours_back_first_run)
    else:
        start_utc = max(last.to_pydatetime() - timedelta(minutes=15),
                        now_utc - timedelta(hours=max_lookback_hours))
    # názvy súborov sú v lokálnom čase; každý súbor nesie ~5 nových minút
    start_local = start_utc.astimezone(TZ).replace(second=0, microsecond=0)
    start_local -= timedelta(minutes=start_local.minute % 5)
    end_local = now_utc.astimezone(TZ).replace(second=0, microsecond=0)
    times = []
    t = start_local
    while t <= end_local:
        times.append(t)
        t += timedelta(minutes=5)
    rows: dict[tuple[str, int], dict] = {}
    weather: dict[int, dict] = {}
    met_records: dict[tuple[str, int], dict] = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for data in ex.map(_fetch_file, times):
            for rec in data:
                if int(rec["ind_kli"]) in WEATHER_STATIONS:
                    prev = weather.get(int(rec["ind_kli"]))
                    if prev is None or rec["minuta"] > prev["minuta"]:
                        weather[int(rec["ind_kli"])] = rec
                if int(rec["ind_kli"]) in PET_MET_STATIONS:
                    met_records[(rec["minuta"], int(rec["ind_kli"]))] = rec
                if rec.get("zra_uhrn") is None and rec.get("zra_trv") is None:
                    continue
                key = (rec["minuta"], int(rec["ind_kli"]))
                rows[key] = {"minuta_utc": rec["minuta"], "ind_kli": int(rec["ind_kli"]),
                             "zra_uhrn": rec.get("zra_uhrn"), "zra_trv": rec.get("zra_trv")}
    if not rows:
        raise RuntimeError("z open data servera sa nepodarilo stiahnuť žiadne dáta")
    new = pd.DataFrame(rows.values(), columns=COLS)
    AWS_DIR.mkdir(parents=True, exist_ok=True)
    added = 0
    for day, grp in new.groupby(new["minuta_utc"].str[:10]):
        path = AWS_DIR / f"{day}.csv"
        if path.exists():
            old = pd.read_csv(path, dtype={"ind_kli": int})
            merged = pd.concat([old, grp], ignore_index=True)
        else:
            merged = grp
        merged = (merged.drop_duplicates(["minuta_utc", "ind_kli"], keep="last")
                        .sort_values(["minuta_utc", "ind_kli"]))
        added += len(merged) - (len(old) if path.exists() else 0)
        merged.to_csv(path, index=False)
    print(f"[aws] stiahnutých {len(times)} súborov, nových riadkov: {added}, "
          f"posledná minúta: {new['minuta_utc'].max()} UTC")
    try:
        update_met_hourly(list(met_records.values()))
    except Exception as e:  # PET vstupy nesmú zhodiť zber zrážok
        print(f"::warning::met_hourly sa nepodarilo aktualizovať: {e}")
    try:
        write_weather_json(weather)
    except Exception as e:  # počasie pre dashboard nesmie zhodiť zber zrážok
        print(f"::warning::pocasie-ba.json sa nepodarilo zapísať: {e}")
    return added

def _mean(vals):
    vals = [float(v) for v in vals if v is not None]
    return round(sum(vals) / len(vals), 3) if vals else None


def aggregate_met_records(records: list[dict]) -> pd.DataFrame:
    """Minútové AWS záznamy -> hodinové priemery pre PET.

    Hodina je začiatok intervalu v UTC (minuta 07:24 patrí do hodiny
    07:00). sunshine_s je súčet sekúnd slnečného svitu za spracované
    minúty; pri vzorkovanom backfille je n_min < 60 a hodnota je
    úmerne nižšia, preto sa pri výpočte PET preferuje zglo.
    """
    groups: dict[tuple[str, int], list[dict]] = {}
    for rec in records:
        hour = rec["minuta"][:13] + ":00:00Z"
        groups.setdefault((hour, int(rec["ind_kli"])), []).append(rec)
    rows = []
    for (hour, ind), recs in sorted(groups.items()):
        rows.append({
            "hour_utc": hour, "ind_kli": ind, "n_min": len(recs),
            "t_c": _mean(r.get("t") for r in recs),
            "rh_pct": _mean(r.get("vlh_rel") for r in recs),
            "wind_ms": _mean(r.get("vie_pr_rych") for r in recs),
            "pressure_hpa": _mean(r.get("tlak") for r in recs),
            "zglo_wm2": _mean(r.get("zglo") for r in recs),
            "zglo_n": sum(1 for r in recs if r.get("zglo") is not None),
            "sunshine_s": round(sum(float(r.get("sln_trv") or 0) for r in recs), 1),
            "snow_cm": _mean(r.get("sneh_pokr") for r in recs),
            "soil_moist10_pct": _mean(r.get("vlh_pod10") for r in recs),
            "soil_temp10_c": _mean(r.get("t_pod10") for r in recs),
        })
    return pd.DataFrame(rows, columns=MET_COLS)


def _merge_met(old: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
    """Vážené zlúčenie hodinových priemerov podľa počtu minút."""
    if old.empty:
        return new
    merged = pd.concat([old, new], ignore_index=True)
    out = []
    mean_cols = ["t_c", "rh_pct", "wind_ms", "pressure_hpa", "snow_cm",
                 "soil_moist10_pct", "soil_temp10_c"]
    for (hour, ind), grp in merged.groupby(["hour_utc", "ind_kli"]):
        if len(grp) == 1:
            out.append(grp.iloc[0].to_dict())
            continue
        row = {"hour_utc": hour, "ind_kli": ind, "n_min": int(grp.n_min.sum())}
        for col in mean_cols:
            vals = grp.dropna(subset=[col])
            row[col] = (round(float((vals[col] * vals.n_min).sum() / vals.n_min.sum()), 3)
                        if len(vals) else None)
        zg = grp.dropna(subset=["zglo_wm2"])
        row["zglo_wm2"] = (round(float((zg.zglo_wm2 * zg.zglo_n).sum() / zg.zglo_n.sum()), 3)
                           if len(zg) and zg.zglo_n.sum() else None)
        row["zglo_n"] = int(grp.zglo_n.fillna(0).sum())
        row["sunshine_s"] = round(float(grp.sunshine_s.fillna(0).sum()), 1)
        out.append(row)
    return pd.DataFrame(out, columns=MET_COLS).sort_values(["hour_utc", "ind_kli"])


def update_met_hourly(records: list[dict]) -> int:
    """Doplní hodinové PET vstupy; stav bráni dvojitému započítaniu minút."""
    if not records:
        return 0
    last_done = None
    if MET_STATE.exists():
        try:
            last_done = json.loads(MET_STATE.read_text(encoding="utf-8")).get("last_minute_utc")
        except Exception:
            last_done = None
    if last_done:
        fresh = [r for r in records if r["minuta"] > last_done]
    else:
        # Bez stavu spracovať len posledných 20 minút, aby sa pri strate
        # stavu nezapočítala celá stiahnutá história druhýkrát.
        newest = max(r["minuta"] for r in records)
        cutoff = (pd.Timestamp(newest, tz="UTC") - pd.Timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%S")
        fresh = [r for r in records if r["minuta"] > cutoff]
    if not fresh:
        return 0
    agg = aggregate_met_records(fresh)
    MET_DIR.mkdir(parents=True, exist_ok=True)
    for month, grp in agg.groupby(agg.hour_utc.str[:7]):
        path = MET_DIR / f"{month}.csv"
        old = pd.read_csv(path) if path.exists() and path.stat().st_size else pd.DataFrame(columns=MET_COLS)
        _merge_met(old, grp).to_csv(path, index=False)
    MET_STATE.parent.mkdir(parents=True, exist_ok=True)
    MET_STATE.write_text(json.dumps(
        {"last_minute_utc": max(r["minuta"] for r in fresh)}, indent=1), encoding="utf-8")
    print(f"[aws] met_hourly: {len(fresh)} minút, {len(agg)} hodinových riadkov")
    return len(fresh)


# Stanice pre kartu počasia v dashboarde. Mlynská dolina (11810) v open
# dátach chýba, najbližšia dostupná k Dúbravke je Koliba, záloha letisko.
WEATHER_STATIONS = {11813: "Bratislava - Koliba", 11816: "Bratislava - letisko"}


def write_weather_json(weather: dict[int, dict]) -> None:
    """Zapíše data/pocasie-ba.json s posledným meraním bratislavských staníc."""
    if not weather:
        return
    df = load_aws(hours=2)
    stations = []
    for ind, name in WEATHER_STATIONS.items():
        rec = weather.get(ind)
        if rec is None:
            continue
        last = pd.Timestamp(rec["minuta"], tz="UTC")
        grp = df[(df["ind_kli"] == ind) &
                 (df["minuta_utc"] > last - pd.Timedelta(minutes=60)) &
                 (df["minuta_utc"] <= last)]
        stations.append({
            "ind_kli": ind, "stanica": name,
            "cas_utc": rec["minuta"],
            "cas": last.tz_convert(TZ).strftime("%d.%m.%Y %H:%M"),
            "teplota": rec.get("t"), "vlhkost": rec.get("vlh_rel"),
            "tlak": rec.get("tlak"),
            "vietor": rec.get("vie_pr_rych"), "narazy": rec.get("vie_max_rych"),
            "smer_vetra": rec.get("vie_pr_smer"),
            "zrazky_1h": round(float(grp["zra_uhrn"].sum()), 2) if len(grp) >= 48 else None,
            "sneh_cm": rec.get("sneh_pokr"), "dohladnost_m": rec.get("dohl"),
        })
    if not stations:
        return
    out = {"zdroj": "SHMÚ open data (CC BY 4.0), opendata.shmu.sk",
           "stanice": stations}
    path = ROOT / "data" / "pocasie-ba.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[aws] pocasie-ba.json: {len(stations)} staníc")


def load_aws(hours: int = 25) -> pd.DataFrame:
    """Načíta uložené minútové dáta za posledných `hours` hodín (UTC)."""
    if not AWS_DIR.exists():
        return pd.DataFrame(columns=COLS)
    cutoff = pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=hours)
    frames = []
    for path in sorted(AWS_DIR.glob("*.csv"))[-3:]:
        try:
            frames.append(pd.read_csv(path))
        except Exception:
            continue
    if not frames:
        return pd.DataFrame(columns=COLS)
    df = pd.concat(frames, ignore_index=True)
    df["minuta_utc"] = pd.to_datetime(df["minuta_utc"], utc=True)
    return df[df["minuta_utc"] > cutoff].sort_values("minuta_utc")


def windows_table(df: pd.DataFrame | None = None) -> tuple[pd.DataFrame, pd.Timestamp | None]:
    """Úhrny 10 min – 24 h a intenzita dažďa po staniciach k poslednej minúte."""
    if df is None:
        df = load_aws()
    if df.empty:
        return pd.DataFrame(), None
    last = df["minuta_utc"].max()
    out = {}
    for ind, grp in df.groupby("ind_kli"):
        own_last = grp["minuta_utc"].max()  # stanice hlásia s rôznym oneskorením
        row = {}
        for w in WINDOWS_MIN:
            sel = grp[(grp["minuta_utc"] > own_last - pd.Timedelta(minutes=w)) &
                      (grp["minuta_utc"] <= own_last)]
            # okno považujeme za platné, ak je pokryté aspoň na 80 %
            row[WINDOW_LABELS[w]] = round(sel["zra_uhrn"].sum(), 2) if len(sel) >= 0.8 * w else None
        row["intenzita_mm_h"] = round(row["10min"] * 6, 1) if row["10min"] is not None else None
        row["minut_24h"] = int(((grp["minuta_utc"] > own_last - pd.Timedelta(hours=24))).sum())
        out[ind] = row
    tab = pd.DataFrame.from_dict(out, orient="index")
    tab.index.name = "ind_kli"
    return tab, last


def html_section(names: dict[str, str], site_dir: Path) -> str:
    """HTML sekcia pre stránku; `names` mapuje station_id (AWS2+ind_kli) na názov."""
    tab, last = windows_table()
    if tab.empty or last is None:
        return ""
    tab = tab.copy()
    tab.insert(0, "stanica", [names.get(f"AWS2{ind}", str(ind)) for ind in tab.index])
    site_dir.mkdir(parents=True, exist_ok=True)
    (site_dir / "data").mkdir(exist_ok=True)
    tab.to_csv(site_dir / "data" / "aws_windows.csv", index_label="ind_kli")
    last_local = last.tz_convert(TZ)
    top = tab.dropna(subset=["1h"]).nlargest(15, "1h")
    ba = tab[tab["stanica"].str.contains("Bratislava", na=False)]
    cols = ["stanica", "10min", "1h", "3h", "6h", "12h", "24h", "intenzita_mm_h"]

    def table(frame: pd.DataFrame) -> str:
        head = "".join(f"<th>{html.escape(c)}</th>" for c in cols)
        body = ""
        for _, r in frame.iterrows():
            cells = [f"<td>{html.escape(str(r['stanica']))}</td>"]
            for c in cols[1:]:
                v = r[c]
                cells.append(f"<td>{'–' if pd.isna(v) else f'{v:.2f}' if c != 'intenzita_mm_h' else f'{v:.1f}'}</td>")
            body += "<tr>" + "".join(cells) + "</tr>"
        return f"<table><tr>{head}</tr>{body}</table>"

    parts = [
        f"<h2>Minútové dáta AWS (k {last_local:%d.%m.%Y %H:%M})</h2>",
        "<p>Zdroj: SHMÚ open data (CC BY 4.0), "
        '<a href="https://opendata.shmu.sk">opendata.shmu.sk</a>; '
        f"{len(tab)} automatických staníc, úhrny počítané z minútových hodnôt, "
        "intenzita = 10-minútový úhrn × 6. Hustá sieť APS2/AHS je v tabuľkách vyššie.</p>",
    ]
    if not ba.empty:
        parts += ["<h3>Bratislava</h3>", table(ba)]
    parts += ["<h3>Top 15 staníc – 1 h</h3>", table(top),
              '<p><a href="data/aws_windows.csv">aws_windows.csv</a> (všetky stanice)</p>']
    return "\n".join(parts)


if __name__ == "__main__":
    try:
        collect_aws()
        tab, last = windows_table()
        print(tab.head(10).to_string())
        print("posledná minúta:", last)
    except Exception as e:  # noqa: BLE001
        print(f"::warning::zber z open dát zlyhal: {e}", file=sys.stderr)
        sys.exit(1)
