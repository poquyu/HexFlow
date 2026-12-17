"""Phase 5: End-to-end CRS/guardrail audit, geometric monotonicity, LISA hotspots, and Commercial Lift."""

from pathlib import Path
import json
import math
import time

import esda
import geopandas as gpd
import libpysal
import networkx as nx
import numpy as np
import osmnx as ox
import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
WEB_DATA_DIR = PROJECT_ROOT / "web" / "public" / "data"
WEB_DIST_DIR = PROJECT_ROOT / "web" / "dist"
PIPELINE_DIR = PROJECT_ROOT / "pipeline"
WEB_SRC_DIR = PROJECT_ROOT / "web" / "src"

GPKG_FILES = (
    "bandung_boundary.gpkg",
    "bandung_admin_boundaries.gpkg",
    "bandung_hexes.gpkg",
    "bandung_pois.gpkg",
    "bandung_edges_calibrated.gpkg",
    "bandung_hexes_scored.gpkg",
    "bandung_isochrones.gpkg",
)

FORBIDDEN_CODE_PATTERNS = {
    "overpass_or_online_osmnx": (
        "overpass-api",
        "overpass.kumi",
        "graph_from_place",
        "graph_from_bbox",
        "graph_from_address",
        "graph_from_point",
    ),
    "paid_map_keys": ("pk.ey", "mapboxgl", "maps.googleapis", "AIzaSy"),
    "deprecated_worldpop_rasterio": ("rasterio", "worldpop"),
    "deprecated_h3_v3": ("geo_to_h3", "h3_to_geo", "h3_to_geo_boundary", "k_ring"),
}


def check_processed_gpkgs() -> dict:
    """Verify all processed GeoPackages are strictly in EPSG:32748 with zero null/empty geometries."""
    results: list[dict] = []
    all_ok = True
    for fname in GPKG_FILES:
        path = PROCESSED_DIR / fname
        if not path.exists():
            results.append({"file": fname, "exists": False, "passed": False})
            all_ok = False
            continue
        gdf = gpd.read_file(path, engine="pyogrio")
        crs_str = str(gdf.crs) if gdf.crs else "None"
        null_geoms = int(gdf.geometry.isna().sum())
        empty_geoms = int(gdf.geometry.is_empty.sum())
        passed = (crs_str == "EPSG:32748") and (null_geoms == 0) and (empty_geoms == 0)
        if not passed:
            all_ok = False
        results.append(
            {
                "file": fname,
                "exists": True,
                "rows": int(len(gdf)),
                "crs": crs_str,
                "null_geoms": null_geoms,
                "empty_geoms": empty_geoms,
                "passed": passed,
            }
        )
    return {"passed": all_ok, "files": results}


def _iter_coords(geom_dict: dict) -> list[tuple[float, float]]:
    coords: list[tuple[float, float]] = []

    def walk(obj: object) -> None:
        if isinstance(obj, (list, tuple)) and obj:
            if isinstance(obj[0], (int, float)) and len(obj) >= 2:
                coords.append((float(obj[0]), float(obj[1])))
            else:
                for item in obj:
                    walk(item)

    if "coordinates" in geom_dict:
        walk(geom_dict["coordinates"])
    elif "geometries" in geom_dict:
        for g in geom_dict["geometries"]:
            walk(g.get("coordinates"))
    return coords


def _bounds_ok(coords: list[tuple[float, float]]) -> bool:
    if not coords:
        return False
    lons = [c[0] for c in coords]
    lats = [c[1] for c in coords]
    return (
        min(lons) >= 107.4
        and max(lons) <= 107.9
        and min(lats) >= -7.1
        and max(lats) <= -6.7
    )


