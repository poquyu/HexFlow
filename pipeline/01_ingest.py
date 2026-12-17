"""Phase 1: Ingest Kota Bandung drive graph (OSM PBF), Kontur H3 Res 8 population, and Overture Maps POIs (DuckDB)."""

from pathlib import Path
from xml.sax.saxutils import quoteattr
import argparse
import gzip
import json
import shutil
import time
import urllib.request

import duckdb
import geopandas as gpd
import h3
import networkx as nx
import osmnx as ox
import osmium
import pyproj
from shapely.geometry import LineString, Point
from shapely.ops import polygonize, transform, unary_union


PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = PROJECT_ROOT / "data" / "raw"
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"

# Generous Greater Bandung bounding box (lon_min, lat_min, lon_max, lat_max)
ROUGH_BBOX = (107.48, -7.05, 107.82, -6.78)
BANDUNG_CENTER_LONLAT = (107.6191, -6.9175)
TARGET_CRS = "EPSG:32748"
OVERTURE_FALLBACK_RELEASE = "2026-12-16.0"
CIHAPIT_CITARUM_HEX = "888c1479e5fffff"

EXCLUDED_HIGHWAY = frozenset(
    {
        "abandoned",
        "bridleway",
        "bus_guideway",
        "construction",
        "corridor",
        "cycleway",
        "elevator",
        "escalator",
        "footway",
        "no",
        "path",
        "pedestrian",
        "planned",
        "platform",
        "proposed",
        "raceway",
        "razed",
        "rest_area",
        "service",
        "services",
        "steps",
        "track",
    }
)
EXCLUDED_SERVICE = frozenset(
    {"alley", "driveway", "emergency_access", "parking", "parking_aisle", "private"}
)
USEFUL_WAY_TAGS = (
    "access",
    "area",
    "bridge",
    "est_width",
    "highway",
    "junction",
    "landuse",
    "lanes",
    "maxspeed",
    "name",
    "oneway",
    "ref",
    "service",
    "tunnel",
    "width",
)
USEFUL_NODE_TAGS = ("highway", "junction", "railway", "ref")

OVERTURE_COMMERCIAL_TOP_CATS = (
    "food_and_drink",
    "shopping",
    "services_and_business",
    "lodging",
    "lifestyle_services",
    "arts_and_entertainment",
    "health_care",
)
OVERTURE_EXTRA_BASIC_CATS = (
    "automotive_service",
    "travel_service",
    "gas_station",
    "fuel_station",
)


def find_raw_inputs() -> tuple[Path, Path]:
    """Locate the local .osm.pbf and Kontur .gpkg (or .gpkg.gz) files in data/raw/."""
    pbf_files = sorted(RAW_DIR.glob("*.osm.pbf"))
    if not pbf_files:
        raise FileNotFoundError(f"No *.osm.pbf file found in {RAW_DIR}")

    kontur_gpkg = sorted(RAW_DIR.glob("*kontur*.gpkg"))
    if kontur_gpkg:
        kontur_path = kontur_gpkg[0]
    else:
        kontur_gz = sorted(RAW_DIR.glob("*kontur*.gpkg.gz"))
        if not kontur_gz:
            raise FileNotFoundError(f"No *kontur*.gpkg or *kontur*.gpkg.gz found in {RAW_DIR}")
        gz_path = kontur_gz[0]
        kontur_path = PROCESSED_DIR / gz_path.name[:-3]
        if not kontur_path.exists():
            print(f"Decompressing {gz_path.name} -> {kontur_path.name}...")
            with gzip.open(gz_path, "rb") as src, open(kontur_path, "wb") as dst:
                shutil.copyfileobj(src, dst)

    return pbf_files[0], kontur_path


def _in_rough_bbox(lon: float, lat: float) -> bool:
    lon_min, lat_min, lon_max, lat_max = ROUGH_BBOX
    return lon_min <= lon <= lon_max and lat_min <= lat <= lat_max


def _is_drivable_way(tags: osmium.osm.TagList) -> bool:
    hw = tags.get("highway")
    if not hw or hw in EXCLUDED_HIGHWAY:
        return False
    if tags.get("area") == "yes":
        return False
    access = tags.get("access", "")
    if access == "no" or "private" in access:
        return False
    if tags.get("motor_vehicle") == "no" or tags.get("motorcar") == "no":
        return False
    service = tags.get("service")
    if service in EXCLUDED_SERVICE:
        return False
    return True


