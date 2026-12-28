// Plain JavaScript UI for the Large CSV Validation Engine.

const state = {
  mode: "upload", // "upload" or "local"
  fileHeaders: {}, // { "orders.csv": ["order_id", "customer_id", ...] }
  currentJobId: null,
  currentReport: null,
  pollTimer: null,
};

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function validateJsonBox(textareaId, badgeId) {
  const text = document.getElementById(textareaId).value.trim();
  const badge = document.getElementById(badgeId);
  if (!text) {
    badge.textContent = "Empty (OK)";
    badge.classList.remove("invalid");
    return {};
  }
  try {
    const parsed = JSON.parse(text);
    if (typeof parsed !== "object" || Array.isArray(parsed) || parsed === null) {
      throw new Error("Must be JSON object");
    }
    badge.textContent = "Valid JSON";
    badge.classList.remove("invalid");
    return parsed;
  } catch {
    badge.textContent = "Invalid JSON";
    badge.classList.add("invalid");
    return null;
  }
}

function setMode(mode) {
  state.mode = mode;
  document.getElementById("modeUploadBtn").classList.toggle("active", mode === "upload");
  document.getElementById("modeLocalBtn").classList.toggle("active", mode === "local");
  document.getElementById("uploadSection").classList.toggle("hidden", mode !== "upload");
  document.getElementById("localSection").classList.toggle("hidden", mode !== "local");
}

function populateJoinDropdowns() {
  const fileNames = Object.keys(state.fileHeaders);
  const srcFile = document.getElementById("srcFileSelect");
  const tgtFile = document.getElementById("tgtFileSelect");

  const optionsHtml = [`<option value="">Select file...</option>`]
    .concat(fileNames.map((f) => `<option value="${escapeHtml(f)}">${escapeHtml(f)}</option>`))
    .join("");
  srcFile.innerHTML = optionsHtml;
  tgtFile.innerHTML = optionsHtml;
  updateColDropdown("srcFileSelect", "srcColSelect");
  updateColDropdown("tgtFileSelect", "tgtColSelect");
  renderJsonHints();
}

// Guess a sensible default type from a column name (only used for quick UI templates).
function guessTypeFromName(colName) {
  const name = colName.toLowerCase();
  if (name.includes("email")) return "email";
  if (name.includes("date") || name.endsWith("_at")) return "date";
  if (name.startsWith("is_") || name.startsWith("has_") || name.includes("active")) return "boolean";
  if (name.includes("amount") || name.includes("price") || name.includes("total") || name.includes("rate")) return "float";
  if (name.endsWith("_id") || name === "id" || name.includes("qty") || name.includes("quantity") || name.includes("count")) return "integer";
  return "string";
}

function formatJsonBox(textareaId, badgeId) {
  const errBox = document.getElementById("formError");
  const parsed = validateJsonBox(textareaId, badgeId);
  if (parsed === null) {
    errBox.textContent = "Fix invalid JSON syntax before formatting.";
    return;
  }
  errBox.textContent = "";
  document.getElementById(textareaId).value = JSON.stringify(parsed, null, 2);
  validateJsonBox(textareaId, badgeId);
}

