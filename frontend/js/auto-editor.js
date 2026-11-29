/* ============================================================
   AI Auto Editor – Frontend Controller
   ============================================================ */

(() => {
  const state = {
    jobId: null,
    parsedScript: null,
    creatorFile: null,
    aiFile: null,
    videosUploaded: false,
    timeline: null,
    pollTimer: null,
    sfxList: [],
    selectedSfx: null,
  };

  // DOM helpers
  const $ = (id) => document.getElementById(id);

  function showToast(msg, type = "info") {
    const container = $("toast-container");
    if (!container) return;
    const t = document.createElement("div");
    t.className = `toast ${type}`;
    t.textContent = msg;
    container.appendChild(t);
    setTimeout(() => t.remove(), 3500);
  }

  function showError(msg) {
    const el = $("ae-global-error");
    if (!msg) {
      el.classList.add("hidden");
      el.textContent = "";
      return;
    }
    el.textContent = msg;
    el.classList.remove("hidden");
    showToast(msg, "error");
  }

  function revealSection(id) {
    const el = $(id);
    if (!el) return;
    const wasHidden = el.classList.contains("hidden");
    el.classList.remove("hidden");
    el.classList.add("is-visible");
    if (wasHidden) {
      el.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  function setStepper(activeStep) {
    document.querySelectorAll("#ae-stepper .ae-step").forEach((el) => {
      const n = Number(el.dataset.step);
      el.classList.remove("active", "done");
      if (n < activeStep) el.classList.add("done");
      else if (n === activeStep) el.classList.add("active");
    });
  }

  function wireDropZone(zoneEl, inputEl, onFile) {
    zoneEl.addEventListener("dragover", (e) => {
      e.preventDefault();
      zoneEl.classList.add("dragover");
    });
    zoneEl.addEventListener("dragleave", () => zoneEl.classList.remove("dragover"));
    zoneEl.addEventListener("drop", (e) => {
      e.preventDefault();
      zoneEl.classList.remove("dragover");
      if (e.dataTransfer.files && e.dataTransfer.files[0]) {
        onFile(e.dataTransfer.files[0]);
      }
    });
    inputEl.addEventListener("change", () => {
      if (inputEl.files && inputEl.files[0]) {
        onFile(inputEl.files[0]);
      }
    });
  }

  // ── Init: Load languages & saved projects ──────────────────────────────────
  async function init() {
    try {
      const [langRes, projRes, sfxRes] = await Promise.all([
        fetch("/api/auto-editor/languages"),
        fetch("/api/auto-editor/jobs"),
        fetch("/api/auto-editor/sfx"),
      ]);
      if (sfxRes && sfxRes.ok) {
        const { sfx_files } = await sfxRes.json();
        state.sfxList = sfx_files || [];
        renderSfxDropdown();
      }
      if (langRes.ok) {
        const { languages } = await langRes.json();
        ["creator-lang-select", "ai-lang-select"].forEach((id) => {
          const sel = $(id);
          languages.forEach((l) => {
            const opt = document.createElement("option");
            opt.value = l.code;
            opt.textContent = `${l.name} (${l.code})`;
            sel.appendChild(opt);
          });
        });
      }
      if (projRes.ok) {
        const { jobs } = await projRes.json();
        populateProjectsDropdown(jobs || []);
      }
    } catch (e) {
      console.warn("Init fetch warning:", e);
    }
  }

  // ── A. Script Upload (File or Direct Text) ────────────────────────────────
  async function submitScriptForm(fd) {
    showError(null);
    if (state.jobId) fd.append("job_id", state.jobId);

    try {
      const res = await fetch("/api/auto-editor/upload-script", {
        method: "POST",
        body: fd,
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Script upload failed.");

      state.jobId = data.job_id;
      state.parsedScript = data.parsed_script;

      $("script-filename").textContent = data.filename;
      $("script-filename").classList.remove("hidden");
      renderParsedScript();
      setStepper(2);
      updateButtonStates();
    } catch (err) {
      showError(err.message);
    }
  }

  async function handleScriptFile(file) {
    const fd = new FormData();
    fd.append("file", file);
    await submitScriptForm(fd);
  }

  async function handleDirectScriptText() {
    const text = $("script-direct-text").value.trim();
    if (!text) {
      showError("Please paste or type your script text first.");
      return;
    }
    const fd = new FormData();
    fd.append("script_text", text);
    await submitScriptForm(fd);
  }

  function renderParsedScript() {
    const parsed = state.parsedScript;
    if (!parsed) return;
    $("script-parsed-wrap").classList.remove("hidden");
    $("script-title-label").textContent = parsed.title || "Parsed Dialogue Blocks";
    $("script-count-badge").textContent = `${parsed.segments.length} blocks`;

    const list = $("script-blocks-list");
    list.innerHTML = "";
    parsed.segments.forEach((seg, idx) => {
      const row = document.createElement("div");
      row.className = "ae-script-item";

      const num = document.createElement("span");
      num.className = "ae-order-num";
      num.textContent = `#${seg.order}`;

      const spkSel = document.createElement("select");
      spkSel.className = "ae-select";
      spkSel.innerHTML = `
        <option value="creator" ${seg.speaker === "creator" ? "selected" : ""}>Creator</option>
        <option value="ai" ${seg.speaker === "ai" ? "selected" : ""}>AI</option>
      `;
      spkSel.addEventListener("change", () => {
        state.parsedScript.segments[idx].speaker = spkSel.value;
      });

      const txt = document.createElement("textarea");
      txt.className = "ae-textarea";
      txt.value = seg.text;
      txt.addEventListener("input", () => {
        state.parsedScript.segments[idx].text = txt.value;
      });

      row.append(num, spkSel, txt);
      list.appendChild(row);
    });
  }

  // ── B. Video Upload ────────────────────────────────────────────────────────
  function setLocalVideoPreview(role, file) {
    if (role === "creator") state.creatorFile = file;
    else state.aiFile = file;
    state.videosUploaded = false;

    const wrap = $(`${role}-preview-wrap`);
    const video = $(`${role}-video-preview`);
    const meta = $(`${role}-video-meta`);
    const removeBtn = $(`${role}-remove-btn`);
    video.src = URL.createObjectURL(file);
    meta.textContent = `${file.name} · ${(file.size / (1024 * 1024)).toFixed(2)} MB`;
    wrap.classList.remove("hidden");
    if (removeBtn) removeBtn.classList.remove("hidden");
    updateButtonStates();
  }

  function clearLocalVideo(role) {
    if (role === "creator") state.creatorFile = null;
    else state.aiFile = null;
    state.videosUploaded = false;
    $(`${role}-video-input`).value = "";
    $(`${role}-video-preview`).removeAttribute("src");
    $(`${role}-preview-wrap`).classList.add("hidden");
    const removeBtn = $(`${role}-remove-btn`);
    if (removeBtn) removeBtn.classList.add("hidden");
    updateButtonStates();
  }

  function updateButtonStates() {
    $("upload-videos-btn").disabled = !(state.jobId && state.creatorFile && state.aiFile);
    $("analyze-btn").disabled = !(state.jobId && state.videosUploaded);
  }

  function uploadBothVideos() {
    if (!state.jobId || !state.creatorFile || !state.aiFile) return;
    showError(null);

    const fd = new FormData();
    fd.append("job_id", state.jobId);
    fd.append("creator_video", state.creatorFile);
    fd.append("ai_video", state.aiFile);

    const progWrap = $("video-upload-progress-wrap");
    const progBar = $("video-upload-bar");
    const progPct = $("video-upload-pct");
    progWrap.classList.remove("hidden");

    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/auto-editor/upload-videos");
    xhr.upload.addEventListener("progress", (e) => {
      if (e.lengthComputable) {
        const pct = Math.round((e.loaded / e.total) * 100);
        progBar.style.width = `${pct}%`;
        progPct.textContent = `${pct}%`;
      }
    });
    xhr.onload = () => {
      try {
        const data = JSON.parse(xhr.responseText);
        if (xhr.status >= 200 && xhr.status < 300) {
          state.videosUploaded = true;
          setStepper(3);
          updateButtonStates();
        } else {
          showError(data.detail || "Video upload failed.");
        }
      } catch {
        showError("Unexpected upload response.");
      }
    };
    xhr.onerror = () => showError("Network error during video upload.");
    xhr.send(fd);
  }

  // ── C & D. Analyze & Poll every 2s ─────────────────────────────────────────
  async function startAnalysis() {
    showError(null);
    const payload = {
      job_id: state.jobId,
      segments: state.parsedScript ? state.parsedScript.segments : null,
      creator_language: $("creator-lang-select").value,
      ai_language: $("ai-lang-select").value,
      model_size: $("model-size-select").value,
      padding_start: parseFloat($("pad-start-input").value) || 0.12,
      padding_end: parseFloat($("pad-end-input").value) || 0.15,
      code_switching: $("code-switching-toggle").checked,
      remove_gaps: $("remove-gaps-toggle").checked,
      remove_long_gaps: $("remove-gaps-toggle").checked,
      preserve_short_pauses: $("preserve-short-pauses-toggle") ? $("preserve-short-pauses-toggle").checked : true,
      silence_threshold_db: parseFloat($("silence-db-input")?.value) || -35.0,
      min_silence_duration: parseFloat($("min-silence-input")?.value) || 0.5,
      boundary_padding: parseFloat($("pad-start-input").value) || 0.08,
      creator_intro_enabled: $("creator-intro-enabled") ? $("creator-intro-enabled").checked : true,
      creator_intro_mode: "auto",
      creator_intro_seconds: parseFloat($("creator-intro-secs").value) || 0.0,
      creator_outro_enabled: $("creator-outro-enabled") ? $("creator-outro-enabled").checked : true,
      creator_outro_seconds: parseFloat($("creator-outro-secs")?.value) || 0.0,
    };

    try {
      const res = await fetch("/api/auto-editor/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Analysis failed to start.");

      $("section-sync").classList.remove("hidden");
      if ($("open-monitor-btn")) {
        $("open-monitor-btn").href = `/auto-processing.html?job_id=${encodeURIComponent(state.jobId)}`;
        $("open-monitor-btn").classList.remove("hidden");
      }
      setStepper(4);
      startPolling();
    } catch (err) {
      showError(err.message);
    }
  }

  function startPolling() {
    if (state.pollTimer) clearInterval(state.pollTimer);
    pollJob();
    state.pollTimer = setInterval(pollJob, 2000);
  }

  async function pollJob() {
    if (!state.jobId) return;
    try {
      const res = await fetch(`/api/auto-editor/jobs/${state.jobId}`);
      if (!res.ok) return;
      const job = await res.json();
      applyJobState(job);
      if (job.status === "awaiting_review" || job.status === "done" || job.status === "failed") {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
      }
    } catch (e) {
      console.warn("Polling error:", e);
    }
  }

  function applyJobState(job) {
    $("sync-status-badge").textContent = job.status;
    $("sync-stage-label").textContent = job.stage || "";
    $("sync-pct-label").textContent = `${job.progress || 0}%`;
    $("sync-progress-bar").style.width = `${job.progress || 0}%`;

    document.querySelectorAll("#ae-stage-list li").forEach((li) => {
      const idx = Number(li.dataset.idx);
      li.classList.remove("active", "done");
      if (idx < (job.stage_index || 0)) li.classList.add("done");
      else if (idx === job.stage_index) li.classList.add(job.progress === 100 ? "done" : "active");
    });

    if (job.error) showError(job.error);

    if (job.sync_report) renderSyncReport(job.sync_report);
    if (job.timeline) {
      state.timeline = job.timeline;
      renderTimeline();
      revealSection("section-timeline");
      revealSection("section-export");
      if (job.status === "awaiting_review") setStepper(5);
    }
    if (job.status === "rendering") {
      $("render-progress-wrap").classList.remove("hidden");
      $("render-stage-label").textContent = job.stage || "Rendering final MP4…";
      $("render-pct-label").textContent = `${job.progress || 0}%`;
      $("render-progress-bar").style.width = `${job.progress || 0}%`;
      $("render-final-btn").disabled = true;
      $("render-final-btn").textContent = "Rendering…";
    } else {
      $("render-final-btn").disabled = false;
      $("render-final-btn").textContent = "Render Final MP4";
    }

    if (job.status === "done" && job.result) {
      $("render-progress-wrap").classList.add("hidden");
      renderFinalResult(job.result);
      setStepper(6);
      showToast("Final MP4 rendered and ready to download.", "success");
    }
  }

  function renderSyncReport(report) {
    const box = $("sync-report-box");
    box.classList.remove("hidden");

    const showLang = (elId, info) => {
      if (!info) return;
      const el = $(elId);
      el.classList.remove("hidden");
      const extra = (info.detected_languages || [])
        .slice(1)
        .map((d) => `${d.code} (${Math.round(d.confidence * 100)}%)`)
        .join(", ");
      el.textContent = `Detected: ${info.name} (${Math.round(info.confidence * 100)}%)${extra ? " · Also: " + extra : ""}`;
    };
    showLang("creator-lang-detected", report.creator_language);
    showLang("ai-lang-detected", report.ai_language);

    const warns = (report.warnings || []).map((w) => `<li>Notice: ${w}</li>`).join("");
    box.innerHTML = `
      <div><strong>Sync Report:</strong> ${report.matched_count}/${report.total_segments} matched ·
      ${report.needs_review_count} needs review · ${report.missing_count} missing</div>
      ${warns ? `<ul>${warns}</ul>` : ""}
    `;
  }

  function fmtHMS(secs) {
    const s = Math.max(0, Number(secs) || 0);
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const rem = (s % 60).toFixed(2).padStart(5, "0");
    return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${rem}`;
  }

  function updateRealtimeDurationSummary() {
    const tl = state.timeline;
    const box = $("duration-summary-box");
    if (!tl || !box) return;

    let creatorIntro = 0;
    let creatorOutro = 0;
    let creatorDial = 0;
    let aiDial = 0;
    let cSegs = 0;
    let aSegs = 0;
    let matched = 0;
    let unmatched = 0;
    let incCount = 0;

    (tl.segments || []).forEach((seg) => {
      if (seg.status === "missing") unmatched++;
      else matched++;
      if (!seg.included || Number(seg.original_end) <= Number(seg.original_start)) return;
      incCount++;
      const dur = Math.max(0, Number(seg.original_end) - Number(seg.original_start));
      if (seg.alignment_method === "camera_intro") creatorIntro += dur;
      else if (seg.alignment_method === "camera_outro") creatorOutro += dur;
      else if (seg.speaker === "creator") { creatorDial += dur; cSegs++; }
      else { aiDial += dur; aSegs++; }
    });

    const trans = Number(tl.transition_duration) || 0;
    const overlap = trans > 0 && incCount > 1 ? (incCount - 1) * trans : 0;
    const finalEst = Math.max(0, creatorIntro + creatorOutro + creatorDial + aiDial - overlap);
    const sum = tl.duration_summary || {};
    const cOrig = Number(sum.creator_original_duration) || 0;
    const aOrig = Number(sum.ai_original_duration) || 0;
    const remSilence = Number(sum.removed_silence) || Math.max(0, cOrig + aOrig - finalEst);

    $("timeline-duration-badge").textContent = `${finalEst.toFixed(2)}s`;
    if ($("ruler-end-label")) $("ruler-end-label").textContent = `${finalEst.toFixed(2)}s`;

    box.classList.remove("hidden");
    box.innerHTML = `
      <div><strong>Duration Calculator &amp; Processing Summary</strong></div>
      <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:.45rem;font-size:.82rem;">
        <div>Creator Original: <strong>${fmtHMS(cOrig)}</strong></div>
        <div>AI Original: <strong>${fmtHMS(aOrig)}</strong></div>
        <div>Creator Dialogue Total: <strong>${fmtHMS(creatorDial)}</strong></div>
        <div>AI Dialogue Total: <strong>${fmtHMS(aiDial)}</strong></div>
        <div>Creator Intro: <strong>${fmtHMS(creatorIntro)}</strong></div>
        <div>Creator Outro: <strong>${fmtHMS(creatorOutro)}</strong></div>
        <div>Removed Silence: <strong>${fmtHMS(remSilence)}</strong></div>
        <div>Final Estimated Duration: <strong>${fmtHMS(finalEst)}</strong></div>
        <div>Segments (C / A): <strong>${cSegs} / ${aSegs}</strong> · Matched: <strong>${matched}</strong> · Missing: <strong>${unmatched}</strong></div>
      </div>
    `;
  }

  // ── E. Timeline Rendering & Editing ────────────────────────────────────────
  function renderTimeline() {
    const tl = state.timeline;
    if (!tl) return;
    $("timeline-duration-badge").textContent = `${tl.total_duration.toFixed(2)}s`;
    if ($("ruler-end-label")) $("ruler-end-label").textContent = `${tl.total_duration.toFixed(2)}s`;
    updateRealtimeDurationSummary();

    const cLane = $("track-creator");
    const aLane = $("track-ai");
    const sfxLane = $("track-sfx");
    cLane.innerHTML = "";
    aLane.innerHTML = "";
    if (sfxLane) sfxLane.innerHTML = "";

    tl.segments.forEach((seg) => {
      const blk = document.createElement("div");
      blk.className = `ae-track-block ${seg.speaker} ${seg.status === "missing" ? "missing" : ""}`;
      blk.style.flex = `${Math.max(0.5, seg.duration || 0.5)} 0 60px`;
      blk.textContent = `#${seg.segment_number} (${seg.duration.toFixed(1)}s)`;
      blk.title = seg.dialogue_text;
      blk.addEventListener("click", () => previewClip(seg.segment_number));
      (seg.speaker === "creator" ? cLane : aLane).appendChild(blk);

      if (sfxLane && seg.alignment_method === "camera_outro" && state.selectedSfx && seg.included) {
        const sfxBlk = document.createElement("div");
        sfxBlk.className = "ae-track-block sfx";
        sfxBlk.style.marginLeft = "auto";
        sfxBlk.style.flex = `${Math.max(0.5, seg.duration || 0.5)} 0 90px`;
        sfxBlk.textContent = `SFX: ${state.selectedSfx.filename} (${seg.duration.toFixed(1)}s)`;
        sfxBlk.addEventListener("click", previewOutroWithSfx);
        sfxLane.appendChild(sfxBlk);
      }
    });

    if ($("preview-outro-sfx-btn")) {
      const hasOutro = tl.segments.some((s) => s.alignment_method === "camera_outro" && s.included);
      $("preview-outro-sfx-btn").disabled = !(state.selectedSfx && hasOutro);
    }

    const list = $("timeline-segments-list");
    list.innerHTML = "";
    tl.segments.forEach((seg, idx) => {
      const card = document.createElement("div");
      card.className = `ae-seg-card status-${seg.status}`;

      card.innerHTML = `
        <div class="ae-seg-top">
          <div class="ae-seg-badges">
            <strong>#${seg.segment_number}</strong>
            <span class="ae-badge-speaker ${seg.speaker}">${seg.speaker.toUpperCase()}</span>
            <span class="ae-badge-status ${seg.status}">${seg.status.replace("_", " ")} (${Math.round(seg.confidence * 100)}%)</span>
            <span class="ae-pill">Out: ${seg.output_start.toFixed(2)}s → ${seg.output_end.toFixed(2)}s</span>
          </div>
          <div class="ae-timeline-actions">
            <button class="btn btn-ghost btn-up" type="button" title="Move up">Up</button>
            <button class="btn btn-ghost btn-down" type="button" title="Move down">Down</button>
            <button class="btn btn-secondary btn-prev" type="button">Preview</button>
          </div>
        </div>
        <div class="ae-seg-controls">
          <div class="ae-field">
            <label>Source Start (s)</label>
            <input type="number" step="0.05" min="0" class="ae-input inp-start" value="${seg.original_start}" />
          </div>
          <div class="ae-field">
            <label>Source End (s)</label>
            <input type="number" step="0.05" min="0" class="ae-input inp-end" value="${seg.original_end}" />
          </div>
          <div class="ae-field">
            <label>Include</label>
            <select class="ae-select inp-inc">
              <option value="true" ${seg.included ? "selected" : ""}>Included</option>
              <option value="false" ${!seg.included ? "selected" : ""}>Excluded</option>
            </select>
          </div>
        </div>
        <div class="ae-field">
          <label>Subtitle / Text Overlay (Burned into Video)</label>
          <textarea class="ae-textarea inp-sub-text">${seg.subtitle_text !== null && seg.subtitle_text !== undefined ? seg.subtitle_text : seg.dialogue_text}</textarea>
        </div>
        <div class="ae-video-meta">Script Dialogue: ${seg.dialogue_text}</div>
        ${seg.matched_transcription ? `<div class="ae-video-meta">ASR Match: "${seg.matched_transcription}"</div>` : ""}
        ${seg.notes ? `<div class="ae-video-meta">Note: ${seg.notes}</div>` : ""}
      `;

      card.querySelector(".inp-start").addEventListener("change", (e) => {
        seg.original_start = parseFloat(e.target.value) || 0;
        updateRealtimeDurationSummary();
      });
      card.querySelector(".inp-end").addEventListener("change", (e) => {
        seg.original_end = parseFloat(e.target.value) || 0;
        updateRealtimeDurationSummary();
      });
      card.querySelector(".inp-inc").addEventListener("change", (e) => {
        seg.included = e.target.value === "true";
        updateRealtimeDurationSummary();
      });
      card.querySelector(".inp-sub-text").addEventListener("input", (e) => {
        seg.subtitle_text = e.target.value;
      });
      card.querySelector(".btn-prev").addEventListener("click", () => previewClip(seg.segment_number));
      card.querySelector(".btn-up").addEventListener("click", () => moveSegment(idx, -1));
      card.querySelector(".btn-down").addEventListener("click", () => moveSegment(idx, 1));

      list.appendChild(card);
    });
  }

  function moveSegment(idx, delta) {
    const arr = state.timeline.segments;
    const target = idx + delta;
    if (target < 0 || target >= arr.length) return;
    [arr[idx], arr[target]] = [arr[target], arr[idx]];
    renderTimeline();
  }

  function previewClip(segNum) {
    showError(null);
    const seg = (state.timeline?.segments || []).find((s) => s.segment_number === segNum);
    if (!seg || Number(seg.original_end) <= Number(seg.original_start)) {
      showError(`Segment #${segNum} has Source Start/End of 0 -> 0. Enter valid timestamps first to preview.`);
      return;
    }
    const box = $("clip-preview-box");
    const player = $("clip-preview-player");
    $("clip-preview-title").textContent = `Previewing Segment #${segNum} (${seg.original_start}s → ${seg.original_end}s)`;
    player.onerror = () => showError(`Could not load preview for Segment #${segNum}.`);
    player.src = `/api/auto-editor/jobs/${state.jobId}/clip/${segNum}?start=${encodeURIComponent(seg.original_start)}&end=${encodeURIComponent(seg.original_end)}&t=${Date.now()}`;
    box.classList.remove("hidden");
    player.load();
    player.play().catch(() => {});
  }

  async function saveTimeline(approve = false) {
    if (!state.jobId || !state.timeline) return;
    showError(null);
    try {
      const res = await fetch(`/api/auto-editor/jobs/${state.jobId}/timeline`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          approved: approve ? true : state.timeline.approved,
          segments: state.timeline.segments,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Failed to save timeline.");
      state.timeline = data;
      renderTimeline();
      if (approve) setStepper(6);
    } catch (err) {
      showError(err.message);
    }
  }

  // ── F. Final Render & Export ───────────────────────────────────────────────
  async function renderFinalVideo() {
    if (!state.jobId) return;
    showError(null);
    const hasIncluded = (state.timeline?.segments || []).some(
      (s) => s.included && Number(s.original_end) > Number(s.original_start)
    );
    if (!hasIncluded) {
      showError(
        "No included segments have valid timestamps yet. Either select the spoken language manually and re-run Analyze, or set Source Start/End and Include = Included on at least one segment."
      );
      return;
    }
    await saveTimeline(true);

    const payload = {
      resolution: $("export-resolution").value,
      aspect_ratio: $("export-aspect").value,
      aspect_fit_mode: $("export-aspect-mode").value,
      transition_duration: parseFloat($("export-transition").value) || 0,
      subtitle_mode: $("export-sub-mode").value,
      subtitle_output: $("export-sub-output").value,
      target_language: $("export-target-lang").value.trim() || null,
      remove_gaps: $("remove-gaps-toggle").checked,
      outro_sfx_id: state.selectedSfx ? state.selectedSfx.sfx_id : null,
      outro_sfx_volume: (parseFloat($("sfx-volume-slider")?.value) || 100) / 100.0,
      outro_original_audio_volume: (parseFloat($("outro-orig-volume-slider")?.value) || 100) / 100.0,
      outro_sfx_fade_in: parseFloat($("sfx-fade-in-input")?.value) || 0.0,
      outro_sfx_fade_out: parseFloat($("sfx-fade-out-input")?.value) || 0.3,
    };

    try {
      $("render-progress-wrap").classList.remove("hidden");
      $("render-stage-label").textContent = "Starting render…";
      $("render-pct-label").textContent = "5%";
      $("render-progress-bar").style.width = "5%";
      $("render-final-btn").disabled = true;
      $("render-final-btn").textContent = "Rendering…";
      $("final-result-box").classList.add("hidden");

      const res = await fetch(`/api/auto-editor/jobs/${state.jobId}/render`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Render failed to start.");
      $("section-sync").classList.remove("hidden");
      startPolling();
    } catch (err) {
      $("render-progress-wrap").classList.add("hidden");
      $("render-final-btn").disabled = false;
      $("render-final-btn").textContent = "Render Final MP4";
      showError(err.message);
    }
  }

  function renderFinalResult(result) {
    const box = $("final-result-box");
    const player = $("final-video-player");
    const dlMp4 = $("download-mp4-btn");
    const dlSrt = $("download-srt-btn");
    const editBtn = $("edit-manually-btn");
    const metaEl = $("final-render-meta");

    const mp4Url = `${result.download_url}&t=${Date.now()}`;
    player.src = mp4Url;
    dlMp4.href = result.download_url;
    if (editBtn && state.jobId) {
      editBtn.href = `/manual-editor.html?job_id=${encodeURIComponent(state.jobId)}`;
    }
    if (metaEl) {
      const dur = result.duration ? `${Number(result.duration).toFixed(2)}s` : "";
      const dims = result.width && result.height ? `${result.width}x${result.height}` : (result.resolution || "");
      metaEl.textContent = [dur, dims].filter(Boolean).join(" · ");
    }

    if (result.srt_download_url) {
      dlSrt.href = result.srt_download_url;
      dlSrt.classList.remove("hidden");
    } else {
      dlSrt.classList.add("hidden");
    }
    box.classList.remove("hidden");
  }

  async function loadSavedProject() {
    const jid = $("saved-projects-select").value;
    if (!jid) return;
    showError(null);
    state.jobId = jid;
    try {
      const res = await fetch(`/api/auto-editor/jobs/${jid}`);
      if (!res.ok) throw new Error("Could not load project.");
      const job = await res.json();
      if (job.parsed_script) {
        state.parsedScript = job.parsed_script;
        renderParsedScript();
      }
      if (job.creator_video && job.ai_video) {
        state.videosUploaded = true;
        updateButtonStates();
      }
      if (job.intro_outro_settings) {
        const io = job.intro_outro_settings;
        if ($("creator-intro-enabled")) $("creator-intro-enabled").checked = !!io.intro_enabled;
        if ($("creator-intro-slider")) $("creator-intro-slider").value = io.intro_seconds;
        if ($("creator-intro-secs")) $("creator-intro-secs").value = io.intro_seconds;
        if ($("creator-outro-enabled")) $("creator-outro-enabled").checked = !!io.outro_enabled;
        if ($("creator-outro-slider")) $("creator-outro-slider").value = io.outro_seconds;
        if ($("creator-outro-secs")) $("creator-outro-secs").value = io.outro_seconds;
        if ($("sfx-volume-slider")) {
          const sv = Math.round((io.sfx_volume ?? 1.0) * 100);
          $("sfx-volume-slider").value = sv;
          $("sfx-volume-label").textContent = `${sv}%`;
        }
        if ($("outro-orig-volume-slider")) {
          const ov = Math.round((io.outro_original_audio_volume ?? 1.0) * 100);
          $("outro-orig-volume-slider").value = ov;
          $("outro-orig-volume-label").textContent = `${ov}%`;
        }
        if ($("sfx-fade-in-input")) $("sfx-fade-in-input").value = io.sfx_fade_in ?? 0.0;
        if ($("sfx-fade-out-input")) $("sfx-fade-out-input").value = io.sfx_fade_out ?? 0.3;
        if (io.sfx_id) {
          state.selectedSfx = {
            sfx_id: io.sfx_id,
            filename: io.sfx_filename || io.sfx_id,
            duration: io.sfx_duration || 0,
            preview_url: `/api/auto-editor/sfx/${io.sfx_id}`,
          };
          renderSfxSelectionUI();
        }
        syncIntroOutroControlStates();
      }
      $("section-sync").classList.remove("hidden");
      applyJobState(job);
    } catch (err) {
      showError(err.message);
    }
  }

  // Event bindings
  wireDropZone($("script-drop-zone"), $("script-file-input"), handleScriptFile);
  wireDropZone($("creator-drop-zone"), $("creator-video-input"), (f) => setLocalVideoPreview("creator", f));
  wireDropZone($("ai-drop-zone"), $("ai-video-input"), (f) => setLocalVideoPreview("ai", f));

  $("parse-direct-script-btn").addEventListener("click", handleDirectScriptText);
  $("upload-videos-btn").addEventListener("click", uploadBothVideos);
  $("analyze-btn").addEventListener("click", startAnalysis);
  $("save-timeline-btn").addEventListener("click", () => saveTimeline(false));
  $("approve-timeline-btn").addEventListener("click", () => saveTimeline(true));
  $("render-final-btn").addEventListener("click", renderFinalVideo);
  $("rerender-ai-btn")?.addEventListener("click", renderFinalVideo);
  $("load-project-btn").addEventListener("click", loadSavedProject);
  $("close-clip-preview").addEventListener("click", () => {
    $("clip-preview-player").pause();
    $("clip-preview-box").classList.add("hidden");
  });

  // Quick language chips <-> select sync
  document.querySelectorAll(".ae-quick-langs").forEach((group) => {
    const selId = group.dataset.targetSelect;
    const sel = $(selId);
    if (!sel) return;
    group.querySelectorAll(".ae-lang-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        sel.value = chip.dataset.lang;
        group.querySelectorAll(".ae-lang-chip").forEach((c) => c.classList.remove("active"));
        chip.classList.add("active");
      });
    });
    sel.addEventListener("change", () => {
      group.querySelectorAll(".ae-lang-chip").forEach((c) => {
        c.classList.toggle("active", c.dataset.lang === sel.value);
      });
    });
  });

  // Stepper click-to-scroll
  document.querySelectorAll("#ae-stepper .ae-step").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = $(btn.dataset.target);
      if (target && !target.classList.contains("hidden")) {
        target.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    });
  });

  function populateProjectsDropdown(jobs) {
    const sel = $("saved-projects-select");
    if (!sel) return;
    sel.innerHTML = `<option value="">Load saved project…</option>`;
    jobs.forEach((j) => {
      const opt = document.createElement("option");
      opt.value = j.job_id;
      opt.textContent = `${j.title || j.job_id.slice(0, 8)} (${j.status})`;
      sel.appendChild(opt);
    });
  }

  async function refreshProjectsDropdown() {
    try {
      const res = await fetch("/api/auto-editor/jobs");
      if (res.ok) {
        const { jobs } = await res.json();
        populateProjectsDropdown(jobs || []);
      }
    } catch {}
  }

  async function clearSavedProjects(singleJobId = null) {
    showError(null);
    const url = singleJobId
      ? `/api/auto-editor/jobs/${encodeURIComponent(singleJobId)}`
      : "/api/auto-editor/jobs";
    try {
      const res = await fetch(url, { method: "DELETE" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Failed to clear saved projects.");
      if (!singleJobId || state.jobId === singleJobId) {
        state.jobId = null;
        state.timeline = null;
        $("section-sync").classList.add("hidden");
        $("section-timeline").classList.add("hidden");
        $("section-export").classList.add("hidden");
      }
      await refreshProjectsDropdown();
      showToast(data.message || "Saved projects cleared.", "success");
    } catch (err) {
      showError(err.message);
    }
  }

  // Modals: Saved Projects & Settings
  async function openProjectsModal() {
    $("projects-modal").classList.remove("hidden");
    const list = $("projects-modal-list");
    list.innerHTML = `<p class="drop-sub">Loading saved projects…</p>`;
    try {
      const res = await fetch("/api/auto-editor/jobs");
      const { jobs } = await res.json();
      if (!jobs || !jobs.length) {
        list.innerHTML = `<p class="drop-sub">No saved projects yet. Upload a script to start.</p>`;
        return;
      }
      list.innerHTML = "";
      jobs.forEach((j) => {
        const item = document.createElement("div");
        item.className = "ae-modal-project-item";
        item.innerHTML = `
          <div>
            <strong>${j.title || j.job_id.slice(0, 8)}</strong>
            <div class="ae-video-meta">${j.status} · ${j.stage || ""}</div>
          </div>
          <div style="display:flex;gap:.4rem;">
            <button class="btn btn-secondary ae-mini-btn btn-open-proj" type="button">Open</button>
            <button class="btn btn-ghost ae-mini-btn btn-del-proj" type="button">Delete</button>
          </div>
        `;
        item.querySelector(".btn-open-proj").addEventListener("click", () => {
          $("saved-projects-select").value = j.job_id;
          $("projects-modal").classList.add("hidden");
          loadSavedProject();
        });
        item.querySelector(".btn-del-proj").addEventListener("click", async () => {
          await clearSavedProjects(j.job_id);
          openProjectsModal();
        });
        list.appendChild(item);
      });
    } catch {
      list.innerHTML = `<p class="drop-sub">Failed to load saved projects.</p>`;
    }
  }

  $("clear-projects-btn")?.addEventListener("click", async () => {
    const selectedId = $("saved-projects-select")?.value;
    if (selectedId) {
      await clearSavedProjects(selectedId);
    } else {
      if (!confirm("Clear all saved projects?")) return;
      await clearSavedProjects(null);
    }
  });
  $("modal-clear-all-projects")?.addEventListener("click", async () => {
    if (!confirm("Clear all saved projects?")) return;
    await clearSavedProjects(null);
    openProjectsModal();
  });

  $("open-projects-modal-btn")?.addEventListener("click", openProjectsModal);
  $("close-projects-modal")?.addEventListener("click", () => $("projects-modal").classList.add("hidden"));
  $("open-settings-modal-btn")?.addEventListener("click", () => $("settings-modal").classList.remove("hidden"));
  $("close-settings-modal")?.addEventListener("click", () => $("settings-modal").classList.add("hidden"));
  $("save-settings-btn")?.addEventListener("click", () => {
    $("model-size-select").value = $("pref-model").value;
    $("creator-intro-secs").value = $("pref-intro").value;
    $("settings-modal").classList.add("hidden");
    showToast("Studio defaults applied.", "success");
  });

  $("creator-remove-btn")?.addEventListener("click", () => clearLocalVideo("creator"));
  $("ai-remove-btn")?.addEventListener("click", () => clearLocalVideo("ai"));

  // Intro & Outro bidirectional slider <-> number <-> toggle + live timeline sync
  let introOutroTimer = null;
  function syncIntroOutroControlStates() {
    const iOn = $("creator-intro-enabled")?.checked ?? true;
    const oOn = $("creator-outro-enabled")?.checked ?? true;
    if ($("creator-intro-slider")) $("creator-intro-slider").disabled = !iOn;
    if ($("creator-intro-secs")) $("creator-intro-secs").disabled = !iOn;
    if ($("creator-outro-slider")) $("creator-outro-slider").disabled = !oOn;
    if ($("creator-outro-secs")) $("creator-outro-secs").disabled = !oOn;
  }

  // Outro Sound Effect upload, selection, controls & preview
  function renderSfxDropdown() {
    const sel = $("sfx-select");
    if (!sel) return;
    const cur = state.selectedSfx ? state.selectedSfx.sfx_id : sel.value;
    sel.innerHTML = `<option value="">None (No sound effect)</option>`;
    state.sfxList.forEach((s) => {
      const opt = document.createElement("option");
      opt.value = s.sfx_id;
      opt.textContent = `${s.filename} (${s.duration}s)`;
      sel.appendChild(opt);
    });
    if (cur) sel.value = cur;
  }

  function renderSfxSelectionUI() {
    const infoWrap = $("sfx-info-wrap");
    const label = $("sfx-meta-label");
    const audio = $("sfx-audio-preview");
    const prevBtn = $("preview-outro-sfx-btn");
    const sel = $("sfx-select");

    if (state.selectedSfx) {
      if (sel) sel.value = state.selectedSfx.sfx_id;
      if (label) label.textContent = `${state.selectedSfx.filename} · ${state.selectedSfx.duration}s`;
      if (audio) audio.src = state.selectedSfx.preview_url;
      infoWrap?.classList.remove("hidden");
      if (prevBtn) prevBtn.disabled = !(state.jobId && state.timeline);
    } else {
      if (sel) sel.value = "";
      if (audio) audio.removeAttribute("src");
      infoWrap?.classList.add("hidden");
      if (prevBtn) prevBtn.disabled = true;
    }
    if (state.timeline) renderTimeline();
  }

  async function handleSfxUpload(file) {
    if (!file) return;
    showError(null);
    const fd = new FormData();
    fd.append("file", file);
    if (state.jobId) fd.append("job_id", state.jobId);
    try {
      const res = await fetch("/api/auto-editor/upload-sfx", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Sound effect upload failed.");
      state.sfxList.unshift(data);
      state.selectedSfx = data;
      renderSfxDropdown();
      renderSfxSelectionUI();
      scheduleIntroOutroUpdate();
      showToast(`Uploaded ${data.filename}`, "success");
    } catch (err) {
      showError(err.message);
    }
  }

  function previewOutroWithSfx() {
    if (!state.jobId || !state.timeline) return;
    showError(null);
    const sfxId = state.selectedSfx ? state.selectedSfx.sfx_id : "";
    const sv = (parseFloat($("sfx-volume-slider")?.value) || 100) / 100.0;
    const ov = (parseFloat($("outro-orig-volume-slider")?.value) || 100) / 100.0;
    const fi = parseFloat($("sfx-fade-in-input")?.value) || 0.0;
    const fo = parseFloat($("sfx-fade-out-input")?.value) || 0.3;

    const box = $("clip-preview-box");
    const player = $("clip-preview-player");
    $("clip-preview-title").textContent = "Previewing Creator Outro + Sound Effect";
    player.onerror = () => showError("Could not load Outro + SFX preview.");
    player.src = `/api/auto-editor/jobs/${state.jobId}/outro-preview?sfx_id=${encodeURIComponent(sfxId)}&sfx_volume=${sv}&orig_volume=${ov}&fade_in=${fi}&fade_out=${fo}&t=${Date.now()}`;
    box.classList.remove("hidden");
    player.load();
    player.play().catch(() => {});
  }

  $("sfx-file-input")?.addEventListener("change", (e) => {
    if (e.target.files && e.target.files[0]) handleSfxUpload(e.target.files[0]);
  });
  $("sfx-select")?.addEventListener("change", (e) => {
    const id = e.target.value;
    state.selectedSfx = state.sfxList.find((s) => s.sfx_id === id) || null;
    renderSfxSelectionUI();
    scheduleIntroOutroUpdate();
  });
  $("sfx-remove-btn")?.addEventListener("click", () => {
    state.selectedSfx = null;
    if ($("sfx-file-input")) $("sfx-file-input").value = "";
    renderSfxSelectionUI();
    scheduleIntroOutroUpdate();
  });
  $("sfx-volume-slider")?.addEventListener("input", (e) => {
    if ($("sfx-volume-label")) $("sfx-volume-label").textContent = `${e.target.value}%`;
    scheduleIntroOutroUpdate();
  });
  $("outro-orig-volume-slider")?.addEventListener("input", (e) => {
    if ($("outro-orig-volume-label")) $("outro-orig-volume-label").textContent = `${e.target.value}%`;
    scheduleIntroOutroUpdate();
  });
  $("sfx-fade-in-input")?.addEventListener("change", scheduleIntroOutroUpdate);
  $("sfx-fade-out-input")?.addEventListener("change", scheduleIntroOutroUpdate);
  $("preview-outro-sfx-btn")?.addEventListener("click", previewOutroWithSfx);

  async function pushIntroOutroToTimeline() {
    if (!state.jobId || !state.timeline) return;
    showError(null);
    const payload = {
      intro_enabled: $("creator-intro-enabled")?.checked ?? true,
      intro_seconds: parseFloat($("creator-intro-secs")?.value) || 0,
      outro_enabled: $("creator-outro-enabled")?.checked ?? true,
      outro_seconds: parseFloat($("creator-outro-secs")?.value) || 0,
      sfx_id: state.selectedSfx ? state.selectedSfx.sfx_id : null,
      sfx_filename: state.selectedSfx ? state.selectedSfx.filename : null,
      sfx_duration: state.selectedSfx ? state.selectedSfx.duration : null,
      sfx_volume: (parseFloat($("sfx-volume-slider")?.value) || 100) / 100.0,
      outro_original_audio_volume: (parseFloat($("outro-orig-volume-slider")?.value) || 100) / 100.0,
      sfx_fade_in: parseFloat($("sfx-fade-in-input")?.value) || 0.0,
      sfx_fade_out: parseFloat($("sfx-fade-out-input")?.value) || 0.3,
    };
    try {
      const res = await fetch(`/api/auto-editor/jobs/${state.jobId}/intro-outro`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Invalid Intro/Outro duration.");
      state.timeline = data;
      renderTimeline();
    } catch (err) {
      showError(err.message);
    }
  }

  function scheduleIntroOutroUpdate() {
    syncIntroOutroControlStates();
    if (!state.jobId || !state.timeline) return;
    if (introOutroTimer) clearTimeout(introOutroTimer);
    introOutroTimer = setTimeout(pushIntroOutroToTimeline, 220);
  }

  [
    ["creator-intro-enabled", "change"],
    ["creator-outro-enabled", "change"],
  ].forEach(([id, evt]) => $(id)?.addEventListener(evt, scheduleIntroOutroUpdate));

  [
    ["creator-intro-slider", "creator-intro-secs", 0, 10],
    ["creator-outro-slider", "creator-outro-secs", 0, 15],
  ].forEach(([sliderId, numId, minV, maxV]) => {
    const sl = $(sliderId);
    const nm = $(numId);
    sl?.addEventListener("input", () => {
      if (nm) nm.value = sl.value;
      scheduleIntroOutroUpdate();
    });
    nm?.addEventListener("input", () => {
      let v = parseFloat(nm.value);
      if (Number.isNaN(v)) v = 0;
      v = Math.max(minV, Math.min(maxV, v));
      if (sl) sl.value = String(v);
      scheduleIntroOutroUpdate();
    });
  });

  syncIntroOutroControlStates();

  if (window.location.hash === "#projects") openProjectsModal();
  if (window.location.hash === "#settings") $("settings-modal")?.classList.remove("hidden");
  const urlJobId = new URLSearchParams(window.location.search).get("job_id");
  if (urlJobId) {
    setTimeout(() => {
      $("saved-projects-select").value = urlJobId;
      loadSavedProject();
    }, 300);
  }

  init();
})();
