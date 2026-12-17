"""Phase 2: 4-layer Off-Peak & Rush-Hour travel-time engine with Zenodo geometric map-matching."""

from collections import defaultdict
from pathlib import Path
import ast
import math
import time

import geopandas as gpd
import networkx as nx
import numpy as np
import osmnx as ox
import pandas as pd
from shapely import STRtree
from shapely.geometry import GeometryCollection, LineString, MultiLineString
from shapely.ops import unary_union


PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
TRAFFIC_DIR = PROJECT_ROOT / "data" / "traffic_bdg_output"
TARGET_CRS = "EPSG:32748"

BASE_SPEED_KPH = {
    "motorway": 55.0,
    "motorway_link": 40.0,
    "trunk": 35.0,
    "trunk_link": 28.0,
    "primary": 25.0,
    "primary_link": 22.0,
    "secondary": 22.0,
    "secondary_link": 18.0,
    "tertiary": 18.0,
    "tertiary_link": 15.0,
    "residential": 12.0,
    "unclassified": 12.0,
    "living_street": 10.0,
}
DEFAULT_SPEED_KPH = 12.0

BUFFER_M = 15.0
MAX_BEARING_DIFF_DEG = 30.0
MIN_OVERLAP_RATIO = 0.30


def _parse_highway_classes(hw_val: object) -> list[str]:
    """Normalize OSM highway attribute (str, list, or stringified list) into a list of tags."""
    if hw_val is None or (isinstance(hw_val, float) and math.isnan(hw_val)):
        return []
    if isinstance(hw_val, (list, tuple)):
        return [str(x) for x in hw_val if x]
    s = str(hw_val).strip()
    if s.startswith("[") and s.endswith("]"):
        try:
            parsed = ast.literal_eval(s)
            if isinstance(parsed, (list, tuple)):
                return [str(x) for x in parsed if x]
        except (ValueError, SyntaxError):
            pass
    return [s] if s else []


def _resolve_base_speed(hw_val: object) -> float:
    classes = _parse_highway_classes(hw_val)
    if not classes:
        return DEFAULT_SPEED_KPH
    speeds = [BASE_SPEED_KPH.get(c, DEFAULT_SPEED_KPH) for c in classes]
    return float(sum(speeds) / len(speeds))


def _primary_highway_label(hw_val: object) -> str:
    classes = _parse_highway_classes(hw_val)
    if not classes:
        return "other"
    return classes[0]


def _robust_minmax_log(values: np.ndarray, q: float = 0.99) -> np.ndarray:
    """Apply log1p, clip at the q-th quantile, and min-max scale to [0, 1]."""
    logged = np.log1p(np.maximum(values, 0.0))
    hi = float(np.quantile(logged, q))
    lo = float(np.min(logged))
    if hi <= lo + 1e-12:
        return np.zeros_like(logged, dtype=float)
    clipped = np.clip(logged, lo, hi)
    return (clipped - lo) / (hi - lo)


def _longest_linestring(geom: object) -> LineString | None:
    """Extract the longest LineString from a LineString, MultiLineString, or GeometryCollection."""
    if geom is None or geom.is_empty:
        return None
    if isinstance(geom, LineString):
        return geom if geom.length > 0 else None
    if isinstance(geom, (MultiLineString, GeometryCollection)):
        candidates = []
        for g in geom.geoms:
            sub = _longest_linestring(g)
            if sub is not None:
                candidates.append(sub)
        if not candidates:
            return None
        return max(candidates, key=lambda g: g.length)
    return None


def _axial_bearing_deg(line: LineString) -> float | None:
    """Compute undirected axial bearing in [0, 180) degrees from segment endpoints."""
    coords = line.coords
    if len(coords) < 2:
        return None
    dx = coords[-1][0] - coords[0][0]
    dy = coords[-1][1] - coords[0][1]
    if math.hypot(dx, dy) < 1e-3:
        return None
    return math.degrees(math.atan2(dx, dy)) % 180.0


def _axial_bearing_diff(b1: float, b2: float) -> float:
    diff = abs(b1 - b2) % 180.0
    return min(diff, 180.0 - diff)


