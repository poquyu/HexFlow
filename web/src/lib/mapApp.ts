import maplibregl from "maplibre-gl";
import type {
  ChoroplethMode,
  GeoJsonGeometry,
  HexFeature,
  HexFeatureCollection,
  HexProperties,
  IsochroneLookup,
  TrafficRegime,
  ValidationMetrics,
} from "../types/geo";

const CLUSTER_COLORS: Record<number, { hex: string; label: string }> = {
  0: { hex: "#f43f5e", label: "CBD & Commercial Core" },
  1: { hex: "#f59e0b", label: "Dense Mixed-Use Arterial" },
  2: { hex: "#10b981", label: "High-Demand Dark-Store Belt" },
  3: { hex: "#38bdf8", label: "Suburban Feeder Zone" },
  4: { hex: "#71717a", label: "Outer / Low-Density Edge" },
};

const EMPTY_FC = {
  type: "FeatureCollection" as const,
  features: [],
};

function emptyFeature(geom?: GeoJsonGeometry) {
  if (!geom) return EMPTY_FC;
  return {
    type: "FeatureCollection" as const,
    features: [{ type: "Feature" as const, properties: {}, geometry: geom }],
  };
}

function formatNum(n: number): string {
  return Math.round(n).toLocaleString("en-US");
}

