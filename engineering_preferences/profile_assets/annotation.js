document.addEventListener("input", (event) => {
  const search = event.target.closest("[data-category-search]");
  if (!search) return;
  const query = search.value.toLowerCase();
  for (const option of search.form.querySelectorAll("[data-category-option]")) {
    option.hidden = !option.firstElementChild.checked && !option.textContent.toLowerCase().includes(query);
  }
});

const reviewStatus = document.querySelector("[data-save-status]");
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
  drafts.add(form);
  if (!saving) status("Draft · unsaved changes.");
});

window.addEventListener("beforeunload", (event) => {
  if (!allowLeave && (drafts.size || saving)) {
    event.preventDefault();
    event.returnValue = "";
  }
});

async function saveReview(form, submitter, destination) {
  if (saving) return;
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
if (reviewWorkspace) {
  const evidence = reviewWorkspace.querySelector(".review-evidence");
  const queue = reviewWorkspace.querySelector(".review-queue");
  const preferences = reviewWorkspace.querySelector("[data-review-queue]");
  if (matchMedia("(max-width: 900px)").matches) preferences.open = false;
  queue.scrollTop = Number(sessionStorage.getItem("annotation-queue-scroll") || 0);
  queue.addEventListener("scroll", () => sessionStorage.setItem("annotation-queue-scroll", queue.scrollTop));
  const target = document.getElementById("evidence-" + reviewWorkspace.dataset.reviewTarget);
  if (target) {
    evidence.scrollTop = target.getBoundingClientRect().top - evidence.getBoundingClientRect().top;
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
  const related = document.getElementById("evidence-" + reviewWorkspace.dataset.reviewTarget)?.querySelector("[data-related-diff]");
  const diffButton = document.querySelector("[data-open-diff]");
  if (!related) {
    diffButton.disabled = true;
    diffButton.title = "No provider-linked diff for this target";
  }
  diffButton.addEventListener("click", () => {
    const target = document.getElementById(related.hash.slice(1));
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
    if (key === "/" || key === "n") control.focus();
    else control.click();
  });
}
