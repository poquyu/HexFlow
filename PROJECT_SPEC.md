# IsoGrid Bandung — Spatial Transit & Delivery Catchment Optimizer

## 1. Overview
A zero-backend geospatial analytics web app that models urban delivery catchments and scores candidate dark-store/warehouse locations across **Kota Bandung, Indonesia**. All routing, congestion calibration, and Graph ML clustering run offline in Python and export to lightweight static JSON/GeoJSON for instant client-side exploration.

## 2. Tech Stack & Constraints
- **Offline ETL & ML (Python 3.11+):** `osmnx` (v2.x), `networkx`, `geopandas`, `pyogrio`, `osmium`, `duckdb` (`httpfs` + `spatial`), `h3` (v4.x), `scikit-learn`, `node2vec` (or PyTorch Geometric), `libpysal` / `esda`.
- **Frontend (Static):** Astro + TypeScript + Tailwind CSS + MapLibre GL JS.
- **No Backend / No Paid APIs:** Zero Overpass API calls, zero live routing servers, zero Mapbox/Google Maps billing keys, zero PMTiles/`tippecanoe` build steps.
- **CRS Hygiene:** Always project to **EPSG:32748 (UTM Zone 48S)** for metric buffers, distances, and spatial joins; reproject to **EPSG:4326 (WGS84)** only at final GeoJSON export.

## 3. Data Sources
1. **Road Network & Boundary (Local `data/raw/`):** Local Java `.osm.pbf` (Geofabrik), extracted locally to Kota Bandung OSM XML via `osmium` and loaded natively via OSMnx 2.x `graph_from_xml` (zero Overpass API calls).
2. **Commercial & Competitor POIs (Overture Maps S3 via DuckDB):** Latest Overture Maps `places` GeoParquet release on S3 (`s3://overturemaps-us-west-2/release/<latest>/theme=places/type=place/*`) queried directly via `duckdb` (`httpfs` + `spatial`), filtered to Kota Bandung, `confidence >= 0.5`, active operating status, and commercial/retail/F&B/service categories.
3. **Population Demand & H3 Grid (Local `data/raw/`):** Kontur Population Indonesia H3 Resolution 8 GeoPackage (`EPSG:3857`), reprojected to `EPSG:32748` for spatial clipping/joins (and `EPSG:4326` at final GeoJSON export), clipped to Kota Bandung (~229 hexes).
4. **Empirical Traffic Anchor (Local `data/traffic_bdg_output/`):** Zenodo Bandung Traffic Congestion Dataset (`10.5281/zenodo.18650760`). Map-match to OSM edges by referencing Stage 2 (OSM-stable segment matching) of `firmanhadi21/traffic-analyses` (`traffic-congestion-pipeline`).

## 4. Core Pipeline

### Phase 1: Data Ingestion & H3 Grid
- Load the Kontur Indonesia H3 Resolution 8 GeoPackage (`EPSG:3857`), reproject to `EPSG:32748`, validate H3 IDs (`h3-py` v4.x: `get_resolution`, `cell_to_latlng`), and clip hexagons to the Kota Bandung boundary.
- Query Overture Maps Places via DuckDB (`httpfs` + `spatial`, `confidence >= 0.5`) and aggregate commercial/competitor POI counts per Kontur H3 hex in `EPSG:32748`.
- Inspect and clean the Zenodo Bandung congestion records.

### Phase 2: 4-Layer Travel-Time Engine (Off-Peak vs. Rush Hour)
Compute directed edge travel times on the Bandung drive graph using four stacked layers:
1. **Custom Base Speeds:** Override OSMnx defaults (`motorway: 55`, `trunk: 35`, `primary: 25`, `secondary: 22`, `tertiary: 18`, `residential: 12`, `unclassified: 12` km/h; fallback `12`).
2. **Intersection & Signal Penalties:** Add `+25s` to edges entering `highway=traffic_signals` nodes and `+7s` for high-degree junctions (degree >= 3).
3. **Structural Bottleneck Friction:** Compute approximate edge betweenness centrality + nearby commercial POI density (50m buffer) to penalize chronic structural chokepoints.
4. **Zenodo Empirical Calibration:** Compute `jam_eff = min(10.0, jam_factor_mean + 1.5 * jam_factor_std)` per time bucket, aggregating **Off-Peak** as the mean of `night_bdg.gpkg` and `late_night_bdg.gpkg`, and **Rush Hour** as the elementwise max of `morning_peak_bdg.gpkg` and `evening_peak_bdg.gpkg`. In `EPSG:32748`, explode Zenodo `MultiLineString` segments to `LineString` parts and map-match to OSM edges using a 15m buffer, <=30° axial bearing difference, and >=30% edge overlap length. Calibrate **Off-Peak** and **Rush Hour** speed multipliers on matched edges, and use Layers 1–3 as the fallback for unmeasured residential streets.

### Phase 3: Isochrones, Graph ML & Site Scoring
- **Pre-Computed Isochrones:** For every H3 Res 8 hex centroid, compute 5-, 10-, and 15-minute driving isochrones for both **Off-Peak** and **Rush Hour**.
- **Graph ML Clustering:** Generate **Node2Vec** road/hex graph embeddings and run **K-Means** to classify commercial vs. residential catchment clusters.
- **Composite Site Score ($S_i$):** Min-max normalize each metric to $[0, 1]$ across all Bandung hexes:
  $$S_i = 0.50 \cdot \hat{P}_i - 0.30 \cdot \hat{B}_i - 0.20 \cdot \hat{C}_i$$
  - $\hat{P}_i$ (**Reachable Population, 50%**): Sum of Kontur H3 Res 8 population across hexes reachable within a 10-min Rush-Hour isochrone.
  - $\hat{B}_i$ (**Bottleneck Penalty, 30%**): Mean centrality + Zenodo jam-factor penalty along outgoing shortest paths.
  - $\hat{C}_i$ (**Competitor Cannibalization, 20%**): Count of competing commercial POIs inside the 10-min catchment.
  - Rescale final $S_i$ to `0–100`.

### Phase 4: Static Export & Frontend (`web/public/data/`)
Export two static files:
1. `bandung_hexes.geojson` — H3 Res 8 polygons with `h3_id`, `population`, `poi_count`, `cluster_id`, `score_0_100`, `reachable_pop_peak`, `bottleneck_idx`, `competitor_count`.
2. `isochrones_lookup.json` — Keyed by `h3_id`, storing simplified 5/10/15-min GeoJSON geometries for `off_peak` and `rush_hour`.

Build an **Astro + MapLibre GL JS** map with:
- Choropleth hex layer colored by `score_0_100` (with toggle for `cluster_id` and `population`).
- Click-to-inspect side drawer showing hex metrics and rendering its 5/10/15-min isochrone polygons.
- **Off-Peak vs. Rush Hour** toggle to visualize catchment shrinkage.

## 5. Validation Metrics
- **Clustering:** Silhouette Score & Davies-Bouldin Index.
- **Spatial Coherence:** Global Moran's I on final site scores.
- **Commercial Lift:** % population coverage gain of Top-$K$ scored sites vs. a naive POI-density baseline.
- **UX:** Map cold-start < 1.5s; click-to-inspect < 50ms.