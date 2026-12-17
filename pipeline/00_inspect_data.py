"""Step 0: Inspect local traffic GeoPackages and raw data inputs without dumping raw geometries."""

from collections import Counter
from pathlib import Path
import sys

import geopandas as gpd
import pandas as pd
import pyogrio


PROJECT_ROOT = Path(__file__).resolve().parent.parent
TRAFFIC_DIR = PROJECT_ROOT / "data" / "traffic_bdg_output"
RAW_DIR = PROJECT_ROOT / "data" / "raw"
MAX_CELL_LEN = 80


def truncate_value(value: object, max_len: int = MAX_CELL_LEN) -> object:
    """Truncate long string representations so stdout stays concise."""
    if isinstance(value, str) and len(value) > max_len:
        return value[: max_len - 3] + "..."
    return value


def sanitize_df_for_display(df: pd.DataFrame) -> pd.DataFrame:
    """Drop geometry columns and truncate long string values."""
    drop_cols = [c for c in df.columns if c.lower() in {"geometry", "geom", "wkt", "wkb"}]
    clean = df.drop(columns=drop_cols, errors="ignore").copy()
    for col in clean.columns:
        if pd.api.types.is_object_dtype(clean[col]) or pd.api.types.is_string_dtype(clean[col]):
            clean[col] = clean[col].map(truncate_value)
    return clean


def inspect_traffic_directory(traffic_dir: Path) -> list[Path]:
    """Recursively scan traffic_bdg_output and print file/layer metadata."""
    print("=" * 80)
    print(f"SECTION 1: Recursive Scan of {traffic_dir}")
    print("=" * 80)

    if not traffic_dir.exists():
        print(f"Directory not found: {traffic_dir}")
        return []

    subdirs = sorted(p.relative_to(traffic_dir).as_posix() for p in traffic_dir.rglob("*") if p.is_dir())
    files = sorted(p for p in traffic_dir.rglob("*") if p.is_file())
    ext_counts = Counter(p.suffix.lower() or "<no_ext>" for p in files)

    print(f"Subdirectories ({len(subdirs)}): {subdirs if subdirs else 'None (flat directory)'}")
    print(f"Total files: {len(files)}")
    print(f"File types: {dict(sorted(ext_counts.items()))}")
    print("\nFiles found:")
    for f in files:
        size_mb = f.stat().st_size / (1024 * 1024)
        rel = f.relative_to(traffic_dir).as_posix()
        print(f"  - {rel} ({size_mb:.2f} MB)")

    gpkg_files = [f for f in files if f.suffix.lower() == ".gpkg"]
    if gpkg_files:
        print("\nGeoPackage layer metadata summary:")
        for gpkg_path in gpkg_files:
            rel = gpkg_path.relative_to(traffic_dir).as_posix()
            layers = pyogrio.list_layers(gpkg_path)
            for layer_name, geom_type in layers:
                info = pyogrio.read_info(gpkg_path, layer=layer_name)
                crs = info.get("crs")
                features = info.get("features")
                fields = info.get("fields")
                field_count = len(fields) if fields is not None else "?"
                print(
                    f"  - {rel} | layer='{layer_name}' | geom={geom_type} | "
                    f"crs={crs} | features={features} | fields={field_count}"
                )

    return files