def _extract_boundary_candidates(pbf_path: Path) -> list[dict]:
    """Pass 1: Read administrative relations to identify Kota Bandung candidates."""
    candidates: list[dict] = []
    fp = (
        osmium.FileProcessor(pbf_path)
        .with_filter(osmium.filter.EntityFilter(osmium.osm.RELATION))
        .with_filter(osmium.filter.KeyFilter("boundary"))
    )
    for rel in fp:
        tags = rel.tags
        if tags.get("boundary") != "administrative":
            continue
        name = tags.get("name", "")
        official_name = tags.get("official_name", "")
        combined = f"{name} {official_name}".lower()
        wikidata = tags.get("wikidata", "")
        admin_level = tags.get("admin_level", "")
        if wikidata == "Q10389" or ("bandung" in combined and admin_level in {"5", "6"}):
            way_ids = {m.ref for m in rel.members if m.type == "w"}
            if way_ids:
                candidates.append(
                    {
                        "rel_id": int(rel.id),
                        "name": name,
                        "admin_level": admin_level,
                        "wikidata": wikidata,
                        "way_ids": way_ids,
                    }
                )
    if not candidates:
        raise RuntimeError("No Bandung administrative boundary relation found in PBF.")
    return candidates


def _select_kota_bandung_polygon(
    candidates: list[dict], boundary_way_coords: dict[int, list[tuple[float, float]]]
) -> tuple[object, dict]:
    """Polygonize candidate boundary relations and select Kota Bandung in EPSG:32748."""
    to_metric = pyproj.Transformer.from_crs("EPSG:4326", TARGET_CRS, always_xy=True).transform
    center_pt = transform(to_metric, Point(BANDUNG_CENTER_LONLAT))

    scored: list[tuple[int, float, object, dict]] = []
    for cand in candidates:
        lines = []
        for wid in cand["way_ids"]:
            coords = boundary_way_coords.get(wid)
            if coords and len(coords) >= 2:
                lines.append(LineString(coords))
        if not lines:
            continue
        polys = list(polygonize(lines))
        if not polys:
            continue
        geom_4326 = unary_union(polys)
        geom_32748 = transform(to_metric, geom_4326)
        area_km2 = geom_32748.area / 1e6
        contains_center = geom_32748.contains(center_pt)
        is_wikidata = cand["wikidata"] == "Q10389"
        if is_wikidata or (contains_center and 120.0 <= area_km2 <= 220.0):
            priority = 0 if is_wikidata else 1
            scored.append((priority, abs(area_km2 - 167.3), geom_32748, {**cand, "area_km2": area_km2}))

    if not scored:
        raise RuntimeError("Failed to polygonize Kota Bandung boundary within expected 120-220 km2 range.")

    scored.sort(key=lambda item: (item[0], item[1]))
    _, _, best_geom_32748, best_meta = scored[0]
    return best_geom_32748, best_meta


