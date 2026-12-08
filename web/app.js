/* wayout front end: one question, one number.
 *
 * The page never computes an exit cost itself. Everything it displays comes
 * from /api/exit, so the number on screen is always the number the module and
 * the tests agree on. The only maths here is formatting.
 */

const $ = (id) => document.getElementById(id);

// Served standalone at / (api at /api) and under a prefix at /wayout/ (api at
// /wayout/api), so the base is taken from the page path rather than hardcoded.
const API = (location.pathname.endsWith("/") ? location.pathname : location.pathname + "/") + "api";

const state = {
  address: null,
  report: null,
  amount: 500,
  loading: false,
  pendingAmount: null,
};

/* ------------------------------------------------------------------ format */

const money = (value) => {
  if (value === null || value === undefined || !isFinite(value)) return "—";
  const abs = Math.abs(value);
  if (abs >= 1e9) return "$" + (value / 1e9).toFixed(2) + "b";
  if (abs >= 1e6) return "$" + (value / 1e6).toFixed(abs >= 1e7 ? 1 : 2) + "m";
  if (abs >= 1e4) return "$" + Math.round(value / 1e3) + "k";
  if (abs >= 100) return "$" + Math.round(value).toLocaleString("en-US");
  if (abs >= 10) {
    return "$" + (Number.isInteger(value) ? value.toFixed(0) : value.toFixed(2));
  }
  if (abs >= 1) return "$" + value.toFixed(2);
  if (abs >= 0.01) return "$" + value.toFixed(3);
  if (abs === 0) return "$0";
  return "$" + value.toPrecision(3);
};

const pct = (fraction, digits = 1) => (fraction * 100).toFixed(digits) + "%";

const price = (value) => {
  if (value === null || value === undefined || !isFinite(value)) return "no price";
  if (value >= 1) return "$" + value.toLocaleString("en-US", { maximumFractionDigits: 2 });
  if (value >= 0.001) return "$" + value.toPrecision(3);
  return "$" + value.toPrecision(3);
};

const count = (value) => {
  if (value === null || value === undefined) return "—";
  return Number(value).toLocaleString("en-US");
};

/* ------------------------------------------------------------------ network */

async function getJSON(url) {
  const res = await fetch(url, { headers: { accept: "application/json" } });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    const error = new Error(body.message || "request failed (" + res.status + ")");
    error.body = body;
    throw error;
  }
  return body;
}

/* -------------------------------------------------------------------- render */

function showNote(text) {
  const note = $("note");
  if (!text) {
    note.hidden = true;
    note.textContent = "";
    return;
  }
  note.textContent = text;
  note.hidden = false;
}

function bandClass(name) {
  return (name || "").replace(/\s+/g, "-");
}

function render(report) {
  state.report = report;

  if (!report.ok) {
    $("card").hidden = true;
    showNote(report.message || "no quote for that token.");
    return;
  }

  showNote(null);
  const { token, quote, band, depth, estimator } = report;

  if (report.served_from === "snapshot") {
    showNote(
      "upstream is unreachable from here, so this is a captured report from " +
      (report.snapshot_built_at || "earlier") + " (" + report.snapshot_age_hours +
      "h ago). every number below is real, just not live."
    );
  }

  $("logo").src = token.image || "";
  $("logo").alt = token.symbol ? token.symbol + " logo" : "";
  $("logo").onerror = () => { $("logo").hidden = true; };
  $("logo").hidden = !token.image;

  $("tname").textContent = token.name || "unknown token";
  $("tsym").textContent = token.symbol || "?";
  $("tprice").textContent = price(token.price_usd);
  $("tholders").textContent = token.holders ? count(token.holders) : "unknown";

  const chip = $("band");
  chip.textContent = band.name;
  chip.className = "band " + bandClass(band.name);

  $("out").textContent = money(quote.out_usd);
  $("vsl").textContent =
    "in " + money(quote.in_usd) +
    " · " + pct(quote.total_cost) + " gone · " + band.line;

  const lostShare = Math.min(1, Math.max(0, quote.total_cost));
  $("barin").style.width = (1 - lostShare) * 100 + "%";
  $("barcost").style.width = lostShare * 100 + "%";

  $("buyc").textContent = pct(quote.buy_cost, 2);
  $("sellc").textContent = pct(quote.sell_cost, 2);
  $("depth").textContent = money(depth.reserve_usd);
  $("pools").textContent = depth.pools + (depth.pools === 1 ? " pool" : " pools");

  renderScenarios(report);
  renderFlags(report);
  renderHow(report);
  renderSlider(report);

  $("card").hidden = false;
}

