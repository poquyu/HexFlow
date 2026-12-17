"""Phase 4: Export static EPSG:4326 GeoJSON/JSON payloads to web/public/data/ for Astro + MapLibre GL JS."""

from pathlib import Path
import json
import time

import geopandas as gpd
import numpy as np
from shapely.geometry import mapping


PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
OUT_DIR = PROJECT_ROOT / "web" / "public" / "data"

REFINED_CLUSTER_LABELS = {
    0: "CBD & Commercial Core",
    1: "Dense Mixed-Use Arterial",
    2: "High-Demand Dark-Store Belt",
    3: "Suburban Feeder Zone",
    4: "Outer / Low-Density Edge",
}
MAJOR_ROAD_CLASSES = frozenset(
    {
        "motorway",
        "motorway_link",
        "trunk",
        "trunk_link",
        "primary",
        "primary_link",
        "secondary",
        "secondary_link",
        "tertiary",
        "tertiary_link",
    }
)


def round_coords(obj: object, ndigits: int = 5) -> object:
    """Recursively round nested GeoJSON coordinate sequences to ndigits decimals."""
    if isinstance(obj, (list, tuple)):
        if obj and isinstance(obj[0], (int, float)):
            return [round(float(x), ndigits) for x in obj]
        return [round_coords(item, ndigits) for item in obj]
    return obj


def round_geometry(geom: object, ndigits: int = 5) -> dict:
    """Convert Shapely geometry (EPSG:4326) to compact rounded GeoJSON geometry dict."""
    geom_dict = mapping(geom)
    if "coordinates" in geom_dict:
        geom_dict["coordinates"] = round_coords(geom_dict["coordinates"], ndigits)
    elif "geometries" in geom_dict:
        geom_dict["geometries"] = [
            {**g, "coordinates": round_coords(g["coordinates"], ndigits)}
            if "coordinates" in g
            else g
            for g in geom_dict["geometries"]
        ]
    return geom_dict


