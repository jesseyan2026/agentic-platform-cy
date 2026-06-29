// ── State ────────────────────────────────────────────────
let tasks = [];
let selectedTaskId = null;
let currentRunId = null;
let agentMode = "scripted";
let ws = null;
let currentTrajectory = null;
let currentJudgeResult = null;

// ── 中文映射 ──────────────────────────────────────────────
const LABELS = {
  category: { office_automation: "办公自动化", general: "通用" },
  policy: {
    strict_assertion: "纯断言",
    llm_only: "纯语义",
    hybrid: "混合",
    voting: "投票",
  },
  verdict: {
    PASS: "通过",
    FAIL: "失败",
    PARTIAL: "部分通过",
    PENDING: "待评判",
  },
  verdictClass: { PASS: "PASS", FAIL: "FAIL", PARTIAL: "PARTIAL", PENDING: "PENDING" },
  criterion: {
    spreadsheet_cell_match: "单元格数值匹配",
    spreadsheet_cell_format: "单元格格式校验",
    no_unintended_mutations: "无意外修改",
  },
  semanticAspect: {
    task_completion: "任务完成度",
    email_understanding: "邮件理解度",
    email_tone: "邮件措辞",
  },
};

function L(map, key) {
  return map[key] || key;
}

// ── Init ─────────────────────────────────────────────────
document.addEventListener("DOMContentLoaded", async () => {
  await loadTasks();
  await loadRuns();
  setupTabs();
  setupModeSelect();
  document.getElementById("runBtn").addEventListener("click", startRun);
});

// ── API Calls ────────────────────────────────────────────
async function api(method, path, body) {
  const opts = { method, headers: { "Content-Type": "application/json" } };
  if (body) opts.body = JSON.stringify(body);
  const resp = await fetch(`/api${path}`, opts);
  return resp.json();
}

async function loadTasks() {
  tasks = await api("GET", "/tasks");
  renderTaskList();
}

async function loadRuns() {
  const runs = await api("GET", "/runs");
  renderRunsList(runs);
}

// ── Task List ────────────────────────────────────────────
function renderTaskList() {
  const el = document.getElementById("taskList");
  if (!tasks.length) {
    el.innerHTML = '<p style="color:var(--text2);font-size:13px;padding:10px;">未找到任务</p>';
    return;
  }
  el.innerHTML = tasks
    .map(
      (t) => `
    <div class="task-card ${t.id === selectedTaskId ? "selected" : ""}" data-id="${t.id}">
      <div class="task-id">${t.id}</div>
      <div class="task-desc">${t.instruction}</div>
      <div class="task-meta">
        <span class="tag diff-${t.difficulty}">难度${t.difficulty}</span>
        <span class="tag">${L(LABELS.category, t.category)}</span>
        <span class="tag">${L(LABELS.policy, t.success_criteria.judge_policy)}</span>
      </div>
    </div>`
    )
    .join("");

  el.querySelectorAll(".task-card").forEach((card) => {
    card.addEventListener("click", () => {
      const changedTask = selectedTaskId !== card.dataset.id;
      selectedTaskId = card.dataset.id;
      renderTaskList();
      document.getElementById("runBtn").disabled = false;
      // 切换任务时清空右侧面板
      if (changedTask) {
        clearPanels();
      }
    });
  });
}

// ── Runs List ────────────────────────────────────────────
function renderRunsList(runs) {
  const el = document.getElementById("runsList");
  if (!runs.length) {
    el.innerHTML = "";
    return;
  }
  el.innerHTML =
    '<div style="font-size:11px;color:var(--text2);margin-bottom:6px;">历史运行</div>' +
    runs
      .slice(0, 5)
      .map(
        (r) => `
    <div class="run-item" data-run-id="${r.run_id}">
      <span class="status-dot ${r.status}"></span>
      <span class="run-id">${r.run_id}</span>
      <span class="run-task">${r.task_id.slice(0, 20)}</span>
      <span class="run-mode">${r.agent_mode === "llm" ? "LLM" : "脚本"}</span>
      <span class="run-verdict ${LABELS.verdictClass[r.verdict] || ""}">${L(LABELS.verdict, r.verdict)}</span>
    </div>`
      )
      .join("");

  el.querySelectorAll(".run-item").forEach((item) => {
    item.addEventListener("click", () => loadRunResult(item.dataset.runId));
  });
}

