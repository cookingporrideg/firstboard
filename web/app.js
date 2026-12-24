(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const ui = {
    messages: $("messages"), input: $("message-input"), send: $("send-button"), busy: $("busy"),
    state: $("state-badge"), connection: $("connection"), projects: $("projects-view"), workbench: $("workbench-view"),
    candidates: $("candidates"), candidateSection: $("candidates-section"), welcome: $("welcome-card"),
    seed: $("seed-card"), config: $("config-section"), error: $("error-card"), run: $("run-button"),
    pickHint: $("pick-hint"), details: $("personalize-details")
  };
  const stateLabels = {
    idle: "等你发消息", discovering: "正在找方案", awaiting_choice: "等你选一个", ready: "可以生成了",
    running: "正在生成", completed: "已经做好", error: "需要处理"
  };
  let session = null;
  let polling = false;
  let activeTab = "projects";
  const apiToken = new URLSearchParams(window.location.search).get("token") || "";
  let lastRenderKey = "";
  let candidatesRenderKey = "";
  let loadedWorkbenchKey = "";

  async function api(path, options = {}) {
    const response = await fetch(path, {
      ...options,
      headers: { "Content-Type": "application/json", "X-FirstBoard-Client": "web", "X-FirstBoard-Token": apiToken, ...(options.headers || {}) }
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error?.message || `请求失败 (${response.status})`);
    return data;
  }

  /** 只接受 http/https，避免把奇怪协议写进 href。 */
  function safeUrl(value) {
    if (typeof value !== "string") return "";
    const raw = value.trim();
    if (!raw) return "";
    try {
      const parsed = new URL(raw, window.location.origin);
      return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.href : "";
    } catch (_error) {
      return "";
    }
  }

  function safeQqUrl(value) {
    const url = safeUrl(value);
    if (!url) return "";
    try {
      const parsed = new URL(url);
      const host = parsed.hostname.toLowerCase();
      return ["qm.qq.com", "jq.qq.com", "qun.qq.com"].includes(host) ? parsed.href : "";
    } catch (_error) {
      return "";
    }
  }

  function setConnection(ok, text) {
    const connectionKey = `${ok}:${text}`;
    if (ui.connection.dataset.state === connectionKey) return;
    ui.connection.dataset.state = connectionKey;
    ui.connection.classList.toggle("off", !ok);
    ui.connection.textContent = "";
    const dot = document.createElement("i");
    ui.connection.append(dot, document.createTextNode(text));
  }

  async function createSession() {
    try {
      session = await api("/api/sessions", { method: "POST", body: "{}" });
      lastRenderKey = "";
      candidatesRenderKey = "";
      loadedWorkbenchKey = "";
      setConnection(true, "本地运行");
      if (ui.details) ui.details.open = false;
      render(true);
    } catch (error) {
      setConnection(false, "连接失败");
      appendLocalError(error.message);
    }
  }

  async function refresh() {
    if (!session || polling) return;
    polling = true;
    try {
      session = await api(`/api/sessions/${session.session_id}`);
      setConnection(true, "本地运行");
      render();
    } catch (error) {
      setConnection(false, "连接中断");
    } finally {
      polling = false;
    }
  }

  async function sendMessage(message) {
    const text = (message || "").trim();
    if (!text || !session) return;
    ui.send.disabled = true;
    try {
      session = await api(`/api/sessions/${session.session_id}/messages`, { method: "POST", body: JSON.stringify({ message: text }) });
      ui.input.value = "";
      render();
      setTimeout(refresh, 250);
    } catch (error) {
      appendLocalError(error.message);
    } finally {
      ui.send.disabled = false;
      ui.input.focus();
    }
  }

  function appendLocalError(text) {
    const row = document.createElement("div");
    row.className = "message error";
    const bubble = document.createElement("div");
    bubble.className = "bubble";
    bubble.textContent = `界面请求失败：${text}`;
    row.appendChild(bubble);
    ui.messages.appendChild(row);
    ui.messages.scrollTop = ui.messages.scrollHeight;
  }

  function buildMessageRow(message) {
    const row = document.createElement("div");
    row.className = `message ${message.role} ${message.kind || "text"}`;
    row.dataset.messageId = message.id;
    if (message.role === "assistant") {
      const avatar = document.createElement("div");
      avatar.className = "avatar";
      avatar.textContent = "FB";
      row.appendChild(avatar);
    }
    const bubble = document.createElement("div");
    bubble.className = "bubble";
    bubble.textContent = message.content;
    row.appendChild(bubble);
    return row;
  }

  function renderMessages(messages) {
    const existingRows = Array.from(ui.messages.querySelectorAll("[data-message-id]"));
    const shouldFollow = existingRows.length === 0 ||
      ui.messages.scrollHeight - ui.messages.scrollTop - ui.messages.clientHeight < 96;
    const isSamePrefix = existingRows.every((row, index) => messages[index]?.id === row.dataset.messageId);

    // 既有消息保持原 DOM，不重放入场动画；只追加真正新增的消息。
    if (!isSamePrefix || existingRows.length > messages.length) {
      ui.messages.textContent = "";
      messages.forEach((message) => ui.messages.appendChild(buildMessageRow(message)));
    } else {
      messages.slice(existingRows.length).forEach((message) => ui.messages.appendChild(buildMessageRow(message)));
    }
    // 用户正在向上阅读时不强制跳底；原本接近底部或首次加载才跟随新消息。
    if (shouldFollow) ui.messages.scrollTop = ui.messages.scrollHeight;
  }

  /** 读取候选的可选 QQ 群字段；没有就返回空，绝不编造。 */
  function readQqGroups(project) {
    const links = [];
    const numbers = [];
    const pushLink = (value) => {
      const url = safeQqUrl(value);
      if (url && !links.includes(url)) links.push(url);
    };
    const pushNumber = (value) => {
      const text = typeof value === "number" ? String(value) : (typeof value === "string" ? value.trim() : "");
      if (text && !numbers.includes(text)) numbers.push(text);
    };

    if (Array.isArray(project.qq_group_links)) project.qq_group_links.forEach(pushLink);
    if (Array.isArray(project.qq_group_numbers)) project.qq_group_numbers.forEach(pushNumber);
    if (Array.isArray(project.qq_groups)) {
      for (const group of project.qq_groups) {
        if (!group || typeof group !== "object") continue;
        if (group.url) pushLink(group.url);
        if (group.number && !group.url) pushNumber(group.number);
      }
    }
    return { links, numbers };
  }

  function renderQqRow(project) {
    const { links, numbers } = readQqGroups(project);
    if (!links.length && !numbers.length) return null;

    const row = document.createElement("div");
    row.className = "candidate-qq";
    for (const url of links) {
      const link = document.createElement("a");
      link.className = "qq-link";
      link.href = url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = "QQ交流群";
      row.appendChild(link);
    }
    for (const number of numbers) {
      const text = document.createElement("span");
      text.className = "qq-number";
      text.textContent = `QQ群：${number}`;
      row.appendChild(text);
    }
    return row;
  }

  function renderCandidates(snapshot) {
    const nextKey = JSON.stringify({
      candidates: snapshot.candidates,
      pickIndex: snapshot.config.pick_index,
      confirmed: snapshot.selection_confirmed
    });
    if (nextKey === candidatesRenderKey) {
      ui.candidates.querySelectorAll("button").forEach((button) => { button.disabled = snapshot.busy; });
      return;
    }
    candidatesRenderKey = nextKey;
    ui.candidates.textContent = "";
    for (const project of snapshot.candidates) {
      const card = document.createElement("article");
      card.className = `candidate${snapshot.selection_confirmed && snapshot.config.pick_index === project.index ? " selected" : ""}`;
      const cover = document.createElement("div");
      cover.className = "candidate-cover";
      if (project.cover_url) {
        const img = document.createElement("img");
        img.src = project.cover_url;
        img.alt = "";
        img.loading = "lazy";
        img.referrerPolicy = "no-referrer";
        img.onerror = () => img.remove();
        cover.appendChild(img);
      }
      const number = document.createElement("span");
      number.className = "candidate-number";
      number.textContent = String(project.index + 1).padStart(2, "0");
      cover.appendChild(number);
      const body = document.createElement("div");
      body.className = "candidate-body";
      const title = document.createElement("h3");
      title.textContent = project.name;
      const meta = document.createElement("div");
      meta.className = "candidate-meta";
      meta.textContent = `${project.author || "未知作者"} · ${project.eda_origin === "pro" ? "嘉立创EDA专业版" : "嘉立创EDA标准版"}`;
      const stats = document.createElement("div");
      stats.className = "candidate-stats";
      const extraParts = Array.isArray(project.extra_parts) ? project.extra_parts : [];
      [`完整度 ${Math.round(project.completeness_score || 0)}`, `BOM ${project.bom_count || 0}`, `板外提醒 ${extraParts.length}`].forEach((value) => {
        const chip = document.createElement("span"); chip.textContent = value; stats.appendChild(chip);
      });
      body.append(title, meta, stats);
      if (project.similarity_reason) {
        const reason = document.createElement("div"); reason.className = "candidate-reason"; reason.textContent = project.similarity_reason; body.appendChild(reason);
      }
      const parts = document.createElement("div");
      parts.className = "candidate-parts";
      parts.textContent = extraParts.length
        ? `别漏买：${extraParts.slice(0, 2).map((p) => p.name).join("、")}`
        : (project.firmware_count ? `含 ${project.firmware_count} 项固件/源码附件` : "原帖含工程与复刻资料，请核对开源协议");
      body.appendChild(parts);
      const qqRow = renderQqRow(project);
      if (qqRow) body.appendChild(qqRow);
      const footer = document.createElement("div"); footer.className = "candidate-footer";
      const link = document.createElement("a"); link.href = project.url; link.target = "_blank"; link.rel = "noopener noreferrer"; link.textContent = "查看原帖 ↗";
      const choose = document.createElement("button"); choose.type = "button"; choose.className = "button button-secondary";
      choose.textContent = snapshot.selection_confirmed && snapshot.config.pick_index === project.index ? "已选择" : "选这个";
      choose.disabled = snapshot.busy;
      choose.addEventListener("click", () => sendMessage(`选第 ${project.index + 1} 个`));
      footer.append(link, choose); body.appendChild(footer); card.append(cover, body); ui.candidates.appendChild(card);
    }
  }

  function render(force = false) {
    if (!session) return;
    const renderKey = `${session.session_id}:${session.updated_at}`;
    if (!force && renderKey === lastRenderKey) return;
    lastRenderKey = renderKey;
    renderMessages(session.messages);
    ui.state.textContent = stateLabels[session.state] || session.state;
    ui.state.className = `state-badge${session.busy ? " busy-state" : ""}${session.state === "error" ? " error-state" : ""}`;
    ui.busy.hidden = !session.busy;
    const hasCandidates = session.candidates.length > 0;
    ui.welcome.hidden = hasCandidates || session.state === "discovering";
    ui.seed.hidden = !session.seed;
    if (session.seed) {
      $("seed-name").textContent = session.seed.inferred_project_name;
      $("seed-detail").textContent = (session.seed.visual_traits || []).slice(0, 2).join("；") || (session.seed.visual_tags || []).join(" · ");
      const backend = session.seed.llm_backend || "";
      $("backend-badge").textContent = backend ? `识别方式：${backend}` : "";
      $("backend-badge").hidden = !backend;
    }
    ui.candidateSection.hidden = !hasCandidates;
    if (ui.pickHint) ui.pickHint.hidden = !hasCandidates || session.selection_confirmed;
    // 选中候选之后才出现生成与个性化设置，避免一上来就堆参数。
    ui.config.hidden = !hasCandidates || !session.selection_confirmed;
    $("match-mode").textContent = session.search?.fallback_mode ? "没有一模一样的，给你找了长得像的" : `按「${session.search?.matched_query || "自动识别"}」找到的`;
    renderCandidates(session);
    if (document.activeElement !== $("signature-input")) $("signature-input").value = session.config.signature_text;
    $("side-input").value = session.config.preferred_side;
    $("decorative-input").checked = session.config.keep_decorative;
    ui.run.disabled = session.busy || !session.selection_confirmed;
    ui.run.textContent = session.report ? "按当前设置再生成一次" : "开始生成";
    ui.error.hidden = !session.error;
    $("error-text").textContent = session.error || "";
    const selected = session.candidates[session.config.pick_index];
    $("project-link").hidden = !selected;
    if (selected) $("project-link").href = selected.url;
    renderWorkbench();
  }

  function renderWorkbench() {
    const ready = !!(session.artifacts && session.report);
    $("workbench-empty").hidden = ready;
    $("deliverables").hidden = !ready;
    $("workbench-frame").hidden = !ready;
    if (ready) {
      const frame = $("workbench-frame");
      const reportKey = `${session.session_id}:${JSON.stringify(session.report)}`;
      if (loadedWorkbenchKey !== reportKey) {
        frame.src = session.artifacts.workbench_url;
        loadedWorkbenchKey = reportKey;
      }
      $("download-bom").href = session.artifacts.bom_url;
      $("download-report").href = session.artifacts.report_url;
    } else {
      const frame = $("workbench-frame");
      if (loadedWorkbenchKey || frame.hasAttribute("src")) frame.removeAttribute("src");
      loadedWorkbenchKey = "";
    }
  }

  function switchTab(tab) {
    activeTab = tab;
    ui.projects.hidden = tab !== "projects";
    ui.workbench.hidden = tab !== "workbench";
    $("tab-projects").classList.toggle("active", tab === "projects");
    $("tab-workbench").classList.toggle("active", tab === "workbench");
    $("tab-projects").setAttribute("aria-selected", String(tab === "projects"));
    $("tab-workbench").setAttribute("aria-selected", String(tab === "workbench"));
  }

  $("composer").addEventListener("submit", (event) => { event.preventDefault(); sendMessage(ui.input.value); });
  ui.input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); sendMessage(ui.input.value); }
  });
  document.querySelectorAll("[data-prompt]").forEach((button) => button.addEventListener("click", () => {
    if (button.dataset.fill === "true") {
      ui.input.value = button.dataset.prompt || "";
      ui.input.focus();
      return;
    }
    sendMessage(button.dataset.prompt);
  }));
  $("new-session").addEventListener("click", () => { session = null; ui.messages.textContent = ""; createSession(); });
  $("tab-projects").addEventListener("click", () => switchTab("projects"));
  $("tab-workbench").addEventListener("click", () => switchTab("workbench"));
  $("apply-config").addEventListener("click", async () => {
    if (!session || session.busy) return;
    const desiredSignature = $("signature-input").value.trim();
    const desiredSide = $("side-input").value;
    const desiredDecorative = $("decorative-input").checked;
    if (!desiredSignature) { appendLocalError("签名不能为空。"); return; }
    if (desiredSignature !== session.config.signature_text) await sendMessage(`签名改成 ${desiredSignature}`);
    if (desiredSide !== session.config.preferred_side) await sendMessage(desiredSide === "bottom" ? "印背面" : "印正面");
    if (desiredDecorative !== session.config.keep_decorative) await sendMessage(desiredDecorative ? "保留装饰丝印" : "隐藏装饰丝印");
  });
  ui.run.addEventListener("click", () => sendMessage(session?.report ? "重新生成" : "开始生成"));
  setInterval(refresh, 1400);
  createSession();
})();