def check_exported_static_files() -> dict:
    """Verify exported JSON/GeoJSON payloads exist, parse cleanly, and satisfy Bandung WGS84 bounds."""
    hex_path = WEB_DATA_DIR / "bandung_hexes.geojson"
    iso_path = WEB_DATA_DIR / "isochrones_lookup.json"
    roads_path = WEB_DATA_DIR / "bandung_roads.geojson"
    val_path = WEB_DATA_DIR / "validation_metrics.json"

    with open(hex_path, "r", encoding="utf-8") as f:
        hex_gj = json.load(f)
    with open(iso_path, "r", encoding="utf-8") as f:
        iso_json = json.load(f)
    with open(roads_path, "r", encoding="utf-8") as f:
        roads_gj = json.load(f)
    with open(val_path, "r", encoding="utf-8") as f:
        val_json = json.load(f)

    hex_feats = hex_gj.get("features", [])
    road_feats = roads_gj.get("features", [])

    hex_coords: list[tuple[float, float]] = []
    ranks: list[int] = []
    scores: list[float] = []
    bad_labels = 0
    cihapit_ok = False
    for feat in hex_feats:
        hex_coords.extend(_iter_coords(feat["geometry"]))
        p = feat.get("properties", {})
        ranks.append(int(p.get("rank", -1)))
        scores.append(float(p.get("score_0_100", -1.0)))
        for field in ("label", "kelurahan", "kecamatan"):
            val = str(p.get(field, "")).strip()
            if not val or val.lower() in {"nan", "none", "null"}:
                bad_labels += 1
        if p.get("h3_id") == "888c1479e5fffff":
            cihapit_ok = (p.get("poi_count") == 706) and (p.get("label") == "Citarum · Jalan Aceh")

    ranks_ok = ranks == list(range(1, len(hex_feats) + 1))
    scores_ok = bool(scores) and min(scores) >= 0.0 and max(scores) <= 100.0

    top10_gj = [
        (
            f["properties"]["h3_id"],
            f["properties"]["label"],
            f["properties"]["score_0_100"],
            f["properties"]["poi_count"],
        )
        for f in hex_feats[:10]
    ]
    top10_val = [
        (c["h3_id"], c["label"], c["score_0_100"], c["poi_count"])
        for c in val_json.get("top_candidates", [])
    ]
    top10_sync_ok = (len(top10_val) == 10) and (top10_gj == top10_val)

    road_coords: list[tuple[float, float]] = []
    for feat in road_feats[:200]:
        road_coords.extend(_iter_coords(feat["geometry"]))

    iso_geom_count = 0
    for hid, regimes in iso_json.items():
        for reg in ("off_peak", "rush_hour"):
            for mins in ("5", "10", "15"):
                if mins in regimes.get(reg, {}):
                    iso_geom_count += 1

    checks = {
        "hex_count": len(hex_feats),
        "isochrone_keys": len(iso_json),
        "isochrone_geometries": iso_geom_count,
        "road_count": len(road_feats),
        "hex_wgs84_bounds_ok": _bounds_ok(hex_coords),
        "road_wgs84_bounds_ok": _bounds_ok(road_coords),
        "ranks_1_to_229_ok": ranks_ok,
        "scores_0_to_100_ok": scores_ok,
        "labels_complete_ok": bad_labels == 0,
        "cihapit_overture_label_ok": cihapit_ok,
        "top10_sync_ok": top10_sync_ok,
        "validation_metrics_keys_ok": all(
            k in val_json
            for k in ("clustering", "spatial_coherence", "commercial_lift", "catchment_shrinkage_10min")
        ),
    }
    passed = (
        checks["hex_count"] == 229
        and checks["isochrone_keys"] == 229
        and checks["isochrone_geometries"] == 1374
        and checks["road_count"] == 7182
        and checks["hex_wgs84_bounds_ok"]
        and checks["road_wgs84_bounds_ok"]
        and checks["ranks_1_to_229_ok"]
        and checks["scores_0_to_100_ok"]
        and checks["labels_complete_ok"]
        and checks["cihapit_overture_label_ok"]
        and checks["top10_sync_ok"]
        and checks["validation_metrics_keys_ok"]
    )
    return {"passed": passed, **checks}