def load_zenodo_segments(bandung_poly_32748: object) -> gpd.GeoDataFrame:
    """Load Off-Peak and Rush-Hour Zenodo buckets, compute jam_eff, clip and explode in EPSG:32748."""
    files = {
        "night": TRAFFIC_DIR / "night_bdg.gpkg",
        "late_night": TRAFFIC_DIR / "late_night_bdg.gpkg",
        "morning_peak": TRAFFIC_DIR / "morning_peak_bdg.gpkg",
        "evening_peak": TRAFFIC_DIR / "evening_peak_bdg.gpkg",
    }
    frames = {k: gpd.read_file(p, engine="pyogrio") for k, p in files.items()}

    base = frames["evening_peak"]
    for name, gdf in frames.items():
        if len(gdf) != len(base):
            raise ValueError(f"Zenodo row count mismatch for {name}: {len(gdf)} vs {len(base)}")
        if not gdf.geometry.equals(base.geometry):
            raise ValueError(f"Zenodo geometry alignment mismatch for {name}")

    jam_eff = {
        name: np.minimum(
            10.0,
            gdf["jam_factor_mean"].to_numpy(dtype=float)
            + 1.5 * gdf["jam_factor_std"].to_numpy(dtype=float),
        )
        for name, gdf in frames.items()
    }

    combined = gpd.GeoDataFrame(
        {
            "zenodo_id": np.arange(len(base), dtype=np.int64),
            "jam_eff_offpeak": 0.5 * (jam_eff["night"] + jam_eff["late_night"]),
            "jam_eff_rushhour": np.maximum(jam_eff["morning_peak"], jam_eff["evening_peak"]),
        },
        geometry=base.geometry,
        crs=base.crs,
    ).to_crs(TARGET_CRS)

    bandung_buf = bandung_poly_32748.buffer(500.0)
    combined = combined[combined.geometry.intersects(bandung_buf)].copy()
    parts = combined.explode(index_parts=False).reset_index(drop=True)
    parts = parts[parts.geometry.length >= 1.0].reset_index(drop=True)
    return parts


def compute_structural_bottleneck(
    G: nx.MultiDiGraph, edges_gdf: gpd.GeoDataFrame, pois_gdf: gpd.GeoDataFrame
) -> np.ndarray:
    """Compute Layer 3 structural bottleneck score in [0, 1] via betweenness + 50m POI density."""
    G_di = nx.DiGraph()
    for u, v, data in G.edges(data=True):
        bt = float(data["base_time_s"])
        if G_di.has_edge(u, v):
            if bt < G_di[u][v]["base_time_s"]:
                G_di[u][v]["base_time_s"] = bt
        else:
            G_di.add_edge(u, v, base_time_s=bt)

    k_samples = min(300, G_di.number_of_nodes())
    eb = nx.edge_betweenness_centrality(G_di, k=k_samples, weight="base_time_s", seed=42)
    edge_bc = np.array([eb.get((u, v), 0.0) for u, v, _ in edges_gdf.index], dtype=float)

    if pois_gdf.empty:
        poi_counts = np.zeros(len(edges_gdf), dtype=float)
    else:
        edge_buffers = gpd.GeoDataFrame(
            {"edge_pos": np.arange(len(edges_gdf))},
            geometry=edges_gdf.geometry.buffer(50.0).to_numpy(),
            crs=TARGET_CRS,
        )
        id_col = "poi_id" if "poi_id" in pois_gdf.columns else "osm_id"
        joined = gpd.sjoin(
            edge_buffers,
            pois_gdf[[id_col, "geometry"]],
            how="inner",
            predicate="intersects",
        )
        counts_series = joined.groupby("edge_pos").size()
        poi_counts = (
            pd.Series(np.arange(len(edges_gdf)))
            .map(counts_series)
            .fillna(0)
            .to_numpy(dtype=float)
        )

    length_km = edges_gdf["length_m"].to_numpy(dtype=float) / 1000.0
    poi_density = poi_counts / (length_km + 0.05)

    bc_norm = _robust_minmax_log(edge_bc, q=0.99)
    poi_norm = _robust_minmax_log(poi_density, q=0.99)
    return 0.60 * bc_norm + 0.40 * poi_norm


