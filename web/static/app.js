/* Costco Tracker PWA Frontend Application */
"use strict";

let dashboardState = null;
let installedModels = [];
let showIgnoredDrops = false;
let selectedPeriod = "all"; // 'all', 'year', '30d', 'month', 'week', or 'YYYY-MM'

function escapeHtml(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function showToast(msg, isError = false) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.style.borderColor = isError ? "var(--red)" : "var(--brand)";
  el.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => el.classList.add("hidden"), 4200);
}

async function apiFetch(url, options = {}) {
  const resp = await fetch(url, {
    credentials: "same-origin",
    ...options,
    headers: {
      ...(options.body && !(options.body instanceof FormData)
        ? { "Content-Type": "application/json" }
        : {}),
      ...(options.headers || {}),
    },
  });
  const data = await resp.json().catch(() => ({}));
  if (resp.status === 401 && url !== "/api/auth/login") {
    showLoginScreen();
    throw new Error(data.error || "Session expired. Please sign in.");
  }
  if (!resp.ok || data.ok === false) {
    throw new Error(data.error || `Request failed (${resp.status})`);
  }
  return data;
}

function showLoginScreen() {
  document.getElementById("app-view").classList.add("hidden");
  document.getElementById("login-view").classList.remove("hidden");
}

function showAppScreen() {
  document.getElementById("login-view").classList.add("hidden");
  document.getElementById("app-view").classList.remove("hidden");
}

/* Modal Helpers */
function openModal(title, htmlContent) {
  document.getElementById("modal-title").textContent = title;
  document.getElementById("modal-body").innerHTML = htmlContent;
  document.getElementById("modal-backdrop").classList.remove("hidden");
}

function closeModal() {
  document.getElementById("modal-backdrop").classList.add("hidden");
  document.getElementById("modal-body").innerHTML = "";
}

function openPdfModal(title, pdfUrl) {
  openModal(
    title,
    `<div style="margin-bottom:0.65rem;display:flex;justify-content:space-between;align-items:center;">
       <span style="font-size:0.82rem;color:var(--muted);">Show this receipt at the Costco customer service desk</span>
       <a href="${escapeHtml(pdfUrl)}" target="_blank" rel="noopener" class="btn btn-sm btn-primary">Open Full PDF in New Tab</a>
     </div>
     <iframe src="${escapeHtml(pdfUrl)}" style="width:100%;height:72vh;border:1px solid var(--border);border-radius:8px;background:#fff;"></iframe>`
  );
}

/* Date / Period Filtering Helpers */
function daysBetween(dateStrA, dateStrB) {
  const a = new Date(dateStrA + "T00:00:00");
  const b = new Date(dateStrB + "T00:00:00");
  return Math.round((b - a) / (1000 * 60 * 60 * 24));
}

function isDateInPeriod(dateStr, period, todayStr) {
  if (!dateStr) return false;
  if (period === "all") return true;
  if (period === "year") return dateStr.slice(0, 4) === todayStr.slice(0, 4);
  if (period === "month") return dateStr.slice(0, 7) === todayStr.slice(0, 7);
  if (period === "30d") {
    const d = daysBetween(dateStr, todayStr);
    return d >= 0 && d <= 30;
  }
  if (period === "week") {
    const d = daysBetween(dateStr, todayStr);
    return d >= 0 && d <= 7;
  }
  if (/^\d{4}-\d{2}$/.test(period)) {
    return dateStr.slice(0, 7) === period;
  }
  return true;
}

function getPeriodLabel(period, todayStr) {
  if (period === "all") return "All Time";
  if (period === "year") return `This Year (${todayStr.slice(0, 4)})`;
  if (period === "month") return `This Month (${todayStr.slice(0, 7)})`;
  if (period === "30d") return "Last 30 Days";
  if (period === "week") return "Last 7 Days";
  return `Month ${period}`;
}

/* Dashboard Loading & Rendering */
async function loadDashboard() {
  try {
    const data = await apiFetch("/api/dashboard");
    dashboardState = data;
    populateMonthPicker(data);
    renderOverview(data);
    renderReceipts(data);
    renderCatalog(data);
  } catch (err) {
    showToast(err.message, true);
  }
}