def check_web_dist_sync() -> dict:
    """Verify web/dist/index.html copy & data payloads match web/public/data/ byte-for-byte."""
    dist_html = WEB_DIST_DIR / "index.html"
    if not dist_html.exists():
        return {"passed": False, "dist_html_exists": False}

    html_text = dist_html.read_text(encoding="utf-8", errors="ignore")
    required_strings = (
        "Kota Bandung delivery catchment analysis",
        "Top 5 recommended locations",
        "Sources: OSM · Overture · Kontur · Zenodo",
    )
    forbidden_strings = (
        "Zero-backend static GeoJSON",
        "Top 5 Candidate Dark-Store Sites",
        "cold-start-badge",
        "inspect-latency",
        "uppercase",
    )
    missing_req = [s for s in required_strings if s not in html_text]
    found_stale = [s for s in forbidden_strings if s in html_text]

    data_files = (
        "bandung_hexes.geojson",
        "isochrones_lookup.json",
        "bandung_roads.geojson",
        "validation_metrics.json",
    )
    mismatched_files: list[str] = []
    for fname in data_files:
        pub_p = WEB_DATA_DIR / fname
        dist_p = WEB_DIST_DIR / "data" / fname
        if not pub_p.exists() or not dist_p.exists() or pub_p.read_bytes() != dist_p.read_bytes():
            mismatched_files.append(fname)

    passed = (not missing_req) and (not found_stale) and (not mismatched_files)
    return {
        "passed": passed,
        "dist_html_exists": True,
        "missing_required_copy": missing_req,
        "stale_copy_found": found_stale,
        "mismatched_data_files": mismatched_files,
    }


def check_isochrone_monotonicity() -> dict:
    """Verify 5 <= 10 <= 15 area nesting and Rush-Hour <= Off-Peak 10-min area monotonicity."""
    iso = gpd.read_file(PROCESSED_DIR / "bandung_isochrones.gpkg", engine="pyogrio")
    piv = iso.pivot(index="h3_id", columns=["regime", "minutes"], values="area_km2")

    off_nest_ok = bool(
        ((piv[("off_peak", 5)] <= piv[("off_peak", 10)] + 1e-6)
         & (piv[("off_peak", 10)] <= piv[("off_peak", 15)] + 1e-6)).all()
    )
    rush_nest_ok = bool(
        ((piv[("rush_hour", 5)] <= piv[("rush_hour", 10)] + 1e-6)
         & (piv[("rush_hour", 10)] <= piv[("rush_hour", 15)] + 1e-6)).all()
    )
    rush_le_off_count = int((piv[("rush_hour", 10)] <= piv[("off_peak", 10)] + 1e-4).sum())
    strict_shrink_count = int((piv[("rush_hour", 10)] < piv[("off_peak", 10)] - 1e-4).sum())
    n_hex = len(piv)

    passed = off_nest_ok and rush_nest_ok and (rush_le_off_count == n_hex)
    return {
        "passed": passed,
        "hexes_checked": n_hex,
        "off_peak_nesting_ok": off_nest_ok,
        "rush_hour_nesting_ok": rush_nest_ok,
        "rush_le_off_10m_count": rush_le_off_count,
        "strictly_shrinking_10m_count": strict_shrink_count,
        "strictly_shrinking_10m_pct": round(100.0 * strict_shrink_count / max(n_hex, 1), 2),
    }


def check_guardrails_source_scan() -> dict:
    """Scan pipeline/*.py (excluding 05_validate.py) and web/src/**/* for forbidden APIs/patterns."""
    files_to_scan = [
        p for p in sorted(PIPELINE_DIR.glob("*.py")) if p.name != "05_validate.py"
    ] + sorted(p for p in WEB_SRC_DIR.rglob("*") if p.is_file())

    violations: list[dict] = []
    for path in files_to_scan:
        text = path.read_text(encoding="utf-8", errors="ignore")
        low = text.lower()
        for category, patterns in FORBIDDEN_CODE_PATTERNS.items():
            for pat in patterns:
                if pat.lower() in low:
                    violations.append(
                        {
                            "file": path.relative_to(PROJECT_ROOT).as_posix(),
                            "category": category,
                            "pattern": pat,
                        }
                    )
    return {
        "passed": len(violations) == 0,
        "files_scanned": len(files_to_scan),
        "violations": violations,
    }


