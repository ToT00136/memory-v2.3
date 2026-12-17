(function (global) {
  "use strict";

  const PALETTE = {
    default: "#80aaff",
    deepseek: "#65cdb7"
  };

  function shortTitle(value) {
    const chars = Array.from(String(value || "未命名会话").trim() || "未命名会话");
    return chars.length > 20 ? `${chars.slice(0, 19).join("")}…` : chars.join("");
  }

  function makeNode(session) {
    const item = session || {};
    const title = String(item.title || "未命名会话");
    const count = Number.isFinite(Number(item.count)) ? Math.max(0, Number(item.count)) : 0;
    const platform = String(item.platform || "未知来源");
    const archiveOnly = Boolean(item.archiveOnly);
    const node = document.createElement("button");
    node.type = "button";
    node.className = "session-node";
    node.title = title;
    node.setAttribute("aria-label", `${title}，${count}条记忆，${platform}`);

    const orb = document.createElement("span");
    orb.className = "session-orb";
    orb.setAttribute("aria-hidden", "true");
    const size = Math.max(16, Math.min(32, Math.sqrt(count) * 4.5));
    orb.style.setProperty("--orb-size", `${size * 2}px`);
    orb.style.setProperty("--session-accent", /deepseek/i.test(platform) ? PALETTE.deepseek : PALETTE.default);

    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 80 80");
    svg.setAttribute("focusable", "false");
    const ring = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    ring.setAttribute("cx", "40");
    ring.setAttribute("cy", "40");
    ring.setAttribute("r", "31");
    ring.setAttribute("class", "session-orbit");
    const circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    circle.setAttribute("cx", "40");
    circle.setAttribute("cy", "40");
    circle.setAttribute("r", String(Math.max(16, Math.min(32, size))));
    circle.setAttribute("class", "session-circle");
    const countText = document.createElementNS("http://www.w3.org/2000/svg", "text");
    countText.setAttribute("x", "40");
    countText.setAttribute("y", "44");
    countText.setAttribute("text-anchor", "middle");
    countText.setAttribute("class", "session-count");
    countText.textContent = String(count);
    svg.append(ring, circle, countText);
    orb.append(svg);

    const titleEl = document.createElement("span");
    titleEl.className = "session-title";
    titleEl.textContent = shortTitle(title);
    const meta = document.createElement("span");
    meta.className = "session-meta";
    meta.textContent = archiveOnly ? `${platform} · 全文归档` : platform;
    if (archiveOnly) node.classList.add("is-archive-only");
    node.append(orb, titleEl, meta);
    return node;
  }

  function render(container, sessions, options) {
    if (!container) return;
    const opts = options || {};
    const fragment = document.createDocumentFragment();
    (Array.isArray(sessions) ? sessions : []).forEach((session) => {
      const node = makeNode(session);
      node.addEventListener("click", () => {
        if (typeof opts.onSelect === "function") opts.onSelect(session);
      });
      fragment.append(node);
    });
    container.replaceChildren(fragment);
  }

  global.MemoryOverview = { render };
})(window);