// ── Tabs ─────────────────────────────────────────────────
function setupTabs() {
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      tab.classList.add("active");
      document.getElementById(`panel-${tab.dataset.tab}`).classList.add("active");
    });
  });
}

// ── Mode Select ──────────────────────────────────────────
function setupModeSelect() {
  document.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".mode-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      agentMode = btn.dataset.mode;
    });
  });
}

// ── Start Run ────────────────────────────────────────────
async function startRun() {
  if (!selectedTaskId) return;
  const btn = document.getElementById("runBtn");
  btn.disabled = true;
  btn.textContent = "执行中...";

  // Clear previous
  document.getElementById("stepsContainer").innerHTML = "";
  document.getElementById("stepsEmpty").style.display = "none";
  document.getElementById("envContainer").innerHTML = "";
  document.getElementById("judgeContainer").innerHTML =
    '<div class="empty-state"><div class="icon">&#9203;</div><h2>评判中...</h2><p>等待执行完成</p></div>';
  document.getElementById("exportContainer").innerHTML = "";
  currentTrajectory = null;
  currentJudgeResult = null;

  // Switch to steps tab
  switchTab("steps");

  const result = await api("POST", "/runs", { task_id: selectedTaskId, agent_mode: agentMode });
  if (result.error) {
    alert(result.error);
    btn.disabled = false;
    btn.textContent = "执行任务";
    return;
  }

  currentRunId = result.run_id;
  connectWS(currentRunId);
}

// ── WebSocket ────────────────────────────────────────────
function connectWS(runId) {
  if (ws) ws.close();
  ws = new WebSocket(`ws://${location.host}/ws/${runId}`);

  ws.onmessage = (event) => {
    const msg = JSON.parse(event.data);
    handleWSMessage(msg);
  };

  ws.onclose = () => {
    const btn = document.getElementById("runBtn");
    btn.disabled = false;
    btn.textContent = "执行任务";
    loadRuns();
  };

  ws.onerror = () => {
    const btn = document.getElementById("runBtn");
    btn.disabled = false;
    btn.textContent = "执行任务";
  };
}

function handleWSMessage(msg) {
  switch (msg.type) {
    case "step":
      renderStep(msg.data);
      break;
    case "rollback":
      renderRollback(msg.data);
      break;
    case "judge":
      currentJudgeResult = msg.data;
      renderJudge(msg.data);
      break;
    case "done":
      loadRunExport(msg.data);
      break;
    case "error":
      renderError(msg.data);
      break;
  }
}

// ── Render Step ──────────────────────────────────────────
function renderStep(step) {
  const container = document.getElementById("stepsContainer");

  let reflectHTML = "";
  if (step.reflect && step.reflect.triggered) {
    const cls = step.reflect.decision === "rollback" ? "rollback" : "continue";
    const decisionText = step.reflect.decision === "rollback" ? " [回滚]" : " [继续]";
    reflectHTML = `
      <div class="step-reflect ${cls}">
        <strong>反思:</strong> ${step.reflect.reason || ""}${decisionText}
      </div>`;
  }

  const actionStr = `${step.action.tool}(${formatParams(step.action.params)})`;
  const obsText = step.observation.visual || JSON.stringify(step.observation.structured, null, 2);

  const card = document.createElement("div");
  card.className = "step-card";
  card.innerHTML = `
    <div class="step-header">
      <span class="step-num">第 ${step.step} 步</span>
      <span class="step-tool">${step.action.tool}</span>
    </div>
    <div class="step-body">
      <div class="step-thought">${escapeHtml(step.thought)}</div>
      <div class="step-action">${escapeHtml(actionStr)}</div>
      <div class="step-obs">${escapeHtml(obsText)}</div>
      ${reflectHTML}
    </div>`;
  container.appendChild(card);
  card.scrollIntoView({ behavior: "smooth", block: "end" });

  // Update env panel
  updateEnvPanel();
}

