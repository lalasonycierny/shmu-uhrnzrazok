# shmu-uhrnzrazok

Hodinový zber úhrnov zrážok zo SHMÚ ([Zrážkomerné stanice](https://www.shmu.sk/sk/?page=838))
a výpočet krátkodobých a dlhodobých štatistík. Údaje SHMÚ sú operatívne, nekorigované.

| Súbor | Čo robí |
|---|---|
| `collect.py` | stiahne stránku, uloží `data/raw/YYYY-MM.csv` (UTC) a `data/stations.csv` |
| `stats.py short` | posledných 72 h → `stats/short_term.md`, `.json`, `short_term_stations.csv`, `hourly_national_72h.csv` |
| `stats.py long` | celá história → `stats/long_term.md`, `stats/long_term/*.csv` |
| `.github/workflows/hourly.yml` | spúšťa všetko každú hodinu a commitne výsledok |

## Spustenie lokálne
```bash
pip install -r requirements.txt
python collect.py
python stats.py all
```
Bez GitHub Actions (vlastný server): `10 * * * * cd /cesta/k/repo && python collect.py && python stats.py short`

## Ako sa počítajú okná
* **1h–24h**: hodnoty, ktoré SHMÚ uvádza priamo (nezávisia od vynechaných behov).
* **48h, 72h**: súčet hodinových hodnôt, ak je okno pokryté aspoň na 90 %; inak súčet nahlásených 24h hodnôt (t, t−24h, t−48h).
* **Denný úhrn**: 24h hodnota o polnoci lokálneho času; ak chýba, súčet hodín (aspoň 22 z 24).
* Mesačné/ročné štatistiky len z úplných období (≥ 90 % dní). Mokrý deň ≥ 1 mm, mokrá hodina ≥ 0,1 mm.

Čas v dátach je UTC (`obs_time`), SHMÚ zverejňuje lokálny čas (Europe/Bratislava).

## Hybridný zber z open dát (od 24. 12. 2026)

Popri scrapovaní stránky sa sťahujú minútové dáta automatických staníc
z [opendata.shmu.sk](https://opendata.shmu.sk) (SHMÚ open data, CC BY 4.0):
`aws_opendata.py` ukladá `data/aws1min/YYYY-MM-DD.csv`
(minuta_utc, ind_kli, zra_uhrn, zra_trv) a na stránke zobrazuje okná
10 min / 1 h / 3 h / 6 h / 12 h / 24 h a intenzitu dažďa pre ~94 AWS
staníc. Hustá sieť APS2/AHS na open data serveri nie je, preto scraping
page=838 zostáva ako doplnok. Ak jeden zdroj zlyhá, beh pokračuje s druhým.

## Stav riek a súvislosť so zrážkami a odparovaním

`rivers.py` v tom istom 15-minútovom behu sťahuje vybraných 24 vodomerných
staníc SHMÚ naprieč povodiami Slovenska (Dunaj, Morava, Váh, Orava, Kysuca,
Nitra, Hron, Ipeľ, Slaná, Poprad, Hornád, Bodva, Laborec, Latorica, Ondava
vrátane Miňoviec nad Domašou a Hencoviec pod ňou, Bodrog) z oficiálnych
detailov staníc `https://www.shmu.sk/sk/?page=765&station_id=...`.
Zobrazuje hladinu, čas merania, zmeny za 1–72 h, teplotu vody, hranice
stupňov povodňovej aktivity a prietok z ranného spravodajstva SHMÚ
(`?page=110`, spravidla 06:00; nie všetky stanice majú Q). Údaje SHMÚ sú
operatívne a nekorigované; web SHMÚ uvádza, že jeho informácie sú jeho
duševným vlastníctvom a bez súhlasu sa nemajú reprodukovať inak než pre
vlastnú potrebu, preto sa ukladajú len hodinové hodnoty vybraných staníc
s odkazom na pôvodný zdroj. Prekročenie hranice stupňa PA neznamená, že
stupeň bol vyhlásený.

Retencia (kompaktná, bez 15-minútovej histórie):

* `data/rivers/hourly/YYYY-MM.csv` – hladina o celej hodine (UTC),
  576 riadkov/deň; detail SHMÚ nesie ~10 dní spätne, takže výpadok behu
  do 10 dní sa sám doplní.
* `data/rivers/daily/YYYY.csv` – denný priemer/min/max/posledná hladina.
* `data/rivers/morning_daily.csv` – ranné H, ΔH, Q a teploty.
* `data/rivers/met_hourly/YYYY-MM.csv` – hodinové priemery vybraných AWS
  staníc (teplota, vlhkosť, vietor, tlak, globálne žiarenie, slnečný svit,
  sneh, pôdna vlhkosť/teplota) z SHMÚ open dát (CC BY 4.0) pre PET.
* `data/rivers/latest.json`, `analysis.json`, `stations.csv`.

### Metodika súvislosti

Pre každú riečnu stanicu sa zrážky berú ako vážený priemer 8 najbližších
zrážkomerných staníc APS2/AWS2 z toho istého povodia (max 75 km, váhy
`1/(d+5 km)^2`; vodomerné AHS stanice sa nepárujú, pretože v snímkach
zrážky nehlásia; súradnice staníc sú približné podľa obce). Váhy sa
renormalizujú podľa staníc dostupných v danej snímke a vzorka sa zahodí,
ak dostupná váha klesne pod 50 %. Používajú sa priamo nahlásené
úhrny SHMÚ za 1/3/6/12/24 h v časoch snímok (48/72 h ako reťaz 24h úhrnov),
pretože hodinové snímky majú pri výpadkoch Actions diery.

Odparovanie sa zohľadňuje potenciálnou evapotranspiráciou **PET** podľa
FAO-56 Penman-Monteith v hodinovej forme z AWS open dát (teplota, relatívna
vlhkosť, vietor prepočítaný z predpokladaných 10 m na 2 m, tlak, globálne
žiarenie `zglo`, resp. slnečný svit). PET je modelový odhad pre referenčný
porast, nie priame meranie skutočného odparovania; v zime, pri snehu a
zamrznutej pôde môže byť skutočné odparovanie výrazne nižšie. Záporné
hodinové ET0 sa pre bilanciu oreže na 0.

Porovnávajú sa štyri prediktory voči následnej zmene hladiny za 3/6/12/24 h:
samotné zrážky, čistá bilancia **zrážky − PET**, index predchádzajúceho
nasýtenia **API** zo zrážok a API z čistej bilancie
(`API_t = P_t + k·API_(t-1)`, polčas útlmu 3 dni; pri snímkach sa API
aproximuje z kumulatívnych úhrnov 1–24 h a geometrického chvosta).
Počítajú sa Pearsonove aj Spearmanove korelácie a počet vzoriek `n`.
Stránka `rieky.html` má navyše samostatnú tabuľku „Korelácia s úhrnmi
zrážok“: pre každú stanicu najlepšiu kombináciu samotného úhrnu
(1/3/6/12/24/48/72 h → Δ 3/6/12/24 h) aj porovnateľnú referenčnú
kombináciu úhrn 24 h → Δ 12 h, vrátane mediánu cez stanice a počtu
staníc so Spearman nad 0,3 a 0,5.
Výsledky sú exploračná súvislosť, nie kauzalita: obmedzeniami sú regulované
toky a manipulácia na vodných dielach, topiaci sa sneh, zamrznutá pôda,
priestorové rozloženie zrážok, hrubé párovanie povodí, prekrývajúce sa
okná a krátka história. Dunaj pri Bratislave reaguje najmä na zrážky mimo
Slovenska, preto je lokálna korelácia očakávane slabá.
