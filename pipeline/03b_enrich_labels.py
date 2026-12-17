"""Phase 3b: Enrich H3 hexes with offline OSM Kelurahan/Kecamatan names and top intersecting road."""

from pathlib import Path
import argparse
import ast
import re
import time

import geopandas as gpd
import osmium
import pandas as pd
import pyproj
from shapely.geometry import LineString
from shapely.ops import polygonize, transform, unary_union


PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = PROJECT_ROOT / "data" / "raw"
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
TARGET_CRS = "EPSG:32748"

PADDED_BBOX = (107.50, -7.02, 107.80, -6.80)
CIHAPIT_CITARUM_HEX = "888c1479e5fffff"

HIGHWAY_RANK = {
    "motorway": 6.0,
    "motorway_link": 5.5,
    "trunk": 5.0,
    "trunk_link": 4.5,
    "primary": 4.0,
    "primary_link": 3.5,
    "secondary": 3.0,
    "secondary_link": 2.5,
    "tertiary": 2.0,
    "tertiary_link": 1.5,
    "unclassified": 1.2,
    "residential": 1.0,
    "living_street": 0.5,
}


def find_pbf_path() -> Path:
    pbf_files = sorted(RAW_DIR.glob("*.osm.pbf"))
    if not pbf_files:
        raise FileNotFoundError(f"No *.osm.pbf file found in {RAW_DIR}")
    return pbf_files[0]


def _clean_admin_name(raw: str) -> str:
    cleaned = re.sub(r"^(Kelurahan|Kecamatan|Desa)\s+", "", raw.strip(), flags=re.IGNORECASE)
    return cleaned.strip()


def _clean_road_name(raw: object) -> str:
    if raw is None:
        return ""
    s = str(raw).strip()
    if not s or s.lower() in {"nan", "none", "null"}:
        return ""
    if s.startswith("[") and s.endswith("]"):
        try:
            parsed = ast.literal_eval(s)
            if isinstance(parsed, (list, tuple)):
                for item in parsed:
                    cand = str(item).strip()
                    if cand and cand.lower() not in {"nan", "none"}:
                        return cand
                return ""
        except (ValueError, SyntaxError):
            pass
    return s


def extract_bandung_admin_boundaries(
    pbf_path: Path, bandung_poly_32748: object
) -> gpd.GeoDataFrame:
    """Fast 3-pass C++ IdFilter extraction of Kota Bandung admin_level 6 & 7 polygons from PBF."""
    t0 = time.time()

    # Pass 1: Candidate administrative relations (admin_level 6 & 7)
    relations: list[dict] = []
    all_way_ids: set[int] = set()
    rel_fp = (
        osmium.FileProcessor(pbf_path)
        .with_filter(osmium.filter.EntityFilter(osmium.osm.RELATION))
        .with_filter(osmium.filter.KeyFilter("boundary"))
    )
    for rel in rel_fp:
        tags = rel.tags
        if tags.get("boundary") != "administrative":
            continue
        al = tags.get("admin_level", "")
        if al not in {"6", "7"}:
            continue
        name = tags.get("name", "")
        if not name:
            continue
        way_ids = [int(m.ref) for m in rel.members if m.type == "w"]
        if not way_ids:
            continue
        relations.append(
            {
                "rel_id": int(rel.id),
                "admin_level": al,
                "name": _clean_admin_name(name),
                "way_ids": way_ids,
            }
        )
        all_way_ids.update(way_ids)

    # Pass 2: Way node references for candidate admin ways
    way_refs: dict[int, list[int]] = {}
    needed_node_ids: set[int] = set()
    way_fp = (
        osmium.FileProcessor(pbf_path)
        .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
        .with_filter(osmium.filter.IdFilter(all_way_ids))
    )
    for w in way_fp:
        refs = [int(n.ref) for n in w.nodes]
        if len(refs) >= 2:
            wid = int(w.id)
            way_refs[wid] = refs
            needed_node_ids.update(refs)

    # Pass 3: Node coordinates inside padded Bandung bbox
    lon_min, lat_min, lon_max, lat_max = PADDED_BBOX
    node_coords: dict[int, tuple[float, float]] = {}
    node_fp = (
        osmium.FileProcessor(pbf_path)
        .with_filter(osmium.filter.EntityFilter(osmium.osm.NODE))
        .with_filter(osmium.filter.IdFilter(needed_node_ids))
    )
    for n in node_fp:
        if n.location.valid():
            lon, lat = n.location.lon, n.location.lat
            if lon_min <= lon <= lon_max and lat_min <= lat <= lat_max:
                node_coords[int(n.id)] = (lon, lat)

    to_metric = pyproj.Transformer.from_crs("EPSG:4326", TARGET_CRS, always_xy=True).transform
    records: list[dict] = []
    for rel in relations:
        lines = []
        for wid in rel["way_ids"]:
            refs = way_refs.get(wid)
            if not refs:
                continue
            pts = [node_coords[nid] for nid in refs if nid in node_coords]
            if len(pts) >= 2:
                lines.append(LineString(pts))
        if not lines:
            continue
        polys = list(polygonize(lines))
        if not polys:
            continue
        geom_4326 = unary_union(polys)
        geom_32748 = transform(to_metric, geom_4326)
        if not geom_32748.is_valid:
            geom_32748 = geom_32748.buffer(0)
        if geom_32748.is_empty or geom_32748.area <= 0:
            continue

        # Keep polygons that lie meaningfully inside Kota Bandung (>=25% area overlap)
        if not geom_32748.intersects(bandung_poly_32748):
            continue
        overlap_frac = geom_32748.intersection(bandung_poly_32748).area / geom_32748.area
        if overlap_frac < 0.25:
            continue

        records.append(
            {
                "rel_id": rel["rel_id"],
                "admin_level": rel["admin_level"],
                "name": rel["name"],
                "geometry": geom_32748,
            }
        )

    admin_gdf = gpd.GeoDataFrame(records, geometry="geometry", crs=TARGET_CRS)
    n6 = int((admin_gdf["admin_level"] == "6").sum())
    n7 = int((admin_gdf["admin_level"] == "7").sum())
    print(f"Extracted Bandung admin boundaries in {time.time() - t0:.1f}s | Kecamatan (lvl 6)={n6}, Kelurahan (lvl 7)={n7}")
    return admin_gdf