function renderRollback(data) {
  const container = document.getElementById("stepsContainer");
  const card = document.createElement("div");
  card.className = "step-card";
  card.innerHTML = `
    <div class="step-header" style="background:rgba(240,104,101,0.1)">
      <span class="step-num" style="background:rgba(240,104,101,0.2);color:var(--red)">回滚</span>
      <span class="step-tool" style="color:var(--red)">恢复到检查点 ${data.checkpoint}</span>
    </div>
    <div class="step-body">
      <div class="step-reflect rollback">${escapeHtml(data.reason || "回滚到检查点")}</div>
    </div>`;
  container.appendChild(card);
  card.scrollIntoView({ behavior: "smooth", block: "end" });
}

function renderError(data) {
  const container = document.getElementById("stepsContainer");
  const card = document.createElement("div");
  card.className = "step-card";
  card.innerHTML = `
    <div class="step-header" style="background:rgba(240,104,101,0.1)">
      <span class="step-num" style="background:rgba(240,104,101,0.2);color:var(--red)">错误</span>
    </div>
    <div class="step-body">
      <div class="step-reflect rollback">${escapeHtml(data.message || "未知错误")}</div>
    </div>`;
  container.appendChild(card);
}

// ── Render Environment ───────────────────────────────────
async function updateEnvPanel() {
  if (!currentRunId) return;
  try {
    const traj = await api("GET", `/runs/${currentRunId}/trajectory`);
    if (traj.error) return;
    renderEnvFromTrajectory(traj);
  } catch (e) {}
}

function renderEnvFromTrajectory(traj) {
  const container = document.getElementById("envContainer");
  const steps = traj.trajectory || [];
  if (!steps.length) return;

  api("GET", `/runs/${currentRunId}/export`).then((data) => {
    if (data.error) return;
    currentTrajectory = data;
    renderEnvState(data);
  });
}

function renderEnvState(data) {
  const container = document.getElementById("envContainer");
  const steps = data.trajectory?.trajectory || [];
  const writeSteps = steps.filter(
    (s) => s.action.tool === "sheets.write_cell" || s.action.tool === "sheets.set_format"
  );

  const sheets = {};
  for (const s of writeSteps) {
    const p = s.action.params;
    const key = `${p.filename} / ${p.tab}`;
    if (!sheets[key]) sheets[key] = {};
    if (s.action.tool === "sheets.write_cell") {
      sheets[key][p.cell] = { value: p.value, format: sheets[key][p.cell]?.format || {} };
    } else if (s.action.tool === "sheets.set_format") {
      if (!sheets[key][p.cell]) sheets[key][p.cell] = { value: null };
      sheets[key][p.cell].format = p.format;
    }
  }

  let html = "";
  for (const [sheetName, cells] of Object.entries(sheets)) {
    html += `<div class="env-section"><h3>表格: ${sheetName}</h3>`;
    html += renderSheetTable(cells);
    html += "</div>";
  }

  const readSteps = steps.filter((s) => s.action.tool === "gmail.read");
  for (const s of readSteps) {
    const obs = s.observation.structured || {};
    html += `
      <div class="env-section">
        <h3>邮件: ${obs.subject || ""}</h3>
        <div class="email-card">
          <div class="email-from">来自: ${obs.from || ""}</div>
          <div class="email-subject">${obs.subject || ""}</div>
          <div class="email-body">${escapeHtml(obs.body || "")}</div>
        </div>
      </div>`;
  }

  if (!html) {
    html = '<div class="empty-state"><div class="icon">&#128202;</div><h2>尚无写入数据</h2></div>';
  }
  container.innerHTML = html;
}

