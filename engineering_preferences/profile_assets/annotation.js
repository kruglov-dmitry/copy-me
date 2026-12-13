const reviewStatus = document.querySelector("[data-save-status]");
const retryButton = document.querySelector("[data-retry-review]");
const draftGuard = document.querySelector("[data-draft-guard]");
const drafts = new Set();
const retries = new WeakMap();
let saving = false;
let allowLeave = false;

function status(message) {
  if (reviewStatus) reviewStatus.textContent = message;
}

if (reviewStatus && sessionStorage.getItem("annotation-saved")) {
  status("Saved.");
  sessionStorage.removeItem("annotation-saved");
}

document.addEventListener("input", (event) => {
  const form = event.target.form;
  if (!form?.matches("[data-review-form]") || event.target.matches("[data-category-search]")) return;
  allowLeave = false;
  drafts.add(form);
  if (!saving) status("Draft · unsaved changes.");
});

window.addEventListener("beforeunload", (event) => {
  if (!allowLeave && (drafts.size || saving)) {
    event.preventDefault();
    event.returnValue = "";
  }
});

document.addEventListener("keydown", (event) => {
  const field = event.target;
  if (event.key === "Enter" && !event.isComposing &&
      field instanceof HTMLInputElement && field.form?.matches("[data-review-form]") &&
      ["search", "text"].includes(field.type)) {
    event.preventDefault();
  }
});

async function saveReview(form, submitter, destination) {
  if (saving) return;
  if (retryButton) retryButton.hidden = true;
  const data = new URLSearchParams(new FormData(form, submitter));
  const signature = data.toString();
  const previous = retries.get(form);
  const requestId = previous?.signature === signature ? previous.requestId : crypto.randomUUID();
  retries.set(form, { signature, requestId });
  data.set("request_id", requestId);
  saving = true;
  status("Saving…");
  const controls = Array.from(form.querySelectorAll("button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled)"));
  controls.forEach((control) => { control.disabled = true; });
  try {
    const response = await fetch(form.action, {
      method: "POST", headers: { Accept: "application/json" }, body: data,
      signal: AbortSignal.timeout(20000),
    });
    const result = await response.json();
    if (!response.ok) {
      status((response.status === 409 ? "Conflict: " : "Save failed: ") + result.error);
      if (retryButton && response.status !== 409) {
        retryButton.onclick = () => saveReview(form, submitter, destination);
        retryButton.hidden = false;
      }
      return;
    }
    drafts.delete(form);
    retries.delete(form);
    status("Saved.");
    if (!drafts.size) {
      allowLeave = true;
      sessionStorage.setItem("annotation-saved", "1");
      if (typeof destination === "function") destination();
      else window.location.assign(destination || result.location);
    }
  } catch {
    status("Save failed: no confirmation received. Your draft is still here. Try again.");
    if (retryButton) {
      retryButton.onclick = () => saveReview(form, submitter, destination);
      retryButton.hidden = false;
    }
  } finally {
    controls.forEach((control) => { control.disabled = false; });
    saving = false;
  }
}

function guardNavigation(destination, go) {
  if (saving) return;
  if (!drafts.size || !draftGuard) {
    go();
    return;
  }
  draftGuard.returnValue = "stay";
  draftGuard.querySelector('button[value="save"]').textContent =
    drafts.size === 1 && [...drafts][0].id === "review-categories" ? "Save as relevant" : "Save";
  draftGuard.addEventListener("close", () => {
    if (draftGuard.returnValue === "discard") {
      drafts.clear();
      allowLeave = true;
      go();
    } else if (draftGuard.returnValue === "save") {
      if (drafts.size !== 1) {
        status("Save each open draft before leaving this evidence.");
        return;
      }
      const [form] = drafts;
      const submitter = form.querySelector('button[value="confirmed"], button[value="edit"], button:not([name])');
      saveReview(form, submitter, destination || go);
    }
  }, { once: true });
  draftGuard.showModal();
}

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (form.method === "dialog") return;
  const submitter = event.submitter;
  if (form.matches("[data-review-form]") && !submitter?.matches('button[value="skip"]')) {
    event.preventDefault();
    if (drafts.size && !drafts.has(form)) {
      status("Save or discard the current draft before another review action.");
      return;
    }
    saveReview(form, submitter);
  } else if (reviewStatus && (drafts.size || saving)) {
    event.preventDefault();
    guardNavigation(null, () => form.requestSubmit(submitter));
  }
});