// Add clickable autocomplete chips under all 3 JSON textareas based on loaded CSV headers.
function renderJsonHints() {
  const fileNames = Object.keys(state.fileHeaders);
  const mandatoryHints = document.getElementById("mandatoryHints");
  const joinHints = document.getElementById("joinHints");
  const typesHints = document.getElementById("typesHints");

  if (!fileNames.length) {
    mandatoryHints.innerHTML = "";
    joinHints.innerHTML = "";
    typesHints.innerHTML = "";
    return;
  }

  // 1. Mandatory column chips: clicking adds "col" into that file's comma-separated list.
  const mChips = [];
  for (const file of fileNames) {
    for (const col of state.fileHeaders[file].slice(0, 8)) {
      mChips.push(
        `<button type="button" class="hint-chip" data-action="add-mandatory" data-file="${escapeHtml(file)}" data-col="${escapeHtml(col)}">+ ${escapeHtml(file)}: ${escapeHtml(col)}</button>`
      );
    }
  }
  mandatoryHints.innerHTML = mChips.join("");

  // 2. Smart Key Join suggestions when two files share the exact same column name (e.g. customer_id).
  const jChips = [];
  for (const fileA of fileNames) {
    for (const fileB of fileNames) {
      if (fileA === fileB) continue;
      for (const col of state.fileHeaders[fileA]) {
        if (col.toLowerCase().includes("id") && state.fileHeaders[fileB].includes(col)) {
          jChips.push(
            `<button type="button" class="hint-chip" data-action="add-join" data-src-file="${escapeHtml(fileA)}" data-tgt-file="${escapeHtml(fileB)}" data-col="${escapeHtml(col)}">+ ${escapeHtml(col)}, ${escapeHtml(fileA)} → ${escapeHtml(fileB)}</button>`
          );
        }
      }
    }
  }
  joinHints.innerHTML = jChips.join("");

  // 3. Column type chips: clicking adds {file: {col: guessedType}} directly into typesJson.
  const tChips = [];
  for (const file of fileNames) {
    for (const col of state.fileHeaders[file]) {
      const guessed = guessTypeFromName(col);
      if (guessed === "string") continue;
      tChips.push(
        `<button type="button" class="hint-chip" data-action="add-type" data-file="${escapeHtml(file)}" data-col="${escapeHtml(col)}" data-type="${guessed}">+ ${escapeHtml(file)}.${escapeHtml(col)}: ${guessed}</button>`
      );
    }
  }
  typesHints.innerHTML = tChips.join("");

  // Wire click handlers on all generated hint chips.
  document.querySelectorAll(".hint-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const action = chip.dataset.action;
      if (action === "add-mandatory") {
        const current = validateJsonBox("mandatoryJson", "mandatoryStatus") || {};
        const file = chip.dataset.file;
        const col = chip.dataset.col;
        const existing = (current[file] || "").split(",").map((c) => c.trim()).filter(Boolean);
        if (!existing.includes(col)) existing.push(col);
        current[file] = existing.join(", ");
        document.getElementById("mandatoryJson").value = JSON.stringify(current, null, 2);
        validateJsonBox("mandatoryJson", "mandatoryStatus");
      } else if (action === "add-join") {
        const current = validateJsonBox("joinsJson", "joinsStatus") || {};
        const col = chip.dataset.col;
        current[`${col}, ${chip.dataset.srcFile}`] = `${col}, ${chip.dataset.tgtFile}`;
        document.getElementById("joinsJson").value = JSON.stringify(current, null, 2);
        validateJsonBox("joinsJson", "joinsStatus");
      } else if (action === "add-type") {
        const current = validateJsonBox("typesJson", "typesStatus") || {};
        const file = chip.dataset.file;
        if (!current[file] || typeof current[file] !== "object") current[file] = {};
        current[file][chip.dataset.col] = chip.dataset.type;
        document.getElementById("typesJson").value = JSON.stringify(current, null, 2);
        validateJsonBox("typesJson", "typesStatus");
      }
    });
  });
}

async function ensureHeadersLoaded() {
  if (Object.keys(state.fileHeaders).length) return true;
  if (state.mode === "local") {
    const paths = document.getElementById("localPathsInput").value.trim();
    if (paths) {
      await inspectLocalHeaders();
      return Object.keys(state.fileHeaders).length > 0;
    }
  }
  document.getElementById("formError").textContent =
    "Select CSV files first (or click 'Load Sample PK/FK Data' / 'Read Headers').";
  return false;
}

async function autoFillMandatoryTemplate() {
  if (!(await ensureHeadersLoaded())) return;
  const fileNames = Object.keys(state.fileHeaders);
  const template = {};
  for (const file of fileNames) {
    template[file] = state.fileHeaders[file].join(", ");
  }
  document.getElementById("formError").textContent = "";
  document.getElementById("mandatoryJson").value = JSON.stringify(template, null, 2);
  validateJsonBox("mandatoryJson", "mandatoryStatus");
}

