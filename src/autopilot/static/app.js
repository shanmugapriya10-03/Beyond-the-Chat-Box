async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || "API Error");
  }
  return res.json();
}

function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function statusPill(status) {
  if (status === "COMPLETED") return "pill pill-ok";
  if (status === "HELD_FOR_REVIEW" || status === "DUPLICATE_SKIPPED") return "pill pill-warn";
  return "pill pill-danger";
}

document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
  });
});

async function refreshMetrics() {
  const m = await api("/api/metrics");
  document.getElementById("pill-llm").textContent = `Model: ${m.llm_provider}`;
  const wBtn = document.getElementById("btn-watcher");
  wBtn.textContent = m.watcher_enabled ? "Watcher: ON" : "Watcher: PAUSED";
  wBtn.className = m.watcher_enabled ? "pill pill-ok" : "pill pill-warn";

  document.getElementById("m-saved").textContent = `${m.total_manual_minutes_saved.toFixed(1)} min`;
  document.getElementById("m-speedup").textContent =
    `Automated in ${m.total_automated_seconds.toFixed(2)}s (${m.speedup_factor}x faster)`;

  document.getElementById("m-runs").textContent = m.total_runs;
  document.getElementById("m-held").textContent =
    `${m.held_for_review} held · ${m.quarantined_items} quarantined · ${m.duplicates_prevented} deduped`;

  const totalRows = m.expenses_logged + m.events_scheduled + m.reimbursements_filed;
  document.getElementById("m-sheets").textContent = `${totalRows} rows`;
  document.getElementById("m-sheets-sub").textContent =
    `${m.expenses_logged} expenses · ${m.events_scheduled} events · ${m.reimbursements_filed} claims`;

  document.getElementById("m-actions").textContent = `${m.ics_events_created + m.messages_routed} acts`;
  document.getElementById("m-actions-sub").textContent =
    `${m.ics_events_created} .ics invites · ${m.messages_routed} messages routed`;

  const icsList = document.getElementById("ics-list");
  if (m.ics_files.length === 0) {
    icsList.innerHTML = `<div class="item-box muted">No .ics events created yet. Seed sample inbox or submit an event request.</div>`;
  } else {
    icsList.innerHTML = m.ics_files
      .map(
        (f) => `
        <div class="item-box">
          <div class="item-top">
            <span class="code">${esc(f)}</span>
            <a class="btn btn-primary" href="/api/calendar/${encodeURIComponent(f)}">Download .ics</a>
          </div>
        </div>`
      )
      .join("");
  }
}

async function refreshRuns() {
  const runs = await api("/api/runs");
  const held = runs.filter((r) => r.status === "HELD_FOR_REVIEW");
  const heldEl = document.getElementById("held-list");
  if (held.length === 0) {
    heldEl.innerHTML = `<div class="item-box muted">No items currently held for review.</div>`;
  } else {
    heldEl.innerHTML = held
      .map(
        (r) => `
        <div class="item-box" style="border-color: rgba(245, 158, 11, 0.7);">
          <div class="item-top">
            <span class="item-title">${esc(r.source_filename)}</span>
            <span class="pill pill-warn">HELD FOR REVIEW</span>
          </div>
          <p class="muted" style="margin:6px 0;">${esc(r.summary)}</p>
          <div class="tags">${Object.entries(r.extracted_data)
            .map(([k, v]) => `<span class="tag">${esc(k)}: ${esc(v)}</span>`)
            .join("")}</div>
          <div class="row" style="margin-top:10px;">
            <button class="btn btn-ok" onclick="decideHeld('${esc(r.run_id)}', true)">Approve & Execute Actions</button>
            <button class="btn btn-danger" onclick="decideHeld('${esc(r.run_id)}', false)">Reject</button>
          </div>
        </div>`
      )
      .join("");
  }

  const runsEl = document.getElementById("runs-list");
  if (runs.length === 0) {
    runsEl.innerHTML = `<div class="item-box muted">Inbox is clear. Click "Seed 5 Sample Club Items" to watch Autopilot act end-to-end.</div>`;
    return;
  }
  runsEl.innerHTML = runs
    .slice(0, 12)
    .map(
      (r) => `
      <div class="item-box">
        <div class="item-top">
          <span class="item-title">${esc(r.source_filename)}</span>
          <span class="${statusPill(r.status)}">${esc(r.status)}</span>
        </div>
        <div class="tags">
          <span class="tag">${esc(r.category)}</span>
          <span class="tag">Routed: ${esc(r.routing_target)}</span>
          <span class="tag">Saved ${r.manual_minutes_saved}m in ${(r.elapsed_seconds * 1000).toFixed(1)}ms</span>
        </div>
        <p class="muted" style="margin:6px 0 4px;">${esc(r.summary)}</p>
        <div class="muted" style="font-size:12px;">
          ${r.actions.map((a) => `<div>• <strong>${esc(a.tool)}</strong> → <span class="code">${esc(a.target)}</span></div>`).join("")}
        </div>
      </div>`
    )
    .join("");
}