def extract_osm_bandung(pbf_path: Path, drive_osm_path: Path) -> object:
    """Extract Kota Bandung boundary and drivable OSM XML from local PBF."""
    t0 = time.time()
    candidates = _extract_boundary_candidates(pbf_path)
    all_boundary_way_ids: set[int] = set()
    for cand in candidates:
        all_boundary_way_ids.update(cand["way_ids"])

    boundary_way_coords: dict[int, list[tuple[float, float]]] = {}
    node_coords: dict[int, tuple[float, float]] = {}
    node_tags: dict[int, dict[str, str]] = {}
    drive_ways: list[tuple[int, list[int], dict[str, str]]] = []

    # Pass 2a: Fast C++-filtered tagged nodes for traffic signals & junction tags
    node_fp = (
        osmium.FileProcessor(pbf_path)
        .with_filter(osmium.filter.EntityFilter(osmium.osm.NODE))
        .with_filter(osmium.filter.KeyFilter("highway", "junction", "railway", "ref"))
    )
    for obj in node_fp:
        if not obj.location.valid():
            continue
        lon = obj.location.lon
        lat = obj.location.lat
        if not _in_rough_bbox(lon, lat):
            continue
        ntags = {k: obj.tags[k] for k in USEFUL_NODE_TAGS if k in obj.tags}
        if ntags:
            node_tags[int(obj.id)] = ntags

    # Pass 2b: Way pass with flex_mem location cache
    way_fp = (
        osmium.FileProcessor(pbf_path)
        .with_locations("flex_mem")
        .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
    )
    for obj in way_fp:
        wid = int(obj.id)
        if wid in all_boundary_way_ids:
            coords = [(n.lon, n.lat) for n in obj.nodes if n.location.valid()]
            if len(coords) >= 2:
                boundary_way_coords[wid] = coords

        if len(obj.nodes) < 2 or not obj.tags:
            continue
        first_loc = obj.nodes[0].location
        if not first_loc.valid() or not _in_rough_bbox(first_loc.lon, first_loc.lat):
            continue

        if _is_drivable_way(obj.tags):
            refs: list[int] = []
            for n in obj.nodes:
                if n.location.valid():
                    rnid = int(n.ref)
                    refs.append(rnid)
                    if rnid not in node_coords:
                        node_coords[rnid] = (n.lon, n.lat)
            if len(refs) >= 2:
                wtags = {k: obj.tags[k] for k in USEFUL_WAY_TAGS if k in obj.tags}
                drive_ways.append((wid, refs, wtags))

    bandung_poly_32748, boundary_meta = _select_kota_bandung_polygon(candidates, boundary_way_coords)
    print(
        f"Boundary selected: {boundary_meta['name']} (rel={boundary_meta['rel_id']}, "
        f"wikidata={boundary_meta['wikidata']}, area={boundary_meta['area_km2']:.2f} km2)"
    )

    with open(drive_osm_path, "w", encoding="utf-8") as out:
        out.write('<?xml version="1.0" encoding="UTF-8"?>\n')
        out.write('<osm version="0.6" generator="hexflow-osmium-clip">\n')
        for nid, (lon, lat) in node_coords.items():
            ntags = node_tags.get(nid)
            if not ntags:
                out.write(f'  <node id="{nid}" visible="true" lat="{lat:.7f}" lon="{lon:.7f}"/>\n')
            else:
                out.write(f'  <node id="{nid}" visible="true" lat="{lat:.7f}" lon="{lon:.7f}">\n')
                for k, v in ntags.items():
                    out.write(f"    <tag k={quoteattr(k)} v={quoteattr(v)}/>\n")
                out.write("  </node>\n")
        for wid, refs, wtags in drive_ways:
            out.write(f'  <way id="{wid}" visible="true">\n')
            for ref in refs:
                out.write(f'    <nd ref="{ref}"/>\n')
            for k, v in wtags.items():
                out.write(f"    <tag k={quoteattr(k)} v={quoteattr(v)}/>\n")
            out.write("  </way>\n")
        out.write("</osm>\n")

    print(
        f"PBF drive extraction finished in {time.time() - t0:.1f}s | "
        f"XML ways={len(drive_ways):,}, XML nodes={len(node_coords):,}"
    )
    return bandung_poly_32748


def build_drive_graph(drive_osm_path: Path, bandung_poly_32748: object) -> nx.MultiDiGraph:
    """Load drive XML via OSMnx 2.x, clip with 300m buffer, take largest SCC, and project to EPSG:32748."""
    to_wgs84 = pyproj.Transformer.from_crs(TARGET_CRS, "EPSG:4326", always_xy=True).transform
    bandung_buf_4326 = transform(to_wgs84, bandung_poly_32748.buffer(300.0))

    G = ox.graph.graph_from_xml(drive_osm_path, simplify=True, retain_all=False)
    G = ox.truncate.truncate_graph_polygon(G, bandung_buf_4326, truncate_by_edge=True)
    G = ox.truncate.largest_component(G, strongly=True)
    G_proj = ox.projection.project_graph(G, to_crs=TARGET_CRS)

    street_counts = ox.stats.count_streets_per_node(G_proj)
    nx.set_node_attributes(G_proj, street_counts, name="street_count")
    return G_proj


