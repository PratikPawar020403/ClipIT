const API_BASE = "http://127.0.0.1:17325";
const NUM_SLOTS = 10;

async function fetchWithTimeout(url, options = {}, timeoutMs = 600) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

async function getLocalSlots() {
  const res = await chrome.storage.local.get("slots");
  const slots = res.slots || {};
  for (let i = 0; i < NUM_SLOTS; i++) {
    if (typeof slots[String(i)] !== "string") slots[String(i)] = "";
  }
  return slots;
}

async function setLocalSlot(slot, text) {
  const slots = await getLocalSlots();
  slots[String(slot)] = text;
  await chrome.storage.local.set({ slots });
}

async function isSyncEnabled() {
  const res = await chrome.storage.local.get("syncDesktop");
  return Boolean(res.syncDesktop);
}

async function saveSlot(slot, text) {
  await setLocalSlot(slot, text);
  if (!(await isSyncEnabled())) return;
  try {
    await fetchWithTimeout(`${API_BASE}/slots/${slot}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text })
    });
  } catch {
    // Desktop app offline; local storage already updated.
  }
}

async function loadSlot(slot) {
  if (await isSyncEnabled()) {
    try {
      const resp = await fetchWithTimeout(`${API_BASE}/slots`);
      if (resp.ok) {
        const data = await resp.json();
        if (data.slots && typeof data.slots[String(slot)] === "string") {
          await chrome.storage.local.set({ slots: data.slots });
          return data.slots[String(slot)];
        }
      }
    } catch {
      // Fallback to local storage.
    }
  }
  const slots = await getLocalSlots();
  return slots[String(slot)] || "";
}

function getPageSelection() {
  const active = document.activeElement;
  if (
    active &&
    (active.tagName === "TEXTAREA" ||
      (active.tagName === "INPUT" &&
        /^(text|search|url|tel|password|email)$/i.test(active.type)))
  ) {
    const start = active.selectionStart ?? 0;
    const end = active.selectionEnd ?? 0;
    if (end > start) return active.value.slice(start, end);
  }
  return window.getSelection ? window.getSelection().toString() : "";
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
    try {
      const dt = new DataTransfer();
      dt.setData("text/plain", text);
      const pasteEvent = new ClipboardEvent("paste", {
        clipboardData: dt,
        bubbles: true,
        cancelable: true
      });
      const notCanceled = active.dispatchEvent(pasteEvent);
      if (!notCanceled) {
        return true; // Editor handled the synthetic paste event
      }
    } catch {
      // Fallback to execCommand below
    }
    return document.execCommand("insertText", false, text);
  }

  return false;
}

chrome.runtime.onInstalled.addListener(async () => {
  try {
    const tabs = await chrome.tabs.query({ url: ["http://*/*", "https://*/*"] });
    for (const tab of tabs) {
      if (tab.id) {
        chrome.scripting.executeScript({
          target: { tabId: tab.id, allFrames: true },
          files: ["content.js"]
        }).catch(() => {});
      }
    }
  } catch {
    // ignore
  }
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg || !msg.type) return false;

  if (msg.type === "SAVE_SLOT") {
    saveSlot(msg.slot, msg.text).then(() => sendResponse({ ok: true }));
    return true;
  }

  if (msg.type === "LOAD_SLOT") {
    loadSlot(msg.slot).then((text) => sendResponse({ text }));
    return true;
  }

  return false;
});

chrome.commands.onCommand.addListener(async (command) => {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.id) return;

  if (command.startsWith("save-slot-")) {
    const slot = Number(command.replace("save-slot-", ""));
    try {
      const [{ result }] = await chrome.scripting.executeScript({
        target: { tabId: tab.id },
        func: getPageSelection
      });
      if (result) {
        await saveSlot(slot, result);
      }
    } catch {
      // Restricted page (e.g. chrome://)
    }
  } else if (command.startsWith("paste-slot-")) {
    const slot = Number(command.replace("paste-slot-", ""));
    const text = await loadSlot(slot);
    if (!text) return;
    try {
      await chrome.scripting.executeScript({
        target: { tabId: tab.id, allFrames: true },
        func: insertTextIntoPage,
        args: [text]
      });
    } catch {
      // Restricted page (e.g. chrome://)
    }
  }
});