def compute_spatial_autocorrelation(hexes_gdf: gpd.GeoDataFrame) -> dict:
    """Compute Global Moran's I and Local Moran's I (LISA) hotspots on score_0_100."""
    w = libpysal.weights.Queen.from_dataframe(hexes_gdf, use_index=False)
    if w.islands:
        w = libpysal.weights.w_union(w, libpysal.weights.KNN.from_dataframe(hexes_gdf, k=1))
    w.transform = "r"
    scores = hexes_gdf["score_0_100"].to_numpy(dtype=float)

    np.random.seed(42)
    moran_global = esda.Moran(scores, w, permutations=999)
    np.random.seed(42)
    lisa = esda.Moran_Local(scores, w, permutations=999)

    sig = lisa.p_sim < 0.05
    # PySAL Moran_Local quadrants: 1=HH, 2=LH, 3=LL, 4=HL
    hh_count = int((sig & (lisa.q == 1)).sum())
    lh_count = int((sig & (lisa.q == 2)).sum())
    ll_count = int((sig & (lisa.q == 3)).sum())
    hl_count = int((sig & (lisa.q == 4)).sum())

    return {
        "global_morans_i": round(float(moran_global.I), 4),
        "expected_i": round(float(moran_global.EI), 4),
        "z_sim": round(float(moran_global.z_sim), 2),
        "p_sim": round(float(moran_global.p_sim), 4),
        "lisa_sig_total_p05": int(sig.sum()),
        "lisa_hh_hotspots": hh_count,
        "lisa_ll_coldspots": ll_count,
        "lisa_lh_outliers": lh_count,
        "lisa_hl_outliers": hl_count,
    }


def compute_commercial_lift_ablation(hexes_gdf: gpd.GeoDataFrame) -> list[dict]:
    """Recompute 10-min Rush-Hour union coverage for Top-K scored vs. POI-only & Pop-only baselines."""
    G = ox.io.load_graphml(
        PROCESSED_DIR / "bandung_calibrated_graph.graphml",
        edge_dtypes={"travel_time_rushhour_s": float},
    )
    G_rush = nx.DiGraph()
    for u, v, d in G.edges(data=True):
        w = float(d["travel_time_rushhour_s"])
        if not G_rush.has_edge(u, v) or w < G_rush[u][v]["weight"]:
            G_rush.add_edge(u, v, weight=w)

    node_sample = next(iter(G.nodes))
    origin_nodes = [
        int(n) if isinstance(node_sample, int) else str(n)
        for n in hexes_gdf["origin_node"].tolist()
    ]
    n_hex = len(hexes_gdf)
    pops = hexes_gdf["population"].to_numpy(dtype=float)
    total_pop = float(pops.sum())

    reach_sets: list[set[int]] = []
    for i, src in enumerate(origin_nodes):
        dist = nx.single_source_dijkstra_path_length(G_rush, src, cutoff=600.0, weight="weight")
        rset = {j for j, onode in enumerate(origin_nodes) if onode in dist}
        rset.add(i)
        reach_sets.append(rset)

    df_idx = hexes_gdf.drop(columns=["geometry"]).copy()
    df_idx["idx"] = np.arange(n_hex)

    scored_order = df_idx.sort_values("score_0_100", ascending=False)["idx"].to_numpy(dtype=int)
    poi_order = df_idx.sort_values(["poi_count", "population"], ascending=[False, False])["idx"].to_numpy(dtype=int)
    pop_order = df_idx.sort_values(["population", "poi_count"], ascending=[False, False])["idx"].to_numpy(dtype=int)

    def union_pop(indices: np.ndarray) -> float:
        u: set[int] = set()
        for idx in indices:
            u.update(reach_sets[int(idx)])
        return float(sum(pops[j] for j in u))

    rows: list[dict] = []
    for k in (3, 5, 10, 15):
        p_scored = union_pop(scored_order[:k])
        p_poi = union_pop(poi_order[:k])
        p_pop = union_pop(pop_order[:k])
        rows.append(
            {
                "k": k,
                "scored_union_pop": int(round(p_scored)),
                "scored_cov_pct": round(100.0 * p_scored / total_pop, 2),
                "poi_base_pop": int(round(p_poi)),
                "poi_cov_pct": round(100.0 * p_poi / total_pop, 2),
                "lift_vs_poi_pct": round(100.0 * (p_scored - p_poi) / max(p_poi, 1.0), 2),
                "pop_base_pop": int(round(p_pop)),
                "pop_cov_pct": round(100.0 * p_pop / total_pop, 2),
                "lift_vs_pop_pct": round(100.0 * (p_scored - p_pop) / max(p_pop, 1.0), 2),
            }
        )
    return rows