def resolve_latest_overture_release() -> str:
    """Resolve the latest Overture Maps release tag from STAC catalog, with fallback."""
    try:
        req = urllib.request.Request(
            "https://stac.overturemaps.org/catalog.json",
            headers={"User-Agent": "HexFlowBandung/1.0"},
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            catalog = json.loads(resp.read().decode("utf-8"))
        latest = str(catalog.get("latest", "")).strip()
        if latest:
            return latest
    except Exception as exc:
        print(f"STAC lookup fallback ({exc}); using {OVERTURE_FALLBACK_RELEASE}")
    return OVERTURE_FALLBACK_RELEASE


def fetch_overture_pois(bandung_poly_32748: object) -> tuple[gpd.GeoDataFrame, str]:
    """Query Overture Maps Places GeoParquet on S3 via DuckDB and clip to Kota Bandung (EPSG:32748)."""
    t0 = time.time()
    release = resolve_latest_overture_release()
    s3_url = f"s3://overturemaps-us-west-2/release/{release}/theme=places/type=place/*"

    to_wgs84 = pyproj.Transformer.from_crs(TARGET_CRS, "EPSG:4326", always_xy=True).transform
    minx, miny, maxx, maxy = transform(to_wgs84, bandung_poly_32748).bounds
    pad = 0.005
    minx -= pad
    miny -= pad
    maxx += pad
    maxy += pad

    top_cats_sql = ", ".join(f"'{c}'" for c in OVERTURE_COMMERCIAL_TOP_CATS)
    extra_cats_sql = ", ".join(f"'{c}'" for c in OVERTURE_EXTRA_BASIC_CATS)

    con = duckdb.connect()
    try:
        con.execute("INSTALL httpfs; LOAD httpfs; INSTALL spatial; LOAD spatial; SET s3_region='us-west-2';")
        query = f"""
            SELECT
                id AS poi_id,
                COALESCE(taxonomy.hierarchy[1], 'other') AS category,
                COALESCE(taxonomy."primary", basic_category, 'unknown') AS subcategory,
                COALESCE(basic_category, 'unknown') AS basic_category,
                COALESCE(names."primary", '') AS name,
                CAST(confidence AS DOUBLE) AS confidence,
                ST_X(ST_Centroid(geometry)) AS lon,
                ST_Y(ST_Centroid(geometry)) AS lat
            FROM read_parquet('{s3_url}', filename=false, hive_partitioning=1)
            WHERE bbox.xmin >= ? AND bbox.xmax <= ?
              AND bbox.ymin >= ? AND bbox.ymax <= ?
              AND confidence >= 0.5
              AND operating_status IS DISTINCT FROM 'permanently_closed'
              AND (
                taxonomy.hierarchy[1] IN ({top_cats_sql})
                OR basic_category IN ({extra_cats_sql})
              )
        """
        df = con.execute(query, [minx, maxx, miny, maxy]).fetchdf()
    finally:
        con.close()

    df = df.dropna(subset=["poi_id", "lon", "lat"]).drop_duplicates(subset=["poi_id"]).reset_index(drop=True)
    pois_4326 = gpd.GeoDataFrame(
        df.drop(columns=["lon", "lat"]),
        geometry=gpd.points_from_xy(df["lon"], df["lat"]),
        crs="EPSG:4326",
    )
    pois_32748 = pois_4326.to_crs(TARGET_CRS)
    pois_32748 = pois_32748[pois_32748.geometry.within(bandung_poly_32748)].reset_index(drop=True)

    print(
        f"Overture Maps release={release} query finished in {time.time() - t0:.1f}s | "
        f"bbox commercial rows={len(df):,} -> clipped inside Kota Bandung={len(pois_32748):,}"
    )
    return pois_32748, release


def build_kontur_hex_grid(
    kontur_path: Path, bandung_poly_32748: object, pois_32748: gpd.GeoDataFrame
) -> gpd.GeoDataFrame:
    """Clip Kontur Indonesia H3 Res 8 hexagons to Kota Bandung and join POI counts in EPSG:32748."""
    to_3857 = pyproj.Transformer.from_crs(TARGET_CRS, "EPSG:3857", always_xy=True).transform
    bbox_3857 = transform(to_3857, bandung_poly_32748.buffer(2000.0)).bounds

    kontur_sub = gpd.read_file(kontur_path, layer="population", bbox=bbox_3857, engine="pyogrio")
    kontur_32748 = kontur_sub.to_crs(TARGET_CRS)
    if "h3" in kontur_32748.columns and "h3_id" not in kontur_32748.columns:
        kontur_32748 = kontur_32748.rename(columns={"h3": "h3_id"})

    res_check = kontur_32748["h3_id"].map(h3.get_resolution)
    if not (res_check == 8).all():
        bad_count = int((res_check != 8).sum())
        raise ValueError(f"Found {bad_count} Kontur cells not at H3 Resolution 8.")

    intersects_mask = kontur_32748.geometry.intersects(bandung_poly_32748)
    within_mask = kontur_32748.geometry.centroid.within(bandung_poly_32748)

    inter_hexes = kontur_32748[intersects_mask]
    bandung_hexes = kontur_32748[within_mask].copy().reset_index(drop=True)

    print(
        f"Kontur H3 Res 8 clip diagnostics | "
        f"centroid-within: {len(bandung_hexes)} hexes, pop={bandung_hexes['population'].sum():,.0f} | "
        f"intersects: {len(inter_hexes)} hexes, pop={inter_hexes['population'].sum():,.0f}"
    )

    latlngs = bandung_hexes["h3_id"].map(h3.cell_to_latlng)
    bandung_hexes["centroid_lat"] = latlngs.map(lambda ll: float(ll[0]))
    bandung_hexes["centroid_lon"] = latlngs.map(lambda ll: float(ll[1]))
    bandung_hexes["population"] = bandung_hexes["population"].astype(float)

    if pois_32748.empty:
        bandung_hexes["poi_count"] = 0
    else:
        joined = gpd.sjoin(
            pois_32748[["poi_id", "geometry"]],
            bandung_hexes[["h3_id", "geometry"]],
            how="inner",
            predicate="within",
        )
        poi_counts = joined.groupby("h3_id").size()
        bandung_hexes["poi_count"] = bandung_hexes["h3_id"].map(poi_counts).fillna(0).astype("int64")

    return bandung_hexes[["h3_id", "population", "poi_count", "centroid_lat", "centroid_lon", "geometry"]]


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest Bandung road network, Kontur H3 grid, and Overture POIs.")
    parser.add_argument("--rebuild-osm", action="store_true", help="Force re-extraction from local .osm.pbf.")
    args = parser.parse_args()

    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    pbf_path, kontur_path = find_raw_inputs()
    print(f"Using PBF: {pbf_path.name}")
    print(f"Using Kontur: {kontur_path.name}")

    boundary_path = PROCESSED_DIR / "bandung_boundary.gpkg"
    graph_path = PROCESSED_DIR / "bandung_drive_graph.graphml"
    drive_osm_path = PROCESSED_DIR / "bandung_drive.osm"

    if not args.rebuild_osm and boundary_path.exists() and graph_path.exists():
        print("Reusing cached bandung_boundary.gpkg and bandung_drive_graph.graphml (pass --rebuild-osm to refresh).")
        boundary_gdf = gpd.read_file(boundary_path, engine="pyogrio").to_crs(TARGET_CRS)
        bandung_poly_32748 = unary_union(boundary_gdf.geometry.tolist())
        G_proj = ox.io.load_graphml(graph_path)
    else:
        bandung_poly_32748 = extract_osm_bandung(pbf_path, drive_osm_path)
        boundary_gdf = gpd.GeoDataFrame(
            {"name": ["Kota Bandung"], "area_km2": [bandung_poly_32748.area / 1e6]},
            geometry=[bandung_poly_32748],
            crs=TARGET_CRS,
        )
        boundary_gdf.to_file(boundary_path, driver="GPKG", engine="pyogrio")
        G_proj = build_drive_graph(drive_osm_path, bandung_poly_32748)
        ox.io.save_graphml(G_proj, filepath=graph_path)

    pois_32748, overture_release = fetch_overture_pois(bandung_poly_32748)
    pois_32748.to_file(PROCESSED_DIR / "bandung_pois.gpkg", driver="GPKG", engine="pyogrio")

    signal_nodes = sum(1 for _, d in G_proj.nodes(data=True) if d.get("highway") == "traffic_signals")
    high_deg_nodes = sum(1 for _, d in G_proj.nodes(data=True) if int(d.get("street_count", 0)) >= 3)

    bandung_hexes = build_kontur_hex_grid(kontur_path, bandung_poly_32748, pois_32748)
    bandung_hexes.to_file(PROCESSED_DIR / "bandung_hexes.gpkg", driver="GPKG", engine="pyogrio")

    cihapit_row = bandung_hexes[bandung_hexes["h3_id"] == CIHAPIT_CITARUM_HEX]
    cihapit_pois = int(cihapit_row["poi_count"].iloc[0]) if not cihapit_row.empty else -1

    print("\n--- PHASE 1 SUMMARY ---")
    print(f"Kota Bandung area (EPSG:32748): {bandung_poly_32748.area / 1e6:.2f} km2")
    print(f"Bandung H3 Res 8 hex count:     {len(bandung_hexes):,}")
    print(f"Bandung summed population:      {bandung_hexes['population'].sum():,.0f}")
    print(f"OSM drive graph nodes:          {G_proj.number_of_nodes():,}")
    print(f"OSM drive graph edges:          {G_proj.number_of_edges():,}")
    print(f"Traffic signal nodes:           {signal_nodes:,}")
    print(f"High-degree nodes (>=3):        {high_deg_nodes:,}")
    print(
        f"Overture POIs ({overture_release}): {len(pois_32748):,} inside Kota Bandung "
        f"(hex sum={bandung_hexes['poi_count'].sum():,})"
    )
    print(f"Hex {CIHAPIT_CITARUM_HEX} (Cihapit-Citarum) poi_count: {cihapit_pois:,}")
    print("Top Overture commercial categories in Bandung:")
    print(pois_32748["category"].value_counts().to_string())


if __name__ == "__main__":
    main()
