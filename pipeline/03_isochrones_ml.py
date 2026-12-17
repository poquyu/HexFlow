"""Phase 3: Pre-computed 5/10/15-min isochrones, Node2Vec + K-Means clustering, site scoring, and validation."""

from pathlib import Path
import json
import math
import time

import esda
import geopandas as gpd
import h3
import libpysal
import networkx as nx
from node2vec import Node2Vec
import numpy as np
import osmnx as ox
import pandas as pd
from shapely import concave_hull
from shapely.geometry import MultiPoint
from shapely.ops import unary_union
from sklearn.cluster import KMeans
from sklearn.decomposition import PCA
from sklearn.metrics import davies_bouldin_score, silhouette_score
from sklearn.preprocessing import StandardScaler


PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
TARGET_CRS = "EPSG:32748"

ISOCHRONE_MINUTES = (5, 10, 15)
SIMPLIFY_TOL_M = 25.0
CONCAVE_RATIO = 0.22


def build_routing_digraph(G: nx.MultiDiGraph, weight_col: str) -> nx.DiGraph:
    """Collapse MultiDiGraph into a simple DiGraph keeping minimum travel-time edges."""
    G_di = nx.DiGraph()
    for nid, data in G.nodes(data=True):
        G_di.add_node(nid, x=float(data["x"]), y=float(data["y"]))

    for u, v, data in G.edges(data=True):
        w = float(data[weight_col])
        length_m = float(data["length_m"])
        b_idx = float(data["bottleneck_idx"])
        if G_di.has_edge(u, v):
            if w < G_di[u][v]["weight"]:
                G_di[u][v]["weight"] = w
                G_di[u][v]["length_m"] = length_m
                G_di[u][v]["bottleneck_idx"] = b_idx
        else:
            G_di.add_edge(u, v, weight=w, length_m=length_m, bottleneck_idx=b_idx)
    return G_di


def build_isochrone_polygon(pts: list[tuple[float, float]]) -> object:
    """Construct a valid concave-hull polygon in EPSG:32748 from reachable node coordinates."""
    if len(pts) < 4:
        return MultiPoint(pts).buffer(150.0)
    mp = MultiPoint(pts)
    hull = concave_hull(mp, ratio=CONCAVE_RATIO)
    if hull.is_empty or hull.geom_type not in {"Polygon", "MultiPolygon"} or hull.area <= 1.0:
        hull = mp.convex_hull
    if hull.is_empty or hull.geom_type not in {"Polygon", "MultiPolygon"} or hull.area <= 1.0:
        hull = mp.buffer(150.0)
    if not hull.is_valid:
        hull = hull.buffer(0)
    return hull


def simplify_and_nest_isochrones(polys: dict[int, object]) -> dict[int, object]:
    """Simplify 5/10/15-min polygons in EPSG:32748 and enforce strict 5 <= 10 <= 15 nesting."""
    simplified: dict[int, object] = {}
    for mins in ISOCHRONE_MINUTES:
        p = polys[mins].simplify(SIMPLIFY_TOL_M, preserve_topology=True)
        if not p.is_valid:
            p = p.buffer(0)
        simplified[mins] = p

    p5 = simplified[5]
    p10 = unary_union([p5, simplified[10]])
    p15 = unary_union([p10, simplified[15]])
    return {5: p5, 10: p10, 15: p15}


def _extract_polygonal(geom: object) -> object | None:
    """Extract only valid polygonal parts from Polygon, MultiPolygon, or GeometryCollection."""
    if geom is None or geom.is_empty:
        return None
    if geom.geom_type in {"Polygon", "MultiPolygon"}:
        fixed = geom if geom.is_valid else geom.buffer(0)
        return fixed if (not fixed.is_empty and fixed.area > 1.0) else None
    if geom.geom_type == "GeometryCollection":
        polys = [g for g in geom.geoms if g.geom_type in {"Polygon", "MultiPolygon"} and not g.is_empty]
        if not polys:
            return None
        merged = unary_union(polys)
        fixed = merged if merged.is_valid else merged.buffer(0)
        return fixed if (not fixed.is_empty and fixed.area > 1.0) else None
    return None