def main() -> None:
    t0 = time.time()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    hexes_32748 = gpd.read_file(PROCESSED_DIR / "bandung_hexes_scored.gpkg", engine="pyogrio")
    iso_32748 = gpd.read_file(PROCESSED_DIR / "bandung_isochrones.gpkg", engine="pyogrio")
    with open(PROCESSED_DIR / "validation_metrics.json", "r", encoding="utf-8") as f:
        validation_metrics = json.load(f)

    # Refine cluster labels to match observed cluster profiles
    hexes_32748["cluster_id"] = hexes_32748["cluster_id"].astype(int)
    hexes_32748["cluster_label"] = hexes_32748["cluster_id"].map(REFINED_CLUSTER_LABELS)

    # Compute 10-min catchment areas & shrinkage metrics in EPSG:32748 before reprojection
    iso_10 = iso_32748[iso_32748["minutes"] == 10]
    area_off_map = (
        iso_10[iso_10["regime"] == "off_peak"].set_index("h3_id")["area_km2"].to_dict()
    )
    area_rush_map = (
        iso_10[iso_10["regime"] == "rush_hour"].set_index("h3_id")["area_km2"].to_dict()
    )

    hexes_32748["iso10_area_offpeak_km2"] = hexes_32748["h3_id"].map(area_off_map).astype(float)
    hexes_32748["iso10_area_rush_km2"] = hexes_32748["h3_id"].map(area_rush_map).astype(float)
    hexes_32748["area_shrinkage_pct"] = (
        100.0
        * (hexes_32748["iso10_area_offpeak_km2"] - hexes_32748["iso10_area_rush_km2"])
        / np.maximum(hexes_32748["iso10_area_offpeak_km2"], 1e-6)
    )
    hexes_32748["pop_shrinkage_pct"] = (
        100.0
        * (hexes_32748["reachable_pop_offpeak"] - hexes_32748["reachable_pop_peak"])
        / np.maximum(hexes_32748["reachable_pop_offpeak"], 1.0)
    )

    hexes_32748 = hexes_32748.sort_values("score_0_100", ascending=False).reset_index(drop=True)
    hexes_32748["rank"] = np.arange(1, len(hexes_32748) + 1, dtype=int)

    # Reproject to EPSG:4326 strictly at export
    hexes_4326 = hexes_32748.to_crs("EPSG:4326")
    iso_4326 = iso_32748.to_crs("EPSG:4326")

    # 1. Export bandung_hexes.geojson
    features: list[dict] = []
    for _, row in hexes_4326.iterrows():
        props = {
            "h3_id": str(row["h3_id"]),
            "label": str(row.get("label", row["h3_id"])),
            "kelurahan": str(row.get("kelurahan", "")),
            "kecamatan": str(row.get("kecamatan", "")),
            "top_road": str(row.get("top_road", "")),
            "rank": int(row["rank"]),
            "population": int(round(float(row["population"]))),
            "poi_count": int(row["poi_count"]),
            "cluster_id": int(row["cluster_id"]),
            "cluster_label": str(row["cluster_label"]),
            "score_0_100": round(float(row["score_0_100"]), 2),
            "reachable_pop_peak": int(round(float(row["reachable_pop_peak"]))),
            "reachable_pop_offpeak": int(round(float(row["reachable_pop_offpeak"]))),
            "bottleneck_idx": round(float(row["bottleneck_idx"]), 4),
            "competitor_count": int(row["competitor_count"]),
            "centroid_lat": round(float(row["centroid_lat"]), 5),
            "centroid_lon": round(float(row["centroid_lon"]), 5),
            "iso10_area_offpeak_km2": round(float(row["iso10_area_offpeak_km2"]), 2),
            "iso10_area_rush_km2": round(float(row["iso10_area_rush_km2"]), 2),
            "area_shrinkage_pct": round(float(row["area_shrinkage_pct"]), 1),
            "pop_shrinkage_pct": round(float(row["pop_shrinkage_pct"]), 1),
        }
        features.append(
            {
                "type": "Feature",
                "id": int(row["rank"]),
                "properties": props,
                "geometry": round_geometry(row["geometry"], ndigits=5),
            }
        )

    hex_geojson_path = OUT_DIR / "bandung_hexes.geojson"
    with open(hex_geojson_path, "w", encoding="utf-8") as f:
        json.dump(
            {"type": "FeatureCollection", "features": features},
            f,
            separators=(",", ":"),
        )

    # 2. Export isochrones_lookup.json keyed by h3_id -> regime -> minutes
    iso_lookup: dict[str, dict[str, dict[str, dict]]] = {}
    for _, row in iso_4326.iterrows():
        hid = str(row["h3_id"])
        regime = str(row["regime"])
        mins_key = str(int(row["minutes"]))
        if hid not in iso_lookup:
            iso_lookup[hid] = {"off_peak": {}, "rush_hour": {}}
        iso_lookup[hid][regime][mins_key] = round_geometry(row["geometry"], ndigits=5)

    iso_json_path = OUT_DIR / "isochrones_lookup.json"
    with open(iso_json_path, "w", encoding="utf-8") as f:
        json.dump(iso_lookup, f, separators=(",", ":"))

    # 3. Enrich and export validation_metrics.json
    cluster_profiles = []
    for cid, grp in hexes_32748.groupby("cluster_id"):
        cluster_profiles.append(
            {
                "cluster_id": int(cid),
                "cluster_label": REFINED_CLUSTER_LABELS[int(cid)],
                "hexes": int(len(grp)),
                "mean_pop": round(float(grp["population"].mean()), 1),
                "mean_poi": round(float(grp["poi_count"].mean()), 2),
                "mean_reach_pop": round(float(grp["reachable_pop_peak"].mean()), 1),
                "mean_bottleneck": round(float(grp["bottleneck_idx"].mean()), 3),
                "mean_score": round(float(grp["score_0_100"].mean()), 2),
            }
        )

    top_candidates = []
    for _, row in hexes_32748.head(10).iterrows():
        top_candidates.append(
            {
                "rank": int(row["rank"]),
                "h3_id": str(row["h3_id"]),
                "label": str(row.get("label", row["h3_id"])),
                "kelurahan": str(row.get("kelurahan", "")),
                "kecamatan": str(row.get("kecamatan", "")),
                "top_road": str(row.get("top_road", "")),
                "score_0_100": round(float(row["score_0_100"]), 2),
                "cluster_id": int(row["cluster_id"]),
                "cluster_label": str(row["cluster_label"]),
                "population": int(round(float(row["population"]))),
                "poi_count": int(row["poi_count"]),
                "reachable_pop_peak": int(round(float(row["reachable_pop_peak"]))),
                "reachable_pop_offpeak": int(round(float(row["reachable_pop_offpeak"]))),
                "bottleneck_idx": round(float(row["bottleneck_idx"]), 4),
                "competitor_count": int(row["competitor_count"]),
                "area_shrinkage_pct": round(float(row["area_shrinkage_pct"]), 1),
                "pop_shrinkage_pct": round(float(row["pop_shrinkage_pct"]), 1),
                "centroid_lat": round(float(row["centroid_lat"]), 5),
                "centroid_lon": round(float(row["centroid_lon"]), 5),
            }
        )

    validation_metrics["total_bandung_population"] = int(round(float(hexes_32748["population"].sum())))
    validation_metrics["total_bandung_pois"] = int(hexes_32748["poi_count"].sum())
    validation_metrics["cluster_profiles"] = cluster_profiles
    validation_metrics["top_candidates"] = top_candidates

    val_json_path = OUT_DIR / "validation_metrics.json"
    with open(val_json_path, "w", encoding="utf-8") as f:
        json.dump(validation_metrics, f, indent=2)

    # 4. Export bandung_roads.geojson (major arterials + Zenodo-matched segments)
    edges_32748 = gpd.read_file(PROCESSED_DIR / "bandung_edges_calibrated.gpkg", engine="pyogrio")
    roads_sub = edges_32748[
        edges_32748["hw_primary"].isin(MAJOR_ROAD_CLASSES)
        | edges_32748["zenodo_matched"].astype(bool)
    ].copy()
    roads_sub = roads_sub.sort_values("speed_rushhour_kph", ascending=True)
    roads_sub["_norm_wkb"] = roads_sub.geometry.apply(lambda g: g.normalize().wkb)
    roads_dedup = roads_sub.drop_duplicates("_norm_wkb").drop(columns=["_norm_wkb"]).copy()
    roads_dedup["geometry"] = roads_dedup.geometry.simplify(8.0, preserve_topology=True)
    roads_4326 = roads_dedup.to_crs("EPSG:4326")

    road_features: list[dict] = []
    for _, row in roads_4326.iterrows():
        road_features.append(
            {
                "type": "Feature",
                "properties": {
                    "hw": str(row["hw_primary"]),
                    "sp_off": round(float(row["speed_offpeak_kph"]), 1),
                    "sp_rush": round(float(row["speed_rushhour_kph"]), 1),
                    "b_idx": round(float(row["bottleneck_idx"]), 3),
                    "z": 1 if bool(row["zenodo_matched"]) else 0,
                },
                "geometry": round_geometry(row["geometry"], ndigits=5),
            }
        )

    roads_geojson_path = OUT_DIR / "bandung_roads.geojson"
    with open(roads_geojson_path, "w", encoding="utf-8") as f:
        json.dump(
            {"type": "FeatureCollection", "features": road_features},
            f,
            separators=(",", ":"),
        )

    print(f"--- PHASE 4 EXPORT SUMMARY ({time.time() - t0:.2f}s) ---")
    print(f"Exported hex features: {len(features):,} -> {hex_geojson_path.name} ({hex_geojson_path.stat().st_size / 1024:.1f} KB)")
    print(f"Exported isochrone keys: {len(iso_lookup):,} -> {iso_json_path.name} ({iso_json_path.stat().st_size / 1024:.1f} KB)")
    print(f"Exported validation metrics: {val_json_path.name} ({val_json_path.stat().st_size / 1024:.1f} KB)")
    print(f"Exported road features: {len(road_features):,} -> {roads_geojson_path.name} ({roads_geojson_path.stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