def match_zenodo_to_edges(
    edges_gdf: gpd.GeoDataFrame, zenodo_parts: gpd.GeoDataFrame
) -> pd.DataFrame:
    """Map-match Zenodo LineStrings to OSM edges using 15m buffer, <=30 deg bearing, >=30% overlap."""
    edge_geoms = edges_gdf.geometry.tolist()
    norm_wkbs = [g.normalize().wkb for g in edge_geoms]

    unique_wkbs: list[bytes] = []
    unique_geoms: list[object] = []
    wkb_to_uidx: dict[bytes, int] = {}
    edge_to_uidx = np.empty(len(edge_geoms), dtype=np.int64)

    for i, (wkb, geom) in enumerate(zip(norm_wkbs, edge_geoms)):
        uidx = wkb_to_uidx.get(wkb)
        if uidx is None:
            uidx = len(unique_geoms)
            wkb_to_uidx[wkb] = uidx
            unique_wkbs.append(wkb)
            unique_geoms.append(geom)
        edge_to_uidx[i] = uidx

    zen_geoms = zenodo_parts.geometry.tolist()
    zen_bufs = [g.buffer(BUFFER_M) for g in zen_geoms]
    zen_offpeak = zenodo_parts["jam_eff_offpeak"].to_numpy(dtype=float)
    zen_rush = zenodo_parts["jam_eff_rushhour"].to_numpy(dtype=float)

    edge_bufs = [g.buffer(BUFFER_M) for g in unique_geoms]
    tree = STRtree(zen_bufs)
    pairs = tree.query(unique_geoms, predicate="intersects")

    accum: dict[int, list[tuple[object, float, float, float]]] = defaultdict(list)
    for uidx, zidx in zip(pairs[0], pairs[1]):
        e_geom = unique_geoms[int(uidx)]
        z_buf = zen_bufs[int(zidx)]
        edge_clip = e_geom.intersection(z_buf)
        if edge_clip.is_empty or edge_clip.length < 0.5:
            continue

        e_line = _longest_linestring(edge_clip)
        if e_line is None:
            continue
        b_edge = _axial_bearing_deg(e_line)
        if b_edge is None:
            continue

        z_geom = zen_geoms[int(zidx)]
        z_clip = z_geom.intersection(edge_bufs[int(uidx)])
        z_line = _longest_linestring(z_clip)
        if z_line is None or z_line.length < 1.0:
            z_line = z_geom
        b_zen = _axial_bearing_deg(z_line)
        if b_zen is None:
            continue

        if _axial_bearing_diff(b_edge, b_zen) > MAX_BEARING_DIFF_DEG:
            continue

        accum[int(uidx)].append(
            (edge_clip, float(edge_clip.length), float(zen_offpeak[int(zidx)]), float(zen_rush[int(zidx)]))
        )

    n_unique = len(unique_geoms)
    u_matched = np.zeros(n_unique, dtype=bool)
    u_overlap = np.zeros(n_unique, dtype=float)
    u_jam_off = np.full(n_unique, np.nan, dtype=float)
    u_jam_rush = np.full(n_unique, np.nan, dtype=float)

    for uidx, items in accum.items():
        e_len = unique_geoms[uidx].length
        if e_len <= 0:
            continue
        union_clip = unary_union([it[0] for it in items])
        overlap = min(1.0, float(union_clip.length / e_len))
        u_overlap[uidx] = overlap
        if overlap >= MIN_OVERLAP_RATIO:
            weights = np.array([it[1] for it in items], dtype=float)
            w_sum = float(weights.sum())
            if w_sum > 0:
                u_matched[uidx] = True
                u_jam_off[uidx] = float(np.sum(weights * np.array([it[2] for it in items])) / w_sum)
                u_jam_rush[uidx] = float(np.sum(weights * np.array([it[3] for it in items])) / w_sum)

    return pd.DataFrame(
        {
            "zenodo_matched": u_matched[edge_to_uidx],
            "overlap_ratio": u_overlap[edge_to_uidx],
            "jam_eff_offpeak": u_jam_off[edge_to_uidx],
            "jam_eff_rushhour": u_jam_rush[edge_to_uidx],
        },
        index=edges_gdf.index,
    )