def clip_rush_to_offpeak(
    nested_rush: dict[int, object], nested_off: dict[int, object]
) -> dict[int, object]:
    """Clip Rush-Hour rings to Off-Peak counterparts so rush_hour <= off_peak and 5 <= 10 <= 15 hold strictly."""
    clipped: dict[int, object] = {}
    for mins in ISOCHRONE_MINUTES:
        inter = nested_rush[mins].intersection(nested_off[mins])
        poly = _extract_polygonal(inter)
        clipped[mins] = poly if poly is not None else nested_off[mins]

    r5 = clipped[5]
    r10 = unary_union([r5, clipped[10]])
    r15 = unary_union([r10, clipped[15]])
    return {5: r5, 10: r10, 15: r15}


def minmax_norm(values: np.ndarray) -> np.ndarray:
    """Min-max normalize array to [0, 1]."""
    vmin = float(np.min(values))
    vmax = float(np.max(values))
    if vmax <= vmin + 1e-12:
        return np.zeros_like(values, dtype=float)
    return (values - vmin) / (vmax - vmin)


def compute_node2vec_kmeans(
    hexes_df: pd.DataFrame,
    rush_travel_times: list[dict[int, float]],
) -> tuple[np.ndarray, list[str], dict]:
    """Build hex transit graph, generate Node2Vec embeddings, and select optimal K-Means clusters."""
    hex_ids = hexes_df["h3_id"].tolist()
    id_to_idx = {hid: idx for idx, hid in enumerate(hex_ids)}
    n_hex = len(hex_ids)

    G_hex = nx.DiGraph()
    for hid in hex_ids:
        G_hex.add_node(hid)

    for i, hid in enumerate(hex_ids):
        times_i = rush_travel_times[i]
        # Connect H3 ring-1 spatial neighbors within Bandung
        for nb_id in h3.grid_disk(hid, 1):
            if nb_id == hid or nb_id not in id_to_idx:
                continue
            j = id_to_idx[nb_id]
            t_sec = times_i.get(j)
            w = math.exp(-t_sec / 300.0) if t_sec is not None else 0.15
            G_hex.add_edge(hid, nb_id, weight=float(w))

        # Connect top 8 fastest-reachable hexes by Rush-Hour travel time
        fastest = sorted(
            ((j, t_sec) for j, t_sec in times_i.items() if j != i),
            key=lambda pair: pair[1],
        )[:8]
        for j, t_sec in fastest:
            nb_id = hex_ids[j]
            w = math.exp(-t_sec / 300.0)
            if not G_hex.has_edge(hid, nb_id) or w > G_hex[hid][nb_id]["weight"]:
                G_hex.add_edge(hid, nb_id, weight=float(w))

    n2v = Node2Vec(
        G_hex,
        dimensions=16,
        walk_length=20,
        num_walks=80,
        p=1.0,
        q=0.5,
        weight_key="weight",
        workers=1,
        quiet=True,
        seed=42,
    )
    w2v_model = n2v.fit(window=5, min_count=1, epochs=10, seed=42)
    raw_emb = np.vstack([w2v_model.wv[hid] for hid in hex_ids])

    emb_scaled = StandardScaler().fit_transform(raw_emb)
    emb_pca = PCA(n_components=4, random_state=42).fit_transform(emb_scaled)
    emb_block = StandardScaler().fit_transform(emb_pca) / math.sqrt(4.0)

    shrinkage_pct = (
        hexes_df["reachable_pop_offpeak"].to_numpy(dtype=float)
        - hexes_df["reachable_pop_peak"].to_numpy(dtype=float)
    ) / np.maximum(hexes_df["reachable_pop_offpeak"].to_numpy(dtype=float), 1.0)

    feat_matrix = np.column_stack(
        [
            np.log1p(hexes_df["population"].to_numpy(dtype=float)),
            np.log1p(hexes_df["poi_count"].to_numpy(dtype=float)),
            np.log1p(hexes_df["competitor_count"].to_numpy(dtype=float)),
            hexes_df["reachable_pop_peak"].to_numpy(dtype=float),
            hexes_df["bottleneck_idx"].to_numpy(dtype=float),
            shrinkage_pct,
        ]
    )
    feat_block = StandardScaler().fit_transform(feat_matrix) / math.sqrt(feat_matrix.shape[1])
    X_cluster = np.hstack([emb_block, feat_block])

    k_scores: list[dict] = []
    best_k = 3
    best_sil = -1.0
    best_labels = np.zeros(n_hex, dtype=int)
    for k in (3, 4, 5):
        km = KMeans(n_clusters=k, n_init=50, random_state=42)
        labels = km.fit_predict(X_cluster)
        sil = float(silhouette_score(X_cluster, labels))
        dbi = float(davies_bouldin_score(X_cluster, labels))
        k_scores.append({"k": k, "silhouette": sil, "davies_bouldin": dbi})
        if sil > best_sil:
            best_sil = sil
            best_k = k
            best_labels = labels

    # Relabel deterministically in descending order of cluster mean poi_count
    tmp_df = pd.DataFrame(
        {"raw_cluster": best_labels, "poi_count": hexes_df["poi_count"].to_numpy(dtype=float)}
    )
    order = (
        tmp_df.groupby("raw_cluster")["poi_count"]
        .mean()
        .sort_values(ascending=False)
        .index.tolist()
    )
    remap = {old_c: new_c for new_c, old_c in enumerate(order)}
    ordered_labels = np.array([remap[c] for c in best_labels], dtype=int)

    label_names_by_k = {
        3: {
            0: "CBD & Commercial Core",
            1: "Dense Urban Transit Belt",
            2: "Residential & Peripheral",
        },
        4: {
            0: "CBD & Commercial Core",
            1: "Dense Mixed-Use Arterial",
            2: "Urban Residential Catchment",
            3: "Outer / Low-Density Edge",
        },
        5: {
            0: "CBD & Commercial Core",
            1: "Dense Mixed-Use Arterial",
            2: "Mid-Density Urban Residential",
            3: "Suburban Feeder Zone",
            4: "Outer / Low-Density Edge",
        },
    }
    name_map = label_names_by_k[best_k]
    cluster_labels = [name_map[int(c)] for c in ordered_labels]

    chosen_metrics = next(m for m in k_scores if m["k"] == best_k)
    return ordered_labels, cluster_labels, {
        "chosen_k": best_k,
        "silhouette_score": chosen_metrics["silhouette"],
        "davies_bouldin_index": chosen_metrics["davies_bouldin"],
        "k_sweep": k_scores,
        "hex_transit_graph_edges": G_hex.number_of_edges(),
    }