function populateMonthPicker(data) {
  const picker = document.getElementById("month-picker");
  const currentVal = picker.value;
  const months = (data.monthly_spend || []).map((m) => m.month).reverse();
  picker.innerHTML =
    `<option value="">— Select —</option>` +
    months.map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`).join("");
  if (months.includes(currentVal)) {
    picker.value = currentVal;
  }
}

function renderDropCards(drops, is90d = false) {
  return drops
    .map((d) => {
      const badgeCls = d.window_type === "30_day" ? "badge-30d" : "badge-90d";
      const pdfBtn = d.pdf_url
        ? `<button class="btn btn-sm btn-primary" data-pdf-url="${escapeHtml(d.pdf_url)}" data-pdf-title="Receipt ${escapeHtml(d.receipt_id)} (${escapeHtml(d.purchase_date)})">View Receipt PDF</button>`
        : "";
      const offerBtn = d.source_url
        ? `<a href="${escapeHtml(d.source_url)}" target="_blank" rel="noopener noreferrer" class="btn btn-sm btn-blue" title="${d.is_exact_post ? "Open the exact deal post where this price drop was found" : "Search this item on your deals website"}">
            ${d.is_exact_post ? "View Deal Post ↗" : "View Offer on Site ↗"}
          </a>`
        : "";
      const claimAdjBtn = `<button class="btn btn-sm btn-green" data-claim-receipt="${escapeHtml(d.receipt_id)}" data-claim-item="${escapeHtml(d.item_id)}" data-claim-savings="${d.savings}" data-claim-sale="${d.sale_price}" title="Record the $${d.savings.toFixed(2)} price adjustment refund">
          Claim Price Match (+$${d.savings.toFixed(2)})
        </button>`;
      const fullReturnBtn = `<button class="btn btn-sm" data-refund-receipt="${escapeHtml(d.receipt_id)}" data-refund-item="${escapeHtml(d.item_id)}" data-refund-val="true" title="Mark the entire item as returned to Costco">
          Mark Full Return
        </button>`;
      const ignoreBtn = `<button class="btn btn-sm" data-ignore-receipt="${escapeHtml(d.receipt_id)}" data-ignore-item="${escapeHtml(d.item_id)}" data-ignore-val="${!d.ignored}">
          ${d.ignored ? "Unignore" : "Ignore"}
        </button>`;
      const cardStyle = d.ignored ? "border-color: var(--border); opacity: 0.72;" : "";

      return `
      <div class="drop-item ${is90d ? "drop-90d" : ""}" style="${cardStyle}">
        <div>
          <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:0.5rem;">
            <div>
              <div style="font-weight:700;font-size:1rem;">${escapeHtml(d.name)} ${
                d.ignored ? '<span class="badge badge-ignored">Ignored</span>' : ""
              }</div>
              <div style="font-size:0.78rem;color:var(--muted);">Item #${escapeHtml(d.item_id)} • Bought ${escapeHtml(d.purchase_date)}</div>
            </div>
            <span class="badge ${badgeCls}">${d.days_left}d left</span>
          </div>
          <div style="margin-top:0.7rem;display:flex;gap:1rem;align-items:baseline;">
            <div><span style="font-size:0.76rem;color:var(--muted);">Paid:</span> <strong>$${d.paid_price.toFixed(2)}</strong></div>
            <div><span style="font-size:0.76rem;color:var(--muted);">Sale:</span> <strong style="color:#34d399;">$${d.sale_price.toFixed(2)}</strong></div>
            <div><span style="font-size:0.76rem;color:var(--muted);">Save:</span> <strong style="color:#34d399;font-size:1.08rem;">$${d.savings.toFixed(2)}</strong></div>
          </div>
          <div style="font-size:0.75rem;color:var(--muted);margin-top:0.4rem;">Bill #: <code>${escapeHtml(d.receipt_id)}</code></div>
        </div>
        <div style="display:flex;gap:0.4rem;flex-wrap:wrap;">
          ${pdfBtn}
          ${offerBtn}
          ${claimAdjBtn}
          ${fullReturnBtn}
          ${ignoreBtn}
        </div>
      </div>`;
    })
    .join("");
}

function renderOverview(data) {
  const s = data.summary;
  const sys = data.system;
  const todayStr = data.today || new Date().toISOString().slice(0, 10);
  const periodLabel = getPeriodLabel(selectedPeriod, todayStr);

  // Status pills
  const wDot = document.getElementById("dot-watcher");
  wDot.className = "dot " + (sys.watcher_service.active ? "ok" : "err");
  document.getElementById("lbl-watcher").textContent = sys.watcher_service.active
    ? "Watcher: Active"
    : `Watcher: ${sys.watcher_service.status}`;

  const oDot = document.getElementById("dot-ollama");
  oDot.className = "dot " + (sys.ollama.online ? "ok" : "err");
  document.getElementById("lbl-ollama").textContent = sys.ollama.online
    ? `LLM: ${sys.ollama.active_model}`
    : "LLM: Offline";

  // Filter receipts & refund PDFs by selected period
  const allReceipts = (data.active_receipts || []).concat(data.archived_receipts || []);
  const periodReceipts = allReceipts.filter((r) =>
    isDateInPeriod(r.purchase_date, selectedPeriod, todayStr)
  );
  const periodRefundPdfs = (data.refund_pdfs || []).filter((rf) =>
    isDateInPeriod(rf.refund_date, selectedPeriod, todayStr)
  );

  // Compute period financial KPIs
  let periodGross = 0;
  let periodNet = 0;
  let periodReturnedVal = 0;
  let periodClaimedAdjVal = 0;
  const periodItemsFlat = [];

  for (const r of periodReceipts) {
    periodGross += r.total_spent;
    periodNet += r.net_spent;
    periodReturnedVal += r.returned_value || 0;
    periodClaimedAdjVal += r.claimed_adjustments_value || 0;
    for (const it of r.items) {
      periodItemsFlat.push({
        ...it,
        purchase_date: r.purchase_date,
        receipt_id: r.receipt_id,
        pdf_url: r.pdf_url,
        window_label: r.window_label,
        window_type: r.window_type,
      });
    }
  }

  const periodRefundPdfSubtotal = periodRefundPdfs.reduce((acc, r) => acc + (r.subtotal || 0), 0);
  const periodTotalClaimed = periodReturnedVal + periodClaimedAdjVal;
  const avgTrip = periodReceipts.length ? periodGross / periodReceipts.length : 0;

  document.getElementById("kpi-spend-title").textContent = `Gross vs. Net Spend (${periodLabel})`;
  document.getElementById("kpi-net-spend").innerHTML = `$${periodNet.toFixed(2)} <span style="font-size:0.86rem;font-weight:600;color:var(--muted);">Net</span>`;
  document.getElementById("kpi-gross-spend").textContent = `Gross: $${periodGross.toFixed(2)} • ${periodReceipts.length} trip(s) • Avg $${avgTrip.toFixed(2)}/trip`;

  document.getElementById("kpi-refunded-title").textContent = `Refunds & Price Matches (${periodLabel})`;
  document.getElementById("kpi-refunded-total").textContent = `$${periodTotalClaimed.toFixed(2)}`;
  document.getElementById("kpi-refunded-breakdown").textContent = `Tracked Returns: $${periodReturnedVal.toFixed(2)} • Price Matches: $${periodClaimedAdjVal.toFixed(2)} (Refund PDFs: $${periodRefundPdfSubtotal.toFixed(2)})`;

  document.getElementById("kpi-30d-savings").textContent = `$${(s.claimable_savings_30d || 0).toFixed(2)}`;
  document.getElementById("kpi-30d-sub").textContent = `${s.claimable_drops_30d_count || 0} drop(s) • ${s.items_in_30d_window} active items ($${(s.spend_in_30d_window || 0).toFixed(2)})`;

  document.getElementById("kpi-90d-savings").textContent = `$${(s.claimable_savings_90d || 0).toFixed(2)}`;
  document.getElementById("kpi-90d-sub").textContent = `${s.claimable_drops_90d_count || 0} drop(s) • ${s.items_in_90d_window} active items ($${(s.spend_in_90d_window || 0).toFixed(2)})`;

  // Ignored toggle button
  const toggleIgBtn = document.getElementById("btn-toggle-ignored");
  const ignoredCount = s.ignored_drops_count || 0;
  if (ignoredCount > 0) {
    toggleIgBtn.classList.remove("hidden");
    toggleIgBtn.textContent = showIgnoredDrops
      ? `Hide Ignored (${ignoredCount})`
      : `Show Ignored (${ignoredCount})`;
  } else {
    showIgnoredDrops = false;
    toggleIgBtn.classList.add("hidden");
  }

  // Section 1: 30-Day Instant Price Adjustments
  const ignored30d = (data.ignored_drops || []).filter((d) => d.window_type === "30_day");
  const drops30d = showIgnoredDrops
    ? (data.claimable_drops_30d || []).concat(ignored30d)
    : data.claimable_drops_30d || [];
  document.getElementById("badge-30d-summary").textContent = `${(data.claimable_drops_30d || []).length} match(es) • Save $${(s.claimable_savings_30d || 0).toFixed(2)}`;
  const el30d = document.getElementById("drops-30d-container");
  el30d.innerHTML = drops30d.length
    ? renderDropCards(drops30d, false)
    : `<div style="color:var(--muted);font-size:0.86rem;">No unclaimed price drops in the 30-day window right now.</div>`;

  // Section 2: 90-Day Return & Rebuy Matches
  const ignored90d = (data.ignored_drops || []).filter((d) => d.window_type !== "30_day");
  const drops90d = showIgnoredDrops
    ? (data.claimable_drops_90d || []).concat(ignored90d)
    : data.claimable_drops_90d || [];
  document.getElementById("badge-90d-summary").textContent = `${(data.claimable_drops_90d || []).length} match(es) • Save $${(s.claimable_savings_90d || 0).toFixed(2)}`;
  const el90d = document.getElementById("drops-90d-container");
  el90d.innerHTML = drops90d.length
    ? renderDropCards(drops90d, true)
    : `<div style="color:var(--muted);font-size:0.86rem;">No unclaimed matches in the 31–90 day return window right now.</div>`;

  // Render Visual Charts & Top Lists for Selected Period
  renderSpendTrendChart(data, periodReceipts, periodLabel);
  renderPriceTiersAndWeekday(periodReceipts, periodItemsFlat, periodGross, periodLabel);
  renderTop5Costliest(periodItemsFlat, periodGross, periodLabel);
  renderTop10Repeat(periodItemsFlat, periodLabel, data.item_catalog || []);
  renderPriceChangesAndTrips(data.item_catalog || [], periodReceipts, data.refund_pdfs || [], periodLabel);

  // Expiring soon
  const expEl = document.getElementById("expiring-container");
  if (!data.expiring_soon.length) {
    expEl.innerHTML = `<div style="color:var(--muted);font-size:0.86rem;">No $10+ items expiring within the next 7 days.</div>`;
  } else {
    expEl.innerHTML = `
      <table>
        <thead>
          <tr><th>Item</th><th>Paid</th><th>Window</th><th>Days Left</th><th>Receipt</th></tr>
        </thead>
        <tbody>
          ${data.expiring_soon
            .map(
              (e) => `
            <tr>
              <td><strong>${escapeHtml(e.name)}</strong> <span style="color:var(--muted);font-size:0.76rem;">(#${escapeHtml(e.item_id)})</span></td>
              <td>$${e.paid_price.toFixed(2)}</td>
              <td>${escapeHtml(e.window_label)}</td>
              <td><strong style="color:var(--amber);">${e.days_left}d</strong></td>
              <td>${
                e.pdf_url
                  ? `<button class="btn btn-sm" data-pdf-url="${escapeHtml(e.pdf_url)}" data-pdf-title="Receipt ${escapeHtml(e.receipt_id)}">PDF</button>`
                  : escapeHtml(e.receipt_id)
              }</td>
            </tr>`
            )
            .join("")}
        </tbody>
      </table>`;
  }

  document.getElementById("logs-container").textContent =
    (sys.recent_logs || []).join("\n") || "No matcher logs yet.";
}

/* Visual 1: Gross vs Net Spend & Refunds Bar Chart */
function renderSpendTrendChart(data, periodReceipts, periodLabel) {
  const container = document.getElementById("chart-spend-trend");
  const titleEl = document.getElementById("chart-trend-title");

  // Use monthly buckets for All Time / Year, or per-trip bars for Month / 30d / Week
  let bars = [];
  if (selectedPeriod === "all" || selectedPeriod === "year") {
    titleEl.textContent = `Monthly Gross vs. Net Spend (${periodLabel})`;
    const months = (data.monthly_spend || []).filter((m) =>
      selectedPeriod === "all" ? true : m.month.startsWith((data.today || "").slice(0, 4))
    );
    bars = months.map((m) => ({
      label: m.month,
      gross: m.gross_spent,
      net: m.net_spent,
      saved: (m.returned_value || 0) + (m.claimed_adjustments || 0),
      sub: `${m.trip_count} trips`,
    }));
  } else {
    titleEl.textContent = `Per-Trip Gross vs. Net Spend (${periodLabel})`;
    bars = periodReceipts
      .slice()
      .reverse()
      .map((r) => ({
        label: r.purchase_date.slice(5),
        gross: r.total_spent,
        net: r.net_spent,
        saved: (r.returned_value || 0) + (r.claimed_adjustments_value || 0),
        sub: `${r.item_count} items`,
      }));
  }

  if (!bars.length) {
    container.innerHTML = `<div style="color:var(--muted);font-size:0.86rem;margin:auto;">No purchases in ${escapeHtml(periodLabel)}.</div>`;
    return;
  }

  const maxVal = Math.max(...bars.map((b) => b.gross), 1);
  container.innerHTML = bars
    .map((b) => {
      const gh = Math.max(4, Math.round((b.gross / maxVal) * 135));
      const nh = Math.max(4, Math.round((b.net / maxVal) * 135));
      const sh = b.saved > 0 ? Math.max(4, Math.round((b.saved / maxVal) * 135)) : 0;
      return `
      <div class="bar-col" title="${escapeHtml(b.label)} — Gross: $${b.gross.toFixed(2)} | Net: $${b.net.toFixed(2)} | Refunded/Saved: $${b.saved.toFixed(2)} (${escapeHtml(b.sub)})">
        <div class="bar-val">$${Math.round(b.net)}</div>
        <div class="bar-pair">
          <div class="vbar gross" style="height:${gh}px;" title="Gross: $${b.gross.toFixed(2)}"></div>
          <div class="vbar net" style="height:${nh}px;" title="Net: $${b.net.toFixed(2)}"></div>
          ${sh > 0 ? `<div class="vbar refund" style="height:${sh}px;" title="Refunded/Saved: $${b.saved.toFixed(2)}"></div>` : ""}
        </div>
        <div class="bar-lbl">${escapeHtml(b.label)}</div>
      </div>`;
    })
    .join("");
}

/* Visual 2: Spend by Price Tier & Weekday Cadence */
function renderPriceTiersAndWeekday(periodReceipts, periodItemsFlat, periodGross, periodLabel) {
  const tierEl = document.getElementById("chart-price-tiers");
  document.getElementById("tier-subtitle").textContent = `${periodItemsFlat.length} items purchased across ${periodReceipts.length} trip(s) in ${periodLabel}`;

  const tiers = [
    { label: "Under $10 (Staples)", color: "#10b981", min: 0, max: 9.999, total: 0, count: 0 },
    { label: "$10–$25 (Everyday)", color: "#0284c7", min: 10, max: 24.999, total: 0, count: 0 },
    { label: "$25–$50 (Bulk / Meat)", color: "#8b5cf6", min: 25, max: 49.999, total: 0, count: 0 },
    { label: "$50+ (Big-Ticket)", color: "#e11d48", min: 50, max: Infinity, total: 0, count: 0 },
  ];

  for (const it of periodItemsFlat) {
    for (const t of tiers) {
      if (it.final_price >= t.min && it.final_price <= t.max) {
        t.total += it.final_price;
        t.count += 1;
        break;
      }
    }
  }

  const denom = Math.max(periodGross, 0.01);
  tierEl.innerHTML = `
    <div class="stacked-bar">
      ${tiers
        .map((t) => {
          const pct = (t.total / denom) * 100;
          return pct > 0
            ? `<div style="width:${pct.toFixed(1)}%;background:${t.color};" title="${escapeHtml(t.label)}: $${t.total.toFixed(2)} (${pct.toFixed(1)}%)"></div>`
            : "";
        })
        .join("")}
    </div>
    <div class="tier-legend">
      ${tiers
        .map((t) => {
          const pct = periodGross > 0 ? Math.round((t.total / periodGross) * 100) : 0;
          return `
          <div class="tier-box">
            <div style="display:flex;align-items:center;gap:0.4rem;font-size:0.75rem;color:var(--muted);">
              <span style="width:10px;height:10px;border-radius:3px;background:${t.color};display:inline-block;"></span>
              ${escapeHtml(t.label)}
            </div>
            <div style="font-weight:800;font-size:1rem;margin-top:0.2rem;">$${t.total.toFixed(2)} <span style="font-size:0.75rem;color:var(--muted);font-weight:600;">(${pct}% • ${t.count})</span></div>
          </div>`;
        })
        .join("")}
    </div>`;

  // Weekday spend & average days between trips
  const weekdayMap = {};
  for (const r of periodReceipts) {
    const wd = r.weekday || "Unknown";
    weekdayMap[wd] = (weekdayMap[wd] || 0) + r.total_spent;
  }
  const wdEntries = Object.entries(weekdayMap).sort((a, b) => b[1] - a[1]);
  const maxWd = wdEntries.length ? Math.max(...wdEntries.map((e) => e[1]), 1) : 1;

  // Compute average days between trips
  let cadenceText = "";
  if (periodReceipts.length >= 2) {
    const dates = periodReceipts.map((r) => r.purchase_date).sort();
    const spanDays = Math.max(1, daysBetween(dates[0], dates[dates.length - 1]));
    const avgGap = (spanDays / (dates.length - 1)).toFixed(1);
    cadenceText = `Avg <strong>${avgGap} days</strong> between Costco trips • Average item price: <strong>$${(periodGross / Math.max(1, periodItemsFlat.length)).toFixed(2)}</strong>`;
  }

  document.getElementById("chart-weekday-spend").innerHTML =
    (cadenceText ? `<div style="font-size:0.8rem;color:var(--muted);margin-bottom:0.55rem;">${cadenceText}</div>` : "") +
    wdEntries
      .slice(0, 4)
      .map(
        ([day, amt]) => `
        <div class="hbar-row">
          <div class="hbar-meta">
            <span><strong>${escapeHtml(day)}</strong></span>
            <span>$${amt.toFixed(2)}</span>
          </div>
          <div class="hbar-track">
            <div class="hbar-fill" style="width:${Math.round((amt / maxWd) * 100)}%;background:var(--blue);"></div>
          </div>
        </div>`
      )
      .join("");
}

/* Top 5 Single Costliest Purchases (Filtered by Selected Period) */
function renderTop5Costliest(periodItemsFlat, periodGross, periodLabel) {
  document.getElementById("top5-title").textContent = `Top 5 Single Costliest Purchases (${periodLabel})`;
  const container = document.getElementById("top5-costliest-container");

  const sorted = periodItemsFlat.slice().sort((a, b) => b.final_price - a.final_price).slice(0, 5);
  if (!sorted.length) {
    container.innerHTML = `<div style="color:var(--muted);font-size:0.86rem;">No purchases found in ${escapeHtml(periodLabel)}.</div>`;
    return;
  }

  const maxP = Math.max(sorted[0].final_price, 1);
  container.innerHTML = `
    <table>
      <thead>
        <tr><th>Rank</th><th>Item</th><th>Paid (Net)</th><th>% of Spend</th><th>Date</th><th>Status</th><th>PDF</th></tr>
      </thead>
      <tbody>
        ${sorted
          .map((it, idx) => {
            const pct = periodGross > 0 ? ((it.final_price / periodGross) * 100).toFixed(1) : "0.0";
            const barW = Math.round((it.final_price / maxP) * 100);
            let badge = `<span style="color:var(--muted);font-size:0.75rem;">Kept</span>`;
            if (it.refunded) badge = `<span class="badge badge-refund">Returned (-$${it.final_price.toFixed(2)})</span>`;
            else if (it.price_matched) badge = `<span class="badge badge-matched">Price-Matched (-$${it.claimed_savings.toFixed(2)})</span>`;
            else if (it.has_price_drop) badge = `<span class="badge badge-30d">Drop -$${it.savings.toFixed(2)}</span>`;

            return `
            <tr>
              <td><strong>#${idx + 1}</strong></td>
              <td>
                <div><strong>${escapeHtml(it.name)}</strong> <span style="color:var(--muted);font-size:0.75rem;">(#${escapeHtml(it.item_id)})</span></div>
                <div class="hbar-track" style="margin-top:4px;height:5px;">
                  <div class="hbar-fill" style="width:${barW}%;background:var(--brand);"></div>
                </div>
              </td>
              <td>
                <strong>$${it.final_price.toFixed(2)}</strong>
                ${it.net_price !== it.final_price ? `<div style="font-size:0.74rem;color:#34d399;">Net: $${it.net_price.toFixed(2)}</div>` : ""}
              </td>
              <td>${pct}%</td>
              <td>${escapeHtml(it.purchase_date)}</td>
              <td>${badge}</td>
              <td>${
                it.pdf_url
                  ? `<button class="btn btn-sm" data-pdf-url="${escapeHtml(it.pdf_url)}" data-pdf-title="Receipt ${escapeHtml(it.receipt_id)}">PDF</button>`
                  : "—"
              }</td>
            </tr>`;
          })
          .join("")}
      </tbody>
    </table>`;
}

/* Top 10 Repeat Purchases (Filtered by Selected Period) */
function renderTop10Repeat(periodItemsFlat, periodLabel, fullCatalog) {
  document.getElementById("top10-title").textContent = `Top 10 Repeat Purchases (${periodLabel})`;
  const container = document.getElementById("top10-repeat-container");

  const byId = {};
  for (const it of periodItemsFlat) {
    const rec = byId[it.item_id] || {
      item_id: it.item_id,
      name: it.name,
      count: 0,
      total: 0,
      min: it.final_price,
      max: it.final_price,
      prices: [],
    };
    rec.count += 1;
    rec.total += it.final_price;
    rec.min = Math.min(rec.min, it.final_price);
    rec.max = Math.max(rec.max, it.final_price);
    rec.prices.push({ date: it.purchase_date, price: it.final_price });
    byId[it.item_id] = rec;
  }

  const top10 = Object.values(byId)
    .sort((a, b) => b.count - a.count || b.total - a.total)
    .slice(0, 10);

  if (!top10.length) {
    container.innerHTML = `<div style="color:var(--muted);font-size:0.86rem;">No purchases found in ${escapeHtml(periodLabel)}.</div>`;
    return;
  }

  const maxCount = Math.max(top10[0].count, 1);
  container.innerHTML = `
    <table>
      <thead>
        <tr><th>Rank</th><th>Item</th><th>Times Bought</th><th>Total Spent</th><th>Price Range / Trend</th></tr>
      </thead>
      <tbody>
        ${top10
          .map((it, idx) => {
            const barW = Math.round((it.count / maxCount) * 100);
            const avg = it.total / it.count;
            let rangeHtml = `$${avg.toFixed(2)} avg`;
            if (it.max > it.min) {
              const ordered = it.prices.slice().sort((a, b) => a.date.localeCompare(b.date));
              const diff = ordered[ordered.length - 1].price - ordered[0].price;
              const diffTag =
                diff > 0
                  ? `<span style="color:var(--red);font-size:0.74rem;">(+$${diff.toFixed(2)})</span>`
                  : diff < 0
                  ? `<span style="color:var(--green);font-size:0.74rem;">(-$${Math.abs(diff).toFixed(2)})</span>`
                  : "";
              rangeHtml = `$${it.min.toFixed(2)}–$${it.max.toFixed(2)} ${diffTag}`;
            }
            return `
            <tr>
              <td><strong>#${idx + 1}</strong></td>
              <td>
                <div><strong>${escapeHtml(it.name)}</strong> <span style="color:var(--muted);font-size:0.75rem;">(#${escapeHtml(it.item_id)})</span></div>
                <div class="hbar-track" style="margin-top:4px;height:5px;">
                  <div class="hbar-fill" style="width:${barW}%;background:var(--green);"></div>
                </div>
              </td>
              <td><strong>${it.count}x</strong></td>
              <td><strong>$${it.total.toFixed(2)}</strong></td>
              <td>${rangeHtml}</td>
            </tr>`;
          })
          .join("")}
      </tbody>
    </table>`;
}

/* Additional Insights: Personal Price Changes, Top 5 Biggest Trips & Scanned Refund PDFs */
function renderPriceChangesAndTrips(catalog, periodReceipts, refundPdfs, periodLabel) {
  // 1. Items whose price changed between trips
  const changedItems = catalog.filter((c) => c.purchase_count >= 2 && c.price_spread > 0.01);
  const pcEl = document.getElementById("price-changes-container");

  if (!changedItems.length) {
    pcEl.innerHTML = `<div style="color:var(--muted);font-size:0.85rem;">All repeat items were bought at consistent prices across your trips.</div>`;
  } else {
    pcEl.innerHTML = `
      <table>
        <thead>
          <tr><th>Product</th><th>Bought</th><th>First Paid</th><th>Latest Paid</th><th>Change</th><th>Trip History</th></tr>
        </thead>
        <tbody>
          ${changedItems
            .map((c) => {
              const hist = c.price_history || [];
              const first = hist[0];
              const last = hist[hist.length - 1];
              const delta = last.price - first.price;
              const deltaBadge =
                delta > 0
                  ? `<span class="badge badge-refund">+$${delta.toFixed(2)} higher</span>`
                  : `<span class="badge badge-30d">-$${Math.abs(delta).toFixed(2)} lower</span>`;
              const timeline = hist.map((h) => `${h.date.slice(5)}: $${h.price.toFixed(2)}`).join(" → ");
              return `
              <tr>
                <td><strong>${escapeHtml(c.name)}</strong> <span style="color:var(--muted);font-size:0.75rem;">(#${escapeHtml(c.item_id)})</span></td>
                <td>${c.purchase_count}x</td>
                <td>$${first.price.toFixed(2)}</td>
                <td>$${last.price.toFixed(2)}</td>
                <td>${deltaBadge}</td>
                <td style="font-size:0.76rem;color:var(--muted);">${escapeHtml(timeline)}</td>
              </tr>`;
            })
            .join("")}
        </tbody>
      </table>`;
  }

  // 2. Top 5 Biggest Single Shopping Trips in Period
  const topTrips = periodReceipts
    .slice()
    .sort((a, b) => b.total_spent - a.total_spent)
    .slice(0, 5);
  const tripsEl = document.getElementById("biggest-trips-container");
  tripsEl.innerHTML = `
    <table>
      <thead>
        <tr><th>Rank</th><th>Date (Day)</th><th>Items</th><th>Gross Bill</th><th>Net Bill</th><th>PDF</th></tr>
      </thead>
      <tbody>
        ${topTrips
          .map(
            (r, idx) => `
          <tr>
            <td><strong>#${idx + 1}</strong></td>
            <td><strong>${escapeHtml(r.purchase_date)}</strong> <span style="color:var(--muted);font-size:0.76rem;">(${escapeHtml(r.weekday || "")})</span></td>
            <td>${r.item_count}</td>
            <td>$${r.total_spent.toFixed(2)}</td>
            <td><strong>$${r.net_spent.toFixed(2)}</strong></td>
            <td>${
              r.pdf_url
                ? `<button class="btn btn-sm" data-pdf-url="${escapeHtml(r.pdf_url)}" data-pdf-title="Receipt ${escapeHtml(r.receipt_id)}">PDF</button>`
                : "—"
            }</td>
          </tr>`
          )
          .join("")}
      </tbody>
    </table>`;

  // 3. Scanned REFUND_*.pdf audit trail
  const refAuditEl = document.getElementById("refund-audit-container");
  if (!refundPdfs.length) {
    refAuditEl.innerHTML = "";
  } else {
    refAuditEl.innerHTML = `
      <div style="font-size:0.76rem;font-weight:700;color:var(--muted);text-transform:uppercase;margin-bottom:0.45rem;">
        Scanned Refund Receipts on Disk (All Time: $${refundPdfs.reduce((a, r) => a + (r.subtotal || 0), 0).toFixed(2)} pre-tax / $${refundPdfs.reduce((a, r) => a + (r.total_with_tax || 0), 0).toFixed(2)} w/ tax)
      </div>
      <table>
        <thead><tr><th>Refund Date</th><th>Items on Refund Receipt</th><th>Pre-Tax</th><th>Total w/ Tax</th><th>PDF</th></tr></thead>
        <tbody>
          ${refundPdfs
            .map(
              (rf) => `
            <tr>
              <td><strong>${escapeHtml(rf.refund_date)}</strong></td>
              <td style="font-size:0.8rem;">${escapeHtml((rf.items_summary || []).join(", ") || rf.filename)}</td>
              <td style="color:#34d399;"><strong>-$${(rf.subtotal || 0).toFixed(2)}</strong></td>
              <td>-$${(rf.total_with_tax || 0).toFixed(2)}</td>
              <td><button class="btn btn-sm" data-pdf-url="${escapeHtml(rf.pdf_url)}" data-pdf-title="${escapeHtml(rf.filename)}">PDF</button></td>
            </tr>`
            )
            .join("")}
        </tbody>
      </table>`;
  }
}

/* Receipts Tab Rendering */
function renderReceipts(data) {
  const query = (document.getElementById("receipt-search").value || "").trim().toLowerCase();
  const scopeFilter = document.getElementById("receipt-scope-filter").value;

  let list = [];
  if (scopeFilter === "active" || scopeFilter === "all") list = list.concat(data.active_receipts);
  if (scopeFilter === "archive" || scopeFilter === "all") list = list.concat(data.archived_receipts);

  if (query) {
    list = list.filter(
      (r) =>
        r.receipt_id.toLowerCase().includes(query) ||
        r.purchase_date.includes(query) ||
        r.items.some(
          (i) => i.name.toLowerCase().includes(query) || i.item_id.toLowerCase().includes(query)
        )
    );
  }

  const container = document.getElementById("receipts-container");
  if (!list.length) {
    container.innerHTML = `<div style="color:var(--muted);font-size:0.88rem;">No matching receipts found.</div>`;
  } else {
    container.innerHTML = list
      .map((r) => {
        const badgeCls =
          r.window_type === "30_day"
            ? "badge-30d"
            : r.window_type === "90_day"
            ? "badge-90d"
            : "";
        const pdfBtn = r.pdf_url
          ? `<button class="btn btn-sm btn-primary" data-pdf-url="${escapeHtml(r.pdf_url)}" data-pdf-title="Receipt ${escapeHtml(r.receipt_id)} (${escapeHtml(r.purchase_date)})">Open Receipt PDF</button>`
          : "";
        const editBtn =
          r.scope === "active"
            ? `<button class="btn btn-sm" data-edit-receipt="${escapeHtml(r.filename)}">Edit Parsed Items</button>`
            : "";

        return `
        <div class="card" style="background:var(--surface-2);margin-bottom:0.85rem;">
          <div class="card-header" style="margin-bottom:0.55rem;">
            <div>
              <strong>${escapeHtml(r.purchase_date)}</strong> (${escapeHtml(r.weekday || "")}) • Bill #<code>${escapeHtml(r.receipt_id)}</code>
              <span class="badge ${badgeCls}" style="margin-left:0.45rem;">
                ${escapeHtml(r.window_label)}${r.days_left > 0 ? ` (${r.days_left}d left)` : ""}
              </span>
            </div>
            <div style="display:flex;gap:0.45rem;align-items:center;flex-wrap:wrap;">
              <span style="font-size:0.85rem;color:var(--muted);">
                ${r.item_count} items • Gross: <strong>$${r.total_spent.toFixed(2)}</strong> • Net: <strong>$${r.net_spent.toFixed(2)}</strong>
              </span>
              ${editBtn}
              ${pdfBtn}
            </div>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr><th>Item ID</th><th>Name</th><th>Gross Paid</th><th>Net Paid</th><th>Alerted Sale</th><th>Status / Action</th></tr>
              </thead>
              <tbody>
                ${r.items
                  .map((item) => {
                    let statusBadge = `<span style="color:var(--muted);font-size:0.78rem;">Tracking</span>`;
                    if (item.refunded) {
                      statusBadge = `<span class="badge badge-refund">Returned (-$${item.final_price.toFixed(2)})</span>`;
                    } else if (item.price_matched) {
                      statusBadge = `<span class="badge badge-matched">Price-Matched (-$${item.claimed_savings.toFixed(2)})</span>`;
                    } else if (item.ignored) {
                      statusBadge = `<span class="badge badge-ignored">Ignored</span>`;
                    } else if (item.has_price_drop) {
                      statusBadge = `<span class="badge badge-30d">Drop! Save $${item.savings.toFixed(2)}</span>`;
                    }

                    const toggleRefundBtn = `<button class="btn btn-sm" style="margin-left:0.35rem;" data-refund-receipt="${escapeHtml(r.receipt_id)}" data-refund-item="${escapeHtml(item.item_id)}" data-refund-val="${!item.refunded}">
                      ${item.refunded ? "Undo Return" : "Mark Returned"}
                    </button>`;

                    const claimMatchBtn =
                      !item.refunded && (item.price_matched || item.alerted_sale_price < item.final_price)
                        ? `<button class="btn btn-sm" style="margin-left:0.35rem;" data-claim-receipt="${escapeHtml(r.receipt_id)}" data-claim-item="${escapeHtml(item.item_id)}" data-claim-val="${!item.price_matched}" data-claim-savings="${item.savings || item.claimed_savings}" data-claim-sale="${item.alerted_sale_price || 0}">
                            ${item.price_matched ? "Undo Price Match" : "Claim Price Match"}
                          </button>`
                        : "";

                    const ignoreBtn =
                      !item.refunded && !item.price_matched
                        ? `<button class="btn btn-sm" style="margin-left:0.35rem;" data-ignore-receipt="${escapeHtml(r.receipt_id)}" data-ignore-item="${escapeHtml(item.item_id)}" data-ignore-val="${!item.ignored}">
                            ${item.ignored ? "Unignore" : "Ignore"}
                          </button>`
                        : "";
                    const saleLink = item.alerted_sale_price
                      ? item.source_url
                        ? `<a href="${escapeHtml(item.source_url)}" target="_blank" rel="noopener noreferrer" style="color:#34d399;font-weight:700;text-decoration:underline;">$${item.alerted_sale_price.toFixed(2)} ↗</a>`
                        : `$${item.alerted_sale_price.toFixed(2)}`
                      : "—";
                    return `
                    <tr>
                      <td><code>${escapeHtml(item.item_id)}</code></td>
                      <td><strong>${escapeHtml(item.name)}</strong></td>
                      <td>$${item.final_price.toFixed(2)}</td>
                      <td><strong>$${item.net_price.toFixed(2)}</strong></td>
                      <td>${saleLink}</td>
                      <td>${statusBadge}${claimMatchBtn}${toggleRefundBtn}${ignoreBtn}</td>
                    </tr>`;
                  })
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>`;
      })
      .join("");
  }

  // Refund PDFs
  const refContainer = document.getElementById("refund-pdfs-container");
  if (!data.refund_pdfs.length) {
    refContainer.innerHTML = `<div style="color:var(--muted);font-size:0.85rem;">No refund PDFs on disk.</div>`;
  } else {
    refContainer.innerHTML = `<div style="display:flex;gap:0.5rem;flex-wrap:wrap;">
      ${data.refund_pdfs
        .map(
          (rf) =>
            `<button class="btn btn-sm" data-pdf-url="${escapeHtml(rf.pdf_url)}" data-pdf-title="${escapeHtml(rf.filename)}">${escapeHtml(rf.refund_date)} • -$${(rf.subtotal || 0).toFixed(2)} (${escapeHtml((rf.items_summary || []).join(", ") || rf.filename)})</button>`
        )
        .join("")}
    </div>`;
  }
}

function renderCatalog(data) {
  const query = (document.getElementById("catalog-search").value || "").trim().toLowerCase();
  let items = data.item_catalog || [];
  if (query) {
    items = items.filter(
      (i) => i.name.toLowerCase().includes(query) || i.item_id.toLowerCase().includes(query)
    );
  }
  const el = document.getElementById("catalog-container");
  el.innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Item ID</th>
          <th>Product Name</th>
          <th>Times Bought</th>
          <th>Min Paid</th>
          <th>Max Paid</th>
          <th>Last Paid</th>
          <th>Lowest Sale Alert</th>
          <th>Gross Spent</th>
          <th>Net Spent</th>
        </tr>
      </thead>
      <tbody>
        ${items
          .map(
            (i) => `
          <tr>
            <td><code>${escapeHtml(i.item_id)}</code></td>
            <td><strong>${escapeHtml(i.name)}</strong></td>
            <td>${i.purchase_count}</td>
            <td>$${i.min_paid.toFixed(2)}</td>
            <td>$${i.max_paid.toFixed(2)}</td>
            <td>$${i.last_paid.toFixed(2)} <span style="color:var(--muted);font-size:0.75rem;">(${escapeHtml(i.last_purchase_date)})</span></td>
            <td>${
              i.lowest_sale_alert
                ? i.source_url
                  ? `<a href="${escapeHtml(i.source_url)}" target="_blank" rel="noopener noreferrer" style="color:#34d399;font-weight:700;text-decoration:underline;">$${i.lowest_sale_alert.toFixed(2)} ↗</a>`
                  : `<strong style="color:#34d399;">$${i.lowest_sale_alert.toFixed(2)}</strong>`
                : "—"
            }</td>
            <td>$${i.total_spent.toFixed(2)}</td>
            <td><strong>$${(i.net_spent ?? i.total_spent).toFixed(2)}</strong></td>
          </tr>`
          )
          .join("")}
      </tbody>
    </table>`;
}

/* Inline Receipt Editor Modal */
function openEditReceiptModal(filename) {
  if (!dashboardState) return;
  const receipt = dashboardState.active_receipts.find((r) => r.filename === filename);
  if (!receipt) return;

  const rowsHtml = receipt.items
    .map(
      (item) => `
      <tr class="edit-item-row">
        <td><input type="text" class="edit-id" value="${escapeHtml(item.item_id)}" required /></td>
        <td><input type="text" class="edit-name" value="${escapeHtml(item.name)}" required /></td>
        <td><input type="number" step="0.01" class="edit-price" value="${item.final_price}" required /></td>
        <td><button type="button" class="btn btn-sm" onclick="this.closest('tr').remove()">Remove</button></td>
      </tr>`
    )
    .join("");

  openModal(
    `Edit Parsed Items — ${receipt.purchase_date} (${receipt.receipt_id})`,
    `<form id="edit-receipt-form" data-filename="${escapeHtml(filename)}">
       <div class="table-wrap">
         <table>
           <thead><tr><th>Item ID (Digits)</th><th>Item Name</th><th>Final Price ($)</th><th></th></tr></thead>
           <tbody id="edit-items-tbody">${rowsHtml}</tbody>
         </table>
       </div>
       <div style="margin-top:0.85rem;display:flex;justify-content:space-between;">
         <button type="button" id="btn-add-item-row" class="btn btn-sm">+ Add Item Row</button>
         <button type="submit" class="btn btn-primary">Save Receipt Changes</button>
       </div>
     </form>`
  );

  document.getElementById("btn-add-item-row").addEventListener("click", () => {
    const tr = document.createElement("tr");
    tr.className = "edit-item-row";
    tr.innerHTML = `
      <td><input type="text" class="edit-id" placeholder="1234567" required /></td>
      <td><input type="text" class="edit-name" placeholder="ITEM NAME" required /></td>
      <td><input type="number" step="0.01" class="edit-price" placeholder="19.99" required /></td>
      <td><button type="button" class="btn btn-sm" onclick="this.closest('tr').remove()">Remove</button></td>`;
    document.getElementById("edit-items-tbody").appendChild(tr);
  });

  document.getElementById("edit-receipt-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const rows = Array.from(document.querySelectorAll("#edit-items-tbody .edit-item-row"));
    const items = rows.map((r) => ({
      item_id: r.querySelector(".edit-id").value.trim(),
      name: r.querySelector(".edit-name").value.trim(),
      final_price: parseFloat(r.querySelector(".edit-price").value),
    }));
    try {
      await apiFetch(`/api/receipts/${encodeURIComponent(filename)}/items`, {
        method: "PUT",
        body: JSON.stringify({ items }),
      });
      closeModal();
      showToast("Receipt items updated!");
      await loadDashboard();
    } catch (err) {
      showToast(err.message, true);
    }
  });
}