function renderSheetTable(cells) {
  const refs = Object.keys(cells).sort((a, b) => {
    const rowA = parseInt(a.replace(/[A-Z]/g, "")) || 0;
    const rowB = parseInt(b.replace(/[A-Z]/g, "")) || 0;
    if (rowA !== rowB) return rowA - rowB;
    return a.localeCompare(b);
  });
  if (!refs.length) return "<p style='color:var(--text2)'>空</p>";

  const maxCol = Math.max(...refs.map((r) => r.replace(/[0-9]/g, "").charCodeAt(0) - 64));
  const maxRow = Math.max(...refs.map((r) => parseInt(r.replace(/[A-Z]/g, "")) || 0));

  let html = '<table class="sheet-table"><thead><tr><th></th>';
  for (let c = 0; c < maxCol; c++) html += `<th>${String.fromCharCode(65 + c)}</th>`;
  html += "</tr></thead><tbody>";

  for (let row = 1; row <= maxRow; row++) {
    html += `<tr><th>${row}</th>`;
    for (let c = 0; c < maxCol; c++) {
      const ref = `${String.fromCharCode(65 + c)}${row}`;
      const cell = cells[ref];
      const val = cell?.value ?? "";
      const isYellow = cell?.format?.bg_color === "#FFFF00";
      html += `<td class="${isYellow ? "cell-highlight" : ""}">${escapeHtml(String(val))}</td>`;
    }
    html += "</tr>";
  }
  html += "</tbody></table>";
  return html;
}

// ── Render Judge ─────────────────────────────────────────
function renderJudge(data) {
  const container = document.getElementById("judgeContainer");
  const verdict = data.verdict || "PENDING";
  const verdictCN = L(LABELS.verdict, verdict);

  let assertionsHTML = "";
  if (data.assertion_results?.length) {
    assertionsHTML =
      '<h3 style="margin:16px 0 10px;font-size:14px;color:var(--text2)">结构化断言</h3><ul class="criterion-list">' +
      data.assertion_results
        .map(
          (r) => `
      <li class="criterion-item">
        <span class="criterion-icon ${r.passed ? "pass" : "fail"}">${r.passed ? "&#10003;" : "&#10007;"}</span>
        <span>${L(LABELS.criterion, r.criterion)}</span>
        <span class="criterion-target">${r.target}</span>
        <span class="criterion-detail">${r.detail}</span>
      </li>`
        )
        .join("") +
      "</ul>";
  }

  let semanticHTML = "";
  if (data.semantic_results?.length) {
    semanticHTML =
      '<h3 style="margin:16px 0 10px;font-size:14px;color:var(--text2)">语义评判</h3><ul class="criterion-list">' +
      data.semantic_results
        .map(
          (r) => `
      <li class="criterion-item">
        <span class="criterion-icon ${r.score >= 3.5 ? "pass" : "fail"}">${r.score >= 3.5 ? "&#10003;" : "&#10007;"}</span>
        <span>${L(LABELS.semanticAspect, r.aspect) || r.aspect}</span>
        <span class="criterion-detail">评分: ${r.score}/5 - ${r.reason}</span>
      </li>`
        )
        .join("") +
      "</ul>";
  }

  container.innerHTML = `
    <div class="judge-verdict ${verdict}">
      <div class="verdict-text">${verdictCN}</div>
      <div class="verdict-policy">策略: ${L(LABELS.policy, data.judge_policy)} | 步数: ${data.total_steps} | 过程评分: ${data.process_score}</div>
    </div>
    ${assertionsHTML}
    ${semanticHTML}`;
}

// ── Export ───────────────────────────────────────────────
async function loadRunExport(doneData) {
  if (!currentRunId) return;
  try {
    const data = await api("GET", `/runs/${currentRunId}/export`);
    if (data.error) return;
    currentTrajectory = data;
    renderExport(data);
    renderEnvState(data);
  } catch (e) {}
}

function renderExport(data) {
  const container = document.getElementById("exportContainer");

  const traj = data.trajectory;
  const sftSteps = (traj.trajectory || [])
    .filter((s) => s.action.tool !== "done")
    .map((s) => ({
      thought: s.thought,
      action: s.action,
      observation_visual: s.observation.visual,
    }));

  const dpoPairs = (traj.branches || [])
    .filter((b) => !b.is_main)
    .map((b) => ({ abandoned_reason: b.abandoned_reason, step_count: b.steps.length }));

  container.innerHTML = `
    <div class="export-actions">
      <button class="export-btn" onclick="downloadJSON('full')">&#128230; 完整轨迹</button>
      <button class="export-btn" onclick="downloadJSON('sft')">&#128218; SFT 格式</button>
      <button class="export-btn" onclick="downloadJSON('dpo')">&#9878; DPO 格式</button>
    </div>
    <h3 style="font-size:14px;color:var(--accent);margin-bottom:10px;">数据预览</h3>
    <div class="export-preview">${escapeHtml(JSON.stringify({ 有效步骤数: sftSteps.length, 分支数: traj.branches?.length || 0, DPO偏好对: dpoPairs }, null, 2))}</div>`;
}