function renderScenarios(report) {
  const body = $("scen");
  body.innerHTML = "";
  for (const row of report.scenarios) {
    const tr = document.createElement("tr");
    const here = Math.abs(row.in_usd - report.quote.in_usd) < 0.5;
    if (here) tr.className = "here";
    const cost = row.total_cost;
    const klass = cost >= 0.08 ? "bad" : cost <= 0.02 ? "ok" : "";
    tr.innerHTML =
      "<td>" + money(row.in_usd) + "</td>" +
      "<td>" + money(row.out_usd) + "</td>" +
      '<td class="r cost ' + klass + '">' + pct(cost) + "</td>";
    body.appendChild(tr);
  }
}

function renderFlags(report) {
  const list = $("flags");
  list.innerHTML = "";
  for (const flag of report.flags) {
    const li = document.createElement("li");
    li.className = "flag-" + (flag.level || "note");
    li.innerHTML = '<span class="dot"></span><span>' + escapeHTML(flag.text) + "</span>";
    list.appendChild(li);
  }
}

function renderHow(report) {
  const est = report.estimator;
  const method =
    est.method === "measured"
      ? "the line is fitted to <code>" + est.samples + "</code> real fills in the two deepest pools (r² " +
        (est.r2 === null ? "n/a" : est.r2.toFixed(2)) + ")"
      : est.method === "blended"
        ? "the fee floor is measured from <code>" + est.samples +
          "</code> real fills and the size term is modelled from pool reserves"
        : "there were too few fills to measure anything, so the whole curve is modelled from pool reserves";

  const slope = est.slope_per_usd;
  const per1k = slope * 1000 * 10000; // basis points per $1,000 of size
  const per10k = slope * 10000 * 100;
  const bigLine = per10k >= 0.01 ? per10k.toFixed(2) + "%" : "under 0.01%";

  $("howbody").innerHTML =
    "<p>cost is modelled per leg as <code>" + pct(est.fee, 2) + " + " +
    (per1k >= 0.01 ? per1k.toFixed(2) : per1k.toPrecision(2)) +
    " bp per $1k</code>. " + method + ".</p>" +
    "<p>at $10,000 the size term alone adds " + bigLine + ". both legs are composed " +
    "rather than added, so a round trip can never claim more than 100%.</p>" +
    "<p>this order is <code>" + pct(est.fee + slope * report.quote.in_usd, 2) + "</code> on the way in. " +
    "pools counted: " + report.depth.pools + ", deepest is " +
    escapeHTML(report.depth.deepest_pool || "unknown") +
    (report.depth.deepest_pool_age_hours !== null && report.depth.deepest_pool_age_hours !== undefined
      ? " (" + Math.round(report.depth.deepest_pool_age_hours) + "h old)"
      : "") + ".</p>";
}

/* ------------------------------------------------------------------- slider */

function sliderMax(report) {
  const depth = report.depth.reserve_usd || 0;
  // Cap at a tenth of total pool depth: past that the model is extrapolation
  // and the honest thing is to stop offering bigger sizes.
  const cap = Math.max(1000, Math.min(2_000_000, Math.round(depth / 10)));
  return Math.round(cap / 100) * 100;
}