def main() -> None:
    t0 = time.time()
    gpkg_audit = check_processed_gpkgs()
    export_audit = check_exported_static_files()
    dist_audit = check_web_dist_sync()
    mono_audit = check_isochrone_monotonicity()
    guardrail_audit = check_guardrails_source_scan()

    hexes_gdf = gpd.read_file(PROCESSED_DIR / "bandung_hexes_scored.gpkg", engine="pyogrio")
    with open(WEB_DATA_DIR / "validation_metrics.json", "r", encoding="utf-8") as f:
        val_export = json.load(f)

    spatial_lisa = compute_spatial_autocorrelation(hexes_gdf)
    lift_ablation = compute_commercial_lift_ablation(hexes_gdf)

    overall_passed = (
        gpkg_audit["passed"]
        and export_audit["passed"]
        and dist_audit["passed"]
        and mono_audit["passed"]
        and guardrail_audit["passed"]
        and spatial_lisa["p_sim"] < 0.05
    )

    report = {
        "overall_passed": overall_passed,
        "gpkg_crs_audit": gpkg_audit,
        "static_export_audit": export_audit,
        "web_dist_sync_audit": dist_audit,
        "isochrone_monotonicity": mono_audit,
        "guardrail_source_scan": guardrail_audit,
        "clustering": val_export["clustering"],
        "spatial_autocorrelation_lisa": spatial_lisa,
        "commercial_lift_ablation": lift_ablation,
    }
    out_path = PROCESSED_DIR / "phase5_validation.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    print(f"--- PHASE 5 VALIDATION SUITE ({time.time() - t0:.2f}s) ---")
    print(f"GPKG CRS (EPSG:32748) & Geometry Audit: {'PASS' if gpkg_audit['passed'] else 'FAIL'} ({len(gpkg_audit['files'])} files)")
    print(
        f"Static Export Audit: {'PASS' if export_audit['passed'] else 'FAIL'} "
        f"(hexes={export_audit['hex_count']}, iso={export_audit['isochrone_geometries']}, roads={export_audit['road_count']}, "
        f"labels_ok={export_audit['labels_complete_ok']}, cihapit_ok={export_audit['cihapit_overture_label_ok']}, top10_sync={export_audit['top10_sync_ok']})"
    )
    print(
        f"Web Dist Sync & Copy Audit: {'PASS' if dist_audit['passed'] else 'FAIL'} "
        f"(missing_copy={dist_audit.get('missing_required_copy')}, stale_copy={dist_audit.get('stale_copy_found')}, "
        f"mismatched_data={dist_audit.get('mismatched_data_files')})"
    )
    print(
        f"Isochrone Monotonicity: {'PASS' if mono_audit['passed'] else 'FAIL'} "
        f"(5<=10<=15 OK, rush<=off={mono_audit['rush_le_off_10m_count']}/{mono_audit['hexes_checked']}, "
        f"strictly shrinking={mono_audit['strictly_shrinking_10m_pct']}%)"
    )
    print(
        f"Source Guardrail Scan: {'PASS' if guardrail_audit['passed'] else 'FAIL'} "
        f"(scanned={guardrail_audit['files_scanned']} files, violations={len(guardrail_audit['violations'])})"
    )
    print(
        f"Clustering (Node2Vec + K-Means): k={val_export['clustering']['chosen_k']}, "
        f"Silhouette={val_export['clustering']['silhouette_score']:.4f}, "
        f"DBI={val_export['clustering']['davies_bouldin_index']:.4f}"
    )
    print(
        f"Spatial Coherence: Global Moran's I={spatial_lisa['global_morans_i']:.4f} "
        f"(z={spatial_lisa['z_sim']}, p={spatial_lisa['p_sim']}) | "
        f"LISA (p<0.05): HH={spatial_lisa['lisa_hh_hotspots']}, LL={spatial_lisa['lisa_ll_coldspots']}, "
        f"LH={spatial_lisa['lisa_lh_outliers']}, HL={spatial_lisa['lisa_hl_outliers']}"
    )
    print("\nCommercial Lift Ablation (10-min Rush-Hour Union Coverage):")
    print(pd.DataFrame(lift_ablation).to_string(index=False))

    if not overall_passed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