/* Settings & Ollama Models Discovery */
async function loadSettingsAndModels() {
  try {
    const [{ settings }, ollamaData] = await Promise.all([
      apiFetch("/api/settings"),
      apiFetch("/api/ollama/models"),
    ]);

    document.getElementById("set-ollama-url").value = settings.ollama_url;
    document.getElementById("set-ollama-model").value = settings.ollama_model;
    document.getElementById("set-ollama-category-model").value = settings.ollama_category_model;
    document.getElementById("set-ollama-assistant-model").value = settings.ollama_assistant_model;
    document.getElementById("set-ollama-timeout").value = settings.ollama_timeout;

    document.getElementById("set-scraper-url").value = settings.cocoeast_base_url;
    document.getElementById("set-scraper-prefix").value = settings.scraper_path_prefix;
    document.getElementById("set-scraper-keywords").value = settings.scraper_keywords;
    document.getElementById("set-scraper-regex").value = settings.scraper_item_regex;

    document.getElementById("set-smtp-host").value = settings.smtp_host;
    document.getElementById("set-smtp-port").value = settings.smtp_port;
    document.getElementById("set-smtp-sender").value = settings.smtp_sender;
    document.getElementById("set-smtp-receiver").value = settings.smtp_receiver;
    document.getElementById("set-smtp-password").value = "";
    document.getElementById("smtp-password-status").textContent = settings.smtp_password_configured
      ? "✓ Gmail App Password is currently saved in .env (hidden for security)"
      : "⚠ No Gmail App Password currently configured";

    document.getElementById("set-price-adj-days").value = settings.price_adjustment_days;
    document.getElementById("set-return-days").value = settings.return_window_days;
    document.getElementById("set-poll-interval").value = settings.watcher_poll_interval;
    document.getElementById("set-max-pdf-mb").value = settings.max_pdf_size_mb;
    document.getElementById("set-trust-ts").value = String(settings.trust_tailscale_header);
    document.getElementById("set-ts-users").value = settings.allowed_tailscale_users;

    renderInstalledModels(ollamaData);
  } catch (err) {
    showToast(err.message, true);
  }
}

