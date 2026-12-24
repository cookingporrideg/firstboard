(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const ui = {
    messages: $("messages"), input: $("message-input"), send: $("send-button"), busy: $("busy"),
    state: $("state-badge"), connection: $("connection"), projects: $("projects-view"), workbench: $("workbench-view"),
    candidates: $("candidates"), candidateSection: $("candidates-section"), welcome: $("welcome-card"),
    seed: $("seed-card"), config: $("config-section"), error: $("error-card"), run: $("run-button")
  };
  const stateLabels = { idle: "等待灵感", discovering: "识别检索中", awaiting_choice: "等待选方案", ready: "等待生成", running: "工具执行中", completed: "本轮已完成", error: "需要处理" };
  let session = null;
  let polling = false;
  let activeTab = "projects";

  async function api(path, options = {}) {
    const response = await fetch(path, {
      ...options,
      headers: { "Content-Type": "application/json", "X-FirstBoard-Client": "web", ...(options.headers || {}) }
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error?.message || `请求失败 (${response.status})`);
    return data;
  }

  function setConnection(ok, text) {
    ui.connection.innerHTML = "";
    const dot = document.createElement("i");
    if (!ok) dot.style.background = "#ef8c7c";
    ui.connection.append(dot, document.createTextNode(text));
  }

  async function createSession() {
    try {
      session = await api("/api/sessions", { method: "POST", body: "{}" });
      setConnection(true, "本地运行");
      render();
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

  function renderMessages(messages) {
    ui.messages.innerHTML = "";
    for (const message of messages) {
      const row = document.createElement("div");
      row.className = `message ${message.role} ${message.kind || "text"}`;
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
      ui.messages.appendChild(row);
    }
    ui.messages.scrollTop = ui.messages.scrollHeight;
  }

  function renderCandidates(snapshot) {
    ui.candidates.innerHTML = "";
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
      [`完整度 ${Math.round(project.completeness_score || 0)}`, `BOM ${project.bom_count || 0}`, `板外提醒 ${project.extra_parts.length}`].forEach((value) => {
        const chip = document.createElement("span"); chip.textContent = value; stats.appendChild(chip);
      });
      body.append(title, meta, stats);
      if (project.similarity_reason) {
        const reason = document.createElement("div"); reason.className = "candidate-reason"; reason.textContent = project.similarity_reason; body.appendChild(reason);
      }
      const parts = document.createElement("div");
      parts.className = "candidate-parts";
      parts.textContent = project.extra_parts.length ? `别漏买：${project.extra_parts.slice(0, 2).map((p) => p.name).join("、")}` : (project.firmware_count ? `含 ${project.firmware_count} 项固件/源码附件` : "原帖含工程与复刻资料，请核对开源协议");
      body.appendChild(parts);
      const footer = document.createElement("div"); footer.className = "candidate-footer";
      const link = document.createElement("a"); link.href = project.url; link.target = "_blank"; link.rel = "noopener noreferrer"; link.textContent = "查看原帖 ↗";
      const choose = document.createElement("button"); choose.type = "button"; choose.className = "button button-secondary";
      choose.textContent = snapshot.selection_confirmed && snapshot.config.pick_index === project.index ? "已选择" : "选这个";
      choose.disabled = snapshot.busy;
      choose.addEventListener("click", () => sendMessage(`选第 ${project.index + 1} 个`));
      footer.append(link, choose); body.appendChild(footer); card.append(cover, body); ui.candidates.appendChild(card);
    }
  }

  function render() {
    if (!session) return;
    renderMessages(session.messages);
    ui.state.textContent = stateLabels[session.state] || session.state;
    ui.state.className = `state-badge${session.busy ? " busy-state" : ""}${session.state === "error" ? " error-state" : ""}`;
    ui.busy.hidden = !session.busy;
    ui.welcome.hidden = session.candidates.length > 0 || session.state === "discovering";
    ui.seed.hidden = !session.seed;
    if (session.seed) {
      $("seed-name").textContent = session.seed.inferred_project_name;
      $("seed-detail").textContent = (session.seed.visual_traits || []).slice(0, 2).join("；") || (session.seed.visual_tags || []).join(" · ");
      $("backend-badge").textContent = session.seed.llm_backend;
    }
    ui.candidateSection.hidden = session.candidates.length === 0;
    ui.config.hidden = session.candidates.length === 0;
    $("match-mode").textContent = session.search?.fallback_mode ? "同外观 / 同玩法近似 Top 3" : `匹配词：${session.search?.matched_query || "自动识别"}`;
    renderCandidates(session);
    if (document.activeElement !== $("signature-input")) $("signature-input").value = session.config.signature_text;
    $("side-input").value = session.config.preferred_side;
    $("decorative-input").checked = session.config.keep_decorative;
    ui.run.disabled = session.busy || !session.selection_confirmed;
    ui.run.textContent = session.report ? "按当前设置重新生成" : "开始生成";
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
      if (frame.dataset.session !== session.session_id || frame.dataset.updated !== session.updated_at) {
        frame.src = session.artifacts.workbench_url;
        frame.dataset.session = session.session_id;
        frame.dataset.updated = session.updated_at;
      }
      $("download-bom").href = session.artifacts.bom_url;
      $("download-report").href = session.artifacts.report_url;
    } else {
      $("workbench-frame").removeAttribute("src");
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
  document.querySelectorAll("[data-prompt]").forEach((button) => button.addEventListener("click", () => sendMessage(button.dataset.prompt)));
  $("new-session").addEventListener("click", () => { session = null; ui.messages.innerHTML = ""; createSession(); });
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
