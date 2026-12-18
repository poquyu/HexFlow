# HexFlow Bandung

Spatial delivery-catchment and hub-siting workbench for Kota Bandung, Indonesia across 229 H3 Resolution 8 hexagons.

## Data Sources

- **Road Network & Administrative Boundaries:** Geofabrik Java `.osm.pbf` processed locally via `osmium` and `osmnx` 2.x (Kota Bandung drive network, traffic signals, Kecamatan `admin_level=6`, and Kelurahan `admin_level=7` polygons).
- **Population Grid:** Kontur Population Indonesia H3 Resolution 8 GeoPackage clipped to Kota Bandung (`229` hexes).
- **Commercial POIs:** Overture Maps Places (`confidence >= 0.5`) queried via DuckDB (`httpfs` and `spatial`) for retail, F&B, and service establishments.
- **Empirical Traffic:** Zenodo Bandung aggregated traffic segments geometrically map-matched onto OSM road edges (`15 m` buffer, `<= 30°` bearing alignment, `>= 30%` overlap) to derive Off-Peak and Rush-Hour travel times.

## Repository Structure

- `pipeline/` — Python 3.11 ETL, traffic calibration, isochrone generation, Node2Vec + K-Means clustering, label enrichment, export, and validation scripts (`00_inspect_data.py` through `05_validate.py`).
- `web/` — Astro, TypeScript, Tailwind CSS, and MapLibre GL JS frontend reading exported datasets from `web/public/data/`.
- `PROJECT_SPEC.md` — Architecture and modeling specification.
- `VALIDATION_REPORT.md` — Validation metrics and audit summary.

## Setup & Usage

### Offline Pipeline (Python 3.11)

Place raw inputs (`java-latest.osm.pbf`, Kontur Indonesia `.gpkg`, and `data/traffic_bdg_output/`) under `data/` (gitignored), then install dependencies and run:

```powershell
pip install -r requirements.txt
py -3.11 pipeline/01_ingest.py
py -3.11 pipeline/02_traffic_model.py
py -3.11 pipeline/03_isochrones_ml.py
py -3.11 pipeline/03b_enrich_labels.py
py -3.11 pipeline/04_export.py
py -3.11 pipeline/05_validate.py
```

### Web Interface

`web/public/data/` already includes the exported Kota Bandung datasets, so the frontend can be run directly without re-running the pipeline:

```powershell
cd web
npm install
npm run dev
```

Build production assets to `web/dist/`:

```powershell
npm run check
npm run build
```

### Deployment

Configured for Cloudflare Workers Static Assets in `web/wrangler.jsonc` (`hexflow-bandung`) and deployed at https://hexflow-bandung.wiliamjeremy8912.workers.dev.