def inspect_sample_file(files: list[Path], traffic_dir: Path) -> None:
    """Open one sample file and print schema, info, head(3), and summary stats."""
    print("\n" + "=" * 80)
    print("SECTION 2: Detailed Inspection of One Sample File")
    print("=" * 80)

    if not files:
        print("No files available to inspect.")
        return

    gpkg_files = [f for f in files if f.suffix.lower() == ".gpkg"]
    parquet_files = [f for f in files if f.suffix.lower() == ".parquet"]
    csv_files = [f for f in files if f.suffix.lower() == ".csv"]

    preferred = traffic_dir / "morning_peak_bdg.gpkg"
    if preferred in gpkg_files:
        sample_path = preferred
    elif gpkg_files:
        sample_path = gpkg_files[0]
    elif parquet_files:
        sample_path = parquet_files[0]
    elif csv_files:
        sample_path = csv_files[0]
    else:
        print("No .gpkg, .parquet, or .csv files found for detailed inspection.")
        return

    print(f"Sample file: {sample_path.relative_to(traffic_dir).as_posix()}")

    pd.set_option("display.max_columns", None)
    pd.set_option("display.width", 200)
    pd.set_option("display.max_colwidth", MAX_CELL_LEN)

    if sample_path.suffix.lower() == ".gpkg":
        layers = pyogrio.list_layers(sample_path)
        print(f"Layers ({len(layers)}): {[(str(name), str(gtype)) for name, gtype in layers]}")
        for layer_name, _ in layers:
            print(f"\n--- Layer: {layer_name} ---")
            gdf = gpd.read_file(sample_path, layer=layer_name, engine="pyogrio")
            has_geom = isinstance(gdf, gpd.GeoDataFrame) and gdf.active_geometry_name is not None
            geom_col = gdf.active_geometry_name if has_geom else None
            print(f"CRS: {gdf.crs if has_geom else 'None'}")
            print(f"Shape: {gdf.shape} | Row count: {len(gdf)}")
            if has_geom:
                print(f"Geometry types: {gdf.geom_type.value_counts(dropna=False).to_dict()}")
            print("\nDataFrame.info():")
            gdf.info(verbose=True, show_counts=True, buf=sys.stdout)

            df_no_geom = gdf.drop(columns=[geom_col], errors="ignore") if geom_col else gdf
            df_display = sanitize_df_for_display(df_no_geom)
            _print_table_summaries(df_display)
    elif sample_path.suffix.lower() == ".parquet":
        df = pd.read_parquet(sample_path)
        print(f"Shape: {df.shape} | Row count: {len(df)}")
        df.info(verbose=True, show_counts=True, buf=sys.stdout)
        _print_table_summaries(sanitize_df_for_display(df))
    else:
        df = pd.read_csv(sample_path)
        print(f"Shape: {df.shape} | Row count: {len(df)}")
        df.info(verbose=True, show_counts=True, buf=sys.stdout)
        _print_table_summaries(sanitize_df_for_display(df))


def _print_table_summaries(df_display: pd.DataFrame) -> None:
    """Print head(3), numeric describe(), and non-numeric sample values."""
    print("\nhead(3) (geometry dropped):")
    print(df_display.head(3).to_string(index=False))

    num_df = df_display.select_dtypes(include="number")
    if not num_df.empty:
        print("\nNumeric summary stats:")
        print(num_df.describe().T[["count", "mean", "std", "min", "50%", "max"]].to_string())

    non_num_cols = [c for c in df_display.columns if c not in num_df.columns]
    if non_num_cols:
        print("\nNon-numeric column summaries (nunique & top 3 values):")
        for col in non_num_cols:
            series = df_display[col].dropna()
            nunique = int(series.nunique())
            top_vals = [truncate_value(str(v), 50) for v in series.value_counts().head(3).index.tolist()]
            print(f"  - {col}: nunique={nunique}, sample_top3={top_vals}")


def inspect_raw_directory(raw_dir: Path) -> None:
    """Check data/raw/ for .osm.pbf and Kontur H3 GeoPackage inputs."""
    print("\n" + "=" * 80)
    print(f"SECTION 3: Check Raw Inputs in {raw_dir}")
    print("=" * 80)

    if not raw_dir.exists():
        print(f"Directory not found: {raw_dir}")
        return

    all_files = sorted(p for p in raw_dir.rglob("*") if p.is_file())
    pbf_files = [p for p in all_files if p.name.lower().endswith(".osm.pbf")]
    kontur_files = [
        p
        for p in all_files
        if "kontur" in p.name.lower() and (p.name.lower().endswith(".gpkg") or p.name.lower().endswith(".gpkg.gz"))
    ]

    if pbf_files:
        print("OSM PBF files:")
        for p in pbf_files:
            print(f"  - {p.relative_to(raw_dir).as_posix()} ({p.stat().st_size / (1024 * 1024):.2f} MB)")
    else:
        print("OSM PBF (.osm.pbf): MISSING")

    if kontur_files:
        print("Kontur Population H3 GeoPackage files:")
        for p in kontur_files:
            print(f"  - {p.relative_to(raw_dir).as_posix()} ({p.stat().st_size / (1024 * 1024):.2f} MB)")
    else:
        print("Kontur Population H3 GeoPackage (*kontur*.gpkg/.gpkg.gz): MISSING")

    other_files = [p for p in all_files if p not in pbf_files and p not in kontur_files]
    if other_files:
        print("Other files in data/raw/:")
        for p in other_files:
            print(f"  - {p.relative_to(raw_dir).as_posix()} ({p.stat().st_size / (1024 * 1024):.2f} MB)")


def main() -> None:
    files = inspect_traffic_directory(TRAFFIC_DIR)
    inspect_sample_file(files, TRAFFIC_DIR)
    inspect_raw_directory(RAW_DIR)


if __name__ == "__main__":
    main()
