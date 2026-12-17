export type ChoroplethMode = "score_0_100" | "cluster_id" | "population";
export type TrafficRegime = "off_peak" | "rush_hour";

export interface GeoJsonGeometry {
  type: "Polygon" | "MultiPolygon" | "Point";
  coordinates: unknown;
}

export interface HexProperties {
  h3_id: string;
  label: string;
  kelurahan: string;
  kecamatan: string;
  top_road: string;
  rank: number;
  population: number;
  poi_count: number;
  cluster_id: number;
  cluster_label: string;
  score_0_100: number;
  reachable_pop_peak: number;
  reachable_pop_offpeak: number;
  bottleneck_idx: number;
  competitor_count: number;
  centroid_lat: number;
  centroid_lon: number;
  iso10_area_offpeak_km2: number;
  iso10_area_rush_km2: number;
  area_shrinkage_pct: number;
  pop_shrinkage_pct: number;
}

export interface HexFeature {
  type: "Feature";
  id?: number;
  properties: HexProperties;
  geometry: GeoJsonGeometry;
}

export interface HexFeatureCollection {
  type: "FeatureCollection";
  features: HexFeature[];
}

export type IsochroneRings = Record<"5" | "10" | "15", GeoJsonGeometry>;

export type IsochroneLookup = Record<
  string,
  {
    off_peak: IsochroneRings;
    rush_hour: IsochroneRings;
  }
>;

export interface ClusterProfile {
  cluster_id: number;
  cluster_label: string;
  hexes: number;
  mean_pop: number;
  mean_poi: number;
  mean_reach_pop: number;
  mean_bottleneck: number;
  mean_score: number;
}

export interface LiftRow {
  k: number;
  scored_union_pop: number;
  scored_coverage_pct: number;
  baseline_union_pop: number;
  baseline_coverage_pct: number;
  lift_pct: number;
}

export interface CandidateSite {
  rank: number;
  h3_id: string;
  label: string;
  kelurahan: string;
  kecamatan: string;
  top_road: string;
  score_0_100: number;
  cluster_id: number;
  cluster_label: string;
  population: number;
  poi_count: number;
  reachable_pop_peak: number;
  reachable_pop_offpeak: number;
  bottleneck_idx: number;
  competitor_count: number;
  area_shrinkage_pct: number;
  pop_shrinkage_pct: number;
  centroid_lat: number;
  centroid_lon: number;
}

export interface ValidationMetrics {
  hex_count: number;
  isochrone_polygon_count: number;
  total_bandung_population: number;
  total_bandung_pois: number;
  catchment_shrinkage_10min: {
    off_peak_mean_area_km2: number;
    rush_hour_mean_area_km2: number;
    mean_area_shrinkage_pct: number;
    off_peak_median_area_km2: number;
    rush_hour_median_area_km2: number;
    median_area_shrinkage_pct: number;
    off_peak_mean_reachable_pop: number;
    rush_hour_mean_reachable_pop: number;
    mean_pop_shrinkage_pct: number;
    off_peak_median_reachable_pop: number;
    rush_hour_median_reachable_pop: number;
    median_pop_shrinkage_pct: number;
  };
  clustering: {
    chosen_k: number;
    silhouette_score: number;
    davies_bouldin_index: number;
    hex_transit_graph_edges: number;
  };
  spatial_coherence: {
    morans_i: number;
    expected_i: number;
    p_sim: number;
    z_sim: number;
  };
  commercial_lift: LiftRow[];
  cluster_profiles: ClusterProfile[];
  top_candidates: CandidateSite[];
}