document.addEventListener("click", (event) => {
  const link = event.target.closest("a[href]");
  if (!link || !(drafts.size || saving) || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey
      || event.button || link.getAttribute("href").startsWith("#")) return;
  event.preventDefault();
  guardNavigation(link.href, () => window.location.assign(link.href));
});

const reviewWorkspace = document.querySelector("[data-review-target]");
const appSidebar = document.querySelector("[data-landing-sidebar]");
if (appSidebar) {
  let visible = appSidebar.open;
  appSidebar.addEventListener("toggle", async () => {
    if (appSidebar.open === visible) return;
    visible = appSidebar.open;
    try {
      const response = await fetch("/review/layout", {
        method: "POST", keepalive: true,
        body: new URLSearchParams({token: appSidebar.dataset.token, key: "app-sidebar", value: visible ? "on" : "off"}),
      });
      if (!response.ok) throw new Error();
    } catch {
      appSidebar.querySelector("[data-landing-message]").textContent = "Could not save your menu preference.";
    }
  });
}
if (reviewWorkspace) {
  const evidence = reviewWorkspace.querySelector(".review-evidence");
  const queue = reviewWorkspace.querySelector(".review-queue");
  const queueContent = queue.querySelector(".review-queue-content");
  const queueToggle = reviewWorkspace.querySelector("[data-toggle-queue]");
  const queueSize = queue.querySelector("[data-queue-size]");
  const hints = reviewWorkspace.querySelector("#review-hint");
  const hintsToggle = reviewWorkspace.querySelector("[data-toggle-hints]");
  const narrow = matchMedia("(max-width: 900px)");
  const layout = JSON.parse(reviewWorkspace.dataset.reviewLayout);
  const token = reviewWorkspace.querySelector("#review-categories input[name=token]").value;
  let layoutSave = Promise.resolve();
  function rememberLayout(key, value) {
    layout[key] = value;
    layoutSave = layoutSave.then(async () => {
      try {
        const response = await fetch("/review/layout", {
          method: "POST", keepalive: true,
          body: new URLSearchParams({token, key, value}),
        });
        if (!response.ok) throw new Error();
      } catch {
        status("Could not save your layout preference.");
      }
    });
  }
  const resizeWorkspace = () => {
    const top = reviewWorkspace.getBoundingClientRect().top + window.scrollY;
    reviewWorkspace.style.setProperty("--review-height", Math.max(0, window.innerHeight - top - 8) + "px");
  };
  resizeWorkspace();
  const queueKey = () => narrow.matches ? "queue-narrow" : "queue-wide";
  let queueScroll = Number(sessionStorage.getItem("annotation-queue-scroll") || 0);
  function showQueue(visible) {
    queue.hidden = !visible;
    reviewWorkspace.classList.toggle("queue-hidden", !visible);
    queueToggle.setAttribute("aria-expanded", visible);
    if (visible) queueContent.scrollTop = queueScroll;
  }
  function restoreQueue() {
    showQueue(layout[queueKey()] === "on");
  }
  queueToggle.addEventListener("click", () => {
    rememberLayout(queueKey(), queue.hidden ? "on" : "off");
    restoreQueue();
  });
  window.addEventListener("resize", resizeWorkspace);
  narrow.addEventListener("change", restoreQueue);
  restoreQueue();
  queueContent.addEventListener("scroll", () => {
    if (queue.hidden) return;
    queueScroll = queueContent.scrollTop;
    sessionStorage.setItem("annotation-queue-scroll", queueScroll);
  });
  queueSize.value = layout["queue-width"];
  function sizeQueue() {
    reviewWorkspace.style.setProperty("--queue-width", queueSize.value + "px");
  }
  sizeQueue();
  queueSize.addEventListener("input", sizeQueue);
  queueSize.addEventListener("change", () => rememberLayout("queue-width", queueSize.value));
  function showHints(visible) {
    hints.hidden = !visible;
    hintsToggle.setAttribute("aria-expanded", visible);
  }
  showHints(layout.hints === "on");
  hintsToggle.addEventListener("click", () => {
    rememberLayout("hints", hints.hidden ? "on" : "off");
    showHints(hints.hidden);
  });
  const target = document.getElementById("evidence-" + reviewWorkspace.dataset.reviewTarget);
  if (target) {
    evidence.scrollTop += target.getBoundingClientRect().top - evidence.getBoundingClientRect().top;
  }
}