def assign_admin_names(
    hexes_gdf: gpd.GeoDataFrame, admin_gdf: gpd.GeoDataFrame, admin_level: str
) -> pd.Series:
    """Spatially join hex centroids to admin polygons (with nearest fallback for boundary hexes)."""
    sub = admin_gdf[admin_gdf["admin_level"] == admin_level][["name", "geometry"]].copy()
    if sub.empty:
        return pd.Series("", index=hexes_gdf.index)

    centroids_gdf = gpd.GeoDataFrame(
        {"h3_id": hexes_gdf["h3_id"]},
        geometry=hexes_gdf.geometry.centroid,
        crs=TARGET_CRS,
    )
    within_join = gpd.sjoin(centroids_gdf, sub, how="left", predicate="within")
    within_join = within_join.drop_duplicates(subset=["h3_id"]).set_index("h3_id")
    result = hexes_gdf["h3_id"].map(within_join["name"])

    missing_mask = result.isna()
    if missing_mask.any():
        missing_pts = centroids_gdf[centroids_gdf["h3_id"].isin(hexes_gdf.loc[missing_mask, "h3_id"])]
        nearest_join = gpd.sjoin_nearest(missing_pts, sub, how="left", max_distance=2000.0)
        nearest_join = nearest_join.drop_duplicates(subset=["h3_id"]).set_index("h3_id")
        fallback_vals = hexes_gdf.loc[missing_mask, "h3_id"].map(nearest_join["name"])
        result = result.where(~missing_mask, fallback_vals)

    return result.fillna("").astype(str)


def extract_top_roads(hexes_gdf: gpd.GeoDataFrame, edges_gdf: gpd.GeoDataFrame) -> pd.Series:
    """Intersect hex polygons with named OSM drive edges and pick top-ranked, longest road per hex."""
    named = edges_gdf.copy()
    named["road_name"] = named["name"].map(_clean_road_name)
    named = named[named["road_name"] != ""].copy()
    named["hw_rank"] = named["hw_primary"].map(lambda h: HIGHWAY_RANK.get(str(h), 0.5)).astype(float)
    named = named.sort_values("hw_rank", ascending=False)
    named["_wkb"] = named.geometry.apply(lambda g: g.normalize().wkb)
    named = named.drop_duplicates("_wkb")[["road_name", "hw_rank", "geometry"]].reset_index(drop=True)

    joined = gpd.sjoin(
        named,
        hexes_gdf[["h3_id", "geometry"]],
        how="inner",
        predicate="intersects",
    )
    if joined.empty:
        return pd.Series("", index=hexes_gdf.index)

    hex_geom_map = hexes_gdf.set_index("h3_id")["geometry"].to_dict()
    joined["inter_len"] = [
        float(geom.intersection(hex_geom_map[hid]).length)
        for geom, hid in zip(joined.geometry, joined["h3_id"])
    ]
    joined = joined[joined["inter_len"] > 0.5]

    agg = (
        joined.groupby(["h3_id", "road_name"], as_index=False)
        .agg(max_rank=("hw_rank", "max"), total_len=("inter_len", "sum"))
        .sort_values(["h3_id", "max_rank", "total_len"], ascending=[True, False, False])
        .drop_duplicates("h3_id")
        .set_index("h3_id")
    )
    return hexes_gdf["h3_id"].map(agg["road_name"]).fillna("").astype(str)


