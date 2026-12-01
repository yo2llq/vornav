"use strict";
const $ = (id) => document.getElementById(id);
const NM = 1852;

function el(tag, attrs, text) {
  const e = document.createElementNS(tag === "svg" || svgTags.has(tag) ? "http://www.w3.org/2000/svg" : "http://www.w3.org/1999/xhtml", tag);
  for (const k in attrs || {}) e.setAttribute(k, attrs[k]);
  if (text !== undefined) e.textContent = text;
  return e;
}
const svgTags = new Set(["g", "line", "circle", "ellipse", "polygon", "polyline", "text", "path", "rect"]);

const f = (v, d = 1, u = "") => (v === null || v === undefined || Number.isNaN(v) ? "—" : v.toFixed(d) + u);
function dur(s) {
  if (s === null || s === undefined) return "—";
  s = Math.round(s);
  if (s < 90) return s + " s";
  if (s < 5400) return Math.round(s / 60) + " min";
  return (s / 3600).toFixed(1) + " h";
}
function dm(v, pos, neg, deg) {
  if (v === null || v === undefined) return "—";
  const h = v >= 0 ? pos : neg, a = Math.abs(v), d = Math.floor(a), m = (a - d) * 60;
  return `${h} ${String(d).padStart(deg, "0")}° ${m.toFixed(3).padStart(6, "0")}′`;
}
function dl(node, rows) {
  node.replaceChildren();
  for (const [k, v, cls] of rows) {
    node.append(el("dt", {}, k));
    const dd = el("dd", cls ? { class: cls } : {}, v);
    node.append(dd);
  }
}
function pill(node, level, text) {
  node.className = node.className.split(" ").filter((c) => !["ok", "warn", "err"].includes(c)).join(" ") + " " + level;
  node.textContent = text;
}

