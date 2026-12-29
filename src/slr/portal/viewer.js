/* The web page of the High Tide Atlas (map and panel).

   The page reads atlas.json and the map tiles, both written by src/slr/atlas.py. No result is
   typed into this file.

   Tiles contain codes and not colours. The colours are set here, so the depth filter and the dark
   mode work without loading new tiles. What the red, green and blue values of a pixel mean:

     flooding     red = depth / depth_step_m (0 = dry), green = 255 if dry behind defences
     terrain      red = hillshade, green = height, blue = 255 if water today
     inhabitants  red and green = inhabitants per hectare x 10, blue = 255 if inhabited
     road access  red = class 1, 2 or 3, blue = 255 if there is one
     probability  red = per cent, blue = 255 if it is shown */
(async function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const statusEl = $("status"), readoutEl = $("readout");

  // ----------------------------------------------------------------------- language
  // All texts of the page in English and German. Names of scenarios and compartments are in
  // atlas.json, the German ones end with `_de`.
  const I18N = {
    en: {
      title: "High Tide Atlas", map: "Map", parameters: "Parameters",
      mapParameters: "Map parameters", language: "Language", legend: "Legend",
      scenario: "Scenario", scenarioInfo: "What the scenarios mean", scenarioInfoTitle: "IPCC AR6 scenarios",
      year: "Year", percentile: "Percentile", barriers: "Locks and barriers", minDepth: "Minimum depth",
      show: "Show", showIso: "Low land behind defences", showTerrain: "DGM1 terrain",
      showLabels: "Place names", showOutlines: "Model compartments",
      legendTitle: "New flooding, depth below the future water level",
      isoLong: "Below the water level, behind defences", waterToday: "Water today",
      tagPresent: "no rise", tagLow: "low confidence",
      qth: (n) => `${n}th`, median: "Median",
      qLow: "Lower end of the likely range", qHigh: "Upper end of the likely range",
      closed: "Closed", closedTip: "Locks, sluices and barriers restored on the bare-earth terrain",
      raw: "As in DGM1",
      rawTip: "Terrain as delivered: openings the bare-earth model cuts through structures stay open (median only)",
      newFlooding: "New flooding", depth: "depth", ground: "ground",
      aboveWater: "Above the water level", atTodaysLevel: "at today's water level",
      loading: "Loading…", noResult: "No result for this combination",
      noData: "Map data could not be read. Start the viewer with: python -m slr.cli atlas",
      blocked: "The browser blocks map data opened as a file. Start the viewer with: python -m slr.cli atlas",
      zoomIn: "Zoom in", zoomOut: "Zoom out",
      attrGauges: "Gauges", attrSlr: "Sea-level rise",
      showDikes: "Official dike lines", dikeLine: "Official dike line", designHeight: "design height",
      shutBarriers: "Storm-surge barriers closed",
      shutTip: "Barriers shut as walls; the rivers behind them keep their own level",
      protection: "Coastal protection", dikesIntact: "Dikes intact", locksClosed: "Locks and sluices closed",
      intactTip: "Off: every official dike line removed from the terrain, lowered to the ground beside it (10 m)",
      locksTip: "Off: terrain as delivered, openings the bare-earth model cuts through structures stay open (median only)",
      dikeRemoved: "Official dike line, removed in this view",
      barrier: "Storm-surge barrier", barrierOpen: "Open in this view", barrierShut: "Closed in this view",
      barrierLegendOpen: "Storm-surge barrier, open", barrierLegendShut: "Storm-surge barrier, closed",
      detailWindow: (name) => `1 m detail: ${name}. Click to zoom in.`,
      showPop: "Inhabitants (Zensus 2022)", attrPop: "Inhabitants",
      popTitle: "Inhabitants per hectare", popInFlood: "In new flooding: under water",
      popBehind: "Behind defences: dry while they hold",
      inhabitants: (n) => `<b>${n}</b> inhabitants per hectare`,
      showFac: "Critical facilities", attrFac: "Facilities",
      facOut: "Flooded: out of service", facBehind: "Behind defences: out of service if they fail",
      facDry: "Dry", facRaw: "Status only with locks and barriers closed",
      facDepthNow: (d) => `${d} m of water: out of service`,
      facDepthFail: (d) => `Below the water level behind defences: ${d} m of water if they fail`,
      facDryText: "Dry in this scenario",
      fac_hospital: "Hospital", fac_fire_station: "Fire station", fac_ambulance_station: "Ambulance station",
      fac_police: "Police", fac_power_substation: "Power substation", fac_water_works: "Water works",
      fac_wastewater_plant: "Wastewater plant", fac_pumping_station: "Pumping station",
      showAcc: "Road access", acc_hospital: "Hospitals", acc_fire_rescue: "Fire and rescue",
      accTitle: (s) => `Road access to the nearest ${s === "hospital" ? "hospital" : "fire or ambulance station"}`,
      accOff: "Cut off: no road to a running service",
      accLate: (n) => `Delayed: more than ${n} minutes longer than today`,
      accFail: "Cut off if the defences fail", attrRoads: "Roads",
      sources: "Sources and licences", close: "Close", closePanel: "Hide parameters and legend",
      sourcesMissing: "The sources page could not be loaded. Credits are listed in the line at the bottom right.",
      showProb: "Flood probability", probTitle: "Probability of new flooding",
      probTip: "Shows how likely new flooding is, in place of the depth colours",
      probOnlyClosed: "Only with dikes intact, locks and sluices closed and storm-surge barriers open",
      probData: "Data errors", probTotal: "+ projection",
      probDataTip: "Errors of the terrain and of the water level between the gauges",
      probTotalTip: "Also the likely range of the IPCC projection (median only)",
      probPossible: "possible", probLikely: "likely", probHigh: "high confidence",
      probInfo: "How the probability is computed",
      probInfoList: (dem, r0, r1, a, b) => [
        ["What it shows", "How likely a cell is to be newly flooded in the chosen scenario, given the errors of the input data. Land outside the blue area of the model result can be possible too."],
        ["Data errors", `The terrain (DGM1, about ±${dem} m) and the water level interpolated between the gauges (${r0} to ${r1} m, from leaving out one gauge at a time), together ${a} to ${b} m as one standard deviation, depending on the model compartment.`],
        ["How", "For each 10 m cell the model knows the rise at which it floods, connection to the sea included. The probability is the chance that the true water level reaches it."],
        ["+ projection", "Also counts the likely range of the IPCC projection (17th to 83rd percentile). Only for the median."],
        ["Limits", "Only with dikes intact, locks and sluices closed and storm-surge barriers open. Computed on the 10 m cells, also when zoomed in further."],
      ],
      probReadout: (p) => `Flood probability <b>${p}</b>`,
    },
    de: {
      title: "Hochwasseratlas", map: "Karte", parameters: "Parameter",
      mapParameters: "Kartenparameter", language: "Sprache", legend: "Legende",
      scenario: "Szenario", scenarioInfo: "Was die Szenarien bedeuten", scenarioInfoTitle: "IPCC-AR6-Szenarien",
      year: "Jahr", percentile: "Perzentil", barriers: "Schleusen und Sperrwerke", minDepth: "Mindesttiefe",
      show: "Anzeigen", showIso: "Tiefland hinter Schutzbauwerken", showTerrain: "DGM1-Gelände",
      showLabels: "Ortsnamen", showOutlines: "Modellabschnitte",
      legendTitle: "Neue Überflutung, Tiefe unter dem künftigen Wasserstand",
      isoLong: "Unter dem Wasserstand, hinter Schutzbauwerken", waterToday: "Heutige Wasserfläche",
      tagPresent: "kein Anstieg", tagLow: "geringes Vertrauen",
      qth: (n) => `${n}.`, median: "Median",
      qLow: "Untere Grenze der wahrscheinlichen Spanne", qHigh: "Obere Grenze der wahrscheinlichen Spanne",
      closed: "Geschlossen",
      closedTip: "Schleusen, Siele und Sperrwerke im Geländemodell (ohne Bauwerke) wieder geschlossen",
      raw: "Wie im DGM1",
      rawTip: "Gelände wie geliefert: Öffnungen, die das Geländemodell durch Bauwerke schneidet, bleiben offen (nur Median)",
      newFlooding: "Neue Überflutung", depth: "Tiefe", ground: "Gelände",
      aboveWater: "Über dem Wasserstand", atTodaysLevel: "beim heutigen Wasserstand",
      loading: "Wird geladen…", noResult: "Für diese Kombination gibt es kein Ergebnis",
      noData: "Die Kartendaten konnten nicht gelesen werden. Viewer starten mit: python -m slr.cli atlas",
      blocked: "Der Browser sperrt Kartendaten, die als Datei geöffnet wurden. Viewer starten mit: python -m slr.cli atlas",
      zoomIn: "Vergrößern", zoomOut: "Verkleinern",
      attrGauges: "Pegel", attrSlr: "Meeresspiegelanstieg",
      showDikes: "Amtliche Deichlinien", dikeLine: "Amtliche Deichlinie", designHeight: "Schutzhöhe",
      shutBarriers: "Sturmflutsperrwerke geschlossen",
      shutTip: "Sperrwerke als Wand geschlossen; die Flüsse dahinter behalten ihren eigenen Wasserstand",
      protection: "Küstenschutz", dikesIntact: "Deiche intakt", locksClosed: "Schleusen und Siele geschlossen",
      intactTip: "Aus: alle amtlichen Deichlinien aus dem Gelände entfernt, auf das Gelände daneben abgesenkt (10 m)",
      locksTip: "Aus: Gelände wie geliefert, Öffnungen, die das Geländemodell durch Bauwerke schneidet, bleiben offen (nur Median)",
      dikeRemoved: "Amtliche Deichlinie, in dieser Ansicht entfernt",
      barrier: "Sturmflutsperrwerk", barrierOpen: "In dieser Ansicht offen", barrierShut: "In dieser Ansicht geschlossen",
      barrierLegendOpen: "Sturmflutsperrwerk, offen", barrierLegendShut: "Sturmflutsperrwerk, geschlossen",
      detailWindow: (name) => `1-m-Detail: ${name}. Zum Hineinzoomen klicken.`,
      showPop: "Einwohner (Zensus 2022)", attrPop: "Einwohner",
      popTitle: "Einwohner je Hektar", popInFlood: "In neuer Überflutung: unter Wasser",
      popBehind: "Hinter Schutzbauwerken: trocken, solange sie halten",
      inhabitants: (n) => `<b>${n}</b> Einwohner je Hektar`,
      showFac: "Kritische Infrastruktur", attrFac: "Einrichtungen",
      facOut: "Überflutet: außer Betrieb", facBehind: "Hinter Schutzbauwerken: außer Betrieb, wenn sie versagen",
      facDry: "Trocken", facRaw: "Zustand nur bei geschlossenen Schleusen und Sperrwerken",
      facDepthNow: (d) => `${d} m Wasser: außer Betrieb`,
      facDepthFail: (d) => `Unter dem Wasserstand hinter Schutzbauwerken: ${d} m Wasser, wenn sie versagen`,
      facDryText: "In diesem Szenario trocken",
      fac_hospital: "Krankenhaus", fac_fire_station: "Feuerwehr", fac_ambulance_station: "Rettungswache",
      fac_police: "Polizei", fac_power_substation: "Umspannwerk", fac_water_works: "Wasserwerk",
      fac_wastewater_plant: "Kläranlage", fac_pumping_station: "Pumpwerk",
      showAcc: "Erreichbarkeit über Straßen", acc_hospital: "Krankenhäuser", acc_fire_rescue: "Feuerwehr/Rettung",
      accTitle: (s) => `Erreichbarkeit ${s === "hospital" ? "des nächsten Krankenhauses" : "der nächsten Feuer- oder Rettungswache"} über Straßen`,
      accOff: "Abgeschnitten: keine Straße zu einer Einrichtung in Betrieb",
      accLate: (n) => `Verzögert: mehr als ${n} Minuten länger als heute`,
      accFail: "Abgeschnitten, wenn Schutzbauwerke versagen", attrRoads: "Straßen",
      sources: "Quellen und Lizenzen", close: "Schließen", closePanel: "Parameter und Legende ausblenden",
      sourcesMissing: "Die Quellenseite konnte nicht geladen werden. Die Quellen stehen in der Zeile unten rechts.",
      showProb: "Überflutungswahrscheinlichkeit", probTitle: "Wahrscheinlichkeit neuer Überflutung",
      probTip: "Zeigt, wie wahrscheinlich neue Überflutung ist, anstelle der Tiefenfarben",
      probOnlyClosed: "Nur mit intakten Deichen, geschlossenen Schleusen und Sielen und offenen Sturmflutsperrwerken",
      probData: "Datenfehler", probTotal: "+ Projektion",
      probDataTip: "Fehler des Geländes und des Wasserstands zwischen den Pegeln",
      probTotalTip: "Zusätzlich die wahrscheinliche Spanne der IPCC-Projektion (nur Median)",
      probPossible: "möglich", probLikely: "wahrscheinlich", probHigh: "sehr wahrscheinlich",
      probInfo: "Wie die Wahrscheinlichkeit berechnet wird",
      probInfoList: (dem, r0, r1, a, b) => [
        ["Was sie zeigt", "Wie wahrscheinlich eine Zelle im gewählten Szenario neu überflutet wird, bei den Fehlern der Eingangsdaten. Auch Land außerhalb der blauen Fläche des Modellergebnisses kann möglich sein."],
        ["Datenfehler", `Das Gelände (DGM1, etwa ±${dem} m) und der zwischen den Pegeln interpolierte Wasserstand (${r0} bis ${r1} m, geprüft durch Weglassen je eines Pegels), zusammen ${a} bis ${b} m als eine Standardabweichung, je nach Modellabschnitt.`],
        ["Wie", "Für jede 10-m-Zelle kennt das Modell den Anstieg, bei dem sie überflutet wird, Verbindung zum Meer eingeschlossen. Die Wahrscheinlichkeit ist die Chance, dass der wahre Wasserstand ihn erreicht."],
        ["+ Projektion", "Berücksichtigt zusätzlich die wahrscheinliche Spanne der IPCC-Projektion (17. bis 83. Perzentil). Nur für den Median."],
        ["Grenzen", "Nur mit intakten Deichen, geschlossenen Schleusen und Sielen und offenen Sturmflutsperrwerken. Berechnet auf den 10-m-Zellen, auch beim weiteren Hineinzoomen."],
      ],
      probReadout: (p) => `Überflutungswahrscheinlichkeit <b>${p}</b>`,
    },
  };
  // Save a value in the browser, or read it.
  const store = (k, v) => {
    try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (e) { /* no storage */ }
    return null;
  };
  const hash = new URLSearchParams(location.hash.slice(1));
  const known = (l) => (l in I18N ? l : null);
  // Language: first from the link, then the last choice, then the language of the browser.
  let lang = known(hash.get("lang")) || known(store("atlas-lang"))
          || (/^de/i.test(navigator.language || "") ? "de" : "en");
  // t = text in the current language, de = German or English field of an object.
  const t = (key, ...args) => { const v = I18N[lang][key] ?? I18N.en[key]; return typeof v === "function" ? v(...args) : v; };
  const de = (obj, key) => (lang === "de" && obj[`${key}_de`]) || obj[key];
  // Number with a decimal point (English) or comma (German).
  const num = (x, digits) => x.toLocaleString(lang === "de" ? "de-DE" : "en-GB",
    { minimumFractionDigits: digits, maximumFractionDigits: digits });
  let statusKey = null;
  // Short message at the bottom of the page.
  const status = (key) => { statusKey = key; statusEl.hidden = !key; if (key) statusEl.textContent = t(key); };
  document.documentElement.lang = lang;

  let A;
  try {
    A = await fetch("atlas.json").then((r) => { if (!r.ok) throw new Error(r.status); return r.json(); });
  } catch (e) {
    status("noData");
    return;
  }
  const step = A.depth_step_m;
  // Up to the zoom "native", tiles are finished files. Above it, the server draws them.
  const D = A.detail || null, native = A.zoom.native, dynamic = !!A.zoom.dynamic;
  const nativeMax = dynamic ? A.zoom.max : D ? D.zoom : native;

  // ----------------------------------------------------------------------- colours
  const RAMP_STOPS = [0, 0.25, 0.5, 0.75, 1, 1.5, 2, 2.5];
  function rampPos(d) { // water depth in m -> position in the colour scale (0 to 1)
    const s = RAMP_STOPS;
    if (d <= 0) return 0;
    if (d >= s[s.length - 1]) return 1;
    for (let i = 0; i < s.length - 1; i++) if (d < s[i + 1]) return (i + (d - s[i]) / (s[i + 1] - s[i])) / (s.length - 1);
    return 1;
  }
  // Inhabitants per hectare on a logarithmic scale from 1 to POP_TOP.
  const POP_TOP = 300;
  const popPos = (perHa) => (perHa <= 1 ? 0 : Math.min(1, Math.log10(perHa) / Math.log10(POP_TOP)));
  const popIndex = new Uint8Array(65536).map((_, code) => Math.round(popPos(code / 10) * 255));
  const hex = (h) => { h = h.trim().replace("#", ""); return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16)); };
  // Turn a list of colours into a table with n colours.
  function rampLut(ramp, n, pos) {
    const lut = new Uint8ClampedArray(n * 3);
    for (let k = 0; k < n; k++) {
      const p = pos(k) * (ramp.length - 1), i = Math.min(ramp.length - 2, Math.floor(p)), f = p - i;
      for (let ch = 0; ch < 3; ch++) lut[k * 3 + ch] = ramp[i][ch] + (ramp[i + 1][ch] - ramp[i][ch]) * f;
    }
    return lut;
  }
  const darkQuery = matchMedia("(prefers-color-scheme: dark)");
  // Is dark mode on?
  const isDark = () => {
    const t = document.documentElement.getAttribute("data-theme");
    return t ? t === "dark" : darkQuery.matches;
  };
  let T;
  // Read all colours from viewer.css.
  function readTheme() {
    const c = getComputedStyle(document.documentElement), g = (n) => c.getPropertyValue(n).trim();
    T = {
      ramp: g("--flood-ramp").split(",").map(hex),
      low: hex(g("--land-low")), high: hex(g("--land-high")),
      shadeBase: parseFloat(g("--shade-base")), shadeGain: parseFloat(g("--shade-gain")),
      isoFill: hex(g("--iso-fill")), isoInk: hex(g("--iso-ink")), outline: g("--outline"), dike: g("--dike"), dikeBand: g("--dike-band"),
      popRamp: g("--pop-ramp").split(",").map(hex), popRampBehind: g("--pop-ramp-behind").split(",").map(hex),
      facOut: g("--fac-out"), facBehind: g("--fac-behind"), facDry: g("--fac-dry"), facRing: g("--fac-ring"),
      panel: g("--panel"),
      acc: [null, hex(g("--acc-off")), hex(g("--acc-late")), hex(g("--acc-fail"))],
      prob: [hex(g("--prob-1")), hex(g("--prob-2")), hex(g("--prob-3"))],
    };
    T.lut = rampLut(T.ramp, 256, (code) => rampPos(code * step));
    T.popLut = rampLut(T.popRamp, 256, (k) => k / 255);
    T.popLutBehind = rampLut(T.popRampBehind, 256, (k) => k / 255);
  }
  readTheme();

  // ----------------------------------------------------------------------- current choice
  const byBase = new Map(A.layers.map((l) => [`${l.base_id}__${l.variant}`, l]));
  const scenarios = A.scenarios.filter((s) => A.layers.some((l) => l.scenario === s.id));
  // What is shown when the page opens. The names of the switches in the panel are the same.
  const state = { scenario: "ssp245", year: 2150, q: 0.5, variant: "closed", minDepth: 0, shut: false, noDikes: false,
                  iso: true, terrain: true, labels: true, outlines: false, dikes: true, pop: false };
  const baseId = (s) => s.scenario === "present" ? "present" : `${s.scenario}_${s.year}_q${String(Math.round(s.q * 100)).padStart(2, "0")}`;
  // The three switches for the defences lead to one of the four variants of the model.
  const variantOf = (s) => (s.noDikes ? "no_dikes" : s.variant === "closed" && s.shut ? "barriers_closed" : s.variant);
  const layerFor = (s) => byBase.get(`${baseId(s)}__${variantOf(s)}`) || null;
  const hasShut = A.layers.some((l) => l.variant === "barriers_closed");
  const hasNoDikes = A.layers.some((l) => l.variant === "no_dikes");

  // Values from the link, so a shared link opens the same view.
  let initialView = null;
  if (hash.has("layer")) {
    const l = A.layers.find((x) => x.id === hash.get("layer"));
    if (l) Object.assign(state, { scenario: l.scenario, variant: l.variant === "raw" ? "raw" : "closed",
                                  shut: l.variant === "barriers_closed", noDikes: l.variant === "no_dikes",
                                  year: l.year ?? state.year, q: l.quantile ?? state.q });
  }
  if (hash.has("min")) state.minDepth = Math.min(1, Math.max(0, parseFloat(hash.get("min")) || 0));
  // Which extra layers exist? Inhabitants:
  const hasPop = !!A.population;
  state.pop = hasPop && hash.get("pop") === "1";
  // Critical facilities
  const hasFac = !!A.facilities;
  state.fac = hasFac && hash.get("fac") === "1";
  // Road access
  const hasAcc = !!A.access && A.access.services.length > 0;
  state.accSvc = hasAcc && A.access.services.includes(hash.get("acc")) ? hash.get("acc") : (hasAcc ? A.access.services[0] : null);
  state.acc = hasAcc && hash.has("acc");
  // Probability of flooding
  const U = A.uncertainty || null, hasProb = !!U && dynamic;
  state.prob = hasProb && hash.has("prob");
  state.probMode = hash.get("prob") === "total" ? "total" : "data";
  if (hash.has("map")) {
    const [z, lat, lon] = hash.get("map").split("/").map(Number);
    if ([z, lat, lon].every(Number.isFinite)) initialView = { z, lat, lon };
  }

  // ----------------------------------------------------------------------- map
  const dataBounds = L.latLngBounds(A.bounds_latlon);
  const map = L.map("map", {
    // Only whole zoom levels. With half levels, the place names could freeze the page.
    zoomControl: false, minZoom: A.zoom.min, maxZoom: A.zoom.max, zoomSnap: 1,
    // How far the map can be moved.
    maxBounds: dataBounds.pad(1), maxBoundsViscosity: 0.8,
  });
  if (initialView) map.setView([initialView.lat, initialView.lon], initialView.z);
  else if (innerWidth > 640) {
    // Open with the start zoom, with the coast in the middle of the part right of the panel.
    // If the screen is too small for the whole coast, start in the west, next to the panel.
    const z = Math.max(A.zoom.start || A.zoom.min, map.getBoundsZoom(dataBounds));
    const panel = $("panel").offsetWidth + 24;
    const middle = map.project(dataBounds.getCenter(), z), west = map.project(dataBounds.getNorthWest(), z);
    middle.x = Math.min(middle.x - panel / 2, west.x - panel + innerWidth / 2);
    map.setView(map.unproject(middle, z), z);
  } else map.fitBounds(dataBounds, { padding: [12, 12] });
  let zoomControl = null, attribution = null; // both are set in applyLang
  L.control.scale({ imperial: false, position: "bottomright" }).addTo(map);
  map.attributionControl.setPrefix(false);
  // On a phone, the sources are cut to one line. A tap shows them completely.
  map.attributionControl.getContainer().addEventListener("click", (e) => e.currentTarget.classList.toggle("open"));
  // The line with the data sources at the bottom right.
  const attributionText = () => {
    const a = A.attribution;
    if (typeof a === "string") return a; // older version of atlas.json
    const dk = A.dikes ? ` &middot; ${A.dikes.attribution}` : "";
    const pp = state.pop ? ` &middot; ${t("attrPop")}: ${A.population.attribution}` : "";
    const fc = state.fac ? ` &middot; ${t("attrFac")}: &copy; OpenStreetMap contributors` : "";
    const rd = state.acc ? ` &middot; ${t("attrRoads")}: &copy; OpenStreetMap contributors (Geofabrik)` : "";
    return `${a.dem} &middot; ${t("attrGauges")}: ${a.gauges} &middot; ${t("attrSlr")}: ${a.slr}${dk}${pp}${fc}${rd}`;
  };
  function refreshAttribution() {
    if (attribution) map.attributionControl.removeAttribution(attribution);
    attribution = attributionText();
    map.attributionControl.addAttribution(attribution);
    map.attributionControl.setPrefix(`<a href="#" class="sources-link">${t("sources")}</a>`);
  }

  // Window "Sources and licences". Its text is in sources.html and is loaded when it is opened.
  const sourcesDlg = $("sources");
  let sourcesHtml = null;
  async function openSources() {
    if (sourcesHtml === null) {
      try {
        const r = await fetch("sources.html", { cache: "no-cache" });
        if (!r.ok) throw new Error(r.status);
        sourcesHtml = await r.text();
      } catch (e) { sourcesHtml = ""; }
    }
    const doc = new DOMParser().parseFromString(sourcesHtml, "text/html");
    const part = doc.querySelector(`section[lang="${lang}"]`) || doc.querySelector("section");
    const body = $("sources-body");
    body.replaceChildren();
    if (part) body.append(...part.childNodes);
    else { const p = document.createElement("p"); p.textContent = t("sourcesMissing"); body.append(p); }
    sourcesDlg.showModal();
  }
  map.attributionControl.getContainer().addEventListener("click", (e) => {
    if (!e.target.closest(".sources-link")) return;
    e.preventDefault();
    e.stopPropagation(); // do not open the line with the sources as well
    openSources();
  }, true);
  $("sources-close").addEventListener("click", () => sourcesDlg.close());
  // A click outside the window closes it.
  sourcesDlg.addEventListener("click", (e) => { if (e.target === sourcesDlg) sourcesDlg.close(); });

  // Order of the layers from bottom to top.
  for (const [name, z] of [["terrain", 250], ["flood", 350], ["prob", 355], ["pop", 360], ["access", 365], ["dikes", 370], ["facilities", 375], ["outlines", 380], ["labels", 420]]) {
    const p = map.createPane(name);
    p.style.zIndex = z;
    if (name === "labels") p.style.pointerEvents = "none";
  }
  const bm = A.basemap;
  // ----------------------------------------------------------------------- background map
  // The background map comes from the own file with OpenStreetMap data and is
  // drawn in the browser. The place names are a separate layer above the flooding.
  const PM = bm.pmtiles && window.protomapsL ? bm.pmtiles : null;
  const pmRules = new Map(); // drawing rules per colour style and language
  // Background and place names use the same tiles, so each tile is loaded only once.
  let pmArchive = null;
  function pmShared() {
    if (pmArchive) return pmArchive;
    const p = new protomapsL.PmtilesSource(PM.file, false).p, get = p.getZxy.bind(p), memo = new Map();
    p.getZxy = (z, x, y) => {
      const k = `${z}/${x}/${y}`;
      let pr = memo.get(k);
      if (pr) memo.delete(k); // put it at the end of the list again
      else pr = get(z, x, y).catch((e) => { memo.delete(k); throw e; });
      memo.set(k, pr);
      // Keep only the last 48 tiles to save memory.
      if (memo.size > 48) memo.delete(memo.keys().next().value);
      return pr;
    };
    return (pmArchive = p);
  }
  // The unpacked tiles are shared as well. Otherwise the memory of the browser fills up.
  const pmViews = new Map();
  function shareViews(layer, maxDataZoom) {
    if (pmViews.has(maxDataZoom)) layer.views = pmViews.get(maxDataZoom);
    else pmViews.set(maxDataZoom, layer.views);
    return layer;
  }
  if (PM) {
    // After a change of zoom, delete the tiles of zoom levels that are no longer needed.
    map.on("zoomend", () => {
      for (const [mdz, views] of pmViews) {
        const dz = Math.max(0, Math.min(mdz, Math.round(map.getZoom()) - 1));
        for (const v of views.values()) {
          for (const k of [...v.tileCache.cache.keys()]) {
            if (Math.abs(+k.split(":")[2] - dz) > 1) v.tileCache.cache.delete(k);
          }
        }
      }
    });
  }
  // Use the own colours for water and land (viewer.css). Parks and woods get the colour of land.
  function recolour(rules) {
    const c = getComputedStyle(document.documentElement), g = (n) => c.getPropertyValue(n).trim();
    const water = g("--basemap-water"), earth = g("--basemap-earth");
    for (const { dataLayer, symbolizer: s } of rules) {
      const col = dataLayer === "water" ? water : dataLayer === "earth" || dataLayer === "landuse" ? earth : "";
      if (!col) continue;
      if (s.fill) { s.fill.str = col; s.fill.perFeature = false; }
      else if (s.color && dataLayer === "water") { s.color.str = col; s.color.perFeature = false; }
    }
  }
  // Create the background map or the place names.
  function pmLayer(kind) {
    const flavor = PM.flavor[isDark() ? "dark" : "light"], key = `${flavor}/${lang}`;
    // This layer is never shown. It is only used to read the drawing rules.
    if (!pmRules.has(key)) {
      pmRules.set(key, protomapsL.leafletLayer({ url: pmShared(), flavor, lang }));
      recolour(pmRules.get(key).paintRules);
    }
    const r = pmRules.get(key), labels = kind === "labels";
    const opts = { url: pmShared(), maxDataZoom: PM.max_zoom, pane: labels ? "labels" : "tilePane" };
    const main = shareViews(protomapsL.leafletLayer({
      ...opts, attribution: labels ? "" : PM.attribution,
      paintRules: labels ? [] : r.paintRules, labelRules: labels ? r.labelRules : [],
    }), PM.max_zoom);
    if (labels) return main;
    // Far away from the compartments, the file has only small zoom levels. A second layer below
    // shows them enlarged, so there is no empty area.
    const under = shareViews(protomapsL.leafletLayer({
      ...opts, maxDataZoom: PM.detail_from_zoom - 1,
      minZoom: PM.detail_from_zoom, maxZoom: PM.detail_from_zoom + 1,
      attribution: "", paintRules: r.paintRules, labelRules: [], backgroundColor: r.backgroundColor,
    }), PM.detail_from_zoom - 1);
    return L.layerGroup([under, main]);
  }
  const background = (kind) => {
    if (PM) return pmLayer(kind);
    const s = bm.pmtiles ? null : bm[kind];
    if (!s) return L.layerGroup();
    return L.tileLayer(s[isDark() ? "dark" : "light"], {
      subdomains: s.subdomains || "abc", maxZoom: A.zoom.max, maxNativeZoom: s.max_native_zoom || 18,
      attribution: s.attribution, pane: kind === "labels" ? "labels" : "tilePane",
    });
  };
  let baseTiles = background("base").addTo(map);
  let labelTiles = background("labels").addTo(map);
  function rebuildBackground() { // after a change of colours or language
    const onBase = map.hasLayer(baseTiles), onLabels = map.hasLayer(labelTiles);
    map.removeLayer(baseTiles); map.removeLayer(labelTiles);
    baseTiles = background("base"); labelTiles = background("labels");
    if (onBase) baseTiles.addTo(map);
    if (onLabels) labelTiles.addTo(map);
  }

  // ----------------------------------------------------------------------- map tiles
  // List of the tiles that exist for a layer, so that no missing tiles are requested.
  const indexes = new Map();
  function tileIndex(name) {
    if (!indexes.has(name)) {
      indexes.set(name, fetch(`tiles/${name}/index.json`).then((r) => r.json()).then((idx) => {
        const set = new Set();
        for (const z in idx) for (let i = 0; i < idx[z].length; i += 2) set.add(`${z}/${idx[z][i]}/${idx[z][i + 1]}`);
        return set;
      }));
    }
    return indexes.get(name);
  }
  // The same list for the 1 m windows. Empty if a layer has none.
  const detailIndexes = new Map();
  function detailIndex(name) {
    if (!detailIndexes.has(name)) {
      detailIndexes.set(name, fetch(`detail/${name}/index.json`).then((r) => (r.ok ? r.json() : null)).then((idx) => {
        if (!idx) return null;
        const set = new Set();
        for (const z in idx) for (let i = 0; i < idx[z].length; i += 2) set.add(`${z}/${idx[z][i]}/${idx[z][i + 1]}`);
        return set;
      }).catch(() => null));
    }
    return detailIndexes.get(name);
  }
  // Does this tile touch a 1 m window?
  const inDetail = (z, x, y) => {
    if (!D || z <= native) return false;
    const s = 256 * 2 ** (D.zoom - z);
    return D.windows.some((w) => x * s < w.px[2] && (x + 1) * s > w.px[0] && y * s < w.px[3] && (y + 1) * s > w.px[1]);
  };
  // Enlarge a part of a tile. Every pixel is repeated, nothing is smoothed.
  function enlarge(src, x, y, dz) {
    const out = new ImageData(256, 256), s = src.data, d = out.data, n = 256 >> dz, m = (1 << dz) - 1;
    const ox = (x & m) * n, oy = (y & m) * n;
    for (let py = 0; py < 256; py++) {
      const row = (oy + (py >> dz)) * 256 + ox;
      for (let px = 0; px < 256; px++) {
        const si = (row + (px >> dz)) * 4, di = (py * 256 + px) * 4;
        d[di] = s[si]; d[di + 1] = s[si + 1]; d[di + 2] = s[si + 2]; d[di + 3] = s[si + 3];
      }
    }
    return out;
  }
  const scratch = Object.assign(document.createElement("canvas"), { width: 256, height: 256 });
  const scratchCtx = scratch.getContext("2d", { willReadFrequently: true });
  const ready = new Map(); // tiles that are loaded, the last used at the end
  const pending = new Map();
  let blocked = false;
  // Load a picture and return its pixels.
  const fetchImage = (url) => new Promise((resolve) => {
    const im = new Image();
    im.onload = () => {
      scratchCtx.clearRect(0, 0, 256, 256);
      scratchCtx.drawImage(im, 0, 0);
      try { resolve(scratchCtx.getImageData(0, 0, 256, 256)); }
      catch (e) { blocked = true; resolve(null); }
    };
    im.onerror = () => resolve(null);
    im.src = url;
  });
  // Requests to the server wait in a queue, 6 at a time. If the map has moved on before a tile
  // is requested, the request is dropped. `wants` counts how many map tiles need a picture.
  const MAX_LOADS = 6, queue = [], wants = new Map();
  let loading = 0;
  const want = (key) => wants.set(key, (wants.get(key) || 0) + 1);
  const unwant = (key) => { const n = (wants.get(key) || 0) - 1; if (n > 0) wants.set(key, n); else wants.delete(key); };
  function pump() {
    while (loading < MAX_LOADS && queue.length) {
      const job = queue.shift();
      if (job.tracked && !wants.has(job.key)) { job.resolve(undefined); continue; } // not needed
      loading++;
      fetchImage(job.url).then((data) => { loading--; job.resolve(data); pump(); });
    }
  }
  const queued = (key, url) => new Promise((resolve) => {
    queue.push({ key, url, resolve, tracked: wants.has(key) });
    pump();
  });
  // Get one tile: from memory, as a file, or drawn by the server.
  function loadTile(name, z, x, y) {
    const key = `${name}/${z}/${x}/${y}`, at = `${z}/${x}/${y}`;
    if (ready.has(key)) { const v = ready.get(key); ready.delete(key); ready.set(key, v); return Promise.resolve(v); }
    if (pending.has(key)) return pending.get(key);
    const enlarged = () => {
      const dz = z - native;
      return loadTile(name, native, x >> dz, y >> dz).then((d) => d && enlarge(d, x, y, dz));
    };
    let p;
    if (name === "population" || name.startsWith("acc_") || name.startsWith("prob_")) p = dynamic ? queued(key, `dyn/${key}.png`) : Promise.resolve(null);
    else if (z <= native) p = tileIndex(name).then((idx) => (idx.has(at) ? queued(key, `tiles/${key}.png`) : null));
    else if (dynamic) p = queued(key, `dyn/${key}.png`);
    // Inside a 1 m window, a missing tile means that nothing is flooded.
    else if (inDetail(z, x, y)) p = detailIndex(name).then((idx) => (idx === null ? enlarged() : idx.has(at) ? fetchImage(`detail/${key}.png`) : null));
    else p = enlarged();
    p = p.then((data) => {
      pending.delete(key);
      if (data === undefined) return null; // the request was dropped
      ready.set(key, data);
      while (ready.size > 900) ready.delete(ready.keys().next().value);
      if (blocked) status("blocked");
      return data;
    });
    pending.set(key, p);
    return p;
  }

  // A map layer that colours its tiles with the function `paint`. `under` is the name of a second
  // layer that is also needed: inhabitants are only shown where the flood layer shows something.
  const DataLayer = L.GridLayer.extend({
    initialize: function (name, paint, options) {
      this.name = name;
      this.paint = paint;
      L.GridLayer.prototype.initialize.call(this, Object.assign({
        tileSize: 256, minNativeZoom: A.zoom.min, maxNativeZoom: nativeMax,
        keepBuffer: 3, updateWhenZooming: false, className: "data-tile", bounds: dataBounds.pad(0.02),
      }, options));
      this.on("tileunload", (e) => e.tile._release && e.tile._release());
    },
    createTile: function (coords, done) {
      const c = document.createElement("canvas");
      c.width = c.height = 256;
      const other = this.options.under ? this.options.under() : null;
      const at = `${coords.z}/${coords.x}/${coords.y}`, keys = [this.name, other].filter(Boolean).map((n) => `${n}/${at}`);
      keys.forEach(want);
      c._release = () => { if (c._release) { c._release = null; keys.forEach(unwant); } };
      Promise.all([loadTile(this.name, coords.z, coords.x, coords.y),
                   other ? loadTile(other, coords.z, coords.x, coords.y) : null]).then(([data, under]) => {
        if (c._release) c._release();
        c._data = data;
        c._under = under;
        if (data) this.paint(c, data, under);
        done(null, c);
      });
      return c;
    },
    // Colour all visible tiles again without loading them.
    repaint: function () {
      for (const k in this._tiles) { const el = this._tiles[k].el; if (el._data) this.paint(el, el._data, el._under); }
    },
  });

  // Terrain: height colour and hillshade.
  function paintTerrain(canvas, src) {
    const ctx = canvas.getContext("2d"), out = ctx.createImageData(256, 256), s = src.data, d = out.data;
    const { low, high, shadeBase, shadeGain } = T;
    for (let i = 0; i < s.length; i += 4) {
      const sh = s[i];
      // Water today stays transparent, so the background map is visible there.
      if (sh === 0 || s[i + 2] > 127) continue;
      const t = s[i + 1] ? (s[i + 1] - 1) / 254 : 0, light = shadeBase + shadeGain * ((sh - 1) / 254);
      d[i] = (low[0] + (high[0] - low[0]) * t) * light;
      d[i + 1] = (low[1] + (high[1] - low[1]) * t) * light;
      d[i + 2] = (low[2] + (high[2] - low[2]) * t) * light;
      d[i + 3] = 255;
    }
    ctx.putImageData(out, 0, 0);
  }
  // Flooding: blue for the depth, hatching for land behind defences.
  function paintFlood(canvas, src) {
    const ctx = canvas.getContext("2d"), out = ctx.createImageData(256, 256), s = src.data, d = out.data;
    const { lut, isoFill, isoInk } = T;
    // If the probability is shown, the blue colours are left out.
    const minCode = probName() ? 256 : Math.max(1, Math.round(state.minDepth / step)), iso = state.iso;
    for (let p = 0, i = 0; p < 65536; p++, i += 4) {
      const code = s[i];
      if (code >= minCode) {
        const k = code * 3;
        d[i] = lut[k]; d[i + 1] = lut[k + 1]; d[i + 2] = lut[k + 2]; d[i + 3] = 238;
      } else if (iso && code === 0 && s[i + 1] > 0) {
        const ink = (((p & 255) + (p >> 8)) % 4) === 0, c = ink ? isoInk : isoFill;
        d[i] = c[0]; d[i + 1] = c[1]; d[i + 2] = c[2]; d[i + 3] = ink ? 130 : 46;
      }
    }
    ctx.putImageData(out, 0, 0);
  }
  // Inhabitants, only where the flood layer shows something: magenta in new flooding, brown behind
  // defences.
  function paintPop(canvas, src, under) {
    const ctx = canvas.getContext("2d"), out = ctx.createImageData(256, 256), s = src.data, d = out.data;
    if (under) {
      const f = under.data, wet = T.popLut, dry = T.popLutBehind;
      const minCode = Math.max(1, Math.round(state.minDepth / step)), iso = state.iso;
      for (let i = 0; i < s.length; i += 4) {
        if (s[i + 2] === 0) continue;
        const code = f[i], flooded = code >= minCode;
        if (!flooded && !(iso && code === 0 && f[i + 1] > 0)) continue;
        const lut = flooded ? wet : dry, k = popIndex[(s[i] << 8) | s[i + 1]] * 3;
        d[i] = lut[k]; d[i + 1] = lut[k + 1]; d[i + 2] = lut[k + 2]; d[i + 3] = 225;
      }
    }
    ctx.putImageData(out, 0, 0);
  }

  const terrainLayer = new DataLayer("terrain", paintTerrain, { pane: "terrain" }).addTo(map);
  let floodLayer = null, floodName = null;
  const popLayer = new DataLayer("population", paintPop, { pane: "pop", under: () => floodName });
  // Road access: 1 = cut off, 2 = delayed, 3 = cut off only if the defences fail.
  function paintAccess(canvas, src) {
    const ctx = canvas.getContext("2d"), out = ctx.createImageData(256, 256), s = src.data, d = out.data;
    for (let i = 0; i < s.length; i += 4) {
      const col = s[i + 2] ? T.acc[s[i]] : null;
      if (!col) continue;
      d[i] = col[0]; d[i + 1] = col[1]; d[i + 2] = col[2]; d[i + 3] = s[i] === 3 ? 200 : 235;
    }
    ctx.putImageData(out, 0, 0);
  }
  let accLayer = null;
  // Name of the tiles for the current choice. Null if there is no result.
  const accName = () => (state.acc && floodName && /__(closed|barriers_closed|no_dikes)$/.test(floodName) ? `acc_${state.accSvc}__${floodName}` : null);
  function showAccess() {
    const name = accName();
    if (accLayer && accLayer.name === name) return;
    if (accLayer) { map.removeLayer(accLayer); accLayer = null; }
    if (name) accLayer = new DataLayer(name, paintAccess, { pane: "access" }).addTo(map);
  }
  // Probability of flooding in three classes, in per cent.
  const probCuts = U ? U.classes.map((c) => Math.round(c * 100)) : [10, 50, 90];
  const probClass = (pc) => (pc >= probCuts[2] ? 2 : pc >= probCuts[1] ? 1 : 0);
  function paintProb(canvas, src) {
    const ctx = canvas.getContext("2d"), out = ctx.createImageData(256, 256), s = src.data, d = out.data;
    for (let i = 0; i < s.length; i += 4) {
      if (!s[i + 2]) continue;
      const col = T.prob[probClass(s[i])];
      d[i] = col[0]; d[i + 1] = col[1]; d[i + 2] = col[2]; d[i + 3] = 230;
    }
    ctx.putImageData(out, 0, 0);
  }
  // The probability exists only for the variant "closed". The uncertainty of the projection can
  // only be included for the median.
  const probAvailable = () => { const l = layerFor(state); return hasProb && !!l && l.variant === U.variant; };
  const probModeNow = () => (state.probMode === "total" && state.scenario !== "present" && state.q === 0.5 ? "total" : "data");
  const probName = () => (state.prob && probAvailable() ? `prob_${probModeNow()}__${layerFor(state).id}` : null);
  let probLayer = null;
  function showProb() {
    const name = probName();
    if (!(probLayer && probLayer.name === name)) {
      if (probLayer) { map.removeLayer(probLayer); probLayer = null; }
      if (name) probLayer = new DataLayer(name, paintProb, { pane: "prob" }).addTo(map);
    }
    for (const l of [floodLayer, ...stale]) if (l) l.repaint();
  }
  // Show another flood layer. The old one stays visible until the new one is loaded.
  const stale = [];
  function showFlood(layer) {
    if (floodName === layer.id) return;
    floodName = layer.id;
    if (map.hasLayer(popLayer)) popLayer.redraw(); // depends on the flood layer
    if (facilities) facilities.setStyle(facStyle);
    if (barrierMarks) barrierMarks.eachLayer((m) => m.setStyle(barrierStyle()));
    barrierLegend();
    showAccess();
    showProb();
    const next = new DataLayer(layer.id, paintFlood, { pane: "flood" });
    if (floodLayer) stale.push(floodLayer);
    floodLayer = next;
    status("loading");
    const swap = () => {
      if (next !== floodLayer) return;
      while (stale.length) map.removeLayer(stale.pop());
      if (!blocked) status(null);
    };
    // Remove the old layer after 3 seconds at the latest.
    next.once("load", swap);
    setTimeout(swap, 3000);
    next.addTo(map);
  }

  // Borders of the compartments.
  const outlines = L.layerGroup(A.compartments.map((c) => Object.assign(L.polygon(c.outline, {
    pane: "outlines", color: T.outline, weight: 1.25, opacity: 0.8, dashArray: "5 4", fill: false,
  }).bindTooltip(c.label, { sticky: true, direction: "top", offset: [0, -8] }), { compartment: c })));

  // Frames around the 1 m windows. A click zooms in. They disappear when zoomed in.
  const detailBoxes = L.layerGroup((D ? D.windows : []).map((w) => L.polygon(w.outline, {
    pane: "outlines", color: T.outline, weight: 1.5, opacity: 0.9, fillOpacity: 0.06,
  }).bindTooltip(() => t("detailWindow", de(w, "label")), { sticky: true, direction: "top", offset: [0, -8] })
    .on("click", (e) => map.fitBounds(e.target.getBounds()))));
  const showBoxes = () => {
    const on = map.getZoom() <= native;
    if (on && !map.hasLayer(detailBoxes)) detailBoxes.addTo(map);
    else if (!on && map.hasLayer(detailBoxes)) map.removeLayer(detailBoxes);
  };
  map.on("zoomend", showBoxes);
  showBoxes();

  // Dikes: the official line, and around it a band with the width of a dike.
  const dikeWeight = () => (map.getZoom() >= 13 ? 2 : map.getZoom() >= 11 ? 1.75 : 1.25);
  const dikeBandWeight = () => {
    const mPerPx = 40075016.686 * Math.cos(map.getCenter().lat * Math.PI / 180) / (256 * 2 ** map.getZoom());
    const w = (A.dikes.width_m || 0) / mPerPx;
    return w < 3 ? 0 : w; // too narrow to be visible
  };
  let dikeBand = null, dikeLine = null;
  // Without dikes, only a dashed line shows where they were.
  const removed = () => variantOf(state) === "no_dikes";
  function styleDikes() {
    if (dikeBand) dikeBand.setStyle({ weight: removed() ? 0 : dikeBandWeight() });
    if (dikeLine) dikeLine.setStyle({ dashArray: removed() ? "4 5" : null, opacity: removed() ? 0.7 : 0.95 });
    const txt = $("sw-dikes-text");
    txt.dataset.i18n = removed() ? "dikeRemoved" : "dikeLine";
    txt.textContent = t(txt.dataset.i18n);
  }
  // Text that appears when the mouse is on a dike.
  const dikeTip = (p) => [p.name, p.kind,
    Number.isFinite(p.height_m) ? `${t("designHeight")} ${num(p.height_m, 1)} m NHN` : null,
    p.state].filter(Boolean).join(" · ");
  let dikes = null;
  if (A.dikes) {
    $("row-dikes").hidden = false;
    $("sw-dikes").hidden = false;
    fetch(A.dikes.file).then((r) => r.json()).then((gj) => {
      const renderer = L.canvas({ pane: "dikes", tolerance: 4 });
      const tip = (f, l) => l.bindTooltip(() => dikeTip(f.properties), { sticky: true, direction: "top", offset: [0, -8] });
      dikeBand = L.geoJSON(gj, {
        pane: "dikes", renderer, onEachFeature: tip,
        style: () => ({ color: T.dikeBand, weight: dikeBandWeight(), opacity: 0.92, lineCap: "butt", lineJoin: "round" }),
      });
      dikeLine = L.geoJSON(gj, {
        pane: "dikes", renderer, onEachFeature: tip,
        style: () => ({ color: T.dike, weight: dikeWeight(), opacity: 0.95, lineCap: "round" }),
      });
      dikes = L.layerGroup([dikeBand, dikeLine, ...(barrierMarks ? [barrierMarks] : [])]);
      if (state.dikes) dikes.addTo(map);
      styleDikes();
    });
    map.on("zoomend", () => {
      if (dikeBand) dikeBand.setStyle({ weight: removed() ? 0 : dikeBandWeight() });
      if (dikeLine) dikeLine.setStyle({ weight: dikeWeight() });
    });
  }

  // Critical facilities. The colour shows the state in the current layer: flooded,
  // behind defences or dry.
  let facilities = null;
  // Make a name safe for HTML.
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
  // The states exist for all variants except the raw terrain.
  const closedLike = (id) => !!id && /__(closed|barriers_closed|no_dikes)$/.test(id);
  const facState = (p) => {
    if (!closedLike(floodName)) return null;
    const s = p.s[floodName];
    if (!s) return "dry";
    if (s[0] !== null && s[0] > A.facilities.failure_depth_m) return "out";
    return s[2] ? "behind" : "dry";
  };
  const facRadius = () => (map.getZoom() >= 13 ? 6 : map.getZoom() >= 10 ? 4.5 : 3);
  const facStyle = (f) => {
    const st = facState(f.properties), r = facRadius();
    return { radius: st === "out" || st === "behind" ? r : r * 0.7, color: T.facRing, weight: 1, opacity: 0.9,
             fillColor: st === "out" ? T.facOut : st === "behind" ? T.facBehind : T.facDry,
             fillOpacity: st === null ? 0.35 : 0.95 };
  };
  const facTip = (p) => {
    const st = facState(p), s = p.s[floodName] || [];
    const what = st === null ? t("facRaw") : st === "out" ? t("facDepthNow", num(s[0], 2))
      : st === "behind" ? t("facDepthFail", num(s[1] ?? 0, 2)) : t("facDryText");
    return `<b>${t("fac_" + p.c)}</b>${p.n ? " · " + esc(p.n) : ""}<br>${what}`;
  };
  if (hasFac) {
    $("row-fac").hidden = false;
    fetch(A.facilities.file).then((r) => r.json()).then((gj) => {
      const renderer = L.canvas({ pane: "facilities", tolerance: 4 });
      facilities = L.geoJSON(gj, {
        pane: "facilities",
        pointToLayer: (f, ll) => L.circleMarker(ll, Object.assign({ renderer, pane: "facilities" }, facStyle(f))),
        onEachFeature: (f, l) => l.bindTooltip(() => facTip(f.properties), { sticky: true, direction: "top", offset: [0, -8] }),
      });
      if (state.fac) facilities.addTo(map);
    });
    map.on("zoomend", () => { if (facilities) facilities.setStyle(facStyle); });
  }

  // Storm-surge barriers: ring = open, filled dot = shut.
  const shutNow = () => variantOf(state) === "barriers_closed";
  const barrierStyle = () => ({ radius: 5, weight: 2, color: T.dike, opacity: 1,
                                fillColor: shutNow() ? T.dike : T.panel, fillOpacity: 1 });
  const barrierMarks = (A.barriers || []).length ? L.layerGroup(A.barriers.map((b) => {
    const mk = L.circleMarker([b.lat, b.lon], Object.assign({ pane: "dikes" }, barrierStyle()));
    return mk.bindTooltip(() => `<b>${t("barrier")}</b>${b.name ? " · " + esc(b.name) : ""}<br>${shutNow() ? t("barrierShut") : t("barrierOpen")}`,
                          { sticky: true, direction: "top", offset: [0, -8] });
  })) : null;
  // The legend shows the same symbol as the map.
  function barrierLegend() {
    if (!barrierMarks) return;
    $("sw-barrier-dot").classList.toggle("shut", shutNow());
    $("sw-barrier-text").textContent = t(shutNow() ? "barrierLegendShut" : "barrierLegendOpen");
  }
  if (barrierMarks) { $("sw-barrier").hidden = false; barrierLegend(); }
  if (hasShut) {
    $("row-shut").hidden = false;
    $("ctl-shut").addEventListener("change", (e) => set({ shut: e.target.checked }));
  }
  if (hasNoDikes) {
    $("row-intact").hidden = false;
    $("ctl-intact").addEventListener("change", (e) => set({ noDikes: !e.target.checked }));
  }
  $("ctl-locks").addEventListener("change", (e) => set({ variant: e.target.checked ? "closed" : "raw" }));

  // ----------------------------------------------------------------------- panel
  // Create one button of a group in which only one can be active.
  function option(parent, cls, label, tag, checked, disabled, onPick, title) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = cls;
    b.setAttribute("role", "radio");
    b.setAttribute("aria-checked", String(checked));
    b.disabled = disabled;
    if (title) b.title = title;
    b.innerHTML = tag ? `<span>${label}</span><span class="tag">${tag}</span>` : label;
    b.addEventListener("click", onPick);
    parent.appendChild(b);
  }
  // Does a result exist for this choice?
  const has = (patch) => !!layerFor(Object.assign({}, state, patch));
  // Draw the buttons for scenario, year and percentile, and set the switches of the defences.
  function renderControls() {
    const sc = $("ctl-scenario"), yr = $("ctl-year"), qu = $("ctl-quantile");
    for (const el of [sc, yr, qu]) { el.replaceChildren(); el.setAttribute("role", "radiogroup"); }
    const present = state.scenario === "present";
    for (const s of scenarios) {
      const tag = s.id === "present" ? t("tagPresent") : s.id === "ssp585_low" ? t("tagLow") : "";
      option(sc, "opt", de(s, "label"), tag, s.id === state.scenario, false, () => set({ scenario: s.id }), de(s, "detail"));
    }
    for (const y of A.years) {
      option(yr, "", String(y), "", !present && y === state.year, present || !has({ year: y }), () => set({ year: y }));
    }
    for (const q of A.quantiles) {
      const n = Math.round(q * 100);
      option(qu, "", t("qth", n), "", !present && q === state.q, present || !has({ q }), () => set({ q }),
             n === 50 ? t("median") : n < 50 ? t("qLow") : t("qHigh"));
    }
    // Without dikes, the switches for locks and barriers have no effect.
    $("ctl-intact").checked = !state.noDikes;
    $("row-intact").title = t("intactTip");
    $("ctl-locks").checked = state.variant === "closed";
    $("ctl-locks").disabled = state.noDikes
      || (state.variant === "closed" && !has({ variant: "raw" }) && !has({ variant: "raw", q: 0.5 }));
    $("row-locks").title = t("locksTip");
    $("ctl-shut").checked = state.shut;
    $("ctl-shut").disabled = state.noDikes || state.variant !== "closed";
    $("row-shut").title = t("shutTip");
    styleDikes();
    renderProbControls();
  }
  // Switch, options and legend of the probability.
  function renderProbControls() {
    if (!hasProb) return;
    const ok = probAvailable(), on = !!probName();
    $("ctl-prob").checked = state.prob;
    $("ctl-prob").disabled = !ok;
    $("row-prob").title = ok ? t("probTip") : t("probOnlyClosed");
    const el = $("ctl-prob-mode");
    el.replaceChildren();
    el.setAttribute("role", "radiogroup");
    el.hidden = !on;
    const median = state.scenario !== "present" && state.q === 0.5, now = probModeNow();
    option(el, "", t("probData"), "", now === "data", false, () => { state.probMode = "data"; probChanged(); }, t("probDataTip"));
    option(el, "", t("probTotal"), "", now === "total", !median, () => { state.probMode = "total"; probChanged(); }, t("probTotalTip"));
    $("legend-depth").hidden = on;
    $("legend-prob").hidden = !on;
    const pct = (v) => `${v}\u202f%`, [c1, c2, c3] = probCuts;
    $("legend-prob-1").textContent = `${pct(c1)}–${pct(c2)}: ${t("probPossible")}`;
    $("legend-prob-2").textContent = `${pct(c2)}–${pct(c3)}: ${t("probLikely")}`;
    $("legend-prob-3").textContent = `≥ ${pct(c3)}: ${t("probHigh")}`;
    fitPanel();
  }
  function probChanged() {
    renderProbControls();
    showProb();
    writeHash();
  }

  // Write the current choice into the address of the page, so it can be shared as a link.
  function writeHash() {
    const c = map.getCenter(), l = layerFor(state);
    const h = new URLSearchParams();
    if (l) h.set("layer", l.id);
    if (state.minDepth) h.set("min", state.minDepth.toFixed(2));
    if (state.pop) h.set("pop", "1");
    if (state.fac) h.set("fac", "1");
    if (state.acc) h.set("acc", state.accSvc);
    if (state.prob) h.set("prob", state.probMode);
    h.set("lang", lang);
    h.set("map", `${map.getZoom()}/${c.lat.toFixed(4)}/${c.lng.toFixed(4)}`);
    history.replaceState(null, "", "#" + h.toString().replace(/%2F/g, "/"));
  }

  // Change the choice. If there is no result for it, the closest year or percentile is used.
  function set(patch) {
    Object.assign(state, patch);
    if (!layerFor(state) && state.variant === "raw" && !state.noDikes) state.q = 0.5;
    if (!layerFor(state)) {
      search: for (const y of [state.year, ...A.years]) for (const q of [state.q, 0.5, ...A.quantiles]) {
        if (layerFor(Object.assign({}, state, { year: y, q }))) { Object.assign(state, { year: y, q }); break search; }
      }
    }
    renderControls();
    const l = layerFor(state);
    if (l) showFlood(l); else status("noResult");
    writeHash();
  }

  // Explanation of the scenarios behind the (i).
  const infoBtn = $("scenario-info-btn"), infoBox = $("scenario-info");
  const renderInfo = () => $("scenario-info-list").replaceChildren(...scenarios.flatMap((s) => {
    const dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = de(s, "label");
    dd.textContent = de(s, "detail");
    return [dt, dd];
  }));
  const showInfo = (open) => { infoBox.hidden = !open; infoBtn.setAttribute("aria-expanded", String(open)); };
  infoBtn.addEventListener("click", (e) => { e.preventDefault(); showInfo(infoBox.hidden); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") showInfo(false); });
  document.addEventListener("click", (e) => {
    if (!infoBox.hidden && !infoBox.contains(e.target) && e.target !== infoBtn) showInfo(false);
  });

  // Slider for the minimum depth.
  const depthInput = $("ctl-depth"), depthOut = $("out-depth");
  depthInput.value = state.minDepth;
  const showDepth = () => { depthOut.textContent = `${num(state.minDepth, 2)} m`; };
  depthInput.addEventListener("input", () => {
    state.minDepth = parseFloat(depthInput.value);
    showDepth();
    for (const l of [floodLayer, ...stale, popLayer]) if (l) l.repaint();
    renderTicks();
    writeHash();
  });
  // Connect a switch in the panel with a function.
  const toggle = (id, key, apply) => {
    const el = $(id);
    el.checked = state[key];
    el.addEventListener("change", () => { state[key] = el.checked; apply(el.checked); });
  };
  toggle("ctl-iso", "iso", () => { for (const l of [floodLayer, ...stale, popLayer]) if (l) l.repaint(); renderPopLegend(); });
  if (hasPop) $("row-pop").hidden = false;
  if (state.pop) popLayer.addTo(map);
  toggle("ctl-pop", "pop", (on) => {
    if (on) popLayer.addTo(map); else map.removeLayer(popLayer);
    renderPopLegend();
    refreshAttribution();
    writeHash();
  });
  // Road access: switch, choice of the service and legend.
  function renderAccControls() {
    if (!hasAcc) return;
    const el = $("ctl-acc-svc");
    el.replaceChildren();
    el.setAttribute("role", "radiogroup");
    el.hidden = !state.acc;
    for (const s of A.access.services) {
      option(el, "", t(`acc_${s}`), "", s === state.accSvc, false, () => {
        state.accSvc = s;
        renderAccControls();
        showAccess();
        renderAccLegend();
        writeHash();
      });
    }
  }
  function renderAccLegend() {
    $("legend-acc").hidden = !state.acc;
    if (!hasAcc) return;
    $("legend-acc-title").textContent = t("accTitle", state.accSvc);
    $("legend-acc-off").textContent = t("accOff");
    $("legend-acc-late").textContent = t("accLate", A.access.delay_min);
    $("legend-acc-fail").textContent = t("accFail");
    fitPanel();
  }
  if (hasAcc) $("row-acc").hidden = false;
  toggle("ctl-acc", "acc", () => {
    renderAccControls();
    showAccess();
    renderAccLegend();
    refreshAttribution();
    writeHash();
  });
  // Probability: switch and explanation behind the (i).
  if (hasProb) {
    $("row-prob").hidden = false;
    toggle("ctl-prob", "prob", () => probChanged());
  }
  const probInfoBtn = $("prob-info-btn"), probInfoBox = $("prob-info");
  const renderProbInfo = () => {
    if (!U) return;
    const [a, b] = U.sigma_data_m.map((v) => num(v, 2)), [r0, r1] = (U.idw_loo_rmse_m || [0, 0]).map((v) => num(v, 2));
    $("prob-info-list").replaceChildren(...t("probInfoList", num(U.dem_sigma_m, 2), r0, r1, a, b).flatMap(([k, v]) => {
      const dt = document.createElement("dt"), dd = document.createElement("dd");
      dt.textContent = k;
      dd.textContent = v;
      return [dt, dd];
    }));
  };
  const showProbInfo = (open) => { probInfoBox.hidden = !open; probInfoBtn.setAttribute("aria-expanded", String(open)); };
  probInfoBtn.addEventListener("click", (e) => { e.preventDefault(); showProbInfo(probInfoBox.hidden); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") showProbInfo(false); });
  document.addEventListener("click", (e) => {
    if (!probInfoBox.hidden && !probInfoBox.contains(e.target) && e.target !== probInfoBtn) showProbInfo(false);
  });
  $("legend-fac").hidden = !state.fac;
  toggle("ctl-fac", "fac", (on) => {
    if (facilities) { if (on) facilities.addTo(map); else map.removeLayer(facilities); }
    $("legend-fac").hidden = !on;
    fitPanel();
    refreshAttribution();
    writeHash();
  });
  toggle("ctl-terrain", "terrain", (on) => on ? terrainLayer.addTo(map) : map.removeLayer(terrainLayer));
  toggle("ctl-labels", "labels", (on) => on ? labelTiles.addTo(map) : map.removeLayer(labelTiles));
  toggle("ctl-outlines", "outlines", (on) => on ? outlines.addTo(map) : map.removeLayer(outlines));
  toggle("ctl-dikes", "dikes", (on) => { if (dikes) on ? dikes.addTo(map) : map.removeLayer(dikes); });

  // Open and close the panel. On a phone it is closed at the start.
  const panel = $("panel"), panelToggle = $("panel-toggle");
  const setPanel = (open) => {
    panel.classList.toggle("collapsed", !open);
    document.body.classList.toggle("panel-collapsed", !open);
    panelToggle.setAttribute("aria-expanded", String(open));
  };
  panelToggle.addEventListener("click", () => setPanel(panel.classList.contains("collapsed")));
  $("panel-close").addEventListener("click", () => { setPanel(false); panelToggle.focus(); });
  if (innerWidth <= 640) setPanel(false);

  // ----------------------------------------------------------------------- legend
  const gradient = (ramp) => `linear-gradient(90deg, ${ramp.map((c, i, a) => `rgb(${c}) ${(100 * i / (a.length - 1)).toFixed(1)}%`).join(", ")})`;
  const paintRamps = () => {
    $("legend-ramp").style.background = gradient(T.ramp);
    $("legend-pop-ramp").style.background = gradient(T.popRamp);
    $("legend-pop-ramp-behind").style.background = gradient(T.popRampBehind);
  };
  paintRamps();
  // Depth classes in the legend.
  const DC = A.depth_classes || null;
  const depthClass = (d) => {
    if (!DC) return "";
    const k = DC.breaks_m.filter((b) => d >= b).length;
    return ((lang === "de" && DC.labels_de) || DC.labels)[k];
  };
  function renderTicks() {
    const ticks = [[0, "0"]];
    const bounds = DC ? DC.breaks_m : [0.5, 1, 1.5];
    // Only the last number gets the unit.
    bounds.forEach((b, k) => ticks.push([b, (Number.isInteger(b) ? String(b) : num(b, 1)) + (k === bounds.length - 1 ? " m" : ""), "cls"]));
    if (state.minDepth > 0) ticks.push([state.minDepth, ""]);
    drawTicks($("legend-ticks"), ticks, rampPos);
  }
  // The panel must not cover the legend.
  const fitPanel = () => document.documentElement.style.setProperty("--legend-h", `${$("legend").offsetHeight}px`);
  addEventListener("resize", fitPanel);
  function renderPopLegend() {
    $("legend-pop").hidden = !state.pop;
    $("legend-pop-behind").hidden = !state.iso;
    drawTicks($("legend-pop-ticks"), [[1, "1"], [10, "10"], [100, "100"], [POP_TOP, `${POP_TOP}+`]], popPos);
    fitPanel();
  }
  // Draw the numbers below a colour scale. `pos` turns a value into a position from 0 to 1.
  function drawTicks(svg, ticks, pos) {
    const width = 220, NS = "http://www.w3.org/2000/svg";
    svg.replaceChildren();
    for (const [dep, label, kind] of ticks) {
      const x = pos(dep) * width, thr = label === "";
      if (kind === "cls") { // border between two depth classes
        const gap = document.createElementNS(NS, "line");
        Object.entries({ x1: x, x2: x, y1: -10, y2: 0, class: "cls", "stroke-width": 2 }).forEach(([k, v]) => gap.setAttribute(k, v));
        svg.appendChild(gap);
      }
      const line = document.createElementNS(NS, "line");
      Object.entries({ x1: x, x2: x, y1: thr ? -12 : 0, y2: thr ? 4 : 3, class: thr ? "thr" : "", "stroke-width": thr ? 2 : 1 })
        .forEach(([k, v]) => line.setAttribute(k, v));
      svg.appendChild(line);
      if (!label) continue;
      const t = document.createElementNS(NS, "text");
      Object.entries({ x, y: 14, "text-anchor": x < 8 ? "start" : x > width - 30 ? "end" : "middle" }).forEach(([k, v]) => t.setAttribute(k, v));
      t.textContent = label;
      svg.appendChild(t);
    }
  }

  // ----------------------------------------------------------------------- box at the mouse
  // Shows depth, height and the other values at the position of the mouse. All values are read
  // from the pixels of the tiles.
  const [elo, ehi] = A.elev_range_m;
  map.on("mousemove", (e) => {
    const z = Math.max(A.zoom.min, Math.min(nativeMax, Math.round(map.getZoom())));
    const p = map.project(e.latlng, z), tx = Math.floor(p.x / 256), ty = Math.floor(p.y / 256);
    const i = (Math.floor(p.y - ty * 256) * 256 + Math.floor(p.x - tx * 256)) * 4;
    const b = ready.get(`terrain/${z}/${tx}/${ty}`), f = floodName ? ready.get(`${floodName}/${z}/${tx}/${ty}`) : null;
    if (!b || b.data[i] === 0) { readoutEl.hidden = true; return; }
    const g = b.data[i + 1];
    const ground = g <= 1 ? `≤ ${num(elo, 0)} m` : g >= 255 ? `≥ ${num(ehi, 0)} m` : `${num(elo + (g - 1) / 254 * (ehi - elo), 1)} m`;
    const code = f ? f.data[i] : 0, iso = f ? f.data[i + 1] : 0;
    let html;
    if (code > 0) {
      const dep = code >= 255 ? `≥ ${num(255 * step, 1)} m` : `${num(code * step, 2)} m`;
      const cls = depthClass(code * step);
      html = `<div class="st">${t("newFlooding")}${cls ? ` · ${cls}` : ""}</div><div>${t("depth")} <b>${dep}</b> · ${t("ground")} ${ground} NHN</div>`;
    } else if (iso > 0) html = `<div class="st">${t("isoLong")}</div><div>${t("ground")} ${ground} NHN</div>`;
    else if (b.data[i + 2] > 127) html = `<div class="st">${t("waterToday")}</div><div>${t("atTodaysLevel")}</div>`;
    else html = `<div class="st">${t("aboveWater")}</div><div>${t("ground")} ${ground} NHN</div>`;
    // Inhabitants, only where the map shows them.
    const pp = state.pop ? ready.get(`population/${z}/${tx}/${ty}`) : null;
    const affected = code >= Math.max(1, Math.round(state.minDepth / step)) || (state.iso && code === 0 && iso > 0);
    if (pp && pp.data[i + 2] > 0 && affected) {
      const v = ((pp.data[i] << 8) | pp.data[i + 1]) / 10;
      html += `<div>${t("inhabitants", v >= 10 ? num(Math.round(v), 0) : num(v, 1))}</div>`;
    }
    const pn = probName(), pt = pn ? ready.get(`${pn}/${z}/${tx}/${ty}`) : null;
    if (pt && pt.data[i + 2] > 0) {
      const pc = pt.data[i], k = probClass(pc);
      html += `<div>${t("probReadout", pc >= 100 ? "> 99\u202f%" : `${pc}\u202f%`)} · ${t(["probPossible", "probLikely", "probHigh"][k])}</div>`;
    }
    const an = accName(), ac = an ? ready.get(`${an}/${z}/${tx}/${ty}`) : null;
    if (ac && ac.data[i + 2] > 0) {
      const c = ac.data[i];
      html += `<div>${c === 1 ? t("accOff") : c === 2 ? t("accLate", A.access.delay_min) : t("accFail")}</div>`;
    }
    readoutEl.innerHTML = html;
    readoutEl.hidden = false;
    const flip = e.containerPoint.x > innerWidth - 240;
    readoutEl.style.left = (flip ? e.containerPoint.x - readoutEl.offsetWidth - 14 : e.containerPoint.x + 14) + "px";
    readoutEl.style.top = Math.max(8, e.containerPoint.y - 42) + "px";
  });
  map.on("mouseout", () => { readoutEl.hidden = true; });
  map.on("moveend", writeHash);

  // ----------------------------------------------------------------------- change of colours
  // Called when the computer switches between light and dark mode.
  function retheme() {
    readTheme();
    terrainLayer.repaint();
    for (const l of [floodLayer, ...stale, popLayer, accLayer, probLayer]) if (l) l.repaint();
    outlines.eachLayer((p) => p.setStyle({ color: T.outline }));
    detailBoxes.eachLayer((p) => p.setStyle({ color: T.outline }));
    if (dikeBand) dikeBand.setStyle({ color: T.dikeBand });
    if (facilities) facilities.setStyle(facStyle);
    if (barrierMarks) barrierMarks.eachLayer((m) => m.setStyle(barrierStyle()));
    if (dikeLine) dikeLine.setStyle({ color: T.dike });
    rebuildBackground();
    paintRamps();
  }
  darkQuery.addEventListener("change", retheme);
  new MutationObserver(retheme).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });

  // ----------------------------------------------------------------------- change of language
  // Replaces all texts. The map and the choice stay as they are.
  function applyLang(next) {
    const changed = next !== lang;
    lang = next;
    if (changed && PM) rebuildBackground(); // place names in the new language
    store("atlas-lang", lang);
    document.documentElement.lang = lang;
    document.title = `${t("title")} · ${de(A, "label")}`;
    for (const el of document.querySelectorAll("[data-i18n]")) el.textContent = t(el.dataset.i18n);
    for (const el of document.querySelectorAll("[data-i18n-aria]")) el.setAttribute("aria-label", t(el.dataset.i18nAria));
    for (const el of document.querySelectorAll("[data-i18n-title]")) el.title = t(el.dataset.i18nTitle);
    barrierLegend();
    for (const b of document.querySelectorAll("#ctl-lang button")) b.setAttribute("aria-checked", String(b.dataset.lang === lang));
    $("brand-sub").textContent = de(A, "label");
    if (zoomControl) map.removeControl(zoomControl);
    zoomControl = L.control.zoom({ position: "topright", zoomInTitle: t("zoomIn"), zoomOutTitle: t("zoomOut") }).addTo(map);
    refreshAttribution();
    outlines.eachLayer((p) => p.setTooltipContent(de(p.compartment, "label")));
    renderInfo();
    renderProbInfo();
    renderControls();
    showDepth();
    renderTicks();
    renderPopLegend();
    renderAccControls();
    renderAccLegend();
    if (statusKey) status(statusKey);
    readoutEl.hidden = true;
  }
  for (const b of document.querySelectorAll("#ctl-lang button")) {
    b.addEventListener("click", () => { if (b.dataset.lang !== lang) { applyLang(b.dataset.lang); writeHash(); } });
  }
  // Start the page.
  applyLang(lang);
  set({});
  if (hash.has("sources")) openSources(); // a link with #sources opens the window
})();