def build_human_label(kelurahan: str, kecamatan: str, top_road: str, h3_id: str) -> str:
    if kelurahan and top_road:
        return f"{kelurahan} · {top_road}"
    if kelurahan and kecamatan:
        return f"{kelurahan}, {kecamatan}"
    if kelurahan:
        return kelurahan
    if kecamatan and top_road:
        return f"{kecamatan} · {top_road}"
    return top_road or kecamatan or h3_id


def main() -> None:
    parser = argparse.ArgumentParser(description="Enrich scored H3 hexes with offline admin + road labels.")
    parser.add_argument("--rebuild-admin", action="store_true", help="Re-extract admin boundaries from PBF.")
    args = parser.parse_args()

    t0 = time.time()
    boundary_gdf = gpd.read_file(PROCESSED_DIR / "bandung_boundary.gpkg", engine="pyogrio").to_crs(TARGET_CRS)
    bandung_poly_32748 = unary_union(boundary_gdf.geometry.tolist())

    admin_cache_path = PROCESSED_DIR / "bandung_admin_boundaries.gpkg"
    if admin_cache_path.exists() and not args.rebuild_admin:
        admin_gdf = gpd.read_file(admin_cache_path, engine="pyogrio").to_crs(TARGET_CRS)
        print(f"Loaded cached admin boundaries: {len(admin_gdf)} polygons")
    else:
        pbf_path = find_pbf_path()
        admin_gdf = extract_bandung_admin_boundaries(pbf_path, bandung_poly_32748)
        admin_gdf.to_file(admin_cache_path, driver="GPKG", engine="pyogrio")

    hexes_gdf = gpd.read_file(PROCESSED_DIR / "bandung_hexes_scored.gpkg", engine="pyogrio").to_crs(TARGET_CRS)
    edges_gdf = gpd.read_file(PROCESSED_DIR / "bandung_edges_calibrated.gpkg", engine="pyogrio").to_crs(TARGET_CRS)

    hexes_gdf["kelurahan"] = assign_admin_names(hexes_gdf, admin_gdf, "7")
    hexes_gdf["kecamatan"] = assign_admin_names(hexes_gdf, admin_gdf, "6")
    hexes_gdf["top_road"] = extract_top_roads(hexes_gdf, edges_gdf)
    hexes_gdf["label"] = [
        build_human_label(kel, kec, road, hid)
        for kel, kec, road, hid in zip(
            hexes_gdf["kelurahan"],
            hexes_gdf["kecamatan"],
            hexes_gdf["top_road"],
            hexes_gdf["h3_id"],
        )
    ]

    hexes_gdf.to_file(PROCESSED_DIR / "bandung_hexes_scored.gpkg", driver="GPKG", engine="pyogrio")

    has_kel = int((hexes_gdf["kelurahan"] != "").sum())
    has_kec = int((hexes_gdf["kecamatan"] != "").sum())
    has_road = int((hexes_gdf["top_road"] != "").sum())
    cihapit = hexes_gdf[hexes_gdf["h3_id"] == CIHAPIT_CITARUM_HEX]
    cihapit_lbl = cihapit["label"].iloc[0] if not cihapit.empty else "N/A"

    print(f"\n--- PHASE 3b LABEL ENRICHMENT SUMMARY ({time.time() - t0:.1f}s) ---")
    print(f"Hexes labeled: {len(hexes_gdf)} | with Kelurahan={has_kel}, Kecamatan={has_kec}, Top Road={has_road}")
    print(f"Hex {CIHAPIT_CITARUM_HEX} (Cihapit-Citarum) label: {cihapit_lbl}")
    print("\nTop 5 Candidate Sites with Labels:")
    top5 = hexes_gdf.drop(columns=["geometry"]).sort_values("score_0_100", ascending=False).head(5)[
        ["h3_id", "score_0_100", "label", "kecamatan", "poi_count"]
    ]
    print(top5.round(2).to_string(index=False))


if __name__ == "__main__":
    main()