if (reviewWorkspace) {
  const help = document.querySelector("[data-shortcuts]");
  const helpButton = document.querySelector("[data-shortcut-help]");
  const switcher = document.querySelector("[data-enable-shortcuts]");
  switcher.checked = localStorage.getItem("annotation-shortcuts") !== "off";
  switcher.addEventListener("change", () =>
    localStorage.setItem("annotation-shortcuts", switcher.checked ? "on" : "off"));
  let helpReturn;
  function showHelp() {
    helpReturn = document.activeElement;
    help.showModal();
  }
  helpButton.addEventListener("click", showHelp);
  help.addEventListener("close", () => (helpReturn === document.body ? helpButton : helpReturn)?.focus());
  const rows = [...document.querySelectorAll("#review-categories [data-category-option]")].slice(0, 9);
  rows.forEach((row, index) => {
    const hint = document.createElement("kbd");
    hint.textContent = String(index + 1);
    row.append(" ", hint);
  });
  const preview = document.getElementById("review-related-diff");
  const related = document.getElementById("evidence-" + reviewWorkspace.dataset.reviewTarget)?.querySelector("[data-related-diff]");
  const diffButton = document.querySelector("[data-open-diff]");
  if (!related && !preview) {
    diffButton.disabled = true;
    diffButton.title = "No provider-linked diff for this target";
  }
  diffButton.addEventListener("click", () => {
    const target = preview || document.getElementById(related.hash.slice(1));
    const disclosure = target?.closest("details");
    if (disclosure) disclosure.open = !disclosure.open;
    if (!disclosure || disclosure.open) target?.scrollIntoView({ block: "nearest" });
  });
  document.addEventListener("keydown", (event) => {
    const origin = event.target instanceof Element ? event.target : document.activeElement;
    if (!switcher.checked || event.defaultPrevented || event.repeat || event.isComposing
        || event.metaKey || event.ctrlKey || event.altKey || (event.shiftKey && event.key !== "?")
        || document.querySelector("dialog[open]")
        || origin?.closest('input,textarea,select,[contenteditable]:not([contenteditable="false"])')) return;
    if (event.key === "Enter" && origin?.closest("a,button,summary")) return;
    const actions = {
      j: '[data-review-nav="next"]', k: '[data-review-nav="previous"]',
      s: 'button[form="review-disposition"][value="skip"]',
      x: 'button[form="review-disposition"][value="irrelevant"]',
      u: 'button[form="review-undo"]', d: "[data-open-diff]",
      Enter: 'button[form="review-categories"][value="continue"]',
      "/": "#review-categories [data-category-search]", n: '#review-categories textarea[name="note"]',
      "?": "[data-shortcut-help]",
    };
    const key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
    if (saving && key !== "?") return;
    const row = /^[1-9]$/.test(key) ? rows[Number(key) - 1] : null;
    const control = row ? (!row.hidden && row.querySelector("input")) : actions[key] && document.querySelector(actions[key]);
    if (!control || control.disabled) return;
    event.preventDefault();
    if (key === "n") control.closest("details").open = true;
    if (key === "/" || key === "n") control.focus();
    else control.click();
  });
}

