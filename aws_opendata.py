#!/usr/bin/env python3
"""Hybridný zber zrážok z SHMÚ open dát (opendata.shmu.sk, CC BY 4.0).

Minútové dáta automatických staníc (AWS):
  meteorology/climate/now/data/YYYYMMDD/aws1min - YYYY-MM-DD HH-MM-00.json
Nový súbor každých 5 minút; názov súboru je v lokálnom čase
(Europe/Bratislava), pole `minuta` je v UTC (overené 24. 12. 2026
porovnaním 1 h úhrnu stanice Bratislava-Koliba s page=838:
open dáta 0,63 mm vs. stránka 0,6 mm pre tú istú hodinu; metadáta
uvádzajú SEC, hodnoty však sedia na UTC).

Ukladá sa len zrážkový úhrn a trvanie za minútu:
  data/aws1min/YYYY-MM-DD.csv   minuta_utc,ind_kli,zra_uhrn,zra_trv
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
    with ThreadPoolExecutor(max_workers=8) as ex:
        for data in ex.map(_fetch_file, times):
            for rec in data:
                if int(rec["ind_kli"]) in WEATHER_STATIONS:
                    prev = weather.get(int(rec["ind_kli"]))
                    if prev is None or rec["minuta"] > prev["minuta"]:
                        weather[int(rec["ind_kli"])] = rec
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
        write_weather_json(weather)
    except Exception as e:  # počasie pre dashboard nesmie zhodiť zber zrážok
        print(f"::warning::pocasie-ba.json sa nepodarilo zapísať: {e}")
    return added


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