function render(s) {
  pill($("overall"), s.overall, { ok: "All systems OK", warn: "Attention", err: "FAULT" }[s.overall]);
  $("clock").textContent = new Date(s.t * 1000).toISOString().replace("T", " ").slice(0, 19) + " UTC";
  const ts = s.time;
  pill($("clocksrc"), ts ? (ts.trusted ? "ok" : "warn") : "warn",
    ts ? (ts.trusted ? "clock: " + ts.source : "clock: unverified") : "clock: ?");

  // alerts
  const al = s.health.filter((h) => h.level !== "ok");
  $("alerts").classList.toggle("hidden", al.length === 0);
  $("alertlist").replaceChildren(...al.map((h) => el("li", { class: h.level }, `${h.what}: ${h.text}`)));

  // position
  const fx = s.fix;
  const ok = fx && fx.status !== "none" && s.fix_age_s < 5;
  pill($("fixstatus"), ok ? (fx.status === "ok" ? "ok" : "warn") : "err", ok ? fx.status : "no fix");
  $("pos").textContent = ok ? `${dm(fx.lat, "N", "S", 2)}\n${dm(fx.lon, "E", "W", 3)}` : "no position";
  dl($("posdetail"), ok ? [
    ["Accuracy (1σ)", `${f(fx.sigma_major_m / NM, 1)} × ${f(fx.sigma_minor_m / NM, 1)} NM`],
    ["HDOP sent", f(fx.hdop, 1)],
    ["Stations used", String(fx.n_used)],
    ["Consistency χ² / dof", `${f(fx.chi2, 1)} / ${fx.dof}`],
    ["Age of data", f(fx.meas_age_s, 1, " s")],
    ["Ground speed / track", fx.gs_kt != null ? `${f(fx.gs_kt, 0)} kt / ${f(fx.trk_deg, 0)}°` : "not estimated"],
    ["Note", fx.reason || "—"],
  ] : [["Reason", fx ? fx.reason || "—" : "waiting for data"]]);

  plan(s, ok ? fx : null);
  stations(s, ok ? fx : null);

  // NMEA
  const nm = s.nmea;
  if (nm) {
    const susp = nm.state === "suspended";
    pill($("nmeastate"), susp ? "warn" : !nm.tx_ok ? "err" : nm.state === "valid" ? "ok" : "warn",
      susp ? "suspended" : nm.tx_ok ? nm.state : "no link");
    dl($("nmeadetail"), [["Format", nm.format === "aviation" ? "Garmin Aviation" : (nm.format || "").toUpperCase()],
      ["Port", `${nm.port} @ ${nm.baud}`], ["Rate", f(nm.rate_hz, 1, " Hz")],
      ["Transmitting", susp ? "no (clock not verified)" : nm.tx_ok ? "yes" : "NO", susp ? "warn" : nm.tx_ok ? "" : "err"],
      ["Time trusted", nm.time_trusted ? "yes" : "no"], ["Message", nm.error || "—"]]);
    $("nmealines").textContent = nm.last_sentences.join("\n");
  } else { $("nmeastate").textContent = ""; dl($("nmeadetail"), [["Status", "no data"]]); $("nmealines").textContent = ""; }

  // time
  if (ts) {
    dl($("timedetail"), [
      ["Trusted", ts.trusted ? "yes" : "no", ts.trusted ? "" : "warn"], ["Verified by", ts.source],
      ["Verified", ts.verified_age_s != null ? dur(ts.verified_age_s) + " ago" : "never"],
      ["G3X time", ts.g3x_ok ? `valid (Δ ${f(ts.g3x_offset_s, 2, " s")})` : "not available"],
      ["RTC (DS3231)", !ts.rtc_present ? "not present" : ts.rtc_ok ? `valid (Δ ${f(ts.rtc_offset_s, 0, " s")})` : "invalid / not set"],
      ["RTC last written", ts.last_rtc_write_utc ? dur(s.t - ts.last_rtc_write_utc) + " ago" : "—"],
      ["Software clock drift", ts.drift_ppm != null ? f(ts.drift_ppm, 1, " ppm") : "—"],
      ["Clock steps", String(ts.steps)], ["Note", ts.note || "—"]]);
  } else dl($("timedetail"), [["Status", "timekeeper not running"]]);

  // G3X
  const ax = s.aux;
  const sol = s.modules.find((m) => m.name === "solver");
  const delta = sol && sol.info ? sol.info.gps_delta_m : null;
  if (ax) {
    dl($("auxdetail"), [["GPS valid", ax.gps_valid ? "yes" : "no"],
      ["Position", ax.gps_valid ? `${f(ax.lat, 4)}, ${f(ax.lon, 4)}` : "—"], ["Altitude", f(ax.alt_m, 0, " m")],
      ["VOR − GPS", delta != null ? f(delta / NM, 2, " NM") : "—"],
      ["Sentences ok / bad", `${ax.sentences_ok} / ${ax.sentences_bad}`]]);
  } else dl($("auxdetail"), [["Status", "G3X input disabled or silent"]]);

  // SDR
  const sdr = $("sdr"); sdr.replaceChildren();
  const d = el("dl", {}); sdr.append(d);
  const rows = [];
  for (const c of s.dongles) {
    rows.push([c.dongle, `${c.state}${c.error ? " — " + c.error : ""}`, c.state === "error" ? "err" : ""]);
    rows.push(["  centre / gain", `${f(c.center_hz / 1e6, 3, " MHz")} / ${f(c.gain_db, 1, " dB")}`]);
    rows.push(["  level / clipping", `${f(c.level_dbfs, 0, " dBFS")} / ${f(c.clip_frac * 100, 1, " %")}`, c.clip_frac > 0.01 ? "warn" : ""]);
  }
  if (!rows.length) rows.push(["Status", "no capture status"]);
  dl(d, rows);
  $("plan2").textContent = s.plan ? `Tuner: ${s.plan.mode} — ${s.plan.windows.length} window(s)${s.plan.note ? " — " + s.plan.note : ""}` : "";

  // system
  const v = s.system || {};
  dl($("sysdetail"), [["Host", v.hostname || "—"], ["CPU temperature", f(v.cpu_temp_c, 0, " °C"), v.cpu_temp_c > 80 ? "warn" : ""],
    ["Load (1/5/15 min)", v.load ? v.load.map((x) => x.toFixed(2)).join(" / ") + ` (${v.cpus} cores)` : "—"],
    ["Memory used", f(v.mem_used_pct, 0, " %")], ["Root filesystem", v.rootfs || "—"],
    ["Power / throttling", v.throttled === undefined ? "n/a" : (v.throttled & 0x5 ? "PROBLEM (0x" + v.throttled.toString(16) + ")" : "ok"), v.throttled & 0x5 ? "err" : ""],
    ["Uptime", dur(v.uptime_s)]]);

  modules(s);
  decl(s);
  const nd = s.navdata || {};
  $("foot").textContent = "Supplemental navigation aid — not approved for primary navigation." +
    (nd.source ? ` Navigation data: ${nd.source}${nd.license ? " — " + nd.license : ""}${nd.declination_sources ? "; station declinations: " + nd.declination_sources : ""}${nd.built_utc ? ", built " + nd.built_utc.slice(0, 10) : ""}.` : "");
}

