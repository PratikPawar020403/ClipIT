(() => {
  function getSlotFromEvent(e) {
    if (e.code && e.code.startsWith("Digit")) {
      return Number(e.code.slice(5));
    }
    if (e.code && e.code.startsWith("Numpad") && /^Numpad[0-9]$/.test(e.code)) {
      return Number(e.code.slice(6));
    }
    return null;
  }

  function getPageSelection() {
    const active = document.activeElement;
    if (
      active &&
      (active.tagName === "TEXTAREA" ||
        (active.tagName === "INPUT" &&
          /^(text|search|url|tel|password|email)$/i.test(active.type || "text")))
    ) {
      const start = active.selectionStart ?? 0;
      const end = active.selectionEnd ?? 0;
      if (end > start) return active.value.slice(start, end);
    }
    return window.getSelection ? window.getSelection().toString() : "";
  }

  let lastFocusedEditable = null;

  function isEditableElement(el) {
    if (!el || el === document.body || el === document.documentElement) return false;
    const nonTextInputTypes = new Set([
      "button", "checkbox", "color", "file", "hidden",
      "image", "radio", "range", "reset", "submit"
    ]);
    if (el.tagName === "TEXTAREA") return true;
    if (el.tagName === "INPUT") {
      return !nonTextInputTypes.has((el.type || "text").toLowerCase());
    }
    return Boolean(el.isContentEditable);
  }

  document.addEventListener(
    "focusin",
    (e) => {
      const target = e.composedPath ? e.composedPath()[0] : e.target;
      if (isEditableElement(target)) {
        lastFocusedEditable = target;
      }
    },
    true
  );

  function getDeepActiveElement() {
    let active = document.activeElement;
    while (active && active.shadowRoot && active.shadowRoot.activeElement) {
      active = active.shadowRoot.activeElement;
    }
    if (isEditableElement(active)) return active;
    if (lastFocusedEditable && lastFocusedEditable.isConnected) {
      return lastFocusedEditable;
    }
    return active;
  }

  function insertTextIntoPage(text, targetEl) {
    let active = targetEl || getDeepActiveElement();
    if (!active || active === document.body || active === document.documentElement) {
      return false;
    }

    const nonTextInputTypes = new Set([
      "button", "checkbox", "color", "file", "hidden",
      "image", "radio", "range", "reset", "submit"
    ]);

    if (
      active.tagName === "TEXTAREA" ||
      (active.tagName === "INPUT" &&
        !nonTextInputTypes.has((active.type || "text").toLowerCase()))
    ) {
      active.focus();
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

  let toastTimer = null;
  function showToast(msg) {
    let targetDoc = document;
    try {
      if (window.top && window.top.document && window.top.document.body) {
        targetDoc = window.top.document;
      }
    } catch {
      // Cross-origin iframe: fall back to current frame document
    }
    if (!targetDoc.body) return;
    let el = targetDoc.getElementById("multiclip-toast");
    if (!el) {
      el = targetDoc.createElement("div");
      el.id = "multiclip-toast";
      Object.assign(el.style, {
        position: "fixed",
        bottom: "16px",
        right: "16px",
        zIndex: "2147483647",
        background: "#1f2328",
        color: "#ffffff",
        fontFamily: "Segoe UI, system-ui, sans-serif",
        fontSize: "12px",
        padding: "6px 10px",
        borderRadius: "6px",
        boxShadow: "0 4px 12px rgba(0,0,0,0.2)",
        pointerEvents: "none",
        opacity: "0",
        transition: "opacity 0.15s ease"
      });
      targetDoc.body.appendChild(el);
    }
    el.textContent = msg;
    el.style.opacity = "1";
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      el.style.opacity = "0";
    }, 1400);
  }

  if (typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.onMessage) {
    chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
      if (msg && msg.type === "PASTE_TEXT" && typeof msg.text === "string") {
        const targetEl = getDeepActiveElement();
        const ok = insertTextIntoPage(msg.text, targetEl);
        if (ok) {
          sendResponse({ ok: true });
        }
        return false;
      }
      return false;
    });
  }

  let pendingAction = null; // "copy" | "paste" | null
  let pendingTimer = null;

  function clearPending() {
    pendingAction = null;
    clearTimeout(pendingTimer);
    pendingTimer = null;
  }

  function setPending(mode) {
    pendingAction = mode;
    clearTimeout(pendingTimer);
    pendingTimer = setTimeout(() => {
      pendingAction = null;
    }, 1500);
  }

  window.addEventListener(
    "keydown",
    (e) => {
      if (e.repeat) return;

      // Leader key: Ctrl+Q (copy) or Ctrl+O (paste)
      if (e.ctrlKey && !e.altKey && !e.shiftKey && !e.metaKey) {
        if (e.code === "KeyQ") {
          e.preventDefault();
          e.stopPropagation();
          setPending("copy");
          showToast("MultiClip Copy: press 0-9");
          return;
        }
        if (e.code === "KeyO") {
          e.preventDefault();
          e.stopPropagation();
          setPending("paste");
          showToast("MultiClip Paste: press 0-9");
          return;
        }
      }

      const slot = getSlotFromEvent(e);
      if (slot === null) {
        if (pendingAction && !["ControlLeft", "ControlRight", "ShiftLeft", "ShiftRight"].includes(e.code)) {
          clearPending();
        }
        return;
      }

      // Copy: Ctrl+Q then 0-9 (or held together)
      if (pendingAction === "copy") {
        clearPending();
        let text = getPageSelection();
        e.preventDefault();
        e.stopPropagation();

        const saveText = (val) => {
          if (!val) {
            showToast("MultiClip: Nothing selected");
            return;
          }
          if (typeof chrome === "undefined" || !chrome.runtime || !chrome.runtime.id) {
            showToast("MultiClip updated — refresh this tab");
            return;
          }
          try {
            chrome.runtime.sendMessage({ type: "SAVE_SLOT", slot, text: val }, () => {
              void chrome.runtime?.lastError;
              showToast(`MultiClip: Saved to Slot ${slot}`);
            });
          } catch {
            showToast("MultiClip updated — refresh this tab");
          }
        };

        if (!text && location.hostname === "docs.google.com") {
          try {
            document.execCommand("copy");
            if (navigator.clipboard && navigator.clipboard.readText) {
              navigator.clipboard.readText().then(saveText).catch(() => saveText(""));
              return;
            }
          } catch {
            // ignore
          }
        }
        saveText(text);
        return;
      }

      // Paste: Ctrl+P then 0-9 (or held together)
      if (pendingAction === "paste") {
        clearPending();
        e.preventDefault();
        e.stopPropagation();
        const targetEl = getDeepActiveElement();
        if (typeof chrome === "undefined" || !chrome.runtime || !chrome.runtime.id) {
          showToast("MultiClip updated — refresh this tab");
          return;
        }
        try {
          chrome.runtime.sendMessage({ type: "LOAD_SLOT", slot }, (resp) => {
            void chrome.runtime?.lastError;
            const text = resp && resp.text ? resp.text : "";
            if (!text) {
              showToast(`MultiClip: Slot ${slot} is empty`);
              return;
            }
            const ok = insertTextIntoPage(text, targetEl);
            if (ok) {
              showToast(`MultiClip: Pasted Slot ${slot}`);
            } else if (navigator.clipboard && navigator.clipboard.writeText) {
              navigator.clipboard.writeText(text).catch(() => {});
              showToast(`MultiClip: Copied Slot ${slot} (press Ctrl+V)`);
            }
          });
        } catch {
          showToast("MultiClip updated — refresh this tab");
        }
      }
    },
    true
  );
})();
