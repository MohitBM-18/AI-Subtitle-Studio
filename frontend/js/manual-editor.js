/* ============================================================
   Manual Video Editor – Real Timeline & FFmpeg Export
   ============================================================ */
(() => {
  const $ = (id) => document.getElementById(id);
  const jobId = new URLSearchParams(window.location.search).get("job_id");

  const state = {
    job: null,
    timeline: null,
    selectedIdx: -1,
    undoStack: [],
    redoStack: [],
    sfxList: [],
    pollTimer: null,
  };

  function showToast(msg, type = "info") {
    const c = $("toast-container");
    if (!c) return;
    const t = document.createElement("div");
    t.className = `toast ${type}`;
    t.textContent = msg;
    c.appendChild(t);
    setTimeout(() => t.remove(), 3200);
  }

  function showError(msg) {
    const el = $("me-error");
    if (!msg) {
      el.classList.add("hidden");
      return;
    }
    el.textContent = msg;
    el.classList.remove("hidden");
  }

  function fmtTC(secs) {
    const s = Math.max(0, Number(secs) || 0);
    const m = Math.floor(s / 60);
    const r = (s % 60).toFixed(2).padStart(5, "0");
    return `${String(m).padStart(2, "0")}:${r}`;
  }

  function pushUndo() {
    if (!state.timeline) return;
    state.undoStack.push(JSON.stringify(state.timeline.segments));
    if (state.undoStack.length > 40) state.undoStack.shift();
    state.redoStack = [];
    updateUndoRedoButtons();
  }

  function updateUndoRedoButtons() {
    $("me-undo-btn").disabled = state.undoStack.length === 0;
    $("me-redo-btn").disabled = state.redoStack.length === 0;
  }

  function recomputeLocalOutputTimes() {
    if (!state.timeline) return;
    let cursor = 0;
    let introDur = 0;
    let outroDur = 0;
    state.timeline.segments.forEach((seg, idx) => {
      seg.segment_number = idx + 1;
      const dur = seg.included ? Math.max(0, Number(seg.original_end) - Number(seg.original_start)) : 0;
      seg.duration = Number(dur.toFixed(3));
      seg.output_start = Number(cursor.toFixed(3));
      seg.output_end = Number((cursor + dur).toFixed(3));
      cursor += dur;
      if (seg.alignment_method === "camera_intro") introDur += dur;
      if (seg.alignment_method === "camera_outro") outroDur += dur;
    });
    state.timeline.total_duration = Number(cursor.toFixed(3));
    $("me-dur-total").textContent = `Total: ${cursor.toFixed(2)}s`;
    $("me-dur-intro").textContent = `Intro: ${introDur.toFixed(2)}s`;
    $("me-dur-outro").textContent = `Outro: ${outroDur.toFixed(2)}s`;
  }

  function renderTracks() {
    recomputeLocalOutputTimes();
    const vLane = $("me-video-lane");
    const aLane = $("me-audio-lane");
    vLane.innerHTML = "";
    aLane.innerHTML = "";

    state.timeline.segments.forEach((seg, idx) => {
      if (!seg.included) return;
      const flexVal = Math.max(0.4, seg.duration || 0.4);
      const isSel = idx === state.selectedIdx;
      const roleClass =
        seg.alignment_method === "camera_intro"
          ? "intro"
          : seg.alignment_method === "camera_outro"
          ? "outro"
          : "";

      const vBlk = document.createElement("div");
      vBlk.className = `me-clip ${roleClass} ${isSel ? "selected" : ""}`;
      vBlk.style.flex = `${flexVal} 0 80px`;
      vBlk.innerHTML = `
        <span>#${seg.segment_number} ${seg.alignment_method === "camera_intro" ? "Intro" : seg.alignment_method === "camera_outro" ? "Outro" : seg.speaker.toUpperCase()}</span>
        <span class="me-clip-meta">${seg.output_start.toFixed(1)}s–${seg.output_end.toFixed(1)}s (${seg.duration.toFixed(1)}s)</span>
      `;
      vBlk.addEventListener("click", () => selectClip(idx));
      vLane.appendChild(vBlk);

      const aBlk = document.createElement("div");
      aBlk.className = `me-clip ${isSel ? "selected" : ""}`;
      aBlk.style.flex = `${flexVal} 0 80px`;
      const volPct = seg.muted ? "MUTED" : `${Math.round((seg.volume ?? 1) * 100)}%`;
      const sfxTag = seg.sfx_id ? " + SFX" : "";
      aBlk.innerHTML = `
        <span>Vol ${volPct}${sfxTag}</span>
        <span class="me-clip-meta">${seg.duration.toFixed(1)}s</span>
      `;
      aBlk.addEventListener("click", () => selectClip(idx));
      aLane.appendChild(aBlk);
    });
  }

  function selectClip(idx) {
    state.selectedIdx = idx;
    renderTracks();
    const seg = state.timeline.segments[idx];
    if (!seg) {
      $("me-inspector-empty").classList.remove("hidden");
      $("me-inspector-body").classList.add("hidden");
      $("me-selected-badge").textContent = "Select a clip";
      return;
    }
    $("me-inspector-empty").classList.add("hidden");
    $("me-inspector-body").classList.remove("hidden");
    $("me-selected-badge").textContent = `#${seg.segment_number} · ${seg.speaker.toUpperCase()}`;

    $("me-start-input").value = seg.original_start;
    $("me-end-input").value = seg.original_end;
    const vPct = Math.round((seg.volume ?? 1.0) * 100);
    $("me-vol-slider").value = vPct;
    $("me-vol-label").textContent = `${vPct}%`;
    $("me-mute-toggle").checked = !!seg.muted;
    $("me-sfx-select").value = seg.sfx_id || "";
    const svPct = Math.round((seg.sfx_volume ?? 1.0) * 100);
    $("me-sfx-vol-slider").value = svPct;
    $("me-sfx-vol-label").textContent = `${svPct}%`;
    $("me-sub-input").value = seg.subtitle_text ?? seg.dialogue_text ?? "";

    // Jump video preview to this clip's output_start
    const vid = $("me-video-player");
    if (vid.readyState >= 1 && Number.isFinite(seg.output_start)) {
      vid.currentTime = Math.min(vid.duration || seg.output_start, seg.output_start);
    }
  }

  // Video transport & playhead sync
  const player = $("me-video-player");
  player.addEventListener("timeupdate", () => {
    const cur = player.currentTime || 0;
    const dur = player.duration || state.timeline?.total_duration || 1;
    $("me-timecode").textContent = `${fmtTC(cur)} / ${fmtTC(dur)}`;
    const pct = Math.min(100, Math.max(0, (cur / dur) * 100));
    $("me-seek-bar").value = pct;
    $("me-playhead").style.left = `${pct}%`;
  });

  $("me-play-btn").addEventListener("click", () => {
    if (player.paused) player.play().catch(() => {});
    else player.pause();
  });
  $("me-frame-back").addEventListener("click", () => {
    player.pause();
    player.currentTime = Math.max(0, (player.currentTime || 0) - 1 / 30);
  });
  $("me-frame-fwd").addEventListener("click", () => {
    player.pause();
    player.currentTime = Math.min(player.duration || 9999, (player.currentTime || 0) + 1 / 30);
  });
  $("me-seek-bar").addEventListener("input", (e) => {
    const dur = player.duration || 0;
    if (dur > 0) player.currentTime = (parseFloat(e.target.value) / 100) * dur;
  });

  // Inspector edits
  $("me-start-input").addEventListener("change", (e) => {
    const seg = state.timeline?.segments[state.selectedIdx];
    if (!seg) return;
    pushUndo();
    seg.original_start = Math.max(0, parseFloat(e.target.value) || 0);
    renderTracks();
  });
  $("me-end-input").addEventListener("change", (e) => {
    const seg = state.timeline?.segments[state.selectedIdx];
    if (!seg) return;
    pushUndo();
    seg.original_end = Math.max(seg.original_start + 0.05, parseFloat(e.target.value) || 0);
    renderTracks();
  });
  $("me-vol-slider").addEventListener("input", (e) => {
    const seg = state.timeline?.segments[state.selectedIdx];
    if (!seg) return;
    $("me-vol-label").textContent = `${e.target.value}%`;
    seg.volume = parseFloat(e.target.value) / 100.0;
    renderTracks();
  });
  $("me-mute-toggle").addEventListener("change", (e) => {
    const seg = state.timeline?.segments[state.selectedIdx];
    if (!seg) return;
    pushUndo();
    seg.muted = e.target.checked;
    renderTracks();
  });
  $("me-sfx-select").addEventListener("change", (e) => {
    const seg = state.timeline?.segments[state.selectedIdx];
    if (!seg) return;
    pushUndo();
    seg.sfx_id = e.target.value || null;
    renderTracks();
  });
  $("me-sfx-vol-slider").addEventListener("input", (e) => {
    const seg = state.timeline?.segments[state.selectedIdx];
    if (!seg) return;
    $("me-sfx-vol-label").textContent = `${e.target.value}%`;
    seg.sfx_volume = parseFloat(e.target.value) / 100.0;
  });
  $("me-sub-input").addEventListener("input", (e) => {
    const seg = state.timeline?.segments[state.selectedIdx];
    if (!seg) return;
    seg.subtitle_text = e.target.value;
  });

  $("me-move-left").addEventListener("click", () => {
    const i = state.selectedIdx;
    if (i <= 0) return;
    pushUndo();
    const arr = state.timeline.segments;
    [arr[i - 1], arr[i]] = [arr[i], arr[i - 1]];
    selectClip(i - 1);
  });
  $("me-move-right").addEventListener("click", () => {
    const i = state.selectedIdx;
    const arr = state.timeline?.segments || [];
    if (i < 0 || i >= arr.length - 1) return;
    pushUndo();
    [arr[i], arr[i + 1]] = [arr[i + 1], arr[i]];
    selectClip(i + 1);
  });
  $("me-split-btn").addEventListener("click", () => {
    const i = state.selectedIdx;
    const seg = state.timeline?.segments[i];
    if (!seg || seg.original_end - seg.original_start < 0.3) {
      showError("Clip is too short to split.");
      return;
    }
    pushUndo();
    const mid = Number(((seg.original_start + seg.original_end) / 2).toFixed(3));
    const clone = JSON.parse(JSON.stringify(seg));
    seg.original_end = mid;
    clone.original_start = mid;
    state.timeline.segments.splice(i + 1, 0, clone);
    selectClip(i);
    showToast("Clip split into two segments.", "success");
  });
  $("me-delete-btn").addEventListener("click", () => {
    const i = state.selectedIdx;
    if (i < 0) return;
    pushUndo();
    state.timeline.segments.splice(i, 1);
    selectClip(-1);
    showToast("Clip removed from manual timeline.", "success");
  });

  $("me-undo-btn").addEventListener("click", () => {
    if (!state.undoStack.length) return;
    state.redoStack.push(JSON.stringify(state.timeline.segments));
    state.timeline.segments = JSON.parse(state.undoStack.pop());
    updateUndoRedoButtons();
    selectClip(-1);
  });
  $("me-redo-btn").addEventListener("click", () => {
    if (!state.redoStack.length) return;
    state.undoStack.push(JSON.stringify(state.timeline.segments));
    state.timeline.segments = JSON.parse(state.redoStack.pop());
    updateUndoRedoButtons();
    selectClip(-1);
  });

  $("me-reset-btn").addEventListener("click", async () => {
    if (!jobId) return;
    try {
      const res = await fetch(`/api/auto-editor/jobs/${jobId}/manual-reset`, { method: "POST" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Reset failed.");
      pushUndo();
      state.timeline = data;
      selectClip(-1);
      showToast("Restored original AI timeline.", "success");
    } catch (err) {
      showError(err.message);
    }
  });

  async function saveManualTimeline() {
    if (!jobId || !state.timeline) return;
    const res = await fetch(`/api/auto-editor/jobs/${jobId}/manual-timeline`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ approved: true, segments: state.timeline.segments }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Save failed.");
    state.timeline = data;
    renderTracks();
  }

  $("me-save-btn").addEventListener("click", async () => {
    try {
      await saveManualTimeline();
      showToast("Manual timeline saved.", "success");
    } catch (err) {
      showError(err.message);
    }
  });

  $("me-render-btn").addEventListener("click", async () => {
    if (!jobId) return;
    showError(null);
    try {
      await saveManualTimeline();
      const renderReq = state.job?.last_render_request || {
        resolution: "original",
        aspect_ratio: "original",
        aspect_fit_mode: "blur",
        subtitle_mode: "none",
        subtitle_output: "overlay",
      };
      $("me-export-card").classList.remove("hidden");
      $("me-final-result").classList.add("hidden");
      $("me-render-btn").disabled = true;

      const res = await fetch(`/api/auto-editor/jobs/${jobId}/manual-render`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(renderReq),
      });
      if (!res.ok) throw new Error("Failed to start manual render.");
      if (state.pollTimer) clearInterval(state.pollTimer);
      state.pollTimer = setInterval(pollManualRender, 2000);
    } catch (err) {
      $("me-render-btn").disabled = false;
      showError(err.message);
    }
  });

  async function pollManualRender() {
    const res = await fetch(`/api/auto-editor/jobs/${jobId}`);
    if (!res.ok) return;
    const job = await res.json();
    $("me-render-status").textContent = job.status;
    $("me-render-stage").textContent = job.stage || "Rendering…";
    $("me-render-pct").textContent = `${job.progress || 0}%`;
    $("me-render-bar").style.width = `${job.progress || 0}%`;

    if (job.status === "done" && job.manual_result) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
      $("me-render-btn").disabled = false;
      $("me-final-result").classList.remove("hidden");
      $("me-final-video").src = `${job.manual_result.download_url}&t=${Date.now()}`;
      $("me-download-manual-btn").href = job.manual_result.download_url;
      if (job.ai_rendered_result) {
        $("me-download-ai-btn").href = job.ai_rendered_result.download_url;
        $("me-download-ai-btn").classList.remove("hidden");
      }
      showToast("Manual MP4 rendered and validated.", "success");
    } else if (job.status === "failed") {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
      $("me-render-btn").disabled = false;
      showError(job.error || "Manual render failed.");
    }
  }

  async function init() {
    if (!jobId) {
      showError("No job_id provided. Open Manual Editor after rendering in AI Auto Editor.");
      return;
    }
    $("back-auto-editor-link").href = `/auto-editor.html?job_id=${encodeURIComponent(jobId)}`;
    try {
      const [jobRes, tlRes, sfxRes] = await Promise.all([
        fetch(`/api/auto-editor/jobs/${jobId}`),
        fetch(`/api/auto-editor/jobs/${jobId}/manual-timeline`),
        fetch("/api/auto-editor/sfx"),
      ]);
      if (!jobRes.ok || !tlRes.ok) throw new Error("Could not load project for manual editing.");
      state.job = await jobRes.json();
      state.timeline = await tlRes.json();
      if (sfxRes.ok) {
        const { sfx_files } = await sfxRes.json();
        state.sfxList = sfx_files || [];
        const sel = $("me-sfx-select");
        state.sfxList.forEach((s) => {
          const opt = document.createElement("option");
          opt.value = s.sfx_id;
          opt.textContent = `${s.filename} (${s.duration}s)`;
          sel.appendChild(opt);
        });
      }

      const previewSrc =
        (state.job.manual_result && state.job.manual_result.download_url) ||
        (state.job.ai_rendered_result && state.job.ai_rendered_result.download_url) ||
        (state.job.result && state.job.result.download_url);
      if (previewSrc) {
        player.src = `${previewSrc}&t=${Date.now()}`;
      }
      $("me-project-sub").textContent = `Project: ${(state.job.parsed_script && state.job.parsed_script.title) || jobId.slice(0, 8)}`;
      renderTracks();
    } catch (err) {
      showError(err.message);
    }
  }

  init();
})();