const picker = document.getElementById("review-categories");
if (picker) {
  const search = picker.querySelector("[data-category-search]");
  const options = [...picker.querySelectorAll("[data-category-option]")];
  const byKey = new Map(options.map((row) => [row.querySelector("input").value, row]));
  const selected = picker.querySelector("[data-selected-categories]");
  const shortcuts = picker.querySelector("[data-category-shortcuts]");
  const preferences = shortcuts ? JSON.parse(shortcuts.dataset.preferences) : null;
  const normalize = (value) => value.toLocaleLowerCase().trim().replace(/\s+/g, " ");
  function fuzzy(haystack, term) {
    let matched = 0;
    for (const char of haystack) {
      if (char === term[matched]) matched++;
      if (matched === term.length) return true;
    }
    return false;
  }
  function searchCategories() {
    const query = normalize(search.value);
    const terms = query.split(" ").filter(Boolean);
    const ranked = options.map((row, index) => {
      const name = normalize(row.dataset.categoryName);
      const definition = [...row.querySelectorAll("small")].map((item) => normalize(item.textContent)).join(" ");
      const rank = !query ? 0 : name === query ? 0 : name.startsWith(query) ? 1 :
        terms.every((term) => name.includes(term) || definition.includes(term)) ? 2 :
        fuzzy(name, query) ? 3 : 4;
      row.dataset.searchRank = rank;
      row.hidden = rank === 4 && !row.querySelector("input").checked;
      return { row, rank, index };
    });
    ranked.sort((a, b) => a.rank - b.rank || a.index - b.index);
    for (const { row } of ranked) row.parentElement.append(row);
  }
  function shortcut(key, remove = false) {
    const row = byKey.get(key);
    if (!row) return null;
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = row.dataset.categoryName + (remove ? " ×" : "");
    button.setAttribute("aria-label", (remove ? "Remove " : "Toggle ") + row.dataset.categoryName);
    button.addEventListener("click", () => row.querySelector("input").click());
    return button;
  }
  function updateSelection() {
    const chips = options.filter((row) => row.querySelector("input").checked)
      .map((row) => shortcut(row.querySelector("input").value, true));
    selected.replaceChildren(...chips);
    selected.hidden = !chips.length;
  }
  function updateShortcuts() {
    for (const [selector, label, keys] of [
      ["[data-pinned-categories]", "Pinned", preferences.pins],
      ["[data-recent-categories]", "Recent", preferences.recent.filter((key) => !preferences.pins.includes(key))],
    ]) {
      const element = shortcuts.querySelector(selector);
      const buttons = keys.map((key) => shortcut(key)).filter(Boolean);
      element.replaceChildren(...(buttons.length ? [label + " ", ...buttons] : []));
    }
    for (const button of picker.querySelectorAll("[data-pin-category]")) {
      const pinned = preferences.pins.includes(button.dataset.pinCategory);
      button.textContent = pinned ? "Unpin" : "Pin";
      button.setAttribute("aria-label", button.textContent + " " + byKey.get(button.dataset.pinCategory).dataset.categoryName);
      button.setAttribute("aria-pressed", pinned ? "true" : "false");
    }
  }
  search.addEventListener("input", searchCategories);
  picker.addEventListener("change", (event) => {
    if (event.target.name === "category") {
      updateSelection();
      const row = event.target.closest("[data-category-option]");
      if (row && row.dataset.searchRank === "4") row.hidden = !event.target.checked;
    }
  });
  const newCategory = picker.elements.new_category;
  newCategory?.addEventListener("input", () => {
    const name = normalize(newCategory.value);
    const similar = options.find((row) => {
      const existing = normalize(row.dataset.categoryName);
      return name.length >= 4 && (existing.includes(name) || name.includes(existing));
    });
    picker.querySelector("[data-duplicate-category]").textContent =
      similar ? "Similar category: " + similar.dataset.categoryName : "";
  });
  if (preferences) {
    updateShortcuts();
    picker.addEventListener("click", async (event) => {
      const button = event.target.closest("[data-pin-category]");
      if (!button || button.disabled) return;
      button.disabled = true;
      try {
        const response = await fetch("/categories/pin", {
          method: "POST", headers: { Accept: "application/json" },
          body: new URLSearchParams({
            token: picker.elements.token.value, category: button.dataset.pinCategory,
            pinned: preferences.pins.includes(button.dataset.pinCategory) ? "0" : "1",
          }),
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error);
        preferences.pins = result.pins;
        updateShortcuts();
      } catch {
        status("Could not save this pin.");
      } finally {
        button.disabled = false;
      }
    });
  }
  updateSelection();
}
