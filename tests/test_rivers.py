import math

import numpy as np
import pandas as pd

import aws_opendata
import rivers


DETAIL = """
<html><body><table>
<tr><td>Názov stanice:</td><td>Miňovce</td></tr>
<tr><td>Tok:</td><td>Ondava</td></tr>
<tr><td>Región:</td><td>Košický región</td></tr>
<tr><td>Oblasť:</td><td>Ondava</td></tr>
<tr><td>Hranica pre 1. stupeň PA:</td><td>320 cm</td></tr>
<tr><td>Hranica pre 2. stupeň PA:</td><td>400 cm</td></tr>
<tr><td>Hranica pre 3. stupeň PA:</td><td>500 cm</td></tr>
</table>
<script>var base_serie = {name:'Meraný vodný stav', data:[[1797292800000,69],[1797293700000,70]]};</script>
<table><tr><td>15.12.2026 00:00</td><td>69</td><td>2.5</td></tr></table>
</body></html>
"""


def test_parse_detail():
    det = rivers.parse_detail(DETAIL, "9603")
    assert det["name"] == "Miňovce"
    assert det["river"] == "Ondava"
    assert det["thresholds_cm"] == [320, 400, 500]
    assert [v for _, v in det["points"]] == [69, 70]
    # epoch nesie lokálny čas; v decembri je UTC o hodinu menej
    assert det["points"][0][0].hour == 23


def test_parse_morning():
    page = """
    <p>Situácia na slovenských tokoch dňa 25.12.2026 o 6:00</p>
    <table><tr><td><a href="?page=765&station_id=5140">Bratislava - Dunaj</a></td>
    <td>309</td><td>-7</td><td>-</td><td>5.1</td><td>3.1</td><td>16.7</td>
    <td>-</td><td>Polojasno</td><td>0</td></tr></table>
    """
    when, rows = rivers.parse_morning(page)
    assert when is not None and rows["5140"]["level_cm"] == 309
    assert rows["5140"]["flow_m3s"] is None


def test_api_decay_and_cumulative():
    api = rivers.api_series(pd.Series([10.0, 0.0, 0.0]))
    assert api.iloc[0] == 10
    assert 0 < api.iloc[2] < api.iloc[1] < 10
    # konštantný dážď 24 mm/deň -> API rádovo 4x denný úhrn
    val = rivers._api_from_cumulative({1: 1, 3: 3, 6: 6, 12: 12, 24: 24})
    assert 80 < val < 120


def test_pet_summer_day_positive_winter_lower():
    hours = pd.date_range("2026-07-15 00:00", periods=24, freq="h", tz="UTC")
    met = pd.DataFrame({
        "hour": hours, "t_c": 25.0, "rh_pct": 50.0, "wind_ms": 2.0,
        "pressure_hpa": 1000.0,
        "zglo_wm2": [max(0, 800 * math.sin(math.pi * (h - 4) / 14)) if 4 <= h <= 18 else 0
                     for h in range(24)],
        "sunshine_s": 3600.0,
    })
    pet = rivers.pet_hourly(met, 48.14, 17.11)
    assert 3 < pet.sum() < 8  # typický letný deň FAO-56 ET0 [mm/deň]
    met_w = met.copy()
    met_w["hour"] = pd.date_range("2026-12-15 00:00", periods=24, freq="h", tz="UTC")
    met_w["t_c"] = 2.0
    met_w["rh_pct"] = 90.0
    met_w["zglo_wm2"] = [max(0, 120 * math.sin(math.pi * (h - 7) / 8)) if 7 <= h <= 15 else 0
                         for h in range(24)]
    pet_w = rivers.pet_hourly(met_w, 48.14, 17.11)
    assert 0 <= pet_w.sum() < pet.sum() / 3


def test_met_aggregation_and_merge():
    recs = [
        {"minuta": "2026-12-25T07:01:00", "ind_kli": 11813, "t": 4.0,
         "vlh_rel": 80, "vie_pr_rych": 2, "tlak": 1000, "zglo": 10,
         "sln_trv": 60, "sneh_pokr": 0, "vlh_pod10": 30, "t_pod10": 5},
        {"minuta": "2026-12-25T07:02:00", "ind_kli": 11813, "t": 6.0,
         "vlh_rel": 90, "vie_pr_rych": 4, "tlak": 1002, "zglo": 20,
         "sln_trv": 30, "sneh_pokr": 0, "vlh_pod10": 32, "t_pod10": 5},
    ]
    agg = aws_opendata.aggregate_met_records(recs)
    assert agg.iloc[0]["hour_utc"] == "2026-12-25T07:00:00Z"
    assert agg.iloc[0]["t_c"] == 5.0 and agg.iloc[0]["n_min"] == 2
    merged = aws_opendata._merge_met(agg, agg.assign(n_min=2, t_c=7.0))
    assert merged.iloc[0]["n_min"] == 4 and merged.iloc[0]["t_c"] == 6.0


def test_precip_pairing_only_aps_aws_not_ahs():
    # AHS vodomerná stanica priamo pri profile nesmie do párovania vstúpiť,
    # aj keď je najbližšia – zrážky v snímkach nehlási.
    stations = pd.DataFrame([
        {"station_id": "AHS9603", "name": "Miňovce – Ondava", "type": "AHS",
         "basin": "Bodrog", "lat": 49.13, "lon": 21.65},
        {"station_id": "APS210001", "name": "Blízka APS", "type": "APS2",
         "basin": "Bodrog", "lat": 49.14, "lon": 21.66},
        {"station_id": "AWS211001", "name": "Blízka AWS", "type": "AWS2",
         "basin": "Bodrog", "lat": 49.15, "lon": 21.67},
    ])
    pairing = rivers.precip_pairing(stations)
    for pair in pairing.values():
        assert pair, "párovanie nesmie byť prázdne"
        assert all(p["type"] in ("APS2", "AWS2") for p in pair)
        assert all(not p["station_id"].startswith("AHS") for p in pair)


def test_weighted_precip_renormalizes_available_weights():
    frame = pd.DataFrame({
        "A": [10.0, 10.0, np.nan],
        "B": [20.0, np.nan, np.nan],
        "C": [30.0, np.nan, 30.0],
    })
    weights = np.array([0.6, 0.2, 0.2])
    out = rivers.weighted_precip(frame, ["A", "B", "C"], weights)
    assert out.iloc[0] == 16.0            # všetky dostupné
    assert out.iloc[1] == 10.0            # renormalizácia: len A (60 % váhy)
    assert np.isnan(out.iloc[2])          # len C = 20 % váhy < 50 % prah