def compute_morans_i(hexes_gdf: gpd.GeoDataFrame) -> dict:
    """Compute Global Moran's I on score_0_100 using Queen contiguity (with KNN island guard)."""
    w = libpysal.weights.Queen.from_dataframe(hexes_gdf, use_index=False)
    islands = list(w.islands)
    if islands:
        w_knn = libpysal.weights.KNN.from_dataframe(hexes_gdf, k=1)
        w = libpysal.weights.w_union(w, w_knn)
    w.transform = "r"
    np.random.seed(42)
    moran = esda.Moran(hexes_gdf["score_0_100"].to_numpy(dtype=float), w, permutations=999)
    return {
        "morans_i": float(moran.I),
        "expected_i": float(moran.EI),
        "p_sim": float(moran.p_sim),
        "z_sim": float(moran.z_sim),
        "islands_fixed": len(islands),
    }


def compute_commercial_lift(
    hexes_df: pd.DataFrame, reachable_sets_peak: list[set[int]]
) -> list[dict]:
    """Compare unique 10-min Rush-Hour population coverage of Top-K scored sites vs. POI-density baseline."""
    pops = hexes_df["population"].to_numpy(dtype=float)
    total_pop = float(pops.sum())

    scored_order = hexes_df["score_0_100"].to_numpy(dtype=float).argsort()[::-1]
    baseline_df = hexes_df.assign(idx=np.arange(len(hexes_df))).sort_values(
        by=["poi_count", "population"], ascending=[False, False]
    )
    baseline_order = baseline_df["idx"].to_numpy(dtype=int)

    results: list[dict] = []
    for k in (3, 5, 10):
        union_scored: set[int] = set()
        for idx in scored_order[:k]:
            union_scored.update(reachable_sets_peak[int(idx)])
        pop_scored = float(sum(pops[j] for j in union_scored))

        union_base: set[int] = set()
        for idx in baseline_order[:k]:
            union_base.update(reachable_sets_peak[int(idx)])
        pop_base = float(sum(pops[j] for j in union_base))

        lift_pct = 100.0 * (pop_scored - pop_base) / max(pop_base, 1.0)
        results.append(
            {
                "k": k,
                "scored_union_pop": pop_scored,
                "scored_coverage_pct": 100.0 * pop_scored / max(total_pop, 1.0),
                "baseline_union_pop": pop_base,
                "baseline_coverage_pct": 100.0 * pop_base / max(total_pop, 1.0),
                "lift_pct": lift_pct,
            }
        )
    return results