def main() -> None:
    t0 = time.time()
    boundary_gdf = gpd.read_file(PROCESSED_DIR / "bandung_boundary.gpkg", engine="pyogrio").to_crs(TARGET_CRS)
    bandung_poly_32748 = unary_union(boundary_gdf.geometry.tolist())
    pois_gdf = gpd.read_file(PROCESSED_DIR / "bandung_pois.gpkg", engine="pyogrio").to_crs(TARGET_CRS)

    G = ox.io.load_graphml(PROCESSED_DIR / "bandung_drive_graph.graphml")
    nodes_gdf, edges_gdf = ox.convert.graph_to_gdfs(G)

    # Layer 1: Custom base speeds
    length_m = np.maximum(edges_gdf.geometry.length.to_numpy(dtype=float), 1.0)
    speed_base_kph = edges_gdf["highway"].map(_resolve_base_speed).to_numpy(dtype=float)
    base_time_s = length_m / (speed_base_kph / 3.6)

    edges_gdf["length_m"] = length_m
    edges_gdf["speed_base_kph"] = speed_base_kph
    edges_gdf["base_time_s"] = base_time_s
    edges_gdf["hw_primary"] = edges_gdf["highway"].map(_primary_highway_label)

    for (u, v, k), bt in zip(edges_gdf.index, base_time_s):
        G[u][v][k]["base_time_s"] = float(bt)

    # Layer 2: Intersection & signal penalties (entering node v)
    signal_penalties = np.array(
        [25.0 if G.nodes[v].get("highway") == "traffic_signals" else 0.0 for _, v, _ in edges_gdf.index],
        dtype=float,
    )
    junction_penalties = np.array(
        [7.0 if int(G.nodes[v].get("street_count", 0)) >= 3 else 0.0 for _, v, _ in edges_gdf.index],
        dtype=float,
    )
    penalty_intersection_s = signal_penalties + junction_penalties
    edges_gdf["penalty_intersection_s"] = penalty_intersection_s

    # Layer 3: Structural bottleneck friction
    bottleneck_struct = compute_structural_bottleneck(G, edges_gdf, pois_gdf)
    struct_mult_offpeak = 1.0 - 0.20 * bottleneck_struct
    struct_mult_rushhour = 1.0 - 0.35 * bottleneck_struct
    edges_gdf["bottleneck_struct"] = bottleneck_struct

    # Layer 4: Zenodo empirical calibration
    zenodo_parts = load_zenodo_segments(bandung_poly_32748)
    print(f"Loaded Zenodo exploded parts in Bandung (+500m): {len(zenodo_parts):,}")
    matched_df = match_zenodo_to_edges(edges_gdf, zenodo_parts)

    matched = matched_df["zenodo_matched"].to_numpy(dtype=bool)
    overlap_ratio = matched_df["overlap_ratio"].to_numpy(dtype=float)
    jam_off = matched_df["jam_eff_offpeak"].to_numpy(dtype=float)
    jam_rush = matched_df["jam_eff_rushhour"].to_numpy(dtype=float)

    jam_mult_off = np.where(matched, np.maximum(0.18, 1.0 - 0.08 * np.nan_to_num(jam_off, nan=0.0)), 1.0)
    jam_mult_rush = np.where(matched, np.maximum(0.18, 1.0 - 0.08 * np.nan_to_num(jam_rush, nan=0.0)), 1.0)

    speed_offpeak_kph = np.maximum(4.0, speed_base_kph * struct_mult_offpeak * jam_mult_off)
    speed_rushhour_unmatched = np.maximum(3.0, speed_base_kph * struct_mult_rushhour)
    speed_rushhour_matched = np.maximum(
        3.0, np.minimum(speed_offpeak_kph, speed_base_kph * struct_mult_offpeak * jam_mult_rush)
    )
    speed_rushhour_kph = np.where(matched, speed_rushhour_matched, speed_rushhour_unmatched)

    travel_time_offpeak_s = length_m / (speed_offpeak_kph / 3.6) + penalty_intersection_s
    travel_time_rushhour_s = length_m / (speed_rushhour_kph / 3.6) + penalty_intersection_s

    eff_speed_offpeak_kph = (length_m / travel_time_offpeak_s) * 3.6
    eff_speed_rushhour_kph = (length_m / travel_time_rushhour_s) * 3.6

    bottleneck_idx = np.where(
        matched,
        0.50 * bottleneck_struct + 0.50 * (np.nan_to_num(jam_rush, nan=0.0) / 10.0),
        bottleneck_struct,
    )

    edges_gdf["zenodo_matched"] = matched
    edges_gdf["overlap_ratio"] = overlap_ratio
    edges_gdf["jam_eff_offpeak"] = jam_off
    edges_gdf["jam_eff_rushhour"] = jam_rush
    edges_gdf["speed_offpeak_kph"] = speed_offpeak_kph
    edges_gdf["speed_rushhour_kph"] = speed_rushhour_kph
    edges_gdf["travel_time_offpeak_s"] = travel_time_offpeak_s
    edges_gdf["travel_time_rushhour_s"] = travel_time_rushhour_s
    edges_gdf["eff_speed_offpeak_kph"] = eff_speed_offpeak_kph
    edges_gdf["eff_speed_rushhour_kph"] = eff_speed_rushhour_kph
    edges_gdf["bottleneck_idx"] = bottleneck_idx

    attr_cols = [
        "length_m",
        "speed_base_kph",
        "penalty_intersection_s",
        "bottleneck_struct",
        "zenodo_matched",
        "overlap_ratio",
        "jam_eff_offpeak",
        "jam_eff_rushhour",
        "speed_offpeak_kph",
        "speed_rushhour_kph",
        "travel_time_offpeak_s",
        "travel_time_rushhour_s",
        "bottleneck_idx",
    ]
    for idx_tuple, row in edges_gdf[attr_cols].iterrows():
        u, v, k = idx_tuple
        edge_dict = G[u][v][k]
        for col in attr_cols:
            val = row[col]
            if col == "zenodo_matched":
                edge_dict[col] = bool(val)
            else:
                edge_dict[col] = float(val)

    ox.io.save_graphml(G, filepath=PROCESSED_DIR / "bandung_calibrated_graph.graphml")
    edges_out = edges_gdf.reset_index()
    for col in edges_out.columns:
        if col != edges_out.geometry.name and edges_out[col].dtype == "object":
            edges_out[col] = edges_out[col].astype(str)
    edges_out.to_file(PROCESSED_DIR / "bandung_edges_calibrated.gpkg", driver="GPKG", engine="pyogrio")

    # Summary statistics
    n_edges = len(edges_gdf)
    n_matched = int(matched.sum())
    pct_matched = 100.0 * n_matched / max(n_edges, 1)

    print(f"\n--- PHASE 2 SUMMARY ({time.time() - t0:.1f}s) ---")
    print(f"Total OSM drive edges:     {n_edges:,}")
    print(f"Zenodo-matched OSM edges:  {n_matched:,} ({pct_matched:.2f}%)")
    print(
        f"All edges median link speed:      Off-Peak = {np.median(speed_offpeak_kph):.2f} km/h | "
        f"Rush Hour = {np.median(speed_rushhour_kph):.2f} km/h"
    )
    print(
        f"All edges median effective speed: Off-Peak = {np.median(eff_speed_offpeak_kph):.2f} km/h | "
        f"Rush Hour = {np.median(eff_speed_rushhour_kph):.2f} km/h"
    )
    if n_matched > 0:
        print(
            f"Matched edges median link speed:  Off-Peak = {np.median(speed_offpeak_kph[matched]):.2f} km/h | "
            f"Rush Hour = {np.median(speed_rushhour_kph[matched]):.2f} km/h"
        )
        print(
            f"Matched edges eff. speed:         Off-Peak = {np.median(eff_speed_offpeak_kph[matched]):.2f} km/h | "
            f"Rush Hour = {np.median(eff_speed_rushhour_kph[matched]):.2f} km/h"
        )

    print("\nMatch rate breakdown by primary highway class (top 10):")
    hw_summary = (
        edges_gdf.groupby("hw_primary")
        .agg(
            edges=("zenodo_matched", "size"),
            matched=("zenodo_matched", "sum"),
            med_offpeak_kph=("speed_offpeak_kph", "median"),
            med_rush_kph=("speed_rushhour_kph", "median"),
        )
        .sort_values("edges", ascending=False)
        .head(10)
    )
    hw_summary["match_pct"] = 100.0 * hw_summary["matched"] / hw_summary["edges"]
    print(hw_summary[["edges", "matched", "match_pct", "med_offpeak_kph", "med_rush_kph"]].to_string())


if __name__ == "__main__":
    main()