function stations(s, fx) {
  const tb = $("stations").tBodies[0]; tb.replaceChildren();
  const used = new Map();
  if (fx) for (const st of fx.stations) used.set(st.freq_khz, st);
  const idents = new Map();
  if (s.set) for (const it of s.set.items) idents.set(it.freq_khz, it);
  for (const r of s.radials) {
    const u = used.get(r.freq_khz), it = idents.get(r.freq_khz);
    const tr = el("tr");
    const cells = [
      (r.freq_khz / 1000).toFixed(2), u ? u.ident : it && it.ident ? it.ident : it ? it.candidates.map((c) => c.ident).join("/") : "—",
      f(r.bearing_mag_deg, 1, "°"), u ? f(u.radial_true_deg, 1, "°") : "—", u ? f(u.resid_deg, 2, "°") : "—",
      u ? f(u.dist_nm, 0, " NM") : "—", f(r.sigma_deg, 2, "°"), f(r.snr_db, 0, " dB"), f(r.age_s, 0, " s"),
      !it ? "—" : it.ident_ok === true ? "confirmed" : it.ident_ok === false ? "MISMATCH" : "not heard",
    ];
    cells.forEach((c) => tr.append(el("td", {}, c)));
    if (!u && fx) tr.style.opacity = ".6";
    tb.append(tr);
  }
  $("stcount").textContent = `${s.radials.length} tracked` + (fx ? `, ${fx.n_used} in the fix` : "");
  $("rejects").textContent = s.rejects.length ? "Not usable: " + s.rejects.map((x) => `${(x.freq_khz / 1000).toFixed(2)} (${x.reason})`).join(", ") : "";
}

function decl(s) {
  const tb = $("decl").tBodies[0]; tb.replaceChildren();
  const d = s.decl;
  $("declnote").textContent = d ? `${d.samples} samples${d.note ? " — " + d.note : ""}` : "no data (needs the G3X GPS on the aux input)";
  if (!d) return;
  for (const e of d.items) {
    const diff = e.db_var_deg == null ? null : e.est_var_deg - e.db_var_deg;
    const tr = el("tr");
    [e.ident, (e.freq_khz / 1000).toFixed(2),
     e.db_var_deg == null ? "—" : `${f(e.db_var_deg, 1, "°")} (${e.db_var_source || "?"})`,
     f(e.est_var_deg, 1, "°"), diff == null ? "—" : (diff >= 0 ? "+" : "") + f(diff, 1, "°"),
     f(e.spread_deg, 2, "°"), String(e.n), f(e.mean_dist_nm, 0, " NM")].forEach((c) => tr.append(el("td", {}, c)));
    if (diff != null && Math.abs(diff) >= 1 && e.n >= 30) tr.style.color = "var(--warn)";
    tb.append(tr);
  }
}

function modules(s) {
  const tb = $("modules").tBodies[0]; tb.replaceChildren();
  for (const m of s.modules) {
    const tr = el("tr");
    const lvl = m.state === "ok" ? "ok" : m.state === "missing" ? (m.critical ? "warn" : "") : m.state === "degraded" ? "warn" : "err";
    const info = m.info ? Object.entries(m.info).filter(([k, v]) => typeof v !== "object").slice(0, 5).map(([k, v]) => `${k}=${typeof v === "number" ? +v.toFixed(2) : v}`).join("  ") : "";
    tr.append(el("td", {}, m.name), el("td", { class: lvl ? "pill small " + lvl : "" }, m.state), el("td", {}, m.age_s == null ? "—" : f(m.age_s, 0, " s")),
      el("td", {}, dur(m.uptime_s)), el("td", { style: "text-align:left;color:var(--muted)" }, info));
    tb.append(tr);
  }
}

