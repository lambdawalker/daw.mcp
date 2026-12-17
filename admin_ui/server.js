"use strict";

(() => {
  const labels = { starting: "Starting", loading: "Loading", ready: "Ready", degraded: "Degraded",
    empty: "No instruments", error: "Configuration error", offline: "Disconnected" };
  const rank = { loading: 0, failed: 1, queued: 2, ready: 3, idle: 4 };
  const loads = $("#parallelLoads");
  let view, filter = "all", initialized = false, copying = false;
  let noticeTimer, lastRows, lastActivity;
  const elapsed = n => n >= 60 ? Math.floor(n / 60) + "m " + Math.floor(n % 60) + "s" : n.toFixed(1) + "s";

  function show(id, limits) {
    for (const tab of document.querySelectorAll(".host-tabs button")) {
      const active = tab.id === id;
      $("#" + tab.getAttribute("aria-controls")).hidden = !active;
      tab.setAttribute("aria-pressed", active);
    }
    document.title = { toServer: "Render server", toStudio: "Studio", toLibrary: "Plugin library", toPresets: "Saved instruments", toSettings: "Render settings" }[id] + " · daw.mcp";
    document.dispatchEvent(new CustomEvent("host-view", { detail: id }));
    if (id === "toSettings") renderSettings.open(limits);
  }
  document.addEventListener("studio-limits", event => show("toSettings", event.detail));
  for (const tab of document.querySelectorAll(".host-tabs button")) tab.onclick = () => show(tab.id);
  $("#choosePlugins").onclick = () => show("toLibrary");

  function notice(text, error = false) {
    clearTimeout(noticeTimer);
    const panel = $("#serverNotice");
    panel.hidden = !text;
    panel.textContent = text;
    panel.classList.toggle("error", error);
    if (!error) noticeTimer = setTimeout(() => { panel.hidden = true; }, 6500);
  }

  function instrument(item) {
    const row = node("li");
    row.dataset.loadState = item.status;
    const title = node("div", undefined, "load-name");
    title.append(node("strong", item.name), node("code", item.alias));
    if (item.error) title.append(node("p", item.error));
    const label = item.status[0].toUpperCase() + item.status.slice(1);
    row.append(pluginTile({ displayKind: "instrument", info: pluginInfo(item.name) }),
      title, node("span", label, "status " + item.status));
    if (item.status === "idle" || item.status === "failed") {
      const action = node("button", item.status === "idle" ? "Load" : "Retry");
      action.setAttribute("aria-label", action.textContent + " " + item.name);
      action.onclick = () => loadNow([item.alias]);
      row.append(action);
    } else {
      row.append(node("span", item.status === "queued" ? "—" : elapsed(item.seconds), "load-time"));
    }
    return row;
  }

  function drawLoads() {
    const { items, phase, seconds, error } = view;
    const selected = state => items.filter(i => state === "all" || i.status === state);
    const { completed, total } = view;
    $("#loadTitle").textContent = items.length
      ? selected("ready").length + " of " + items.length + " instruments loaded"
      : "Instruments";
    $(".elapsed").hidden = $(".load-track").hidden = !total;
    $("#onDemandHint").hidden = !items.length;
    $("#startupTime").textContent = (phase === "loading" ? "Loading " : "Last load ") +
      completed + "/" + total + " · " + elapsed(seconds);
    $("#loadBar").max = total || 1;
    $("#loadBar").value = completed;
    $("#loadPercent").textContent = total ? Math.floor(completed / total * 100) + "%" : "—";
    for (const button of document.querySelectorAll("[data-load]")) {
      button.querySelector("span").textContent = selected(button.dataset.load).length;
      button.setAttribute("aria-pressed", button.dataset.load === filter);
    }
    const rows = selected(filter).sort((a,b) => rank[a.status] - rank[b.status]);
    const signature = JSON.stringify(rows.map(({ seconds, ...rest }) => rest));
    if (lastRows !== signature) {
      $("#instrumentLoads").replaceChildren(...rows.map(instrument));
      lastRows = signature;
    }
    const list = $("#instrumentLoads");
    rows.forEach((item, i) => {
      if (item.status === "loading") list.children[i].lastElementChild.textContent = elapsed(item.seconds);
    });
    for (const button of list.querySelectorAll("button")) {
      button.disabled = ["starting", "error", "offline"].includes(phase);
    }
    $("#noLoads").hidden = rows.length > 0;
    $("#noLoads h2").textContent = items.length ? "No matching instruments" :
      phase === "starting" ? "Reading configuration" : error || "No instruments enabled";
    $("#noLoads p").textContent = items.length ? "Try another status above." :
      phase === "empty" ? "Enable a trusted VST3 instrument to render MIDI." : "";
    $("#choosePlugins").hidden = items.length > 0 || phase === "starting";
  }

  for (const button of document.querySelectorAll("[data-load]")) {
    button.onclick = () => {
      filter = button.dataset.load;
      drawLoads();
      $("#loadList").scrollTop = 0;
    };
  }

  function drawActivity({ active, preview, activity, phase }) {
    const busy = Boolean(active || preview);
    const mode = {stream: "HTTP preview", listen: "Live preview", analyze: "Audio analysis"};
    $("#renderState").textContent = phase === "loading" ? "Loading" : active ? "Rendering" : preview ? "AI preview" : "Idle";
    $("#renderState").classList.toggle("checking", busy);
    $("#activeRender").hidden = !busy;
    if (busy) {
      const text = active ? [active.aliases.join(", ")] : [];
      if (preview) text.push(mode[preview.mode] + " · rev " + preview.revision +
        (preview.beat == null ? " · preparing" : " · beat " + preview.beat));
      $("#activeRender strong").textContent = text.join(" / ");
      $("#activeRender span").textContent = active ? elapsed(active.seconds) : "";
    }
    $("#noActivity").hidden = busy || activity.length > 0;
    const signature = JSON.stringify(activity);
    if (signature === lastActivity) return;
    lastActivity = signature;
    $("#requests").replaceChildren(...activity.map(item => {
      const row = node("li");
      const code = node("span", item.status, item.status < 400 ? "ok" : "bad");
      const post = ["/session", "/render", "/instruments/load", "/instruments/audition", "/studio/edit",
        "/studio/render", "/studio/stream", "/studio/analyze"];
      const method = item.operation === "/studio/listen" ? "WS" : post.includes(item.operation) ? "POST" : "GET";
      row.append(node("time", item.time), node("code", method + " " + item.operation), code,
        node("span", item.duration_ms >= 1000 ? elapsed(item.duration_ms / 1000) : item.duration_ms + " ms"));
      if (item.limits) {
        const review = node("button", "Review limits", "review-limits");
        review.onclick = () => show("toSettings", item.limits);
        row.append(review);
      }
      return row;
    }));
  }

  function draw(data) {
    const { phase, limits, address } = data;
    if (!initialized) {
      $(".host-tabs").hidden = false;
      show("toServer");
      loads.add(new Option("Auto (" + limits.auto + ")", "auto"));
      for (let i = 1; i <= limits.max_manual; ++i) loads.add(new Option(String(i), String(i)));
      loads.value = String(data.parallel_loads ?? "auto");
      loads.disabled = false;
      initialized = true;
    }
    if (view?.phase !== phase) {
      if (data.error) notice(data.error, true);
      else if (["offline", "error"].includes(view?.phase)) notice("");
    }
    if (view && view.parallel_loads !== data.parallel_loads && !loads.disabled) {
      loads.value = String(data.parallel_loads ?? "auto");
    }
    if (view?.phase === "offline") loads.disabled = false;
    view = data;
    if (data.sample_rate) $("#audio").textContent = (data.sample_rate / 1000) + " kHz  ·  " + data.bit_depth + " bit";
    $("#serverPhase").textContent = labels[phase];
    $("#serverPhase").dataset.phase = $("#hostLight").dataset.phase = phase;
    $("#serverAddress").textContent = address || data.invite_error || "Waiting for the render API…";
    $("#serverAdapter").hidden = !data.adapter;
    $("#serverAdapter").textContent = data.adapter || "";
    $("#checkNetwork").hidden = !address;
    if (!address) setNetworkHelp(false);
    const testUrl = address ? address + "/ai" : "";
    if ($("#testAddress").textContent !== testUrl) $("#testAddress").textContent = testUrl;
    $("#copyInvite").disabled = !address || copying || phase === "error";
    $("#retryLoads").hidden = phase !== "degraded";
    $("#retryLoads").disabled = Boolean(data.active);
    $("#loadHint").textContent = "Applies to live preview, agent previews and renders. Auto uses 60% of " + limits.cores + " available CPU cores. Choose a lower limit for large sample libraries.";
    drawLoads();
    drawActivity(data);
  }

  function setNetworkHelp(open) {
    $("#networkHelp").hidden = !open;
    $("#checkNetwork").setAttribute("aria-expanded", open);
  }
  $("#checkNetwork").onclick = () => setNetworkHelp($("#networkHelp").hidden);
  $("#copyTestAddress").onclick = async () => {
    try {
      await navigator.clipboard.writeText($("#testAddress").textContent);
      notice("Test URL copied. Open it on the AI computer.");
    } catch {
      window.getSelection().selectAllChildren($("#testAddress"));
      notice("Copy the selected test URL and open it on the AI computer.");
    }
  };

  loads.onchange = async () => {
    loads.disabled = true;
    try {
      const limit = loads.value === "auto" ? null : Number(loads.value);
      await request("server/parallel", { parallel_loads: limit });
      notice("Saved. The new limit applies to the next load.");
    } catch (e) {
      loads.value = String(view.parallel_loads ?? "auto");
      notice(e.message, true);
    } finally {
      loads.disabled = false;
    }
  };
  async function loadNow(aliases) {
    try {
      filter = "all";
      draw(await request("server/load", { aliases }));
      notice(aliases.length === 1 ? aliases[0] + " is ready." : "Instruments loaded.");
    } catch (e) { notice(e.message, true); }
  }
  $("#retryLoads").onclick = () => loadNow(view.items.filter(i => i.status === "failed").map(i => i.alias));
  $("#copyInvite").onclick = async () => {
    copying = $("#copyInvite").disabled = true;
    try {
      const { url } = await request("server/invite", {});
      try {
        await navigator.clipboard.writeText(url);
        notice("New AI link copied. Use it once within 15 minutes. Previous unused links have expired.");
      } catch {
        $("#inviteUrl").value = url;
        $("#inviteDialog").showModal();
        $("#inviteUrl").select();
      }
    } catch (e) { notice(e.message, true); }
    finally {
      copying = $("#copyInvite").disabled = false;
    }
  };
  $("#inviteDialog").onclose = () => { $("#inviteUrl").value = ""; };

  async function refreshHost() {
    try {
      const data = await request("server");
      if (data.phase === "standalone") return;
      draw(data);
    } catch {
      if (view && view.phase !== "offline") {
        view.phase = "offline";
        $("#serverPhase").dataset.phase = $("#hostLight").dataset.phase = "offline";
        $("#serverPhase").textContent = "Disconnected";
        $("#copyInvite").disabled = $("#retryLoads").disabled = loads.disabled = true;
        notice("Connection lost. Retrying the host. If it restarted, open its new private dashboard link.", true);
      }
    }
    setTimeout(refreshHost, document.hidden ? 3500 : view?.phase === "loading" || view?.active ? 400 : 1000);
  }
  pluginInfo.ready.then(refreshHost);
})();
