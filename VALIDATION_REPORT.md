# HexFlow Bandung — Validation Report

Comprehensive end-to-end verification of data ingestion (Kontur H3 + Overture Maps Places + local Java OSM PBF), Zenodo empirical traffic calibration, offline Kelurahan/Kecamatan & top-road enrichment, spatial/ML modeling, guardrail compliance, static build synchronization, and live browser UX rendering.

---

## 1. Executive Scorecard

| Validation Dimension | Target / Requirement | Measured Result | Status |
|---|---|---|---|
| **GPKG CRS & Geometry Audit** | All processed GeoPackages in `EPSG:32748`, `0` null/empty geoms | `7 / 7` GeoPackages verified (`EPSG:32748`, `0` null/empty) | **PASS** |
| **Static Export Integrity** | Clean `EPSG:4326` payloads, complete `1..229` ranks, labels, top-10 sync | `229` hexes (`229/229` labeled), `1,374` isochrones, `7,182` road segments | **PASS** |
| **Web Dist & Copy Sync** | `web/dist/data/*` byte-identical to `web/public/data/*`; updated copy | `0` mismatched files, `0` stale strings, `0` missing copy | **PASS** |
| **Isochrone Monotonicity** | `5m <= 10m <= 15m` nesting & `rush_hour <= off_peak` (10m) | `229 / 229` (`100%`) monotone; `100.0%` strictly shrinking | **PASS** |
| **Guardrail Source Scan** | Zero Overpass API, paid map keys, `rasterio`/WorldPop, or `h3` v3 | `0` violations across `10` scanned files | **PASS** |
| **Graph ML Clustering** | Node2Vec + K-Means separation (`k` sweep 3–5) | `k = 5`, Silhouette = **`0.2247`**, Davies-Bouldin = **`1.3679`** | **PASS** |
| **Spatial Coherence (Moran's I)** | Statistically significant clustering on `score_0_100` | Global Moran's `I = 0.2923` (`z = 7.13`, `p = 0.0010`); `22` LISA HH hotspots | **PASS** |
| **Commercial Lift** | Positive 10-min Rush-Hour pop lift vs. naive POI-density baseline | **`+65.07%`** (Top 3), **`+108.31%`** (Top 5), **`+86.24%`** (Top 10), **`+87.36%`** (Top 15) | **PASS** |
| **Frontend Type-Check & Build** | Zero errors (`astro check` + `astro build`) | `0` errors, `0` warnings, `0` hints; static build in `4.65s` | **PASS** |
| **Live Browser Verification** | Clean render, interactive controls, `0` JS/network errors | All controls & copy verified on `http://localhost:4322/`; `0` errors | **PASS** |

---

## 2. Phase 1 & 2 Calibration Summary

- **Kota Bandung Boundary ([bandung_boundary.gpkg](file:///C:/HexFlow/data/processed/bandung_boundary.gpkg)):** OSM relation `13290062` (`wikidata=Q10389`), **`167.58 km²`** (`EPSG:32748`).
- **Admin Boundaries ([bandung_admin_boundaries.gpkg](file:///C:/HexFlow/data/processed/bandung_admin_boundaries.gpkg)):** **`30` Kecamatan (`admin_level=6`)** and **`151` Kelurahan (`admin_level=7`)** extracted locally from `java-261215.osm.pbf` (`229/229` hexes assigned; `227/229` matched to named intersecting roads).
- **Kontur Population H3 Res 8 ([bandung_hexes.gpkg](file:///C:/HexFlow/data/processed/bandung_hexes.gpkg)):** **`229`** unique hexagons (`167.45 km²` summed hex area, `0` duplicates), total Kontur 2026 population = **`3,606,731`**.
- **Overture Maps Places POIs (`2026-12-16.0` via DuckDB `httpfs` + `spatial`, `confidence >= 0.5`):**
  - Total active commercial POIs clipped inside Kota Bandung: **`34,624`** (`34,273` inside centroid-clipped hexes).
  - Hex `888c1479e5fffff` (`Citarum · Jalan Aceh`): **`706`** commercial POIs.
  - Top categories: `food_and_drink` (`11,340`), `shopping` (`8,542`), `services_and_business` (`7,283`), `lodging` (`2,082`), `travel_and_transportation` (`1,763`), `health_care` (`1,346`), `lifestyle_services` (`1,312`), `arts_and_entertainment` (`956`).
- **OSM Drive Network ([bandung_drive_graph.graphml](file:///C:/HexFlow/data/processed/bandung_drive_graph.graphml)):** **`29,605`** nodes (`122` `traffic_signals`, `20,379` junctions with `street_count >= 3`) and **`68,491`** directed edges.
- **Zenodo Empirical Traffic Calibration ([02_traffic_model.py](file:///C:/HexFlow/pipeline/02_traffic_model.py)):**
  - **Map-Matched Edges:** **`8,409 / 68,491` (`12.28%`)** overall, calibrating **`93.8%` of major arterials** (`100.0%` `trunk`, `96.42%` `primary`, `88.33%` `secondary`, `54.64%` `tertiary`), while unmonitored residential streets (`82.3%` of edges) fall back to Layers 1–3.
  - **Median Speeds (Off-Peak → Rush Hour):** Zenodo-matched link speed **`16.49`** → **`11.65 km/h`** (`9.73` → `7.71 km/h` effective); all-edge link speed **`11.56`** → **`11.17 km/h`** (`8.21` → `7.92 km/h` effective).

---

## 3. Analytical & ML Validation ([05_validate.py](file:///C:/HexFlow/pipeline/05_validate.py))

### 3.1 10-Minute Catchment Shrinkage (Off-Peak → Rush Hour)
- **Mean Catchment Area:** `2.73 km²` → `1.68 km²` (**`38.4%` shrinkage**)
- **Median Catchment Area:** `2.48 km²` → `1.50 km²` (**`39.4%` shrinkage**)
- **Mean Reachable Population:** `72,152` → `49,415` (**`31.5%` shrinkage**)
- **Median Reachable Population:** `67,697` → `41,118` (**`39.3%` shrinkage**)

### 3.2 Spatial Autocorrelation (Global & Local Moran's I)
Computed on `score_0_100` using row-standardized Queen contiguity (`999` permutations, `0` islands):
- **Global Moran's I:** **`0.2923`** (`z = 7.13`, `p = 0.0010`)
- **LISA Hotspots/Coldspots (`p_sim < 0.05`, `49` total significant hexes):** `22` High-High hotspots, `21` Low-Low coldspots, `4` Low-High outliers, `2` High-Low outliers.

### 3.3 Node2Vec + K-Means Cluster Profiles (`k = 5`, Silhouette = `0.2247`, DBI = `1.3679`)

| Cluster | Label | Hexes | Mean Pop | Mean POIs | Mean Reach Pop (Peak) | Mean Bottleneck | Mean Score |
|---:|---|---:|---:|---:|---:|---:|---:|
| `0` | CBD & Commercial Core | 51 | 18,772.2 | 327.63 | 75,014.1 | 0.352 | 46.68 |
| `1` | Dense Mixed-Use Arterial | 35 | 16,592.4 | 166.00 | 46,944.3 | 0.279 | 45.77 |
| `2` | High-Demand Dark-Store Belt | 38 | 19,533.1 | 136.16 | 64,239.8 | 0.287 | 58.01 |
| `3` | Suburban Feeder Zone | 39 | 17,459.4 | 99.05 | 39,532.7 | 0.249 | 47.14 |
| `4` | Outer / Low-Density Edge | 66 | 9,779.4 | 41.17 | 28,249.5 | 0.178 | 49.98 |

### 3.4 Commercial Lift Ablation (10-min Rush-Hour Union Population Coverage)

| Top-$K$ | HexFlow Scored Pop (% Bandung) | POI-Density Baseline (% Bandung) | Lift vs. POI | Local-Pop Baseline (% Bandung) | Lift vs. Pop |
|---:|---:|---:|---:|---:|---:|
| **3** | 351,163 (`9.74%`) | 212,734 (`5.90%`) | **`+65.07%`** | 182,676 (`5.06%`) | **`+92.23%`** |
| **5** | 555,719 (`15.41%`) | 266,771 (`7.40%`) | **`+108.31%`** | 287,098 (`7.96%`) | **`+93.56%`** |
| **10** | 902,614 (`25.03%`) | 484,638 (`13.44%`) | **`+86.24%`** | 432,771 (`12.00%`) | **`+108.57%`** |
| **15** | 1,164,364 (`32.28%`) | 621,452 (`17.23%`) | **`+87.36%`** | 667,905 (`18.52%`) | **`+74.33%`** |

### 3.5 Top 5 Recommended Locations

| Rank | Label | `h3_id` | Score | Cluster | Hex Pop | Hex POIs | Reach Pop (Peak) | Bottleneck Idx | 10m Competitors |
|---:|---|---|---:|---|---:|---:|---:|---:|---:|
| 1 | `Babakan Ciparay · Jalan Caringin` | `888c1479d3fffff` | 100.00 | High-Demand Dark-Store Belt | 19,653 | 65 | 99,637 | 0.1918 | 455 |
| 2 | `Neglasari · Jalan PH. H. Mustofa` | `888c16b6cbfffff` | 95.75 | CBD & Commercial Core | 17,805 | 254 | 131,722 | 0.3048 | 1,491 |
| 3 | `Kebonlega · Jalan Soekarno-Hatta` | `888c147837fffff` | 93.72 | High-Demand Dark-Store Belt | 18,918 | 281 | 119,804 | 0.2951 | 1,015 |
| 4 | `Dunguscariang · Jalan Garuda` | `888c1479b9fffff` | 93.58 | High-Demand Dark-Store Belt | 21,221 | 151 | 122,636 | 0.3276 | 820 |
| 5 | `Padasuka · Jalan PH. H. Mustofa` | `888c147923fffff` | 91.32 | CBD & Commercial Core | 19,767 | 252 | 120,085 | 0.2975 | 1,198 |

---

## 4. Static Payloads & Live Browser Verification

- **Exported Files ([web/public/data/](file:///C:/HexFlow/web/public/data) & synced in [web/dist/data/](file:///C:/HexFlow/web/dist/data)):**
  - [bandung_hexes.geojson](file:///C:/HexFlow/web/public/data/bandung_hexes.geojson) (`173.8 KB`)
  - [isochrones_lookup.json](file:///C:/HexFlow/web/public/data/isochrones_lookup.json) (`1,039.8 KB`)
  - [bandung_roads.geojson](file:///C:/HexFlow/web/public/data/bandung_roads.geojson) (`1,351.1 KB`)
  - [validation_metrics.json](file:///C:/HexFlow/web/public/data/validation_metrics.json) (`10.1 KB`)
- **Live Browser Check (`astro preview` on `http://localhost:4322/`):** Verified clean initial map/hex/road/isochrone rendering, updated header/footer/legend copy (`Kota Bandung Delivery Catchment Analysis`, `Population (per Hex)`, `Top 5 Recommended Locations`, `Sources: OSM · Overture · Kontur · Zenodo`), `#1` → `#2` candidate selection, `Off-Peak` ↔ `Rush Hour` regime switching, `Validation & Lift` modal tables, HTTP `200` on all 7 local assets, and `0` JS console errors.
