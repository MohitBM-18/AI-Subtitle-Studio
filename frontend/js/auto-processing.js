/* ============================================================
   Auto Processing Monitor – Real-Time 2s Polling Controller
   ============================================================ */
(() => {
  const $ = (id) => document.getElementById(id);
  const params = new URLSearchParams(window.location.search);
  const jobId = params.get("job_id");

  let pollTimer = null;

  function fmtHMS(secs) {
    const s = Math.max(0, Number(secs) || 0);
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const rem = (s % 60).toFixed(2).padStart(5, "0");
    return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${rem}`;
  }

  function showError(msg) {
    const el = $("ap-error");
    if (!msg) {
      el.classList.add("hidden");
      return;
    }
    el.textContent = msg;
    el.classList.remove("hidden");
  }

  function renderJob(job) {
    const pd = job.progress_detail || {};
    const overall = pd.overall_progress ?? job.overall_progress ?? job.progress ?? 0;
    const completed = pd.completed_tasks ?? job.completed_tasks ?? 0;
    const total = pd.total_tasks ?? job.total_tasks ?? 0;
    const remaining = Math.max(0, total - completed);

    $("ap-current-stage").textContent = pd.stage_name || job.stage_name || job.stage || "Processing";
    $("ap-current-msg").textContent = pd.message || job.message || "";
    $("ap-overall-pct").textContent = `${overall}%`;
    $("ap-overall-bar").style.width = `${overall}%`;

    $("ap-status-val").textContent = job.status;
    $("ap-completed-tasks").textContent = `${completed} / ${total}`;
    $("ap-remaining-tasks").textContent = String(remaining);
    $("ap-current-file").textContent = pd.current_file || job.current_file || "—";
    $("ap-eta").textContent =
      pd.eta_seconds !== null && pd.eta_seconds !== undefined
        ? `${pd.eta_seconds}s`
        : "Calculating…";

    if (job.error) showError(job.error);
    else showError(null);

    // Render 12-stage cards
    const grid = $("ap-stages-grid");
    const stages = pd.stages || [];
    if (stages.length) {
      grid.innerHTML = "";
      stages.forEach((st) => {
        const card = document.createElement("div");
        card.className = `ap-stage-card ${st.status}`;
        const tasksHtml = (st.tasks || [])
          .map(
            (t) => `
            <li class="ap-task-item ${t.status}">
              <span>${t.label}</span>
              <span class="ap-badge ${t.status}">${t.status}</span>
            </li>
          `
          )
          .join("");
        card.innerHTML = `
          <div class="ap-stage-head">
            <h3>${st.title}</h3>
            <span class="ap-badge ${st.status}">${st.progress || 0}%</span>
          </div>
          <ul class="ap-task-list">${tasksHtml}</ul>
        `;
        grid.appendChild(card);
      });
    }

    // Processing Summary & Duration Calculator
    const sum = job.duration_summary || (job.timeline && job.timeline.duration_summary);
    if (sum) {
      $("ap-summary-panel").classList.remove("hidden");
      $("ap-summary-grid").innerHTML = `
        <div class="ap-stat"><span class="ap-stat-label">Creator Original</span><strong>${fmtHMS(sum.creator_original_duration)}</strong></div>
        <div class="ap-stat"><span class="ap-stat-label">AI Original</span><strong>${fmtHMS(sum.ai_original_duration)}</strong></div>
        <div class="ap-stat"><span class="ap-stat-label">Creator Dialogue Total</span><strong>${fmtHMS(sum.creator_dialogue_duration)}</strong></div>
        <div class="ap-stat"><span class="ap-stat-label">AI Dialogue Total</span><strong>${fmtHMS(sum.ai_dialogue_duration)}</strong></div>
        <div class="ap-stat"><span class="ap-stat-label">Removed Silence</span><strong>${fmtHMS(sum.removed_silence)}</strong></div>
        <div class="ap-stat"><span class="ap-stat-label">Creator Introduction</span><strong>${fmtHMS(sum.creator_introduction)}</strong></div>
        <div class="ap-stat"><span class="ap-stat-label">Estimated Final Duration</span><strong>${fmtHMS(sum.final_estimated_duration)}</strong></div>
        <div class="ap-stat"><span class="ap-stat-label">Segments (Creator / AI)</span><strong>${sum.creator_segments} / ${sum.ai_segments}</strong></div>
        <div class="ap-stat"><span class="ap-stat-label">Matched / Unmatched</span><strong>${sum.matched_dialogues} / ${sum.unmatched_dialogues}</strong></div>
      `;

      const warns = (job.sync_report && job.sync_report.warnings) || [];
      if (warns.length) {
        $("ap-warnings-box").classList.remove("hidden");
        $("ap-warnings-box").innerHTML = warns.map((w) => `<div>Warning: ${w}</div>`).join("");
      } else {
        $("ap-warnings-box").classList.add("hidden");
      }
    }

    // Completed or Awaiting Review state
    if (job.status === "awaiting_review") {
      $("ap-current-stage").textContent = "Timeline Ready for Review";
      $("ap-current-msg").textContent = "Analysis complete! Click 'Back to Timeline' to review cuts, preview clips, and render your final MP4.";
      $("back-to-editor-btn").classList.remove("btn-secondary");
      $("back-to-editor-btn").classList.add("btn-primary");
      clearInterval(pollTimer);
      pollTimer = null;
    } else if ((job.status === "done" || job.status === "completed") && job.result) {
      $("ap-completed-panel").classList.remove("hidden");
      $("ap-final-dur-badge").textContent = fmtHMS(job.result.duration || 0);
      const vid = $("ap-final-video");
      if (!vid.getAttribute("src")) {
        vid.src = `${job.result.download_url}&t=${Date.now()}`;
      }
      $("ap-download-mp4").href = job.result.download_url;
      if (job.result.srt_download_url) {
        $("ap-download-srt").href = job.result.srt_download_url;
        $("ap-download-srt").classList.remove("hidden");
      }
      clearInterval(pollTimer);
      pollTimer = null;
    } else if (job.status === "failed") {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  async function poll() {
    if (!jobId) {
      showError("No job_id provided in URL. Open this monitor from AI Auto Editor.");
      return;
    }
    try {
      const res = await fetch(`/api/auto-editor/jobs/${jobId}`);
      if (!res.ok) throw new Error("Job not found.");
      const job = await res.json();
      renderJob(job);
    } catch (err) {
      showError(err.message);
    }
  }

  if (jobId) {
    $("back-to-editor-btn").href = `/auto-editor.html?job_id=${encodeURIComponent(jobId)}`;
    poll();
    pollTimer = setInterval(poll, 2000);
  } else {
    showError("No job_id provided. Start a job in AI Auto Editor first.");
  }
})();