window.decideHeld = async function (runId, approved) {
  await api(`/api/runs/${runId}/review`, {
    method: "POST",
    body: JSON.stringify({
      approved,
      reviewer: "club-treasurer@campus.edu",
      note: approved ? "Confirmed Demo Day AV rental." : "Declined expense.",
    }),
  });
  await refreshAll();
};

async function refreshSheet() {
  const sheet = document.getElementById("sheet-select").value;
  document.getElementById("sheet-download").href = `/api/sheets/${encodeURIComponent(sheet)}/download`;
  const data = await api(`/api/sheets/${encodeURIComponent(sheet)}`);
  const rows = data.rows || [];
  const wrap = document.getElementById("sheet-table-wrap");
  if (rows.length === 0) {
    wrap.innerHTML = `<p class="muted">No rows in ${esc(sheet)} yet.</p>`;
    return;
  }
  const cols = Object.keys(rows[0]);
  wrap.innerHTML = `
    <table>
      <thead><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead>
      <tbody>
        ${rows.map((r) => `<tr>${cols.map((c) => `<td>${esc(r[c])}</td>`).join("")}</tr>`).join("")}
      </tbody>
    </table>
  `;
}

async function refreshOutbox() {
  const msgs = await api("/api/outbox");
  const el = document.getElementById("outbox-list");
  if (msgs.length === 0) {
    el.innerHTML = `<div class="item-box muted">No routed notifications yet.</div>`;
    return;
  }
  el.innerHTML = msgs
    .slice(0, 15)
    .map(
      (m) => `
      <div class="item-box">
        <div class="item-top">
          <span class="item-title">${esc(m.subject)}</span>
          <span class="tag">${esc(m.recipient_role)} → ${esc(m.recipient_address)}</span>
        </div>
        <pre style="white-space:pre-wrap;font-size:12px;color:#cbd5e1;margin:6px 0 0;">${esc(m.body)}</pre>
      </div>`
    )
    .join("");
}

async function refreshMemory() {
  const mem = await api("/api/memory");
  document.getElementById("budgets-list").innerHTML = mem.budgets
    .map((b) => {
      const pct = Math.min(100, Math.round((b.spent_usd / b.monthly_limit_usd) * 100));
      return `
      <div class="item-box">
        <div class="item-top">
          <span class="item-title">${esc(b.expense_category)}</span>
          <span class="code">$${b.spent_usd.toFixed(2)} / $${b.monthly_limit_usd.toFixed(2)} (${pct}%)</span>
        </div>
        <div class="progress-track"><div class="progress-fill" style="width:${pct}%"></div></div>
      </div>`;
    })
    .join("");

  document.getElementById("vendors-list").innerHTML = mem.vendors
    .map(
      (v) => `
      <div class="item-box">
        <div class="item-top">
          <span class="item-title">${esc(v.vendor_name)}</span>
          <span class="tag">${esc(v.expense_category)} · seen ${v.seen_count}x</span>
        </div>
      </div>`
    )
    .join("");
}

document.getElementById("btn-seed").addEventListener("click", async () => {
  await api("/api/inbox/seed", { method: "POST" });
  await refreshAll();
});

document.getElementById("btn-scan-now").addEventListener("click", async () => {
  await api("/api/inbox/scan", { method: "POST" });
  await refreshAll();
});

document.getElementById("btn-watcher").addEventListener("click", async () => {
  await api("/api/watcher/toggle", { method: "POST" });
  await refreshMetrics();
});

document.getElementById("btn-preset-event").addEventListener("click", () => {
  document.getElementById("intake-filename").value = "spring_kickoff_event.txt";
  document.getElementById("intake-content").value =
    "Event: Club Spring Kickoff & Pizza Social\nDate: 2026-12-20\nStart: 18:00\nEnd: 20:00\nLocation: Student Union Ballroom B\nOrganizer: Maya Chen\nAudience: All Students\nDescription: Welcome night, lightning talks, and project team signups.";
});

document.getElementById("intake-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  await api("/api/inbox/submit", {
    method: "POST",
    body: JSON.stringify({
      filename: document.getElementById("intake-filename").value.trim(),
      content: document.getElementById("intake-content").value,
    }),
  });
  e.target.reset();
  await refreshAll();
});

document.getElementById("sheet-select").addEventListener("change", refreshSheet);
document.getElementById("btn-refresh").addEventListener("click", refreshAll);

async function refreshAll() {
  await Promise.all([
    refreshMetrics(),
    refreshRuns(),
    refreshSheet(),
    refreshOutbox(),
    refreshMemory(),
  ]);
}

refreshAll();
setInterval(refreshAll, 4000);