function escapeHtml(text: string): string {
  return text
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function buildFillColorExpr(mode: ChoroplethMode): maplibregl.ExpressionSpecification {
  if (mode === "cluster_id") {
    return [
      "match",
      ["get", "cluster_id"],
      0,
      CLUSTER_COLORS[0].hex,
      1,
      CLUSTER_COLORS[1].hex,
      2,
      CLUSTER_COLORS[2].hex,
      3,
      CLUSTER_COLORS[3].hex,
      4,
      CLUSTER_COLORS[4].hex,
      "#52525b",
    ];
  }
  if (mode === "population") {
    return [
      "interpolate",
      ["linear"],
      ["get", "population"],
      1000,
      "#1c1917",
      8000,
      "#572214",
      14000,
      "#9a3412",
      18000,
      "#d97706",
      21500,
      "#fbbf24",
    ];
  }
  return [
    "interpolate",
    ["linear"],
    ["get", "score_0_100"],
    0,
    "#1c1f24",
    25,
    "#0f766e",
    50,
    "#14b8a6",
    75,
    "#10b981",
    90,
    "#facc15",
    100,
    "#fde047",
  ];
}

function buildRoadColorExpr(regime: TrafficRegime): maplibregl.ExpressionSpecification {
  const field = regime === "off_peak" ? "sp_off" : "sp_rush";
  return [
    "interpolate",
    ["linear"],
    ["get", field],
    10,
    "#f43f5e",
    13,
    "#fb923c",
    17,
    "#facc15",
    22,
    "#22d3ee",
    28,
    "#34d399",
  ];
}

function buildRoadWidthExpr(extra: number): maplibregl.ExpressionSpecification {
  return [
    "interpolate",
    ["linear"],
    ["zoom"],
    10.5,
    [
      "match",
      ["get", "hw"],
      ["motorway", "trunk"],
      1.6 + extra,
      ["primary", "motorway_link", "trunk_link"],
      1.15 + extra,
      ["secondary", "primary_link"],
      0.8 + extra,
      0.55 + extra,
    ],
    14.5,
    [
      "match",
      ["get", "hw"],
      ["motorway", "trunk"],
      3.8 + extra,
      ["primary", "motorway_link", "trunk_link"],
      2.8 + extra,
      ["secondary", "primary_link"],
      2.0 + extra,
      1.3 + extra,
    ],
  ];
}

export async function initHexFlowApp(): Promise<void> {
  const mapEl = document.getElementById("map");
  if (!mapEl) return;

  const rawBase = import.meta.env.BASE_URL;
  const baseUrl = rawBase.endsWith("/") ? rawBase : `${rawBase}/`;

  const coreDataPromise = Promise.all([
    fetch(`${baseUrl}data/bandung_hexes.geojson`).then((r) => r.json() as Promise<HexFeatureCollection>),
    fetch(`${baseUrl}data/isochrones_lookup.json`).then((r) => r.json() as Promise<IsochroneLookup>),
    fetch(`${baseUrl}data/validation_metrics.json`).then((r) => r.json() as Promise<ValidationMetrics>),
  ]);
  const roadsPromise = fetch(`${baseUrl}data/bandung_roads.geojson`).then(
    (r) => r.json() as Promise<GeoJSON.GeoJSON>,
  );

  const map = new maplibregl.Map({
    container: mapEl,
    center: [107.6191, -6.9175],
    zoom: 11.75,
    minZoom: 10,
    maxZoom: 16.5,
    attributionControl: { compact: true },
    style: "https://tiles.openfreemap.org/styles/dark",
  });

  map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-left");

  const styleReadyPromise = new Promise<void>((resolve) => {
    if (map.isStyleLoaded()) {
      resolve();
    } else {
      map.once("style.load", () => resolve());
    }
  });

  const [, [hexGeoJson, isoLookup, validationMetrics]] = await Promise.all([
    styleReadyPromise,
    coreDataPromise,
  ]);

  const hexById = new Map<string, HexProperties>();
  for (const feat of hexGeoJson.features) {
    hexById.set(feat.properties.h3_id, feat.properties);
  }

  let currentMode: ChoroplethMode = "score_0_100";
  let currentRegime: TrafficRegime = "rush_hour";
  let showGhostOffPeak = true;
  let showRoads = true;
  let hexOpacity = 0.42;
  let inspectorOpen = true;
  let selectedHexId: string | null =
    validationMetrics.top_candidates[0]?.h3_id ?? hexGeoJson.features[0]?.properties.h3_id ?? null;

  const drawerEl = document.getElementById("inspector-drawer")!;
  const hoverHudEl = document.getElementById("hover-hud")!;
  const legendBodyEl = document.getElementById("legend-body")!;
  const ghostToggleBtn = document.getElementById("ghost-toggle") as HTMLButtonElement;
  const roadsToggleBtn = document.getElementById("roads-toggle") as HTMLButtonElement;
  const inspectorToggleBtn = document.getElementById("inspector-toggle") as HTMLButtonElement;
  const validationModalEl = document.getElementById("validation-modal")!;

  function setInspectorVisibility(open: boolean): void {
    inspectorOpen = open;
    drawerEl.classList.toggle("translate-x-full", !open);
    drawerEl.classList.toggle("opacity-0", !open);
    drawerEl.classList.toggle("pointer-events-none", !open);
    inspectorToggleBtn.classList.toggle("bg-[#232325]", open);
    inspectorToggleBtn.classList.toggle("text-[#ededed]", open);
    inspectorToggleBtn.classList.toggle("bg-[#19191b]", !open);
    inspectorToggleBtn.classList.toggle("text-[#a1a1a6]", !open);
  }

  function setToggleVisual(btn: HTMLButtonElement, active: boolean, disabled = false): void {
    btn.disabled = disabled;
    btn.classList.toggle("opacity-40", disabled);
    btn.classList.toggle("cursor-not-allowed", disabled);
    btn.classList.toggle("bg-[#232325]", active);
    btn.classList.toggle("text-[#ededed]", active);
    btn.classList.toggle("shadow-[inset_0_1px_0_rgba(255,255,255,0.08)]", active);
    btn.classList.toggle("bg-[#19191b]", !active);
    btn.classList.toggle("text-[#85858b]", !active);
    const dot = btn.querySelector<HTMLElement>(".toggle-dot");
    if (dot) {
      dot.classList.toggle("bg-[#f59e0b]", active && !disabled);
      dot.classList.toggle("bg-[#85858b]/40", !active || disabled);
    }
  }

  function updateLegend(mode: ChoroplethMode, regime: TrafficRegime): void {
    const isoRingColors =
      regime === "off_peak"
        ? ["#e0f2fe", "#38bdf8", "#0284c7"]
        : ["#fef08a", "#fb923c", "#f43f5e"];
    const isoLabel = regime === "off_peak" ? "Off-peak isochrones" : "Rush-hour isochrones";

    let choroplethHtml = "";
    if (mode === "score_0_100") {
      choroplethHtml = `
        <div class="text-xs font-medium text-[#ededed] mb-2">Site score (0–100)</div>
        <div class="h-2 w-full rounded-full bg-gradient-to-r from-[#1c1f24] via-[#14b8a6] via-70% to-[#fde047]"></div>
        <div class="flex justify-between text-xs text-[#85858b] font-mono mt-1.5 tabular-nums">
          <span>0</span><span>50</span><span>100</span>
        </div>
      `;
    } else if (mode === "population") {
      choroplethHtml = `
        <div class="text-xs font-medium text-[#ededed] mb-2">Population (per hex)</div>
        <div class="h-2 w-full rounded-full bg-gradient-to-r from-[#1c1917] via-[#9a3412] via-55% to-[#fbbf24]"></div>
        <div class="flex justify-between text-xs text-[#85858b] font-mono mt-1.5 tabular-nums">
          <span>1k</span><span>14k</span><span>21.4k+</span>
        </div>
      `;
    } else {
      choroplethHtml = `
        <div class="text-xs font-medium text-[#ededed] mb-2">Catchment clusters</div>
        <div class="space-y-1.5">
          ${Object.entries(CLUSTER_COLORS)
            .map(
              ([cid, cfg]) => `
              <div class="flex items-center gap-2 text-xs text-[#a1a1a6]">
                <span class="inline-block w-2 h-2 rounded-full shrink-0" style="background:${cfg.hex}"></span>
                <span class="truncate"><span class="text-[#85858b] font-mono">C${cid}</span> ${cfg.label}</span>
              </div>
            `,
            )
            .join("")}
        </div>
      `;
    }

    legendBodyEl.innerHTML = `
      ${choroplethHtml}
      <div class="border-t border-[rgba(237,237,237,0.08)] mt-3 pt-3">
        <div class="text-xs font-medium text-[#ededed] mb-2">${isoLabel}</div>
        <div class="flex items-center gap-3 text-xs font-mono text-[#a1a1a6] tabular-nums">
          <span class="inline-flex items-center gap-1.5"><span class="w-2.5 h-2.5 rounded-full border" style="background:${isoRingColors[0]}33;border-color:${isoRingColors[0]}"></span>5m</span>
          <span class="inline-flex items-center gap-1.5"><span class="w-2.5 h-2.5 rounded-full border" style="background:${isoRingColors[1]}28;border-color:${isoRingColors[1]}"></span>10m</span>
          <span class="inline-flex items-center gap-1.5"><span class="w-2.5 h-2.5 rounded-full border" style="background:${isoRingColors[2]}20;border-color:${isoRingColors[2]}"></span>15m</span>
        </div>
        ${
          regime === "rush_hour" && showGhostOffPeak
            ? `<div class="mt-2 flex items-center gap-2 text-xs text-[#a1a1a6]">
                 <span class="inline-block w-4 border-t-2 border-dashed border-[#38bdf8]"></span>
                 <span>Off-peak 10m baseline</span>
               </div>`
            : ""
        }
      </div>
      ${
        showRoads
          ? `<div class="border-t border-[rgba(237,237,237,0.08)] mt-3 pt-3">
               <div class="text-xs font-medium text-[#ededed] mb-2">Road speed (km/h)</div>
               <div class="h-1.5 w-full rounded-full bg-gradient-to-r from-[#f43f5e] via-[#facc15] via-50% to-[#34d399]"></div>
               <div class="flex justify-between text-xs text-[#85858b] font-mono mt-1.5 tabular-nums">
                 <span>≤10</span><span>17</span><span>28+</span>
               </div>
             </div>`
          : ""
      }
      <div class="border-t border-[rgba(237,237,237,0.08)] mt-3 pt-3">
        <div class="flex items-center justify-between text-xs mb-2">
          <span class="text-[#a1a1a6]">Hex opacity</span>
          <span id="hex-opacity-val" class="font-mono text-[#ededed] tabular-nums">${Math.round(hexOpacity * 100)}%</span>
        </div>
        <input
          id="hex-opacity-slider"
          type="range"
          min="0"
          max="85"
          value="${Math.round(hexOpacity * 100)}"
          class="hex-slider w-full"
        />
      </div>
    `;

    const slider = document.getElementById("hex-opacity-slider") as HTMLInputElement | null;
    const valLabel = document.getElementById("hex-opacity-val");
    slider?.addEventListener("input", () => {
      hexOpacity = Number(slider.value) / 100;
      if (valLabel) valLabel.textContent = `${slider.value}%`;
      if (map.getLayer("hex-fill")) {
        map.setPaintProperty("hex-fill", "fill-opacity", hexOpacity);
      }
    });
  }

  function renderIsochronesAndDrawer(h3Id: string): void {
    const props = hexById.get(h3Id);
    const isoEntry = isoLookup[h3Id];
    if (!props || !isoEntry) return;

    const ringSet = isoEntry[currentRegime];
    (map.getSource("iso-15") as maplibregl.GeoJSONSource | undefined)?.setData(
      emptyFeature(ringSet["15"]) as GeoJSON.GeoJSON,
    );
    (map.getSource("iso-10") as maplibregl.GeoJSONSource | undefined)?.setData(
      emptyFeature(ringSet["10"]) as GeoJSON.GeoJSON,
    );
    (map.getSource("iso-5") as maplibregl.GeoJSONSource | undefined)?.setData(
      emptyFeature(ringSet["5"]) as GeoJSON.GeoJSON,
    );

    const ghostGeom =
      currentRegime === "rush_hour" && showGhostOffPeak ? isoEntry.off_peak["10"] : undefined;
    (map.getSource("iso-ghost-10") as maplibregl.GeoJSONSource | undefined)?.setData(
      emptyFeature(ghostGeom) as GeoJSON.GeoJSON,
    );

    (map.getSource("selected-centroid") as maplibregl.GeoJSONSource | undefined)?.setData({
      type: "FeatureCollection",
      features: [
        {
          type: "Feature",
          properties: {},
          geometry: { type: "Point", coordinates: [props.centroid_lon, props.centroid_lat] },
        },
      ],
    });

    if (map.getLayer("hex-selected-line")) {
      map.setFilter("hex-selected-line", ["==", ["get", "h3_id"], h3Id]);
    }

    const isOff = currentRegime === "off_peak";
    const c5 = isOff ? "#e0f2fe" : "#fef08a";
    const c10 = isOff ? "#38bdf8" : "#fb923c";
    const c15 = isOff ? "#0284c7" : "#f43f5e";

    if (map.getLayer("iso-5-fill")) {
      map.setPaintProperty("iso-5-fill", "fill-color", c5);
      map.setPaintProperty("iso-5-line", "line-color", c5);
      map.setPaintProperty("iso-10-fill", "fill-color", c10);
      map.setPaintProperty("iso-10-line", "line-color", c10);
      map.setPaintProperty("iso-15-fill", "fill-color", c15);
      map.setPaintProperty("iso-15-line", "line-color", c15);
    }

    const clusterCfg = CLUSTER_COLORS[props.cluster_id] ?? {
      hex: "#85858b",
      label: props.cluster_label,
    };
    document.getElementById("d-rank")!.textContent = `#${props.rank}`;
    document.getElementById("d-label")!.textContent = props.label || props.h3_id;
    document.getElementById("d-score")!.textContent = props.score_0_100.toFixed(1);
    document.getElementById("d-h3id")!.textContent = props.h3_id;
    document.getElementById("d-kecamatan-wrap")!.textContent = props.kecamatan
      ? `· Kec. ${props.kecamatan}`
      : "";

    (document.getElementById("d-cluster-dot") as HTMLElement).style.backgroundColor = clusterCfg.hex;
    document.getElementById("d-cluster-text")!.textContent = `C${props.cluster_id} · ${props.cluster_label}`;

    // Signature nested shrinkage gauges
    const popRatio =
      props.reachable_pop_offpeak > 0
        ? (props.reachable_pop_peak / props.reachable_pop_offpeak) * 100
        : 100;
    const areaRatio =
      props.iso10_area_offpeak_km2 > 0
        ? (props.iso10_area_rush_km2 / props.iso10_area_offpeak_km2) * 100
        : 100;

    document.getElementById("d-reach-peak")!.textContent = formatNum(props.reachable_pop_peak);
    document.getElementById("d-pop-shrink")!.textContent = `-${props.pop_shrinkage_pct.toFixed(1)}% vs off-peak`;
    document.getElementById("d-reach-off-cmp")!.textContent = `${formatNum(props.reachable_pop_offpeak)} off-peak`;
    (document.getElementById("d-pop-bar") as HTMLElement).style.width = `${Math.max(4, Math.min(100, popRatio)).toFixed(1)}%`;

    document.getElementById("d-area-peak")!.textContent = `${props.iso10_area_rush_km2.toFixed(2)} km²`;
    document.getElementById("d-area-shrink")!.textContent = `-${props.area_shrinkage_pct.toFixed(1)}% vs off-peak`;
    document.getElementById("d-area-off-cmp")!.textContent = `${props.iso10_area_offpeak_km2.toFixed(2)} km² off-peak`;
    (document.getElementById("d-area-bar") as HTMLElement).style.width = `${Math.max(4, Math.min(100, areaRatio)).toFixed(1)}%`;

    document.getElementById("d-local-pop")!.textContent = formatNum(props.population);
    document.getElementById("d-local-poi")!.textContent = formatNum(props.poi_count);
    document.getElementById("d-competitors")!.textContent = formatNum(props.competitor_count);
    document.getElementById("d-bottleneck")!.textContent = props.bottleneck_idx.toFixed(3);

    document.querySelectorAll<HTMLButtonElement>("[data-candidate-h3]").forEach((btn) => {
      const active = btn.dataset.candidateH3 === h3Id;
      btn.classList.toggle("bg-[#232325]", active);
      btn.classList.toggle("border-[rgba(237,237,237,0.16)]", active);
      btn.classList.toggle("border-l-2", active);
      btn.classList.toggle("border-l-[#f59e0b]", active);
      btn.classList.toggle("bg-[#141415]", !active);
      btn.classList.toggle("border-[rgba(237,237,237,0.06)]", !active);
    });

    setInspectorVisibility(true);
  }

  function populateTopCandidates(): void {
    const container = document.getElementById("top-candidates-list")!;
    container.innerHTML = validationMetrics.top_candidates
      .slice(0, 5)
      .map(
        (c) => `
        <button
          type="button"
          data-candidate-h3="${c.h3_id}"
          class="w-full text-left px-3 py-2 rounded-[8px] border border-[rgba(237,237,237,0.06)] bg-[#141415] hover:bg-[#19191b] transition-colors duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] flex items-center justify-between gap-3 cursor-pointer focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-[#f59e0b]"
        >
          <div class="flex items-start gap-2.5 min-w-0">
            <span class="w-6 font-mono text-xs text-[#85858b] tabular-nums shrink-0 pt-0.5">#${c.rank}</span>
            <div class="min-w-0">
              <div class="text-[13px] font-medium text-[#ededed] truncate">${escapeHtml(c.label || c.h3_id)}</div>
              <div class="text-xs text-[#85858b] truncate mt-0.5">
                <span class="font-mono">${c.h3_id}</span> · ${formatNum(c.reachable_pop_peak)} reach
              </div>
            </div>
          </div>
          <span class="text-[13px] font-medium font-mono tabular-nums text-[#ededed] shrink-0">${c.score_0_100.toFixed(1)}</span>
        </button>
      `,
      )
      .join("");

    container.querySelectorAll<HTMLButtonElement>("[data-candidate-h3]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const hid = btn.dataset.candidateH3;
        if (!hid) return;
        selectedHexId = hid;
        const props = hexById.get(hid);
        if (props) {
          map.flyTo({
            center: [props.centroid_lon, props.centroid_lat],
            zoom: Math.max(map.getZoom(), 12.6),
            duration: 450,
          });
        }
        renderIsochronesAndDrawer(hid);
      });
    });
  }

  function populateValidationModal(): void {
    const m = validationMetrics;
    const body = document.getElementById("validation-body")!;
    body.innerHTML = `
      <div class="grid grid-cols-1 sm:grid-cols-3 gap-3 mb-5">
        <div class="rounded-[12px] bg-[#19191b] border border-[rgba(237,237,237,0.08)] p-4">
          <div class="text-xs text-[#85858b]">Clustering silhouette (k=${m.clustering.chosen_k})</div>
          <div class="text-2xl font-medium font-mono text-[#ededed] tabular-nums mt-1">${m.clustering.silhouette_score.toFixed(3)}</div>
          <div class="text-xs text-[#85858b] font-mono mt-1">DBI ${m.clustering.davies_bouldin_index.toFixed(3)}</div>
        </div>
        <div class="rounded-[12px] bg-[#19191b] border border-[rgba(237,237,237,0.08)] p-4">
          <div class="text-xs text-[#85858b]">Global Moran's I</div>
          <div class="text-2xl font-medium font-mono text-[#ededed] tabular-nums mt-1">${m.spatial_coherence.morans_i.toFixed(3)}</div>
          <div class="text-xs text-[#85858b] font-mono mt-1">z=${m.spatial_coherence.z_sim.toFixed(2)}, p=${m.spatial_coherence.p_sim.toFixed(3)}</div>
        </div>
        <div class="rounded-[12px] bg-[#19191b] border border-[rgba(237,237,237,0.08)] p-4">
          <div class="text-xs text-[#85858b]">Mean 10-min shrinkage</div>
          <div class="text-2xl font-medium font-mono text-[#e5484d] tabular-nums mt-1">-${m.catchment_shrinkage_10min.mean_area_shrinkage_pct.toFixed(1)}%</div>
          <div class="text-xs text-[#85858b] font-mono mt-1">${m.catchment_shrinkage_10min.off_peak_mean_area_km2.toFixed(2)} → ${m.catchment_shrinkage_10min.rush_hour_mean_area_km2.toFixed(2)} km²</div>
        </div>
      </div>

      <div class="mb-5">
        <h3 class="text-[13px] font-medium text-[#ededed] mb-2">Commercial lift vs. POI-density baseline (10-min rush hour)</h3>
        <div class="overflow-x-auto rounded-[10px] border border-[rgba(237,237,237,0.08)]">
          <table class="w-full text-[13px] text-left">
            <thead class="bg-[#19191b] text-xs text-[#85858b]">
              <tr>
                <th class="px-3 py-2 font-normal">Top-K sites</th>
                <th class="px-3 py-2 font-normal">HexFlow reach</th>
                <th class="px-3 py-2 font-normal">POI baseline</th>
                <th class="px-3 py-2 font-normal text-right">Population lift</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-[rgba(237,237,237,0.06)]">
              ${m.commercial_lift
                .map(
                  (r) => `
                  <tr class="bg-[#141415]">
                    <td class="px-3 py-2 font-medium text-[#ededed]">Top ${r.k}</td>
                    <td class="px-3 py-2 font-mono tabular-nums text-[#ededed]">${formatNum(r.scored_union_pop)} (${r.scored_coverage_pct.toFixed(1)}%)</td>
                    <td class="px-3 py-2 font-mono tabular-nums text-[#85858b]">${formatNum(r.baseline_union_pop)} (${r.baseline_coverage_pct.toFixed(1)}%)</td>
                    <td class="px-3 py-2 text-right font-mono font-medium tabular-nums text-[#4cc38a]">+${r.lift_pct.toFixed(1)}% vs baseline</td>
                  </tr>
                `,
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>

      <div>
        <h3 class="text-[13px] font-medium text-[#ededed] mb-2">Catchment clusters (Node2Vec + K-Means)</h3>
        <div class="overflow-x-auto rounded-[10px] border border-[rgba(237,237,237,0.08)]">
          <table class="w-full text-[13px] text-left">
            <thead class="bg-[#19191b] text-xs text-[#85858b]">
              <tr>
                <th class="px-3 py-2 font-normal">Cluster</th>
                <th class="px-3 py-2 font-normal text-right">Hexes</th>
                <th class="px-3 py-2 font-normal text-right">Mean pop</th>
                <th class="px-3 py-2 font-normal text-right">Mean POIs</th>
                <th class="px-3 py-2 font-normal text-right">Mean score</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-[rgba(237,237,237,0.06)]">
              ${m.cluster_profiles
                .map((cp) => {
                  const cfg = CLUSTER_COLORS[cp.cluster_id] ?? { hex: "#85858b", label: cp.cluster_label };
                  return `
                    <tr class="bg-[#141415]">
                      <td class="px-3 py-2 text-[#ededed] flex items-center gap-2">
                        <span class="w-2 h-2 rounded-full shrink-0" style="background:${cfg.hex}"></span>
                        <span>C${cp.cluster_id} · ${cp.cluster_label}</span>
                      </td>
                      <td class="px-3 py-2 text-right font-mono tabular-nums text-[#a1a1a6]">${cp.hexes}</td>
                      <td class="px-3 py-2 text-right font-mono tabular-nums text-[#a1a1a6]">${formatNum(cp.mean_pop)}</td>
                      <td class="px-3 py-2 text-right font-mono tabular-nums text-[#a1a1a6]">${Math.round(cp.mean_poi)}</td>
                      <td class="px-3 py-2 text-right font-mono font-medium tabular-nums text-[#ededed]">${cp.mean_score.toFixed(1)}</td>
                    </tr>
                  `;
                })
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  map.addSource("bandung-hexes", {
    type: "geojson",
    data: hexGeoJson as unknown as GeoJSON.GeoJSON,
  });
  map.addSource("iso-ghost-10", { type: "geojson", data: EMPTY_FC });
  map.addSource("iso-15", { type: "geojson", data: EMPTY_FC });
  map.addSource("iso-10", { type: "geojson", data: EMPTY_FC });
  map.addSource("iso-5", { type: "geojson", data: EMPTY_FC });
  map.addSource("selected-centroid", { type: "geojson", data: EMPTY_FC });

  const styleLayers = map.getStyle().layers ?? [];
  for (const layer of styleLayers) {
    if (
      layer.type === "symbol" &&
      (layer.id.startsWith("highway_name") || layer.id.startsWith("place_"))
    ) {
      map.setPaintProperty(
        layer.id,
        "text-color",
        layer.id === "highway_name_other" ? "#cbd5e1" : "#ededed",
      );
      map.setPaintProperty(layer.id, "text-halo-color", "rgba(15, 15, 16, 0.94)");
      map.setPaintProperty(layer.id, "text-halo-width", 2.0);
    } else if (layer.id === "highway_minor") {
      map.setPaintProperty(layer.id, "line-color", "#262a30");
    } else if (
      layer.id === "highway_major_inner" ||
      layer.id === "highway_motorway_inner"
    ) {
      map.setPaintProperty(layer.id, "line-color", "#323740");
    }
  }

  const labelAnchorId = styleLayers.find(
    (layer) =>
      layer.type === "symbol" &&
      (layer.id.startsWith("highway_name") || layer.id.startsWith("place_")),
  )?.id;

  map.addLayer(
    {
      id: "hex-fill",
      type: "fill",
      source: "bandung-hexes",
      paint: {
        "fill-color": buildFillColorExpr(currentMode),
        "fill-opacity": hexOpacity,
      },
    },
    labelAnchorId,
  );

  map.addLayer(
    {
      id: "hex-outline",
      type: "line",
      source: "bandung-hexes",
      paint: {
        "line-color": "rgba(237, 237, 237, 0.16)",
        "line-width": 0.85,
      },
    },
    labelAnchorId,
  );

  map.addLayer({
    id: "hex-hover",
    type: "line",
    source: "bandung-hexes",
    filter: ["==", ["get", "h3_id"], ""],
    paint: {
      "line-color": "#ededed",
      "line-width": 1.8,
    },
  });

  map.addLayer({
    id: "iso-ghost-10-line",
    type: "line",
    source: "iso-ghost-10",
    paint: {
      "line-color": "#38bdf8",
      "line-width": 1.8,
      "line-dasharray": [3, 2],
      "line-opacity": 0.9,
    },
  });

  map.addLayer({
    id: "iso-15-fill",
    type: "fill",
    source: "iso-15",
    paint: { "fill-color": "#f43f5e", "fill-opacity": 0.14 },
  });
  map.addLayer({
    id: "iso-15-casing",
    type: "line",
    source: "iso-15",
    layout: { "line-cap": "round", "line-join": "round" },
    paint: { "line-color": "rgba(15, 15, 16, 0.85)", "line-width": 3.4 },
  });
  map.addLayer({
    id: "iso-15-line",
    type: "line",
    source: "iso-15",
    layout: { "line-cap": "round", "line-join": "round" },
    paint: { "line-color": "#f43f5e", "line-width": 1.8, "line-opacity": 0.95 },
  });

  map.addLayer({
    id: "iso-10-fill",
    type: "fill",
    source: "iso-10",
    paint: { "fill-color": "#fb923c", "fill-opacity": 0.18 },
  });
  map.addLayer({
    id: "iso-10-casing",
    type: "line",
    source: "iso-10",
    layout: { "line-cap": "round", "line-join": "round" },
    paint: { "line-color": "rgba(15, 15, 16, 0.85)", "line-width": 3.8 },
  });
  map.addLayer({
    id: "iso-10-line",
    type: "line",
    source: "iso-10",
    layout: { "line-cap": "round", "line-join": "round" },
    paint: { "line-color": "#fb923c", "line-width": 2.1, "line-opacity": 1.0 },
  });

  map.addLayer({
    id: "iso-5-fill",
    type: "fill",
    source: "iso-5",
    paint: { "fill-color": "#fef08a", "fill-opacity": 0.22 },
  });
  map.addLayer({
    id: "iso-5-casing",
    type: "line",
    source: "iso-5",
    layout: { "line-cap": "round", "line-join": "round" },
    paint: { "line-color": "rgba(15, 15, 16, 0.85)", "line-width": 4.0 },
  });
  map.addLayer({
    id: "iso-5-line",
    type: "line",
    source: "iso-5",
    layout: { "line-cap": "round", "line-join": "round" },
    paint: { "line-color": "#fef08a", "line-width": 2.2, "line-opacity": 1.0 },
  });

  map.addLayer({
    id: "hex-selected-line",
    type: "line",
    source: "bandung-hexes",
    filter: ["==", ["get", "h3_id"], ""],
    paint: {
      "line-color": "#ededed",
      "line-width": 2.4,
    },
  });

  map.addLayer({
    id: "selected-centroid-dot",
    type: "circle",
    source: "selected-centroid",
    paint: {
      "circle-radius": 5,
      "circle-color": "#ededed",
      "circle-stroke-color": "#0f0f10",
      "circle-stroke-width": 2,
    },
  });

  map.on("mousemove", "hex-fill", (e) => {
    map.getCanvas().style.cursor = "pointer";
    const feat = e.features?.[0] as unknown as HexFeature | undefined;
    if (!feat) return;
    const p = feat.properties;
    map.setFilter("hex-hover", ["==", ["get", "h3_id"], p.h3_id]);
    hoverHudEl.classList.remove("hidden");
    hoverHudEl.classList.add("flex");
    hoverHudEl.innerHTML = `
      <span class="font-medium text-[#ededed]">${escapeHtml(p.label || p.h3_id)}</span>
      <span class="font-mono text-[#85858b]">${p.h3_id}</span>
      <span class="text-[#85858b]">·</span>
      <span class="font-mono text-[#f59e0b] tabular-nums">Score ${p.score_0_100.toFixed(1)}</span>
      <span class="text-[#85858b]">·</span>
      <span class="font-mono text-[#a1a1a6] tabular-nums">${formatNum(p.population)} pop</span>
    `;
  });

  map.on("mouseleave", "hex-fill", () => {
    map.getCanvas().style.cursor = "";
    map.setFilter("hex-hover", ["==", ["get", "h3_id"], ""]);
    hoverHudEl.classList.add("hidden");
    hoverHudEl.classList.remove("flex");
  });

  map.on("click", "hex-fill", (e) => {
    const feat = e.features?.[0] as unknown as HexFeature | undefined;
    if (!feat) return;
    selectedHexId = feat.properties.h3_id;
    renderIsochronesAndDrawer(selectedHexId);
  });

  populateTopCandidates();
  populateValidationModal();
  updateLegend(currentMode, currentRegime);
  if (selectedHexId) {
    renderIsochronesAndDrawer(selectedHexId);
  }

  void roadsPromise.then((roadsGeoJson) => {
    map.addSource("bandung-roads", {
      type: "geojson",
      data: roadsGeoJson,
    });
    map.addLayer(
      {
        id: "roads-casing",
        type: "line",
        source: "bandung-roads",
        layout: {
          "line-cap": "round",
          "line-join": "round",
          visibility: showRoads ? "visible" : "none",
        },
        paint: {
          "line-color": "rgba(15, 15, 16, 0.72)",
          "line-width": buildRoadWidthExpr(0.9),
        },
      },
      labelAnchorId,
    );
    map.addLayer(
      {
        id: "roads-line",
        type: "line",
        source: "bandung-roads",
        layout: {
          "line-cap": "round",
          "line-join": "round",
          visibility: showRoads ? "visible" : "none",
        },
        paint: {
          "line-color": buildRoadColorExpr(currentRegime),
          "line-width": buildRoadWidthExpr(0),
          "line-opacity": 0.8,
        },
      },
      labelAnchorId,
    );
  });

  // UI Control Bindings
  document.querySelectorAll<HTMLButtonElement>("[data-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const mode = btn.dataset.mode as ChoroplethMode;
      currentMode = mode;
      document.querySelectorAll<HTMLButtonElement>("[data-mode]").forEach((b) => {
        const active = b.dataset.mode === mode;
        b.classList.toggle("bg-[#232325]", active);
        b.classList.toggle("text-[#ededed]", active);
        b.classList.toggle("shadow-[inset_0_1px_0_rgba(255,255,255,0.1)]", active);
        b.classList.toggle("text-[#a1a1a6]", !active);
      });
      if (map.getLayer("hex-fill")) {
        map.setPaintProperty("hex-fill", "fill-color", buildFillColorExpr(mode));
      }
      updateLegend(currentMode, currentRegime);
    });
  });

  document.querySelectorAll<HTMLButtonElement>("[data-regime]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const regime = btn.dataset.regime as TrafficRegime;
      currentRegime = regime;
      document.querySelectorAll<HTMLButtonElement>("[data-regime]").forEach((b) => {
        const active = b.dataset.regime === regime;
        b.classList.toggle("bg-[#232325]", active);
        b.classList.toggle("text-[#ededed]", active);
        b.classList.toggle("shadow-[inset_0_1px_0_rgba(255,255,255,0.1)]", active);
        b.classList.toggle("text-[#a1a1a6]", !active);
      });
      setToggleVisual(ghostToggleBtn, showGhostOffPeak, regime === "off_peak");
      if (map.getLayer("roads-line")) {
        map.setPaintProperty("roads-line", "line-color", buildRoadColorExpr(regime));
      }
      updateLegend(currentMode, currentRegime);
      if (selectedHexId) {
        renderIsochronesAndDrawer(selectedHexId);
      }
    });
  });

  ghostToggleBtn.addEventListener("click", () => {
    showGhostOffPeak = !showGhostOffPeak;
    setToggleVisual(ghostToggleBtn, showGhostOffPeak, currentRegime === "off_peak");
    updateLegend(currentMode, currentRegime);
    if (selectedHexId) {
      renderIsochronesAndDrawer(selectedHexId);
    }
  });

  roadsToggleBtn.addEventListener("click", () => {
    showRoads = !showRoads;
    setToggleVisual(roadsToggleBtn, showRoads);
    const vis = showRoads ? "visible" : "none";
    if (map.getLayer("roads-casing")) {
      map.setLayoutProperty("roads-casing", "visibility", vis);
    }
    if (map.getLayer("roads-line")) {
      map.setLayoutProperty("roads-line", "visibility", vis);
    }
    updateLegend(currentMode, currentRegime);
  });

  inspectorToggleBtn.addEventListener("click", () => {
    setInspectorVisibility(!inspectorOpen);
  });

  document.getElementById("drawer-close")?.addEventListener("click", () => {
    setInspectorVisibility(false);
  });

  document.getElementById("validation-open")?.addEventListener("click", () => {
    validationModalEl.classList.remove("hidden");
  });
  document.getElementById("validation-close")?.addEventListener("click", () => {
    validationModalEl.classList.add("hidden");
  });
  validationModalEl.addEventListener("click", (e) => {
    if (e.target === validationModalEl) {
      validationModalEl.classList.add("hidden");
    }
  });
}