function renderInstalledModels(ollamaData) {
  installedModels = ollamaData.models || [];
  const datalist = document.getElementById("ollama-models-datalist");
  const hint = document.getElementById("ollama-models-hint");
  const chips = document.getElementById("installed-models-chips");

  if (!ollamaData.online) {
    hint.textContent = `Ollama server unreachable at ${ollamaData.endpoint} (${ollamaData.error || "offline"})`;
    datalist.innerHTML = "";
    chips.innerHTML = "";
    return;
  }

  hint.textContent = `${installedModels.length} local model(s) detected on ${ollamaData.endpoint}. Click any chip below to assign it:`;
  datalist.innerHTML = installedModels
    .map((m) => `<option value="${escapeHtml(m.name)}">${escapeHtml(m.parameter_size)} (${m.size_gb} GB)</option>`)
    .join("");

  chips.innerHTML = installedModels
    .map(
      (m) =>
        `<button type="button" class="btn btn-sm" style="margin:0.2rem;" data-pick-model="${escapeHtml(m.name)}">
          <strong>${escapeHtml(m.name)}</strong>
          <span style="color:var(--muted);font-size:0.74rem;">${escapeHtml(m.parameter_size || m.family)} • ${m.size_gb} GB</span>
        </button>`
    )
    .join("");
}

