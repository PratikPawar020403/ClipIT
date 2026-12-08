const API_BASE = "http://127.0.0.1:17325";
const NUM_SLOTS = 10;

const slotsContainer = document.getElementById("slotsContainer");
const syncBadge = document.getElementById("syncBadge");
const statusBar = document.getElementById("statusBar");
const combineBtn = document.getElementById("combineBtn");
const uncheckBtn = document.getElementById("uncheckBtn");

let syncEnabled = false;
let desktopOnline = false;
let slotsState = {};
const checkboxes = {};
const textareas = {};
const metaLabels = {};

function setStatus(msg) {
  statusBar.textContent = msg;
}

function formatMeta(text) {
  if (!text) return "Empty";
  const lines = text.split("\n").length;
  return `${text.length}c · ${lines}L`;
}

async function fetchWithTimeout(url, options = {}, timeoutMs = 600) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

async function loadSlots() {
  const res = await chrome.storage.local.get(["slots", "syncDesktop"]);
  syncEnabled = Boolean(res.syncDesktop);

  if (syncEnabled) {
    try {
      const resp = await fetchWithTimeout(`${API_BASE}/slots`);
      if (resp.ok) {
        const data = await resp.json();
        desktopOnline = true;
        slotsState = data.slots || {};
        await chrome.storage.local.set({ slots: slotsState });
        syncBadge.textContent = "Desktop Synced";
        syncBadge.className = "badge badge-online";
        return;
      }
    } catch {
      // Desktop app not running
    }
    desktopOnline = false;
    syncBadge.textContent = "Sync: Offline";
    syncBadge.className = "badge badge-offline";
  } else {
    desktopOnline = false;
    syncBadge.textContent = "Independent";
    syncBadge.className = "badge badge-independent";
  }

  slotsState = res.slots || {};
  for (let i = 0; i < NUM_SLOTS; i++) {
    if (typeof slotsState[String(i)] !== "string") slotsState[String(i)] = "";
  }
}

