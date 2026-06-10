const state = {
  dashboard: null,
  system: null,
  auth: {},
  activeRun: null,
  activeCategory: "all",
  activeEvidenceSource: "all",
  currentRunId: "",
  history: [],
  runs: [],
};

const $ = (id) => document.getElementById(id);

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || res.statusText);
  }
  return res.json();
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function addMessage(role, content) {
  state.history.push({ role, content });
  renderMessages();
}

function agentHistoryPayload() {
  return state.history
    .filter((msg) => msg.role === "user" || msg.role === "assistant")
    .slice(-8)
    .map((msg) => ({ role: msg.role, content: msg.content }));
}

function setMessageContent(id, content) {
  const item = state.history.find((msg) => msg.id === id);
  if (!item) return;
  item.content = content;
  renderMessages();
}

function addRunAnswer(run) {
  const report = run?.report || {};
  addMessage("assistant", report.answer || run?.answer || "Agent 已完成。");
}

function renderMessages() {
  const messages = $("messages");
  if (!state.history.length) {
    messages.innerHTML = `
      <div class="empty-chat">
        <strong>我可以像情报分析师一样工作。</strong>
        <span>问一个企业、品牌、关键词或风险场景，Agent 会自己决定调用哪些工具，并在对话中展示计划与执行过程。</span>
      </div>
    `;
    return;
  }
  messages.innerHTML = state.history
    .map(
      (msg) => `
        <article class="message ${messageClass(msg)}">
          <div class="message-role">${messageRoleLabel(msg)}</div>
          <div class="message-body">${formatMessage(msg.content)}</div>
        </article>
      `,
    )
    .join("");
  messages.scrollTop = messages.scrollHeight;
}

function messageClass(msg) {
  if (msg.role === "user") return "user";
  if (msg.role === "plan") return "assistant plan";
  return "assistant";
}

function messageRoleLabel(msg) {
  if (msg.role === "user") return "你";
  if (msg.role === "plan") return "Agent 计划";
  return "Agent";
}