/* Upload Handler */
async function uploadFiles(fileList) {
  if (!fileList || !fileList.length) return;
  const statusEl = document.getElementById("upload-status");
  const fd = new FormData();
  for (const f of fileList) {
    fd.append("file", f, f.name);
  }
  fd.append("process_now", "true");

  statusEl.innerHTML = `<div class="pill"><span class="dot ok"></span> Uploading &amp; parsing ${fileList.length} PDF(s) with local Ollama LLM... (may take 15–60s)</div>`;
  try {
    const res = await apiFetch("/api/upload", { method: "POST", body: fd });
    const count = (res.uploads || []).length;
    statusEl.innerHTML = `<div style="color:var(--green);font-size:0.88rem;font-weight:600;">✓ Uploaded and processed ${count} PDF receipt(s)!</div>`;
    showToast(`Processed ${count} receipt(s)`);
    await loadDashboard();
  } catch (err) {
    statusEl.innerHTML = `<div style="color:var(--red);font-size:0.88rem;">Upload error: ${escapeHtml(err.message)}</div>`;
    showToast(err.message, true);
  }
}

/* Event Wiring */
document.addEventListener("DOMContentLoaded", async () => {
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }

  // Tab switching
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.add("hidden"));
      btn.classList.add("active");
      const target = btn.getAttribute("data-tab");
      document.getElementById(target).classList.remove("hidden");
      if (target === "tab-settings") loadSettingsAndModels();
    });
  });

  // Time Period filter buttons & month picker
  document.querySelectorAll(".period-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".period-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById("month-picker").value = "";
      selectedPeriod = btn.getAttribute("data-period");
      if (dashboardState) renderOverview(dashboardState);
    });
  });

  document.getElementById("month-picker").addEventListener("change", (e) => {
    const val = e.target.value;
    if (val) {
      document.querySelectorAll(".period-btn").forEach((b) => b.classList.remove("active"));
      selectedPeriod = val;
      if (dashboardState) renderOverview(dashboardState);
    }
  });

  document.getElementById("modal-close").addEventListener("click", closeModal);
  document.getElementById("modal-backdrop").addEventListener("click", (e) => {
    if (e.target.id === "modal-backdrop") closeModal();
  });

  // Delegated click handlers for PDF viewer, Claim Price Match, Full Return, Ignore, Edit receipt, Model chips
  document.body.addEventListener("click", async (e) => {
    const pdfBtn = e.target.closest("[data-pdf-url]");
    if (pdfBtn) {
      openPdfModal(pdfBtn.getAttribute("data-pdf-title") || "Receipt PDF", pdfBtn.getAttribute("data-pdf-url"));
      return;
    }

    const claimBtn = e.target.closest("[data-claim-receipt]");
    if (claimBtn) {
      const receiptId = claimBtn.getAttribute("data-claim-receipt");
      const itemId = claimBtn.getAttribute("data-claim-item");
      const claimedAttr = claimBtn.getAttribute("data-claim-val");
      const claimed = claimedAttr === null ? true : claimedAttr === "true";
      const savings = parseFloat(claimBtn.getAttribute("data-claim-savings") || "0");
      const salePrice = parseFloat(claimBtn.getAttribute("data-claim-sale") || "0");
      try {
        await apiFetch("/api/items/claim-adjustment", {
          method: "POST",
          body: JSON.stringify({
            receipt_id: receiptId,
            item_id: itemId,
            claimed,
            savings,
            sale_price: salePrice,
          }),
        });
        showToast(
          claimed
            ? `Recorded $${savings.toFixed(2)} price adjustment claimed for #${itemId}!`
            : `Removed price adjustment claim for #${itemId}`
        );
        await loadDashboard();
      } catch (err) {
        showToast(err.message, true);
      }
      return;
    }

    const refBtn = e.target.closest("[data-refund-receipt]");
    if (refBtn) {
      const receiptId = refBtn.getAttribute("data-refund-receipt");
      const itemId = refBtn.getAttribute("data-refund-item");
      const refunded = refBtn.getAttribute("data-refund-val") === "true";
      try {
        await apiFetch("/api/items/refund", {
          method: "POST",
          body: JSON.stringify({ receipt_id: receiptId, item_id: itemId, refunded }),
        });
        showToast(refunded ? `Marked item #${itemId} as full item return` : `Restored tracking for #${itemId}`);
        await loadDashboard();
      } catch (err) {
        showToast(err.message, true);
      }
      return;
    }

    const igBtn = e.target.closest("[data-ignore-receipt]");
    if (igBtn) {
      const receiptId = igBtn.getAttribute("data-ignore-receipt");
      const itemId = igBtn.getAttribute("data-ignore-item");
      const ignored = igBtn.getAttribute("data-ignore-val") === "true";
      try {
        await apiFetch("/api/items/ignore", {
          method: "POST",
          body: JSON.stringify({ receipt_id: receiptId, item_id: itemId, ignored }),
        });
        showToast(ignored ? `Ignored price drop for item #${itemId}` : `Restored price drop for #${itemId}`);
        await loadDashboard();
      } catch (err) {
        showToast(err.message, true);
      }
      return;
    }

    const editBtn = e.target.closest("[data-edit-receipt]");
    if (editBtn) {
      openEditReceiptModal(editBtn.getAttribute("data-edit-receipt"));
      return;
    }

    const modelChip = e.target.closest("[data-pick-model]");
    if (modelChip) {
      const mName = modelChip.getAttribute("data-pick-model");
      document.getElementById("set-ollama-model").value = mName;
      showToast(`Selected ${mName} as Receipt Parsing LLM`);
    }
  });

  // Login form
  document.getElementById("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = document.getElementById("login-error");
    errEl.classList.add("hidden");
    try {
      const pin = document.getElementById("login-pin").value;
      await apiFetch("/api/auth/login", { method: "POST", body: JSON.stringify({ pin }) });
      document.getElementById("login-pin").value = "";
      showAppScreen();
      await loadDashboard();
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  });

  document.getElementById("btn-logout").addEventListener("click", async () => {
    await apiFetch("/api/auth/logout", { method: "POST" });
    showLoginScreen();
  });

  document.getElementById("btn-refresh").addEventListener("click", loadDashboard);
  document.getElementById("btn-toggle-ignored").addEventListener("click", () => {
    showIgnoredDrops = !showIgnoredDrops;
    if (dashboardState) renderOverview(dashboardState);
  });

  document.getElementById("btn-run-matcher").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "Checking Deals...";
    try {
      const res = await apiFetch("/api/actions/run-matcher", { method: "POST" });
      showToast(res.ok ? "Price check completed!" : "Price check finished with warnings");
      await loadDashboard();
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "Check Prices Now";
    }
  });

  document.getElementById("btn-process-inbox").addEventListener("click", async () => {
    showToast("Processing inbox PDFs...");
    try {
      await apiFetch("/api/actions/process-inbox", { method: "POST" });
      showToast("Inbox processing complete!");
      await loadDashboard();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // Upload dropzone
  const dz = document.getElementById("upload-dropzone");
  const fi = document.getElementById("pdf-file-input");
  dz.addEventListener("click", () => fi.click());
  fi.addEventListener("change", () => uploadFiles(fi.files));
  dz.addEventListener("dragover", (e) => {
    e.preventDefault();
    dz.classList.add("dragover");
  });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
    uploadFiles(e.dataTransfer.files);
  });

  // Search filters
  document.getElementById("receipt-search").addEventListener("input", () => {
    if (dashboardState) renderReceipts(dashboardState);
  });
  document.getElementById("receipt-scope-filter").addEventListener("change", () => {
    if (dashboardState) renderReceipts(dashboardState);
  });
  document.getElementById("catalog-search").addEventListener("input", () => {
    if (dashboardState) renderCatalog(dashboardState);
  });

  // Settings presets & live tests
  document.getElementById("preset-east").addEventListener("click", () => {
    document.getElementById("set-scraper-url").value = "https://cocoeast.ca/";
    document.getElementById("set-scraper-prefix").value = "/costco-";
    document.getElementById("set-scraper-keywords").value = "sale,weekend,weekly,treasure,super";
    showToast("Applied Costco East (cocoeast.ca) preset");
  });

  document.getElementById("preset-west").addEventListener("click", () => {
    document.getElementById("set-scraper-url").value = "https://cocowest.ca/";
    document.getElementById("set-scraper-prefix").value = "/";
    document.getElementById("set-scraper-keywords").value = "sale,weekend,weekly,treasure,super,costco";
    showToast("Applied Costco West (cocowest.ca) preset — click Test Scraper Live to verify!");
  });

  document.getElementById("btn-refresh-models").addEventListener("click", async () => {
    const data = await apiFetch("/api/ollama/models");
    renderInstalledModels(data);
    showToast("Refreshed local Ollama model list");
  });

  document.getElementById("btn-test-ollama").addEventListener("click", async () => {
    const out = document.getElementById("ollama-test-output");
    const model = document.getElementById("set-ollama-model").value.trim();
    out.innerHTML = `<div class="pill">Testing ${escapeHtml(model)} on sample receipt discount line...</div>`;
    try {
      const res = await apiFetch("/api/settings/test-ollama", {
        method: "POST",
        body: JSON.stringify({ model }),
      });
      out.innerHTML = `<pre style="background:#0f172a;padding:0.7rem;border-radius:8px;font-size:0.78rem;border:1px solid var(--green);">✓ Model ${escapeHtml(res.model)} responded in ${res.elapsed_seconds}s:\n${escapeHtml(JSON.stringify(res.sample_output, null, 2))}</pre>`;
    } catch (err) {
      out.innerHTML = `<div style="color:var(--red);font-size:0.83rem;">✗ Ollama test failed: ${escapeHtml(err.message)}</div>`;
    }
  });

  document.getElementById("btn-test-scraper").addEventListener("click", async () => {
    const out = document.getElementById("scraper-test-output");
    out.innerHTML = `<div class="pill">Fetching deals website &amp; testing regex...</div>`;
    try {
      const res = await apiFetch("/api/settings/test-scraper", {
        method: "POST",
        body: JSON.stringify({
          cocoeast_base_url: document.getElementById("set-scraper-url").value.trim(),
          scraper_path_prefix: document.getElementById("set-scraper-prefix").value.trim(),
          scraper_keywords: document.getElementById("set-scraper-keywords").value.trim(),
          scraper_item_regex: document.getElementById("set-scraper-regex").value.trim(),
        }),
      });
      out.innerHTML = `<pre style="background:#0f172a;padding:0.7rem;border-radius:8px;font-size:0.78rem;border:1px solid var(--green);max-height:240px;overflow:auto;">✓ Matched ${res.matched_posts_count} sale post(s) in ${res.elapsed_seconds}s.\nInspected: ${escapeHtml(res.inspected_post || "none")}\nExtracted ${res.sample_items_count} sample item(s):\n${escapeHtml(JSON.stringify(res.sample_items, null, 2))}</pre>`;
    } catch (err) {
      out.innerHTML = `<div style="color:var(--red);font-size:0.83rem;">✗ Scraper test failed: ${escapeHtml(err.message)}</div>`;
    }
  });

  document.getElementById("btn-test-email").addEventListener("click", async () => {
    showToast("Sending test email...");
    try {
      const res = await apiFetch("/api/settings/test-email", { method: "POST" });
      showToast(`Test email sent to ${res.receiver}`);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiFetch("/api/settings", {
        method: "PUT",
        body: JSON.stringify({
          ollama_url: document.getElementById("set-ollama-url").value.trim(),
          ollama_model: document.getElementById("set-ollama-model").value.trim(),
          ollama_category_model: document.getElementById("set-ollama-category-model").value.trim(),
          ollama_assistant_model: document.getElementById("set-ollama-assistant-model").value.trim(),
          ollama_timeout: parseInt(document.getElementById("set-ollama-timeout").value, 10),
          cocoeast_base_url: document.getElementById("set-scraper-url").value.trim(),
          scraper_path_prefix: document.getElementById("set-scraper-prefix").value.trim(),
          scraper_keywords: document.getElementById("set-scraper-keywords").value.trim(),
          scraper_item_regex: document.getElementById("set-scraper-regex").value.trim(),
          smtp_host: document.getElementById("set-smtp-host").value.trim(),
          smtp_port: parseInt(document.getElementById("set-smtp-port").value, 10),
          smtp_sender: document.getElementById("set-smtp-sender").value.trim(),
          smtp_password: document.getElementById("set-smtp-password").value,
          smtp_receiver: document.getElementById("set-smtp-receiver").value.trim(),
          price_adjustment_days: parseInt(document.getElementById("set-price-adj-days").value, 10),
          return_window_days: parseInt(document.getElementById("set-return-days").value, 10),
          watcher_poll_interval: parseInt(document.getElementById("set-poll-interval").value, 10),
          max_pdf_size_mb: parseInt(document.getElementById("set-max-pdf-mb").value, 10),
          trust_tailscale_header: document.getElementById("set-trust-ts").value === "true",
          allowed_tailscale_users: document.getElementById("set-ts-users").value.trim(),
        }),
      });
      showToast("All settings saved to .env!");
      await loadSettingsAndModels();
      await loadDashboard();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("pin-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiFetch("/api/auth/change-pin", {
        method: "POST",
        body: JSON.stringify({
          current_pin: document.getElementById("cur-pin").value,
          new_pin: document.getElementById("new-pin").value,
        }),
      });
      document.getElementById("cur-pin").value = "";
      document.getElementById("new-pin").value = "";
      showToast("Dashboard access PIN updated!");
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // Initial auth check
  try {
    const auth = await apiFetch("/api/auth/status");
    if (auth.authenticated) {
      showAppScreen();
      await loadDashboard();
    } else {
      showLoginScreen();
    }
  } catch {
    showLoginScreen();
  }
});