async function autoFillTypesTemplate() {
  if (!(await ensureHeadersLoaded())) return;
  const fileNames = Object.keys(state.fileHeaders);
  const template = {};
  for (const file of fileNames) {
    const map = {};
    for (const col of state.fileHeaders[file]) {
      const guessed = guessTypeFromName(col);
      if (guessed !== "string") map[col] = guessed;
    }
    if (Object.keys(map).length) template[file] = map;
  }
  if (!Object.keys(template).length) {
    document.getElementById("formError").textContent =
      "No obvious numeric/date/email column names detected — add overrides manually.";
    return;
  }
  document.getElementById("formError").textContent = "";
  document.getElementById("typesJson").value = JSON.stringify(template, null, 2);
  validateJsonBox("typesJson", "typesStatus");
}

function updateColDropdown(fileSelectId, colSelectId) {
  const fileName = document.getElementById(fileSelectId).value;
  const cols = state.fileHeaders[fileName] || [];
  document.getElementById(colSelectId).innerHTML = [`<option value="">Select column...</option>`]
    .concat(cols.map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`))
    .join("");
}

// Read only the first 64 KB of each browser-selected CSV to grab header names (never loads 500 MB!).
async function readUploadedHeaders(fileList) {
  state.fileHeaders = {};
  const chips = [];
  for (const file of fileList) {
    const sizeMB = (file.size / (1024 * 1024)).toFixed(2);
    chips.push(`<span class="chip">${escapeHtml(file.name)} (${sizeMB} MB)</span>`);

    const sliceText = await file.slice(0, 65536).text();
    const firstLine = sliceText.split(/\r?\n/)[0] || "";
    const cols = firstLine
      .replace(/^\uFEFF/, "")
      .split(",")
      .map((c) => c.trim().replace(/^"|"$/g, ""))
      .filter(Boolean);
    state.fileHeaders[file.name] = cols;
  }
  document.getElementById("selectedFilesList").innerHTML = chips.join("");
  populateJoinDropdowns();
}

async function inspectLocalHeaders() {
  const paths = document
    .getElementById("localPathsInput")
    .value.split("\n")
    .map((p) => p.trim())
    .filter(Boolean);
  if (!paths.length) return;

  const res = await fetch("/api/validate/inspect-local", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ file_paths: paths }),
  });
  const data = await res.json();
  if (!res.ok) {
    document.getElementById("formError").textContent = data.detail || "Failed to read headers.";
    return;
  }
  document.getElementById("formError").textContent = "";
  state.fileHeaders = data.headers;
  populateJoinDropdowns();
}

function addJoinFromBuilder() {
  const srcFile = document.getElementById("srcFileSelect").value;
  const srcCol = document.getElementById("srcColSelect").value;
  const tgtFile = document.getElementById("tgtFileSelect").value;
  const tgtCol = document.getElementById("tgtColSelect").value;
  if (!srcFile || !srcCol || !tgtFile || !tgtCol) return;

  const current = validateJsonBox("joinsJson", "joinsStatus") || {};
  current[`${srcCol}, ${srcFile}`] = `${tgtCol}, ${tgtFile}`;
  document.getElementById("joinsJson").value = JSON.stringify(current, null, 2);
  validateJsonBox("joinsJson", "joinsStatus");
}

async function loadSamplePreset() {
  const res = await fetch("/api/sample-preset");
  const data = await res.json();
  if (!data.file_paths.length) {
    document.getElementById("formError").textContent =
      "No sample CSVs found yet. Run scripts/generate_sample_data.py first.";
    return;
  }

  setMode("local");
  document.getElementById("localPathsInput").value = data.file_paths.join("\n");
  document.getElementById("mandatoryJson").value = JSON.stringify(data.mandatory_columns, null, 2);
  document.getElementById("joinsJson").value = JSON.stringify(data.key_joins, null, 2);
  document.getElementById("typesJson").value = JSON.stringify(data.column_types, null, 2);
  state.fileHeaders = data.headers;
  populateJoinDropdowns();

  validateJsonBox("mandatoryJson", "mandatoryStatus");
  validateJsonBox("joinsJson", "joinsStatus");
  validateJsonBox("typesJson", "typesStatus");
  document.getElementById("formError").textContent = "";
}

async function runValidation() {
  const errBox = document.getElementById("formError");
  errBox.textContent = "";

  const mandatory = validateJsonBox("mandatoryJson", "mandatoryStatus");
  const joins = validateJsonBox("joinsJson", "joinsStatus");
  const primaryKeys = validateJsonBox("primaryKeysJson", "primaryKeysStatus");
  const types = validateJsonBox("typesJson", "typesStatus");
  if (mandatory === null || joins === null || primaryKeys === null || types === null) {
    errBox.textContent = "Please fix invalid JSON before running validation.";
    return;
  }

  const matchThreshold = Number(document.getElementById("matchThresholdInput").value);
  const threshold = Number.isNaN(matchThreshold) ? 95 : matchThreshold;
  const chunkRows = Number(document.getElementById("chunkRowsInput").value) || 10000;
  const caseInsensitive = document.getElementById("caseInsensitiveCheck").checked;
  const btn = document.getElementById("runValidationBtn");
  btn.disabled = true;

  try {
    let res;
    if (state.mode === "upload") {
      const files = document.getElementById("csvFileInput").files;
      if (!files.length) {
        errBox.textContent = "Please select at least one CSV file.";
        btn.disabled = false;
        return;
      }
      const formData = new FormData();
      for (const file of files) {
        formData.append("files", file);
      }
      formData.append("mandatory_columns", JSON.stringify(mandatory));
      formData.append("key_joins", JSON.stringify(joins));
      formData.append("primary_keys", JSON.stringify(primaryKeys));
      formData.append("column_types", JSON.stringify(types));
      formData.append("relationship_match_threshold", String(threshold));
      formData.append("chunk_rows", String(chunkRows));
      formData.append("case_insensitive_duplicates", String(caseInsensitive));

      res = await fetch("/api/validate/upload", { method: "POST", body: formData });
    } else {
      const paths = document
        .getElementById("localPathsInput")
        .value.split("\n")
        .map((p) => p.trim())
        .filter(Boolean);
      if (!paths.length) {
        errBox.textContent = "Please enter at least one local CSV path.";
        btn.disabled = false;
        return;
      }
      res = await fetch("/api/validate/local", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          file_paths: paths,
          mandatory_columns: mandatory,
          key_joins: joins,
          primary_keys: primaryKeys,
          column_types: types,
          relationship_match_threshold: threshold,
          chunk_rows: chunkRows,
          case_insensitive_duplicates: caseInsensitive,
        }),
      });
    }

    const data = await res.json();
    if (!res.ok) {
      errBox.textContent = data.detail || "Could not start validation job.";
      btn.disabled = false;
      return;
    }

    state.currentJobId = data.jobId;
    document.getElementById("resultsSection").classList.add("hidden");
    document.getElementById("progressCard").classList.remove("hidden");
    document.getElementById("progressJobId").textContent = data.jobId;
    pollJob(data.jobId);
  } catch (err) {
    errBox.textContent = err.message;
    btn.disabled = false;
  }
}

function pollJob(jobId) {
  clearInterval(state.pollTimer);
  state.pollTimer = setInterval(async () => {
    const res = await fetch(`/api/jobs/${jobId}`);
    const job = await res.json();

    if (job.status === "running") {
      const p = job.progress || {};
      const rows = (p.currentFileRows || 0).toLocaleString();
      document.getElementById("progressText").textContent = p.currentFile
        ? `Processing ${p.currentFile}: ${rows} rows | Live RAM: ${p.memoryMB || 0} MB`
        : "Preparing validation engine...";
      return;
    }

    clearInterval(state.pollTimer);
    document.getElementById("progressCard").classList.add("hidden");
    document.getElementById("runValidationBtn").disabled = false;

    if (job.status === "failed") {
      document.getElementById("formError").textContent = `Validation failed: ${job.error}`;
      return;
    }

    await loadJobResults(jobId);
  }, 700);
}

async function loadJobResults(jobId) {
  const [reportRes, logRes] = await Promise.all([
    fetch(`/api/jobs/${jobId}/report`),
    fetch(`/api/jobs/${jobId}/log`),
  ]);
  const report = await reportRes.json();
  const logText = await logRes.text();

  state.currentReport = report;
  renderResults(report, logText);
  document.getElementById("resultsSection").classList.remove("hidden");
}

function renderResults(report, logText) {
  const s = report.summary;
  const kpis = [
    ["Files Validated", s.totalFiles],
    ["Total Data Rows", s.totalDataRows.toLocaleString()],
    ["Total Errors", s.totalErrors.toLocaleString()],
    ["Duration", `${report.durationSeconds}s`],
    ["Peak RAM", `${s.peakMemoryMB} MB`],
  ];
  document.getElementById("kpiGrid").innerHTML = kpis
    .map(
      ([label, val]) => `
        <div class="kpi-card">
          <div class="kpi-label">${escapeHtml(label)}</div>
          <div class="kpi-value">${escapeHtml(val)}</div>
        </div>
      `
    )
    .join("");

  document.getElementById("fileSummaryBody").innerHTML = report.fileSummaries
    .map(
      (f) => `
        <tr>
          <td><strong>${escapeHtml(f.fileName)}</strong></td>
          <td>${f.fileSizeMB}</td>
          <td>${f.totalDataRows.toLocaleString()}</td>
          <td>${f.duplicateRows.toLocaleString()}</td>
          <td>${f.emptyMandatoryValues.toLocaleString()}</td>
          <td>${f.invalidTypeValues.toLocaleString()}</td>
          <td>${f.invalidDateValues.toLocaleString()}</td>
          <td>${f.missingKeyValues.toLocaleString()}</td>
          <td>${f.durationSeconds}</td>
        </tr>
      `
    )
    .join("");

  const joinCard = document.getElementById("joinSummaryCard");
  if (!report.joinSummaries.length) {
    joinCard.classList.add("hidden");
  } else {
    joinCard.classList.remove("hidden");
    document.getElementById("joinSummaryBody").innerHTML = report.joinSummaries
      .map(
        (j) => `
          <tr>
            <td>${escapeHtml(j.source)}</td>
            <td>${escapeHtml(j.target)}</td>
            <td>${(j.totalValidSourceRows ?? j.uniqueSourceValues).toLocaleString()}</td>
            <td>${(j.matchedSourceRows ?? 0).toLocaleString()}</td>
            <td><strong>${j.missingUniqueKeys.toLocaleString()}</strong></td>
            <td>${j.matchPercentage ?? 0}% <span class="muted">(&ge;${j.thresholdPercentage ?? 95}%)</span></td>
            <td><span class="status-badge status-${escapeHtml(j.status || "PASS")}">${escapeHtml(j.status || "PASS")}</span></td>
          </tr>
        `
      )
      .join("");
  }

  // Error filter dropdown
  const types = Object.keys(s.errorsByType || {});
  const filter = document.getElementById("errorTypeFilter");
  filter.innerHTML = [`<option value="All">All Error Types (${s.totalErrors.toLocaleString()})</option>`]
    .concat(
      types.map((t) => `<option value="${escapeHtml(t)}">${escapeHtml(t)} (${s.errorsByType[t].toLocaleString()})</option>`)
    )
    .join("");

  renderErrorTable("All");
  document.getElementById("logViewer").textContent = logText;
  document.getElementById("jsonViewer").textContent = JSON.stringify(report, null, 2);
}

function renderErrorTable(filterType) {
  const report = state.currentReport;
  if (!report) return;

  const filtered =
    filterType === "All"
      ? report.errors
      : report.errors.filter((e) => e.ErrorType === filterType);

  document.getElementById("errorCountNote").textContent = report.summary.errorSamplesTruncated
    ? `Showing ${filtered.length} sampled error(s) (capped per file/type; exact totals in JSON summary).`
    : `Showing ${filtered.length} error(s).`;

  if (!filtered.length) {
    document.getElementById("errorsTableBody").innerHTML =
      `<tr><td colspan="3" style="text-align:center;color:#15803d;padding:20px;">No errors found!</td></tr>`;
    return;
  }

  document.getElementById("errorsTableBody").innerHTML = filtered
    .map((err) => {
      const detail = err.missingReference || err.message || JSON.stringify(err);
      return `
        <tr>
          <td><span class="err-badge">${escapeHtml(err.ErrorType)}</span></td>
          <td>${escapeHtml(err.fileName)}</td>
          <td>${escapeHtml(detail)}</td>
        </tr>
      `;
    })
    .join("");
}

function switchResultTab(tab) {
  document.getElementById("errorsPane").classList.toggle("hidden", tab !== "errors");
  document.getElementById("logPane").classList.toggle("hidden", tab !== "log");
  document.getElementById("jsonPane").classList.toggle("hidden", tab !== "json");
  document.getElementById("tabErrors").classList.toggle("active", tab === "errors");
  document.getElementById("tabLog").classList.toggle("active", tab === "log");
  document.getElementById("tabJson").classList.toggle("active", tab === "json");
}

// Wire events
document.getElementById("modeUploadBtn").addEventListener("click", () => setMode("upload"));
document.getElementById("modeLocalBtn").addEventListener("click", () => setMode("local"));
document.getElementById("csvFileInput").addEventListener("change", (e) => readUploadedHeaders(e.target.files));
document.getElementById("inspectHeadersBtn").addEventListener("click", inspectLocalHeaders);
document.getElementById("srcFileSelect").addEventListener("change", () => updateColDropdown("srcFileSelect", "srcColSelect"));
document.getElementById("tgtFileSelect").addEventListener("change", () => updateColDropdown("tgtFileSelect", "tgtColSelect"));
document.getElementById("addJoinBtn").addEventListener("click", addJoinFromBuilder);
document.getElementById("loadSampleBtn").addEventListener("click", loadSamplePreset);
document.getElementById("runValidationBtn").addEventListener("click", runValidation);

document.getElementById("mandatoryJson").addEventListener("input", () => validateJsonBox("mandatoryJson", "mandatoryStatus"));
document.getElementById("joinsJson").addEventListener("input", () => validateJsonBox("joinsJson", "joinsStatus"));
document.getElementById("primaryKeysJson").addEventListener("input", () => validateJsonBox("primaryKeysJson", "primaryKeysStatus"));
document.getElementById("typesJson").addEventListener("input", () => validateJsonBox("typesJson", "typesStatus"));

document.getElementById("autoFillMandatoryBtn").addEventListener("click", autoFillMandatoryTemplate);
document.getElementById("autoFillTypesBtn").addEventListener("click", autoFillTypesTemplate);
document.getElementById("formatMandatoryBtn").addEventListener("click", () => formatJsonBox("mandatoryJson", "mandatoryStatus"));
document.getElementById("formatJoinsBtn").addEventListener("click", () => formatJsonBox("joinsJson", "joinsStatus"));
document.getElementById("formatTypesBtn").addEventListener("click", () => formatJsonBox("typesJson", "typesStatus"));

document.getElementById("errorTypeFilter").addEventListener("change", (e) => renderErrorTable(e.target.value));
document.getElementById("tabErrors").addEventListener("click", () => switchResultTab("errors"));
document.getElementById("tabLog").addEventListener("click", () => switchResultTab("log"));
document.getElementById("tabJson").addEventListener("click", () => switchResultTab("json"));

document.getElementById("downloadReportBtn").addEventListener("click", () => {
  if (state.currentJobId) window.location.href = `/api/jobs/${state.currentJobId}/report/download`;
});
document.getElementById("downloadLogBtn").addEventListener("click", () => {
  if (state.currentJobId) window.location.href = `/api/jobs/${state.currentJobId}/log/download`;
});