function plan(s, fx) {
  const svg = $("plan"); svg.replaceChildren();
  if (!fx) { svg.append(el("text", { x: 200, y: 150, "text-anchor": "middle" }, "no position")); return; }
  const lat0 = fx.lat, lon0 = fx.lon, kx = Math.cos(lat0 * Math.PI / 180);
  const xy = (la, lo) => [(lo - lon0) * 60 * kx, (la - lat0) * 60]; // NM east, north
  const pts = fx.stations.map((st) => xy(st.lat, st.lon));
  const aux = s.aux && s.aux.gps_valid ? xy(s.aux.lat, s.aux.lon) : null;
  if (aux) pts.push(aux);
  let r = Math.max(10, ...pts.map((p) => Math.hypot(p[0], p[1]))) * 1.15;
  const sc = 135 / r, cx = 200, cy = 150, P = (p) => [cx + p[0] * sc, cy - p[1] * sc];
  for (const k of [0.5, 1]) svg.append(el("circle", { cx, cy, r: 135 * k, fill: "none", stroke: "currentColor", opacity: ".12" }));
  svg.append(el("text", { x: cx + 137, y: cy - 2, "text-anchor": "end", opacity: ".6" }, `${r.toFixed(0)} NM`));
  const trail = s.track.map((t) => P(xy(t[1], t[2]))).map((p) => p.join(",")).join(" ");
  if (s.track.length > 1) svg.append(el("polyline", { class: "trail", points: trail }));
  fx.stations.forEach((st, i) => {
    const sp = P(pts[i]), bad = Math.abs(st.resid_deg) * Math.PI / 180 * st.dist_nm * NM > 3 * fx.sigma_major_m && fx.dof > 0;
    svg.append(el("line", { class: "ray" + (bad ? " bad" : ""), x1: sp[0], y1: sp[1], x2: cx, y2: cy }));
    svg.append(el("polygon", { class: "st", points: `${sp[0]},${sp[1] - 6} ${sp[0] - 5},${sp[1] + 4} ${sp[0] + 5},${sp[1] + 4}` }));
    svg.append(el("text", { x: sp[0] + 8, y: sp[1] + 3 }, st.ident));
  });
  const maj = Math.max(3, fx.sigma_major_m / NM * sc), min = Math.max(3, fx.sigma_minor_m / NM * sc);
  svg.append(el("ellipse", { class: "ell", cx, cy, rx: min, ry: maj, transform: `rotate(${fx.ellipse_az_deg} ${cx} ${cy})` }));
  svg.append(el("circle", { class: "fix", cx, cy, r: 3 }));
  if (aux) { const g = P(aux); svg.append(el("polygon", { class: "gps", points: `${g[0]},${g[1] - 6} ${g[0] + 6},${g[1]} ${g[0]},${g[1] + 6} ${g[0] - 6},${g[1]}` })); }
}

async function spectrum() {
  try {
    const r = await fetch("/api/spectrum", { cache: "no-store" });
    const j = await r.json(), k = Object.keys(j)[0], svg = $("spec");
    svg.replaceChildren();
    if (!k) return;
    const b = j[k].bins_db; if (!b.length) return;
    const lo = Math.min(...b), hi = Math.max(...b, lo + 10);
    const pts = b.map((v, i) => `${(i / (b.length - 1) * 400).toFixed(1)},${(68 - (v - lo) / (hi - lo) * 64).toFixed(1)}`).join(" ");
    svg.append(el("polyline", { points: pts }));
  } catch (e) { /* optional */ }
}

let es, lastRx = 0;
function connect() {
  es = new EventSource("/api/stream");
  es.onmessage = (ev) => { lastRx = Date.now(); try { render(JSON.parse(ev.data)); } catch (e) { console.error(e); } };
  es.onerror = () => { pill($("overall"), "err", "dashboard disconnected"); };
}
connect();
setInterval(spectrum, 2000);
setInterval(() => { if (Date.now() - lastRx > 8000) { es.close(); connect(); } }, 4000);