function downloadJSON(format) {
  if (!currentTrajectory) return;
  let data;
  let filename;

  if (format === "full") {
    data = currentTrajectory;
    filename = `${currentRunId}_full.json`;
  } else if (format === "sft") {
    const traj = currentTrajectory.trajectory;
    data = {
      task_id: traj.task_id,
      instruction: tasks.find((t) => t.id === traj.task_id)?.instruction || "",
      trajectory: (traj.trajectory || []).map((s) => ({
        thought: s.thought,
        action: s.action,
        observation_visual: s.observation.visual,
      })),
    };
    filename = `${currentRunId}_sft.json`;
  } else if (format === "dpo") {
    const traj = currentTrajectory.trajectory;
    data = {
      task_id: traj.task_id,
      pairs: (traj.branches || []).map((b) => ({
        from_checkpoint: b.from_checkpoint,
        abandoned_reason: b.abandoned_reason,
        rejected_steps: b.steps,
        chosen_steps: (traj.trajectory || []).filter(
          (s) => s.checkpoint_ref === b.from_checkpoint
        ),
      })),
    };
    filename = `${currentRunId}_dpo.json`;
  }

  const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

// ── Load Previous Run ────────────────────────────────────
async function loadRunResult(runId) {
  currentRunId = runId;
  switchTab("steps");

  const traj = await api("GET", `/runs/${runId}/trajectory`);
  if (traj.error) return;

  document.getElementById("stepsContainer").innerHTML = "";
  document.getElementById("stepsEmpty").style.display = "none";

  for (const step of traj.trajectory || []) {
    renderStep(step);
  }

  const judgeData = await api("GET", `/runs/${runId}/export`);
  if (!judgeData.error) {
    currentTrajectory = judgeData;
    renderEnvState(judgeData);
    renderExport(judgeData);

    if (judgeData.judge_result) {
      currentJudgeResult = judgeData.judge_result;
      renderJudge(judgeData.judge_result);
    }
  }
}

// ── Helpers ──────────────────────────────────────────────
function clearPanels() {
  // 断开旧 WebSocket
  if (ws) { ws.close(); ws = null; }
  currentRunId = null;
  currentTrajectory = null;
  currentJudgeResult = null;

  // 重置按钮状态
  const btn = document.getElementById("runBtn");
  btn.disabled = false;
  btn.textContent = "执行任务";

  // 清空步骤面板
  document.getElementById("stepsContainer").innerHTML = "";
  document.getElementById("stepsEmpty").style.display = "flex";

  // 清空环境面板
  document.getElementById("envContainer").innerHTML =
    '<div class="empty-state"><div class="icon">&#128202;</div><h2>暂无环境状态</h2><p>执行任务后可查看环境状态</p></div>';

  // 清空调评判面板
  document.getElementById("judgeContainer").innerHTML =
    '<div class="empty-state"><div class="icon">&#9878;</div><h2>暂无评判结果</h2><p>任务执行完成后将自动评判</p></div>';

  // 清空导出面板
  document.getElementById("exportContainer").innerHTML =
    '<div class="empty-state"><div class="icon">&#128230;</div><h2>暂无可导出数据</h2><p>完成任务执行后可导出轨迹数据</p></div>';

  // 切换到步骤 tab
  switchTab("steps");
}

function switchTab(name) {
  document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
  document.querySelector(`.tab[data-tab="${name}"]`).classList.add("active");
  document.getElementById(`panel-${name}`).classList.add("active");
}

function formatParams(params) {
  return Object.entries(params || {})
    .map(([k, v]) => {
      const val = typeof v === "object" ? JSON.stringify(v) : JSON.stringify(v);
      return `${k}=${val}`;
    })
    .join(", ");
}

function escapeHtml(str) {
  if (!str) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}