async function saveSlot(n, text) {
  slotsState[String(n)] = text;
  await chrome.storage.local.set({ slots: slotsState });
  if (syncEnabled && desktopOnline) {
    try {
      await fetchWithTimeout(`${API_BASE}/slots/${n}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text })
      });
    } catch {
      desktopOnline = false;
      syncBadge.textContent = "Sync: Offline";
      syncBadge.className = "badge badge-offline";
    }
  }
}

async function clearSlot(n) {
  slotsState[String(n)] = "";
  textareas[n].value = "";
  metaLabels[n].textContent = formatMeta("");
  await chrome.storage.local.set({ slots: slotsState });
  if (syncEnabled && desktopOnline) {
    try {
      await fetchWithTimeout(`${API_BASE}/slots/${n}`, { method: "DELETE" });
    } catch {
      // ignore
    }
  }
  setStatus(`Cleared Slot ${n}`);
}

function insertTextIntoPage(text) {
  let active = document.activeElement;
  while (active && active.shadowRoot && active.shadowRoot.activeElement) {
    active = active.shadowRoot.activeElement;
  }
  if (!active || active === document.body || active === document.documentElement) {
    return false;
  }

  const nonTextInputTypes = new Set([
    "button", "checkbox", "color", "file", "hidden",
    "image", "radio", "range", "reset", "submit"
  ]);

  if (
    active.tagName === "TEXTAREA" ||
    (active.tagName === "INPUT" && !nonTextInputTypes.has((active.type || "text").toLowerCase()))
  ) {
    const start = active.selectionStart ?? active.value.length;
    const end = active.selectionEnd ?? active.value.length;
    active.setRangeText(text, start, end, "end");
    active.dispatchEvent(new Event("input", { bubbles: true }));
    active.dispatchEvent(new Event("change", { bubbles: true }));
    return true;
  }

  if (active.isContentEditable) {
    active.focus();
    const before = active.textContent || "";
    const inserted = document.execCommand("insertText", false, text);
    if (inserted && (active.textContent || "") !== before) {
      return true;
    }
    try {
      const dt = new DataTransfer();
      dt.setData("text/plain", text);
      const pasteEvent = new ClipboardEvent("paste", {
        clipboardData: dt,
        bubbles: true,
        cancelable: true
      });
      active.dispatchEvent(pasteEvent);
      if ((active.textContent || "") !== before) {
        return true;
      }
    } catch {
      // ignore
    }
    return inserted;
  }

  return false;
}

async function pasteToActiveTab(n) {
  const text = textareas[n].value;
  if (!text) {
    setStatus(`Slot ${n} is empty`);
    return;
  }
  await saveSlot(n, text);

  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (tab && tab.id) {
      try {
        const resp = await chrome.tabs.sendMessage(tab.id, { type: "PASTE_TEXT", text });
        if (resp && resp.ok) {
          window.close();
          return;
        }
      } catch {
        // Fallback to executeScript if content script isn't active
      }
      const results = await chrome.scripting.executeScript({
        target: { tabId: tab.id, allFrames: true },
        func: insertTextIntoPage,
        args: [text]
      });
      if (results && results.some((r) => r.result)) {
        window.close();
        return;
      }
    }
  } catch {
    // Restricted tab or no editable element focused
  }

  await navigator.clipboard.writeText(text);
  setStatus(`No text field focused — copied Slot ${n} to clipboard`);
}

async function copySlot(n) {
  const text = textareas[n].value;
  if (!text) {
    setStatus(`Slot ${n} is empty`);
    return;
  }
  await saveSlot(n, text);
  await navigator.clipboard.writeText(text);
  setStatus(`Copied Slot ${n} to clipboard`);
}

function renderSlots() {
  slotsContainer.innerHTML = "";
  for (let i = 0; i < NUM_SLOTS; i++) {
    const text = slotsState[String(i)] || "";

    const row = document.createElement("div");
    row.className = "slot-row";

    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.title = `Select Slot ${i} to combine`;
    checkboxes[i] = cb;

    const metaCol = document.createElement("div");
    metaCol.className = "slot-meta-col";
    const nameEl = document.createElement("span");
    nameEl.className = "slot-name";
    nameEl.textContent = `Slot ${i}`;
    const metaEl = document.createElement("span");
    metaEl.className = "slot-meta";
    metaEl.textContent = formatMeta(text);
    metaLabels[i] = metaEl;
    metaCol.append(nameEl, metaEl);

    const ta = document.createElement("textarea");
    ta.className = "slot-text";
    ta.value = text;
    ta.placeholder = "Empty";
    ta.addEventListener("input", () => {
      metaEl.textContent = formatMeta(ta.value);
    });
    ta.addEventListener("blur", async () => {
      if (ta.value !== slotsState[String(i)]) {
        await saveSlot(i, ta.value);
        setStatus(`Saved Slot ${i}`);
      }
    });
    textareas[i] = ta;

    const actions = document.createElement("div");
    actions.className = "slot-actions";

    const topRow = document.createElement("div");
    topRow.className = "slot-actions-top";

    const pasteBtn = document.createElement("button");
    pasteBtn.className = "btn";
    pasteBtn.textContent = "Paste";
    pasteBtn.addEventListener("click", () => pasteToActiveTab(i));

    const copyBtn = document.createElement("button");
    copyBtn.className = "btn";
    copyBtn.textContent = "Copy";
    copyBtn.addEventListener("click", () => copySlot(i));

    topRow.append(pasteBtn, copyBtn);

    const clearBtn = document.createElement("button");
    clearBtn.className = "btn btn-danger";
    clearBtn.textContent = "Clear";
    clearBtn.addEventListener("click", () => clearSlot(i));

    actions.append(topRow, clearBtn);
    row.append(cb, metaCol, ta, actions);
    slotsContainer.appendChild(row);
  }
}

combineBtn.addEventListener("click", async () => {
  const selected = [];
  for (let i = 0; i < NUM_SLOTS; i++) {
    if (textareas[i].value !== slotsState[String(i)]) {
      await saveSlot(i, textareas[i].value);
    }
    if (checkboxes[i].checked && textareas[i].value) {
      selected.push(textareas[i].value);
    }
  }
  if (!selected.length) {
    setStatus("Select at least one non-empty slot to combine");
    return;
  }
  const combined = selected.join("\n");
  await navigator.clipboard.writeText(combined);
  setStatus(`Combined ${selected.length} slot(s) → clipboard`);
});

uncheckBtn.addEventListener("click", () => {
  for (let i = 0; i < NUM_SLOTS; i++) checkboxes[i].checked = false;
  setStatus("Unchecked all slots");
});

syncBadge.addEventListener("click", async () => {
  await chrome.storage.local.set({ syncDesktop: !syncEnabled });
  await loadSlots();
  renderSlots();
  setStatus(
    !syncEnabled
      ? "Independent mode (browser-only storage)"
      : desktopOnline
        ? "Synced with MultiClip desktop app"
        : "Sync enabled, but desktop app is offline"
  );
});

(async () => {
  await loadSlots();
  renderSlots();
  setStatus(
    !syncEnabled
      ? "Independent mode (browser-only storage)"
      : desktopOnline
        ? "Synced with MultiClip desktop app"
        : "Sync enabled, but desktop app is offline"
  );
})();
