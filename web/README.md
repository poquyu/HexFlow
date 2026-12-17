# HexFlow Bandung — Web Frontend

Spatial delivery-catchment and hub-siting interface for Kota Bandung built with **Astro**, **TypeScript**, **Tailwind CSS**, and **MapLibre GL JS**.

## Static Data Inputs (`public/data/`)
Generated offline by `pipeline/04_export.py`:
- `bandung_hexes.geojson` — 229 Kota Bandung H3 Resolution 8 hexagons with Kontur population, Node2Vec + K-Means cluster assignments, and composite site scores.
- `bandung_roads.geojson` — Kota Bandung road network segments used for map overlays.
- `isochrones_lookup.json` — Pre-computed 5-, 10-, and 15-minute Off-Peak and Rush-Hour driving isochrones keyed by `h3_id`.
- `validation_metrics.json` — Clustering, spatial autocorrelation (Global Moran's I), catchment shrinkage, and Commercial Lift validation metrics.

## Local Development & Build
```powershell
cd C:\HexFlow\web
npm install
npm run dev
```

Build static production output to `dist/`:
```powershell
npm run check
npm run build
```