function formatMessage(content) {
  return String(content || "")
    .split("\n")
    .map((line) => {
      if (/^##\s+/.test(line)) return `<h4>${escapeHtml(line.replace(/^##\s+/, ""))}</h4>`;
      if (/^-\s+/.test(line)) return `<div class="msg-list-item">${linkifyRefs(escapeHtml(line.replace(/^-\s+/, "")))}</div>`;
      if (!line.trim()) return `<div class="msg-space"></div>`;
      return `<p>${linkifyRefs(escapeHtml(line))}</p>`;
    })
    .join("");
}

function linkifyRefs(html) {
  return html.replace(/\[(E\d+)\]/g, `<button class="ref-link" type="button" data-ref="$1">[$1]</button>`);
}

function renderSteps(run) {
  const steps = run?.steps || [];
  $("step-list").innerHTML =
    steps
      .map((step) => {
        const toolName = step.tool_name || step.action;
        const decision = step.decision || {};
        const confidence = Number(decision.confidence);
        const decisionRows = [
          ["动作", decision.action || step.action],
          ["工具", decision.tool_name || step.tool_name || ""],
          ["置信度", Number.isFinite(confidence) ? confidence.toFixed(2) : ""],
          ["fallback", decision.reasoner_fallback || decision.planner_fallback ? "是" : ""],
        ].filter(([, value]) => value !== "" && value !== undefined && value !== null);
        return `
          <article class="trace-item">
            <div class="item-head">
              <div>
                <div class="item-title">${step.index}. ${escapeHtml(toolName)}</div>
                <div class="meta">${escapeHtml(step.reason || "")}</div>
              </div>
              <span class="badge ${statusClass(step.status)}">${escapeHtml(statusLabel(step.status))}</span>
            </div>
            ${
              step.thought_summary || decisionRows.length
                ? `<div class="decision-box">
                    <div class="decision-title">LLM 决策</div>
                    ${step.thought_summary ? `<p>${escapeHtml(step.thought_summary)}</p>` : ""}
                    <div class="decision-grid">
                      ${decisionRows.map(([label, value]) => `<span><strong>${escapeHtml(label)}</strong>${escapeHtml(value)}</span>`).join("")}
                    </div>
                  </div>`
                : ""
            }
            <div class="meta">${Number(step.latency_ms) || 0}ms</div>
            ${step.error ? `<div class="notice fail">${escapeHtml(step.error)}</div>` : ""}
            <details>
              <summary>参数与观察</summary>
              <pre>${escapeHtml(JSON.stringify({ decision: step.decision, arguments: step.arguments, observation: step.observation }, null, 2))}</pre>
            </details>
          </article>
        `;
      })
      .join("") || `<div class="empty-block">还没有工具调用轨迹。</div>`;
}

function formatAgentPlan(steps, running = false) {
  if (running) {
    return ["## 计划", "- 理解问题和业务上下文", "- 检查证据库与新鲜度", "- 自主选择采集/清洗/研判工具", "- 生成带引用的结论"].join("\n");
  }
  const rows = (steps || [])
    .map((step) => {
      const status = statusLabel(step.status);
      const tool = step.action === "final" ? "final" : step.tool_name || step.action;
      const summary = step.thought_summary || step.reason || "";
      const prefix = step.status === "running" ? "进行中" : status;
      return `- ${prefix} · ${tool}${summary ? `：${summary}` : ""}`;
    });
  return ["## 计划与工具流", ...(rows.length ? rows : ["- 未产生工具调用。"])].join("\n");
}

function renderReport(run) {
  const report = run?.report || {};
  const hasReport = Boolean(run);
  const risk = report.risk_level || "none";
  const summary = report.conclusion || report.executive_summary || run?.answer || "运行一次 Agent 后，这里会展示事件、趋势、研判、建议和证据。";
  const categories = report.risk_categories || [];
  const visibleEvidence = filterEvidence(report.evidence_items || []);
  $("report").innerHTML = `
    <section class="report-summary">
      <div class="risk-band ${riskClass(risk)}">
        <span>风险等级</span>
        <strong>${escapeHtml(riskLabel(risk))}</strong>
      </div>
      <div>
        <h3>${hasReport ? "研判结论" : "等待研判"}</h3>
        <p>${escapeHtml(summary)}</p>
      </div>
    </section>

    <section class="report-section">
      <div class="section-head">
        <h3>研判概览</h3>
        <span class="meta">${hasReport ? "本次 Agent 输出" : "等待 Agent 运行"}</span>
      </div>
      <div class="metric-row">
        ${renderReportMetrics(run, report)}
      </div>
    </section>

    <section class="report-section">
      <div class="section-head">
        <h3>风险分类</h3>
        <span class="meta">${categories.length ? "选择分类后，引用证据会联动过滤。" : "暂无分类。"}</span>
      </div>
      <div class="category-grid">
        ${renderRiskCategories(categories)}
      </div>
    </section>

    <section class="report-section">
      <div class="section-head">
        <h3>引用证据</h3>
        <button class="secondary" type="button" data-open-evidence>查看证据表</button>
      </div>
      <div class="evidence-table">
        ${renderEvidenceItems(visibleEvidence.slice(0, 6)) || `<div class="empty-block">暂无引用证据。</div>`}
      </div>
    </section>

    <section class="report-section">
      <h3>趋势信号</h3>
      <ul class="plain-list">${renderList(report.trend_signals || ["暂无趋势信号。"])}</ul>
    </section>

    <section class="report-section">
      <h3>建议动作</h3>
      <ul class="plain-list">${renderList(report.recommended_actions || ["等待 Agent 完成后生成建议。"])}</ul>
    </section>
  `;
}

function renderReportMetrics(run, report) {
  const evidence = report?.evidence || {};
  const steps = run?.steps || [];
  const metrics = [
    ["样本", evidence.sample_count || 0],
    ["线索", evidence.lead_count || 0],
    ["实体", evidence.entity_count || 0],
    ["证据", (report?.evidence_items || []).length],
    ["工具步", steps.length],
  ];
  return metrics.map(([label, value]) => `<div class="metric"><strong>${escapeHtml(value)}</strong><span>${escapeHtml(label)}</span></div>`).join("");
}

function renderRiskCategories(items) {
  const allCount = (items || []).reduce((sum, item) => sum + Number(item.sample_count || 0), 0);
  const rows = [
    `<button type="button" class="category-chip ${state.activeCategory === "all" ? "active" : ""}" data-category="all">
      <strong>全部</strong><span>${allCount} 样本</span>
    </button>`,
  ];
  rows.push(
    ...(items || []).map(
      (item) => `
        <button type="button" class="category-chip ${state.activeCategory === item.risk_type ? "active" : ""}" data-category="${escapeHtml(item.risk_type)}">
          <strong>${escapeHtml(item.label || item.risk_type)}</strong>
          <span>${Number(item.sample_count) || 0} 样本 · ${Number(item.lead_count) || 0} 线索</span>
        </button>
      `,
    ),
  );
  return rows.join("") || `<div class="empty-block">暂无风险分类。</div>`;
}

function renderList(items) {
  return items.map((item) => `<li>${escapeHtml(item)}</li>`).join("");
}

function renderDashboard() {
  const dashboard = state.dashboard || {};
  const stats = dashboard.stats || {};
  $("stats-grid").innerHTML = [
    ["Raw", stats.raw_count || 0],
    ["样本", stats.sample_count || 0],
    ["实体", stats.entity_count || 0],
    ["线索", stats.lead_count || 0],
    ["报告", stats.finding_count || 0],
    ["高危", stats.high_risk_count || 0],
  ]
    .map(([label, value]) => `<div class="stat"><strong>${value}</strong><span>${label}</span></div>`)
    .join("");
  const activeEvidence = state.activeRun?.report?.evidence_items || [];
  const activeChains = state.activeRun?.report?.lead_evidence_chains || buildFallbackEvidenceChains(state.activeRun?.report || {});
  renderEvidenceFilters(activeEvidence);
  $("evidence-chain-list").innerHTML =
    renderEvidenceChains(filterEvidenceChains(activeChains)) || `<div class="empty-block">当前报告暂无证据链。运行一次 Agent 后会按“线索 -> 样本 -> 实体”展示。</div>`;
}

function renderEvidenceFilters(items) {
  const el = $("evidence-filters");
  if (!el) return;
  const sources = Array.from(new Set((items || []).map((item) => item.source_type || "unknown")));
  el.innerHTML = [
    `<button type="button" class="filter-chip ${state.activeEvidenceSource === "all" ? "active" : ""}" data-source-filter="all">全部</button>`,
    ...sources.map(
      (source) =>
        `<button type="button" class="filter-chip ${state.activeEvidenceSource === source ? "active" : ""}" data-source-filter="${escapeHtml(source)}">${escapeHtml(sourceLabel(source))}</button>`,
    ),
  ].join("");
}

function renderEvidenceChains(chains) {
  return (chains || [])
    .map(
      (chain) => `
        <article class="chain-card">
          <div class="item-head">
            <div>
              <div class="item-title">${escapeHtml(chain.title || "风险线索")}</div>
              <div class="meta">${escapeHtml(truncate(chain.summary || "", 220))}</div>
            </div>
            <span class="badge ${riskClass(chain.risk_level)}">${escapeHtml(riskLabel(chain.risk_level))}</span>
          </div>
          <div class="tag-row">
            ${(chain.risk_type_labels || chain.risk_types || []).map((tag) => `<span>${escapeHtml(tag)}</span>`).join("")}
            <span>${Number(chain.sample_count || (chain.samples || []).length) || 0} 样本</span>
            <span>${Number(chain.entity_count || (chain.entities || []).length) || 0} 实体</span>
          </div>
          <div class="chain-grid">
            <section class="chain-column">
              <div class="chain-label">样本证据</div>
              <div class="chain-samples">
                ${renderEvidenceItems(chain.samples || []) || `<div class="empty-block compact">暂无样本证据。</div>`}
              </div>
            </section>
            <section class="chain-column">
              <div class="chain-label">绑定实体</div>
              ${renderLeadEntities(chain.entities || [])}
            </section>
          </div>
        </article>
      `,
    )
    .join("");
}

function buildFallbackEvidenceChains(report) {
  const events = report.risk_events || [];
  const evidenceItems = report.evidence_items || [];
  if (!events.length && evidenceItems.length) {
    return [{ title: "引用证据", summary: "当前报告引用的样本证据。", risk_level: report.risk_level || "low", samples: evidenceItems, entities: [] }];
  }
  return events.map((event) => {
    const sampleIds = new Set(event.sample_ids || []);
    return {
      ...event,
      samples: evidenceItems.filter((item) => sampleIds.has(item.sample_id || item.id)),
      entities: event.entities || entitiesForLead(event),
    };
  });
}

function filterEvidenceChains(chains) {
  let rows = chains || [];
  if (state.activeCategory !== "all") rows = rows.filter((item) => (item.risk_types || []).includes(state.activeCategory));
  if (state.activeEvidenceSource !== "all") {
    rows = rows
      .map((chain) => ({ ...chain, samples: (chain.samples || []).filter((item) => item.source_type === state.activeEvidenceSource) }))
      .filter((chain) => chain.samples.length);
  }
  return rows;
}

function entitiesForLead(lead) {
  if (Array.isArray(lead.entities) && lead.entities.length) {
    return sortEntities(lead.entities).slice(0, 10);
  }
  const dashboard = state.dashboard || {};
  const ids = new Set(lead.entity_ids || []);
  const sampleIds = new Set(lead.sample_ids || []);
  const rows = (dashboard.entities || []).filter((entity) => ids.has(entity.id) || sampleIds.has(entity.sample_id));
  return sortEntities(rows).slice(0, 10);
}

function sortEntities(rows) {
  const priority = ["seller_account", "im_account", "wechat", "telegram", "url", "domain", "item_id", "price", "account_asset", "tool_asset", "data_asset", "payment_signal", "risk_feature", "location"];
  rows.sort((a, b) => {
    const left = priority.indexOf(a.entity_type);
    const right = priority.indexOf(b.entity_type);
    return (left < 0 ? 99 : left) - (right < 0 ? 99 : right);
  });
  return rows;
}

function renderLeadEntities(entities) {
  if (!entities.length) return `<div class="entity-strip muted">暂无绑定实体</div>`;
  return `
    <div class="entity-strip">
      ${entities
        .map(
          (entity) => `
            <span class="bound-entity" title="${escapeHtml(entity.entity_type)}">
              <strong>${escapeHtml(entityTypeLabel(entity.entity_type))}</strong>
              ${escapeHtml(truncate(entity.normalized_value || entity.value, 42))}
            </span>
          `,
        )
        .join("")}
    </div>
  `;
}

function renderEvidenceItems(items) {
  return (items || [])
    .map(
      (item) => `
        <article class="evidence-row" data-evidence-ref="${escapeHtml(item.ref)}">
          <div class="evidence-ref">${escapeHtml(item.ref || "E?")}</div>
          <div class="evidence-main">
            <div class="item-head">
              <div>
                <div class="item-title">${escapeHtml(item.summary || "证据样本")}</div>
                <div class="meta">${escapeHtml(truncate(item.text || item.summary || "", 180))}</div>
              </div>
              <span class="badge ${riskClass(item.severity)}">${escapeHtml(riskLabel(item.severity))}</span>
            </div>
            <div class="source-line">
              <span>${escapeHtml(item.platform || sourceLabel(item.source_type))}</span>
              <span>${escapeHtml(item.source_name || item.source_type || "未知来源")}</span>
              ${item.author ? `<span>${escapeHtml(item.author)}</span>` : ""}
              ${item.published_at ? `<span>${escapeHtml(formatTime(item.published_at))}</span>` : ""}
              ${item.url ? `<a href="${escapeHtml(item.url)}" target="_blank" rel="noreferrer">打开来源</a>` : "<span>无链接</span>"}
            </div>
            <div class="tag-row">
              ${(item.risk_type_labels || []).map((tag) => `<span>${escapeHtml(tag)}</span>`).join("")}
              ${(item.risk_tags || []).slice(0, 5).map((tag) => `<span>${escapeHtml(tag)}</span>`).join("")}
            </div>
            ${renderArtifactPreview(item)}
          </div>
        </article>
      `,
    )
    .join("");
}

function renderArtifactPreview(item) {
  const url = item.screenshot_url || (item.artifacts || []).find((artifact) => artifact.url)?.url || "";
  if (!url) return "";
  const title = item.screenshot_path || "采集截图";
  return `
    <a class="artifact-preview" href="${escapeHtml(url)}" target="_blank" rel="noreferrer" title="${escapeHtml(title)}">
      <img src="${escapeHtml(url)}" alt="采集截图" loading="lazy" />
      <span>采集截图</span>
    </a>
  `;
}

function renderSources() {
  const configs = state.system?.source_configs || [];
  $("source-list").innerHTML =
    configs
      .map(
        (item) => `
          <article class="data-item">
            <div class="item-head">
              <div class="item-title">${escapeHtml(item.name)}</div>
              <span class="badge ${item.enabled ? "ok" : ""}">${escapeHtml(item.source_type)}</span>
            </div>
            <div class="meta">${escapeHtml(item.target || "未设置目标")}</div>
          </article>
        `,
      )
      .join("") || `<div class="empty-block">暂无配置源。可以用上方表单临时采集。</div>`;
}

function renderSourceRuns() {
  const runs = state.dashboard?.source_runs || [];
  $("source-run-list").innerHTML = runs.length
    ? runs.slice(0, 30).map(sourceRunTemplate).join("")
    : `<div class="empty-block">还没有采集记录。</div>`;
}

function sourceRunTemplate(item) {
  const status = String(item.status || "");
  return `
    <article class="data-item">
      <div class="item-head">
        <div class="item-title">${escapeHtml(item.source_name || item.source_type)}</div>
        <span class="badge ${statusClass(status)}">${escapeHtml(statusLabel(status))}</span>
      </div>
      <div class="meta">${escapeHtml(item.source_type)} · 采集 ${Number(item.raw_count) || 0} 条 · ${escapeHtml(formatTime(item.created_at))}</div>
      ${item.target ? `<div class="meta">目标：${escapeHtml(item.target)}</div>` : ""}
      ${item.error ? `<div class="notice fail">${escapeHtml(item.error)}</div>` : ""}
    </article>
  `;
}

async function refresh() {
  const [system, dashboard, auth] = await Promise.all([api("/api/system"), api("/api/dashboard"), api("/api/browser-auth/status")]);
  state.system = system;
  state.dashboard = dashboard;
  state.auth = auth.items || {};
  $("system-pill").textContent = system.llm.enabled ? "LLM 已连接" : "规则 fallback";
  $("system-subtitle").textContent = `${system.mode} · ${system.stats.raw_count || 0} raw · ${system.stats.lead_count || 0} 线索`;
  renderDashboard();
  renderSources();
  renderSourceRuns();
  renderAuth();
  await refreshRuns();
}

function renderAuth() {
  for (const platform of ["goofish", "xhs"]) {
    const item = state.auth?.[platform] || {};
    const ready = Boolean(item.has_storage_state || item.has_cookie);
    const badge = $(`auth-${platform}-badge`);
    const status = $(`auth-${platform}-status`);
    if (!badge || !status) continue;
    badge.textContent = ready ? "已授权" : item.session_status === "running" ? "登录中" : "待授权";
    badge.className = `badge ${ready ? "ok" : item.session_status === "running" ? "run" : ""}`;
    const method = item.has_storage_state ? "浏览器登录态" : item.has_cookie ? "Cookie" : "未保存";
    const session = item.session_status ? ` · ${item.session_status}` : "";
    status.textContent = `${method}${session}`;
  }
}

async function refreshRuns() {
  try {
    const data = await api("/api/agent/runs");
    state.runs = data.items || [];
  } catch (_) {
    state.runs = [];
  }
  renderRuns();
}

function renderRuns() {
  const runs = state.runs || [];
  $("run-list").innerHTML = runs.length
    ? runs.map(runTemplate).join("")
    : `<div class="empty-block">还没有研判记录。</div>`;
}

function runTemplate(item) {
  const risk = item.report?.risk_level || "";
  const steps = (item.steps || []).length;
  const active = state.activeRun?.run_id === item.run_id ? " active" : "";
  return `
    <article class="data-item run-item${active}" data-run-id="${escapeHtml(item.run_id)}" role="button" tabindex="0">
      <div class="item-head">
        <div class="item-title">${escapeHtml(item.objective || "(无目标)")}</div>
        <div class="run-actions">
          <span class="badge ${riskClass(risk)}">${escapeHtml(riskLabel(risk || item.status || ""))}</span>
          <button class="icon-button danger" type="button" data-delete-run-id="${escapeHtml(item.run_id)}" title="删除历史报告" aria-label="删除历史报告">×</button>
        </div>
      </div>
      <div class="meta">${escapeHtml(truncate(compactRunSummary(item.answer || ""), 120))}</div>
      <div class="meta">${escapeHtml(item.planner || "")} · ${steps} 步 · ${escapeHtml(formatTime(item.updated_at || item.created_at))}</div>
    </article>
  `;
}

function compactRunSummary(value) {
  return String(value || "")
    .replace(/^#+\s*/gm, "")
    .replace(/\s+/g, " ")
    .trim();
}

async function deleteRun(runId) {
  if (!runId) return;
  const ok = window.confirm("确定删除这份历史报告吗？不会删除已入库的样本、线索和实体。");
  if (!ok) return;
  await api(`/api/agent/runs/${encodeURIComponent(runId)}`, { method: "DELETE" });
  if (state.activeRun?.run_id === runId || state.currentRunId === runId) {
    state.activeRun = null;
    state.currentRunId = "";
    state.activeCategory = "all";
    state.activeEvidenceSource = "all";
    renderSteps(null);
    renderReport(null);
    renderDashboard();
  }
  await refresh();
}

function replayRun(runId) {
  const run = (state.runs || []).find((item) => item.run_id === runId);
  if (!run) return;
  state.activeRun = run;
  state.currentRunId = run.run_id || "";
  state.activeCategory = "all";
  state.activeEvidenceSource = "all";
  renderSteps(run);
  renderReport(run);
  renderDashboard();
  renderRuns();
  activateTab("report");
}

function activateTab(name) {
  document.querySelectorAll(".tab").forEach((item) => item.classList.toggle("active", item.dataset.tab === name));
  document.querySelectorAll(".tab-page").forEach((item) => item.classList.toggle("active", item.id === `tab-${name}`));
}

function setQuestion(text) {
  $("agent-input").value = text;
  $("agent-input").focus();
}

function buildProfilePrefix() {
  const brand = $("profile-brand").value.trim();
  const keywords = $("profile-keywords").value
    .split(/\n+/)
    .map((item) => item.trim())
    .filter(Boolean);
  const parts = [];
  if (brand) parts.push(`企业/品牌：${brand}`);
  if (keywords.length) parts.push(`重点关键词：${keywords.join("、")}`);
  return parts.length ? `${parts.join("；")}。\n` : "";
}

async function runAgent(message) {
  addMessage("user", message);
  if (!state.currentRunId) state.currentRunId = newRunId();
  const runId = state.currentRunId;
  const planId = `plan_${Date.now()}`;
  state.history.push({ id: planId, role: "plan", content: formatAgentPlan([], true) });
  renderMessages();
  $("run-button").disabled = true;
  $("run-button").textContent = "研判中";
  try {
    const run = await runAgentStream(message, planId);
    await finishAgentRun(run, planId);
  } catch (err) {
    try {
      // 流式中断时，run 可能已经在服务端执行甚至落库；只有在请求从未送达时才重跑，
      // 否则改为轮询历史记录恢复结果，避免重复采集与落库。
      const run = err.receivedEvents ? await recoverRun(runId) : await runAgentFallback(message, planId);
      await finishAgentRun(run, planId);
    } catch (fallbackErr) {
      setMessageContent(planId, ["## 计划与工具流", `- 失败：${fallbackErr.message}`].join("\n"));
      addMessage("assistant", `执行失败：${fallbackErr.message}`);
    }
  } finally {
    $("run-button").disabled = false;
    $("run-button").textContent = "运行 Agent";
  }
}

function newRunId() {
  return `chat_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function recoverRun(runId) {
  for (let attempt = 0; attempt < 5; attempt += 1) {
    await sleep(2000);
    const data = await api("/api/agent/runs").catch(() => null);
    const run = (data?.items || []).find((item) => item.run_id === runId);
    if (run) return run;
  }
  throw new Error("流式连接中断，且未能从历史记录恢复本次运行；请刷新历史报告确认结果，避免直接重跑造成重复采集。");
}

async function runAgentFallback(message, planId) {
  const run = await api("/api/agent/chat", {
    method: "POST",
    body: JSON.stringify({ message, run_id: state.currentRunId || "", history: agentHistoryPayload(), max_steps: 12 }),
  });
  setMessageContent(planId, formatAgentPlan(run.steps || []));
  return run;
}

async function runAgentStream(message, planId) {
  if (!window.ReadableStream) throw new Error("当前浏览器不支持流式读取");
  const res = await fetch("/api/agent/chat/stream", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, run_id: state.currentRunId || "", history: agentHistoryPayload(), max_steps: 12 }),
  });
  if (!res.ok || !res.body) {
    const text = await res.text();
    throw new Error(text || res.statusText);
  }

  const decoder = new TextDecoder();
  const reader = res.body.getReader();
  let buffer = "";
  let latestSteps = [];
  let finalRun = null;
  let receivedEvents = false;

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const chunks = buffer.split("\n\n");
      buffer = chunks.pop() || "";
      for (const chunk of chunks) {
        const event = parseSseChunk(chunk);
        if (!event) continue;
        receivedEvents = true;
        if (event.event === "step_started" || event.event === "step_completed") {
          latestSteps = event.data.steps || (event.data.step ? [...latestSteps.filter((step) => step.index !== event.data.step.index), event.data.step] : latestSteps);
          latestSteps.sort((a, b) => Number(a.index || 0) - Number(b.index || 0));
          setMessageContent(planId, formatAgentPlan(latestSteps));
        } else if (event.event === "final") {
          finalRun = event.data.run;
        } else if (event.event === "error") {
          throw new Error(event.data.error || "流式执行失败");
        }
      }
    }

    if (!finalRun) throw new Error("Agent 未返回最终报告");
  } catch (err) {
    err.receivedEvents = receivedEvents;
    throw err;
  }
  setMessageContent(planId, formatAgentPlan(finalRun.steps || latestSteps));
  return finalRun;
}

function parseSseChunk(chunk) {
  const eventLine = chunk
    .split("\n")
    .find((line) => line.startsWith("event:"));
  const dataLines = chunk
    .split("\n")
    .filter((line) => line.startsWith("data:"))
    .map((line) => line.replace(/^data:\s?/, ""));
  if (!dataLines.length) return null;
  try {
    return { event: eventLine ? eventLine.replace(/^event:\s?/, "") : "message", data: JSON.parse(dataLines.join("\n")) };
  } catch (_) {
    return null;
  }
}

async function finishAgentRun(run, planId) {
  state.activeRun = run;
  state.currentRunId = run?.run_id || state.currentRunId || "";
  state.activeCategory = "all";
  state.activeEvidenceSource = "all";
  setMessageContent(planId, formatAgentPlan(run.steps || []));
  addRunAnswer(run);
  renderSteps(run);
  renderReport(run);
  renderDashboard();
  activateTab("report");
  await refresh();
  state.activeRun = run;
  state.currentRunId = run?.run_id || state.currentRunId || "";
  renderReport(run);
  renderDashboard();
}

function bindEvents() {
  // 列表类内容由 innerHTML 反复重渲染，统一用事件委托，避免每次渲染后重新绑定监听
  document.addEventListener("click", (event) => {
    const refButton = event.target.closest("[data-ref]");
    if (refButton) {
      state.activeEvidenceSource = "all";
      activateTab("evidence");
      renderDashboard();
      setTimeout(() => {
        const target = document.querySelector(`[data-evidence-ref="${refButton.dataset.ref}"]`);
        if (target) target.scrollIntoView({ behavior: "smooth", block: "center" });
      }, 50);
      return;
    }
    const categoryButton = event.target.closest("[data-category]");
    if (categoryButton) {
      state.activeCategory = categoryButton.dataset.category || "all";
      renderReport(state.activeRun);
      renderDashboard();
      return;
    }
    const sourceFilterButton = event.target.closest("[data-source-filter]");
    if (sourceFilterButton) {
      state.activeEvidenceSource = sourceFilterButton.dataset.sourceFilter || "all";
      renderDashboard();
      return;
    }
    if (event.target.closest("[data-open-evidence]")) {
      activateTab("evidence");
      return;
    }
    const deleteButton = event.target.closest("[data-delete-run-id]");
    if (deleteButton) {
      deleteRun(deleteButton.dataset.deleteRunId);
      return;
    }
    const runItem = event.target.closest("[data-run-id]");
    if (runItem) replayRun(runItem.dataset.runId);
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const runItem = event.target instanceof Element ? event.target.closest("[data-run-id]") : null;
    if (!runItem) return;
    event.preventDefault();
    replayRun(runItem.dataset.runId);
  });

  $("agent-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const message = $("agent-input").value.trim();
    if (!message) return;
    $("agent-input").value = "";
    runAgent(`${buildProfilePrefix()}${message}`);
  });

  $("new-chat").addEventListener("click", () => {
    state.history = [];
    state.activeRun = null;
    state.currentRunId = "";
    renderMessages();
    renderSteps(null);
    renderReport(null);
    $("agent-input").focus();
  });

  $("apply-profile").addEventListener("click", () => {
    const prefix = buildProfilePrefix();
    if (!prefix) return;
    const current = $("agent-input").value.trim();
    $("agent-input").value = current || "我们公司最近 30 天有哪些外部风险？";
    $("agent-input").focus();
  });

  document.querySelectorAll(".tab").forEach((button) => {
    button.addEventListener("click", () => activateTab(button.dataset.tab));
  });

  $("history-refresh").addEventListener("click", () => refreshRuns());
  $("auth-refresh").addEventListener("click", () => refreshAuth());

  document.querySelectorAll("[data-auth-start]").forEach((button) => {
    button.addEventListener("click", () => startBrowserAuth(button.dataset.authStart));
  });
  document.querySelectorAll("[data-auth-complete]").forEach((button) => {
    button.addEventListener("click", () => completeBrowserAuth(button.dataset.authComplete));
  });
  document.querySelectorAll("[data-auth-clear]").forEach((button) => {
    button.addEventListener("click", () => clearBrowserAuth(button.dataset.authClear));
  });
  document.querySelectorAll("[data-cookie-save]").forEach((button) => {
    button.addEventListener("click", () => saveCookieAuth(button.dataset.cookieSave));
  });

  $("source-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const sourceType = $("source-type").value;
    const text = $("source-text").value.trim();
    const links = $("source-links").value
      .split(/\n+/)
      .map((item) => item.trim())
      .filter(Boolean);
    const imageRef = $("source-image").value.trim();
    const imageText = $("source-image-text").value.trim();
    const target = $("source-target").value.trim();
    const body = {
      source_type: sourceType,
      name: $("source-name").value.trim() || sourceType,
      target,
      items: [],
      options: {},
      process: true,
    };
    if (sourceType === "manual_upload") {
      body.options.text = text;
      body.options.links = links;
      body.options.images = imageRef ? [{ path: imageRef, ocr_text: imageText }] : [];
    } else if (sourceType === "rss") {
      body.options.feeds = target ? [target] : [];
    } else if (sourceType === "goofish" || sourceType === "xhs") {
      if (target && !/^https?:\/\//i.test(target)) {
        body.options.keyword = target;
        body.options.mode = "browser";
      }
      if (target && /^https?:\/\//i.test(target)) body.target = target;
      if (text) body.options.content = text;
      if (links.length) body.items = links.map((url) => ({ url }));
    }
    await api("/api/sources/collect", { method: "POST", body: JSON.stringify(body) });
    $("source-text").value = "";
    $("source-links").value = "";
    $("source-image").value = "";
    $("source-image-text").value = "";
    await refresh();
    activateTab("evidence");
  });
}

async function refreshAuth() {
  const auth = await api("/api/browser-auth/status");
  state.auth = auth.items || {};
  renderAuth();
}

async function startBrowserAuth(platform) {
  setAuthMessage("正在打开登录窗口。如果你在 Docker 容器里运行，容器通常无法弹出宿主机浏览器，请改用 Cookie 授权。");
  try {
    const result = await api("/api/browser-auth/start", { method: "POST", body: JSON.stringify({ platform }) });
    setAuthMessage(result.message || "已启动登录授权。");
    await refreshAuth();
  } catch (err) {
    setAuthMessage(`启动失败：${err.message}。Docker 场景建议使用 Cookie 授权。`, true);
  }
}

async function completeBrowserAuth(platform) {
  try {
    const result = await api("/api/browser-auth/complete", { method: "POST", body: JSON.stringify({ platform }) });
    setAuthMessage(result.message || "已请求保存授权。");
    await refreshAuth();
  } catch (err) {
    setAuthMessage(`保存失败：${err.message}`, true);
  }
}

async function saveCookieAuth(platform) {
  const input = $(`cookie-${platform}`);
  const cookie = input.value.trim();
  if (!cookie) {
    setAuthMessage("请先粘贴 Cookie。", true);
    input.focus();
    return;
  }
  try {
    const result = await api("/api/browser-auth/cookie", { method: "POST", body: JSON.stringify({ platform, cookie }) });
    input.value = "";
    setAuthMessage(result.message || "Cookie 已保存。");
    await refreshAuth();
  } catch (err) {
    setAuthMessage(`保存 Cookie 失败：${err.message}`, true);
  }
}

async function clearBrowserAuth(platform) {
  try {
    const result = await api("/api/browser-auth/clear", { method: "POST", body: JSON.stringify({ platform }) });
    setAuthMessage(result.message || "授权已清除。");
    await refreshAuth();
  } catch (err) {
    setAuthMessage(`清除失败：${err.message}`, true);
  }
}

function setAuthMessage(message, failed = false) {
  const el = $("auth-message");
  el.textContent = message;
  el.className = `notice ${failed ? "fail" : ""}`;
}

function statusLabel(status) {
  return { completed: "成功", failed: "失败", running: "进行中" }[status] || status || "未知";
}

function statusClass(status) {
  return { completed: "ok", failed: "fail", running: "run" }[status] || "";
}

function riskLabel(risk) {
  return { none: "无明确风险", low: "低", medium: "中", high: "高", critical: "严重", completed: "完成" }[risk] || risk || "待定";
}

function riskClass(risk) {
  if (risk === "critical" || risk === "high") return "critical";
  if (risk === "medium") return "medium";
  if (risk === "low") return "low";
  return "";
}

function filterEvidence(items) {
  let rows = items || [];
  if (state.activeCategory !== "all") rows = rows.filter((item) => (item.risk_types || []).includes(state.activeCategory));
  if (state.activeEvidenceSource !== "all") rows = rows.filter((item) => item.source_type === state.activeEvidenceSource);
  return rows;
}

function riskTypeLabel(value) {
  return {
    fraud: "诈骗",
    traffic_diversion: "引流",
    cheating: "作弊",
    tool_trade: "工具交易",
    account_trade: "账号买卖",
    data_trade: "数据交易",
    code_farm: "接码养号",
    recruiting: "招募代理",
    benign: "低风险",
  }[value] || value || "未知";
}

function sourceLabel(value) {
  return { goofish: "闲鱼", xhs: "小红书", rss: "RSS/Atom", manual_upload: "手动上传", unknown: "未知来源" }[value] || value || "未知来源";
}

function entityTypeLabel(value) {
  return {
    seller_account: "卖家",
    im_account: "账号",
    wechat: "微信",
    telegram: "TG",
    qq: "QQ",
    phone: "手机号",
    email: "邮箱",
    url: "链接",
    domain: "域名",
    item_id: "商品ID",
    price: "价格",
    location: "地区",
    account_asset: "账号资产",
    tool_asset: "工具资产",
    data_asset: "数据资产",
    payment_signal: "资金信号",
    risk_feature: "风险特征",
    slang: "黑话",
  }[value] || value || "实体";
}

function formatTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString("zh-CN", { hour12: false });
}

function truncate(value, max) {
  const text = String(value || "");
  return text.length > max ? `${text.slice(0, max)}...` : text;
}

bindEvents();
renderMessages();
renderSteps(null);
renderReport(null);
refresh().catch((err) => {
  $("system-pill").textContent = "连接失败";
  $("system-subtitle").textContent = err.message;
});