function amountFromSlider(raw) {
  const max = state.sliderCap || 100_000;
  // exponential mapping so the low end (where most people live) is usable
  const lo = Math.log(50);
  const hi = Math.log(max);
  const value = Math.exp(lo + (hi - lo) * (raw / 1000));
  const rounded =
    value < 1000 ? Math.round(value / 10) * 10 :
    value < 10000 ? Math.round(value / 100) * 100 :
    Math.round(value / 1000) * 1000;
  return Math.max(50, Math.min(max, rounded));
}

function sliderRawFor(amount) {
  const max = state.sliderCap || 100_000;
  const lo = Math.log(50);
  const hi = Math.log(max);
  const clamped = Math.max(50, Math.min(max, amount));
  return Math.round(((Math.log(clamped) - lo) / (hi - lo)) * 1000);
}

function renderSlider(report) {
  state.sliderCap = sliderMax(report);
  $("smin").textContent = money(50);
  $("smax").textContent = money(state.sliderCap);
  $("size").value = sliderRawFor(report.quote.in_usd);
  $("amt").textContent = money(report.quote.in_usd);
}

let sliderTimer = null;

function onSlide(event) {
  const amount = amountFromSlider(Number(event.target.value));
  $("amt").textContent = money(amount);
  state.amount = amount;
  clearTimeout(sliderTimer);
  sliderTimer = setTimeout(() => {
    if (!state.address) return;
    load(state.address, amount, { quiet: true });
  }, 260);
}

/* --------------------------------------------------------------------- load */

function setLoading(on) {
  state.loading = on;
  $("go").disabled = on;
  $("go").textContent = on ? "…" : "check";
}

async function load(query, amount, opts = {}) {
  setLoading(true);
  if (!opts.quiet) showNote(null);
  try {
    const report = await getJSON(
      API + "/exit?token=" + encodeURIComponent(query) + "&amount=" + Math.round(amount)
    );
    if (report.ok) {
      state.address = report.token.address;
      state.amount = report.quote.in_usd;
      if (/^[1-9A-HJ-NP-Za-km-z]{32,44}$/.test($("q").value.trim())) {
        $("q").value = report.token.symbol || report.token.address;
      }
      render(report);
      history.replaceState(
        null, "",
        "?token=" + encodeURIComponent(report.token.symbol || report.token.address) +
        "&amount=" + Math.round(report.quote.in_usd)
      );
    } else {
      state.report = null;
      render(report);
    }
  } catch (error) {
    showNote(error.message || "could not reach the server.");
    if (!state.report) $("card").hidden = true;
  } finally {
    setLoading(false);
  }
}

async function copyLink() {
  const url = location.href;
  try {
    await navigator.clipboard.writeText(url);
  } catch {
    // clipboard is blocked on some http origins: fall back to a selection
    const field = document.createElement("input");
    field.value = url;
    document.body.appendChild(field);
    field.select();
    document.execCommand("copy");
    field.remove();
  }
  const copied = $("copied");
  copied.hidden = false;
  setTimeout(() => { copied.hidden = true; }, 1600);
}

/* --------------------------------------------------------------------- boot */

function escapeHTML(text) {
  return String(text).replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

function boot() {
  $("form").addEventListener("submit", (event) => {
    event.preventDefault();
    const query = $("q").value.trim();
    if (!query) return;
    load(query, state.amount || 500);
  });

  $("size").addEventListener("input", onSlide);
  $("copy").addEventListener("click", copyLink);

  for (const chip of document.querySelectorAll(".chip[data-token]")) {
    chip.addEventListener("click", () => {
      $("q").value = chip.dataset.token;
      load(chip.dataset.token, state.amount || 500);
    });
  }

  const params = new URLSearchParams(location.search);
  const token = params.get("token");
  const amount = Number(params.get("amount")) || 500;
  if (token) {
    $("q").value = token;
    state.amount = amount;
    load(token, amount);
  }
}

document.addEventListener("DOMContentLoaded", boot);