def main() -> None:
    t0 = time.time()
    hexes_gdf = gpd.read_file(PROCESSED_DIR / "bandung_hexes.gpkg", engine="pyogrio").to_crs(TARGET_CRS)
    n_hex = len(hexes_gdf)

    edge_dtypes = {
        "length_m": float,
        "speed_base_kph": float,
        "penalty_intersection_s": float,
        "bottleneck_struct": float,
        "overlap_ratio": float,
        "jam_eff_offpeak": float,
        "jam_eff_rushhour": float,
        "speed_offpeak_kph": float,
        "speed_rushhour_kph": float,
        "travel_time_offpeak_s": float,
        "travel_time_rushhour_s": float,
        "bottleneck_idx": float,
    }
    G = ox.io.load_graphml(PROCESSED_DIR / "bandung_calibrated_graph.graphml", edge_dtypes=edge_dtypes)

    G_off = build_routing_digraph(G, "travel_time_offpeak_s")
    G_rush = build_routing_digraph(G, "travel_time_rushhour_s")
    node_xy = {nid: (float(d["x"]), float(d["y"])) for nid, d in G.nodes(data=True)}

    centroids = hexes_gdf.geometry.centroid
    origin_nodes = ox.distance.nearest_nodes(G, X=centroids.x.to_numpy(), Y=centroids.y.to_numpy())
    origin_nodes = [int(n) if isinstance(next(iter(G.nodes)), int) else n for n in origin_nodes]
    hexes_gdf["origin_node"] = origin_nodes

    pops = hexes_gdf["population"].to_numpy(dtype=float)
    pois = hexes_gdf["poi_count"].to_numpy(dtype=float)
    hex_ids = hexes_gdf["h3_id"].tolist()

    iso_records: list[dict] = []
    reachable_sets_peak: list[set[int]] = []
    reachable_sets_offpeak: list[set[int]] = []
    reachable_pop_peak = np.zeros(n_hex, dtype=float)
    reachable_pop_offpeak = np.zeros(n_hex, dtype=float)
    competitor_count = np.zeros(n_hex, dtype=float)
    hex_bottleneck_idx = np.full(n_hex, np.nan, dtype=float)
    rush_travel_times: list[dict[int, float]] = []

    for i in range(n_hex):
        src = origin_nodes[i]
        hid = hex_ids[i]

        pred_off, dist_off = nx.dijkstra_predecessor_and_distance(
            G_off, source=src, cutoff=900.0, weight="weight"
        )
        pred_rush, dist_rush = nx.dijkstra_predecessor_and_distance(
            G_rush, source=src, cutoff=900.0, weight="weight"
        )

        # Build 5, 10, 15-min concave-hull isochrones (Off-Peak first, then Rush-Hour clipped <= Off-Peak)
        raw_off = {
            mins: build_isochrone_polygon([node_xy[v] for v, t in dist_off.items() if t <= mins * 60.0])
            for mins in ISOCHRONE_MINUTES
        }
        nested_off = simplify_and_nest_isochrones(raw_off)

        raw_rush = {
            mins: build_isochrone_polygon([node_xy[v] for v, t in dist_rush.items() if t <= mins * 60.0])
            for mins in ISOCHRONE_MINUTES
        }
        nested_rush = clip_rush_to_offpeak(simplify_and_nest_isochrones(raw_rush), nested_off)

        for regime, nested_polys in (("off_peak", nested_off), ("rush_hour", nested_rush)):
            for mins in ISOCHRONE_MINUTES:
                poly = nested_polys[mins]
                iso_records.append(
                    {
                        "h3_id": hid,
                        "regime": regime,
                        "minutes": mins,
                        "area_km2": float(poly.area / 1e6),
                        "geometry": poly,
                    }
                )

        # Reachable hexes within 10-min (600s) driving time
        reach_off = {j for j, onode in enumerate(origin_nodes) if onode in dist_off and dist_off[onode] <= 600.0}
        reach_off.add(i)
        reach_peak = {j for j, onode in enumerate(origin_nodes) if onode in dist_rush and dist_rush[onode] <= 600.0}
        reach_peak.add(i)

        reachable_sets_offpeak.append(reach_off)
        reachable_sets_peak.append(reach_peak)
        reachable_pop_offpeak[i] = float(sum(pops[j] for j in reach_off))
        reachable_pop_peak[i] = float(sum(pops[j] for j in reach_peak))
        competitor_count[i] = float(sum(pois[j] for j in reach_peak))

        # Store Rush-Hour travel times up to 15 min (900s) for Node2Vec hex transit graph
        t_map = {
            j: float(dist_rush[onode])
            for j, onode in enumerate(origin_nodes)
            if j != i and onode in dist_rush
        }
        rush_travel_times.append(t_map)

        # Length-weighted mean bottleneck_idx along outgoing 10-min Rush-Hour shortest-path tree edges
        weighted_b = 0.0
        total_len = 0.0
        for v, t in dist_rush.items():
            if t <= 600.0 and v != src:
                plist = pred_rush.get(v)
                if plist:
                    u = plist[0]
                    edata = G_rush[u][v]
                    elen = edata["length_m"]
                    weighted_b += elen * edata["bottleneck_idx"]
                    total_len += elen
        if total_len > 0.0:
            hex_bottleneck_idx[i] = weighted_b / total_len

    median_b = float(np.nanmedian(hex_bottleneck_idx))
    hex_bottleneck_idx = np.where(np.isnan(hex_bottleneck_idx), median_b, hex_bottleneck_idx)

    hexes_gdf["reachable_pop_peak"] = reachable_pop_peak
    hexes_gdf["reachable_pop_offpeak"] = reachable_pop_offpeak
    hexes_gdf["competitor_count"] = competitor_count.astype("int64")
    hexes_gdf["bottleneck_idx"] = hex_bottleneck_idx

    # Composite Site Score: S_i = 0.50 * P_hat - 0.30 * B_hat - 0.20 * C_hat, rescaled to 0-100
    p_hat = minmax_norm(reachable_pop_peak)
    b_hat = minmax_norm(hex_bottleneck_idx)
    c_hat = minmax_norm(competitor_count)
    score_raw = 0.50 * p_hat - 0.30 * b_hat - 0.20 * c_hat
    score_0_100 = 100.0 * minmax_norm(score_raw)
    hexes_gdf["score_raw"] = score_raw
    hexes_gdf["score_0_100"] = score_0_100

    # Graph ML Clustering (Node2Vec + K-Means)
    cluster_ids, cluster_labels, cluster_metrics = compute_node2vec_kmeans(
        hexes_gdf.drop(columns=["geometry"]), rush_travel_times
    )
    hexes_gdf["cluster_id"] = cluster_ids
    hexes_gdf["cluster_label"] = cluster_labels

    # Validation Metrics
    iso_gdf = gpd.GeoDataFrame(iso_records, geometry="geometry", crs=TARGET_CRS)
    iso_10_off = iso_gdf[(iso_gdf["regime"] == "off_peak") & (iso_gdf["minutes"] == 10)]["area_km2"].to_numpy()
    iso_10_rush = iso_gdf[(iso_gdf["regime"] == "rush_hour") & (iso_gdf["minutes"] == 10)]["area_km2"].to_numpy()

    area_shrink_pct = 100.0 * (np.mean(iso_10_off) - np.mean(iso_10_rush)) / max(np.mean(iso_10_off), 1e-9)
    med_area_shrink_pct = 100.0 * (np.median(iso_10_off) - np.median(iso_10_rush)) / max(np.median(iso_10_off), 1e-9)
    pop_shrink_pct = 100.0 * (np.mean(reachable_pop_offpeak) - np.mean(reachable_pop_peak)) / max(np.mean(reachable_pop_offpeak), 1e-9)
    med_pop_shrink_pct = 100.0 * (np.median(reachable_pop_offpeak) - np.median(reachable_pop_peak)) / max(np.median(reachable_pop_offpeak), 1e-9)

    moran_metrics = compute_morans_i(hexes_gdf)
    lift_metrics = compute_commercial_lift(hexes_gdf.drop(columns=["geometry"]), reachable_sets_peak)

    validation_summary = {
        "hex_count": int(n_hex),
        "isochrone_polygon_count": int(len(iso_gdf)),
        "catchment_shrinkage_10min": {
            "off_peak_mean_area_km2": float(np.mean(iso_10_off)),
            "rush_hour_mean_area_km2": float(np.mean(iso_10_rush)),
            "mean_area_shrinkage_pct": float(area_shrink_pct),
            "off_peak_median_area_km2": float(np.median(iso_10_off)),
            "rush_hour_median_area_km2": float(np.median(iso_10_rush)),
            "median_area_shrinkage_pct": float(med_area_shrink_pct),
            "off_peak_mean_reachable_pop": float(np.mean(reachable_pop_offpeak)),
            "rush_hour_mean_reachable_pop": float(np.mean(reachable_pop_peak)),
            "mean_pop_shrinkage_pct": float(pop_shrink_pct),
            "off_peak_median_reachable_pop": float(np.median(reachable_pop_offpeak)),
            "rush_hour_median_reachable_pop": float(np.median(reachable_pop_peak)),
            "median_pop_shrinkage_pct": float(med_pop_shrink_pct),
        },
        "clustering": cluster_metrics,
        "spatial_coherence": moran_metrics,
        "commercial_lift": lift_metrics,
    }

    # Save processed outputs (all geometries strictly in EPSG:32748)
    hexes_gdf["origin_node"] = hexes_gdf["origin_node"].astype(str)
    hexes_gdf.to_file(PROCESSED_DIR / "bandung_hexes_scored.gpkg", driver="GPKG", engine="pyogrio")
    iso_gdf.to_file(PROCESSED_DIR / "bandung_isochrones.gpkg", driver="GPKG", engine="pyogrio")
    with open(PROCESSED_DIR / "validation_metrics.json", "w", encoding="utf-8") as f:
        json.dump(validation_summary, f, indent=2)

    # Print concise summary (Context Hygiene: no raw geometries or coordinate dumps)
    print(f"\n--- PHASE 3 SUMMARY ({time.time() - t0:.1f}s) ---")
    print(f"Hexes scored: {n_hex:,} | Isochrone polygons: {len(iso_gdf):,} (valid={int(iso_gdf.is_valid.all())})")
    print(
        f"10-min Catchment Area: Off-Peak mean={np.mean(iso_10_off):.2f} km2 (med={np.median(iso_10_off):.2f}) -> "
        f"Rush Hour mean={np.mean(iso_10_rush):.2f} km2 (med={np.median(iso_10_rush):.2f}) "
        f"[mean shrinkage={area_shrink_pct:.1f}%, med={med_area_shrink_pct:.1f}%]"
    )
    print(
        f"10-min Reachable Pop:  Off-Peak mean={np.mean(reachable_pop_offpeak):,.0f} (med={np.median(reachable_pop_offpeak):,.0f}) -> "
        f"Rush Hour mean={np.mean(reachable_pop_peak):,.0f} (med={np.median(reachable_pop_peak):,.0f}) "
        f"[mean shrinkage={pop_shrink_pct:.1f}%, med={med_pop_shrink_pct:.1f}%]"
    )
    print(
        f"Clustering (Node2Vec + K-Means): k={cluster_metrics['chosen_k']}, "
        f"Silhouette={cluster_metrics['silhouette_score']:.4f}, "
        f"Davies-Bouldin={cluster_metrics['davies_bouldin_index']:.4f}"
    )
    print("K-sweep:", [(d["k"], round(d["silhouette"], 4), round(d["davies_bouldin"], 4)) for d in cluster_metrics["k_sweep"]])
    print(
        f"Global Moran's I (score_0_100): I={moran_metrics['morans_i']:.4f}, "
        f"z={moran_metrics['z_sim']:.2f}, p={moran_metrics['p_sim']:.4f}, islands_fixed={moran_metrics['islands_fixed']}"
    )

    print("\nCluster Profiles:")
    prof = (
        hexes_gdf.drop(columns=["geometry"])
        .groupby(["cluster_id", "cluster_label"])
        .agg(
            hexes=("h3_id", "size"),
            mean_pop=("population", "mean"),
            mean_poi=("poi_count", "mean"),
            mean_reach_pop=("reachable_pop_peak", "mean"),
            mean_bottleneck=("bottleneck_idx", "mean"),
            mean_score=("score_0_100", "mean"),
        )
    )
    print(prof.round(2).to_string())

    print("\nCommercial Lift (Unique 10-min Rush-Hour Population Coverage: Scored vs. Naive POI-Density):")
    print(pd.DataFrame(lift_metrics).round(2).to_string(index=False))

    print("\nTop 5 Candidate Dark-Store Hexes (geometry dropped):")
    top5_cols = [
        "h3_id",
        "score_0_100",
        "cluster_id",
        "cluster_label",
        "population",
        "poi_count",
        "reachable_pop_peak",
        "bottleneck_idx",
        "competitor_count",
    ]
    top5 = hexes_gdf.drop(columns=["geometry"]).sort_values("score_0_100", ascending=False).head(5)[top5_cols]
    print(top5.round(3).to_string(index=False))


if __name__ == "__main__":
    main()
