(function (global) {
  const { getLang, t, translateServerError } = window.KhataI18n;

  const MAX_RECORD_SECONDS = 60;
  const GEMINI_DIRECT_MIMES = ["audio/webm", "audio/ogg", "audio/wav", "audio/mp3", "audio/mpeg"];

  let bridge = null;
  let speechRec = null;
  let isSpeechActive = false;

  let mediaRecorder = null;
  let mediaStream = null;
  let recordedChunks = [];
  let recordTimer = null;
  let recordSeconds = 0;
  let recordingMime = "";
  let cancelRequested = false;

  let previewState = {
    confirmToken: "",
    items: [],
    confirmInFlight: false
  };

  let readoutState = {
    audio: null,
    objectUrl: null,
    isPlaying: false,
    text: ""
  };

  function el(id) {
    return document.getElementById(id);
  }

  function showInlineError(msg) {
    const box = el("voice-inline-error");
    if (!box) return;
    if (!msg) {
      box.textContent = "";
      box.classList.add("hidden");
    } else {
      box.textContent = msg;
      box.classList.remove("hidden");
    }
  }

  function formatTimer(sec) {
    const mm = String(Math.floor(sec / 60)).padStart(2, "0");
    const ss = String(sec % 60).padStart(2, "0");
    return `${mm}:${ss} / 01:00`;
  }

  function stopMicStream() {
    if (recordTimer) {
      clearInterval(recordTimer);
      recordTimer = null;
    }
    if (mediaStream) {
      mediaStream.getTracks().forEach((tr) => tr.stop());
      mediaStream = null;
    }
  }

  async function parseSmartText(rawText) {
    showInlineError("");
    const text = String(rawText || "").trim();
    if (!text) {
      showInlineError(t("voice_empty"));
      return;
    }

    try {
      const data = await bridge.apiFetch("/api/voice/smart-parse", {
        method: "POST",
        body: {
          text,
          lang: getLang()
        }
      });
      openPreviewModal(data);
    } catch (err) {
      showInlineError(err.message);
    }
  }

  function startWebSpeechDictation() {
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRec) return false;

    speechRec = new SpeechRec();
    speechRec.lang = getLang() === "ur" ? "ur-PK" : "en-PK";
    speechRec.interimResults = true;
    speechRec.continuous = false;

    const btn = el("bol-kar-btn");
    const input = el("smart-entry-text");
    isSpeechActive = true;
    btn.classList.add("is-listening");
    el("voice-status-text").textContent = t("voice_recording_title");
    el("voice-timer").textContent = "ur-PK / en-PK";
    el("voice-recorder-panel").classList.remove("hidden");

    let finalTranscript = "";
    speechRec.onresult = (event) => {
      let interim = "";
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const piece = event.results[i][0].transcript;
        if (event.results[i].isFinal) {
          finalTranscript += piece + " ";
        } else {
          interim += piece;
        }
      }
      input.value = (finalTranscript + interim).trim();
    };

    speechRec.onerror = (event) => {
      isSpeechActive = false;
      btn.classList.remove("is-listening");
      el("voice-recorder-panel").classList.add("hidden");
      if (event.error === "not-allowed" || event.error === "service-not-allowed") {
        showInlineError(t("mic_denied"));
      } else if (event.error !== "aborted") {
        startAudioRecorderFallback();
      }
    };

    speechRec.onend = () => {
      isSpeechActive = false;
      btn.classList.remove("is-listening");
      el("voice-recorder-panel").classList.add("hidden");
      const val = input.value.trim();
      if (!cancelRequested && val) {
        parseSmartText(val);
      }
      cancelRequested = false;
    };

    cancelRequested = false;
    speechRec.start();
    return true;
  }

  function pickSupportedRecorderMime() {
    if (typeof MediaRecorder === "undefined") return "";
    const candidates = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/ogg", "audio/mp4"];
    for (const mime of candidates) {
      if (MediaRecorder.isTypeSupported(mime)) return mime;
    }
    return "";
  }

  function encodeWav16kMono(audioBuffer) {
    const targetRate = 16000;
    const channelData = audioBuffer.getChannelData(0);
    const ratio = audioBuffer.sampleRate / targetRate;
    const newLength = Math.max(1, Math.floor(channelData.length / ratio));
    const samples = new Int16Array(newLength);
    for (let i = 0; i < newLength; i++) {
      const idx = Math.min(channelData.length - 1, Math.floor(i * ratio));
      const s = Math.max(-1, Math.min(1, channelData[idx]));
      samples[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    const buffer = new ArrayBuffer(44 + samples.length * 2);
    const view = new DataView(buffer);
    const writeStr = (o, s) => {
      for (let i = 0; i < s.length; i++) view.setUint8(o + i, s.charCodeAt(i));
    };
    writeStr(0, "RIFF");
    view.setUint32(4, 36 + samples.length * 2, true);
    writeStr(8, "WAVE");
    writeStr(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, targetRate, true);
    view.setUint32(28, targetRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, "data");
    view.setUint32(40, samples.length * 2, true);
    let offset = 44;
    for (let i = 0; i < samples.length; i++) {
      view.setInt16(offset, samples[i], true);
      offset += 2;
    }
    return new Blob([view], { type: "audio/wav" });
  }

  async function ensureCompatibleAudioBlob(rawBlob, rawMime) {
    const baseMime = String(rawMime || rawBlob.type || "").split(";")[0].trim().toLowerCase();
    if (GEMINI_DIRECT_MIMES.includes(baseMime)) {
      return { blob: rawBlob, mimeType: baseMime };
    }
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return { blob: rawBlob, mimeType: baseMime || "audio/mp4" };
    const ctx = new AudioCtx();
    try {
      const arrayBuf = await rawBlob.arrayBuffer();
      const decoded = await ctx.decodeAudioData(arrayBuf);
      return { blob: encodeWav16kMono(decoded), mimeType: "audio/wav" };
    } finally {
      ctx.close().catch(() => {});
    }
  }

  async function startAudioRecorderFallback() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || typeof MediaRecorder === "undefined") {
      showInlineError(t("mic_unsupported"));
      return;
    }
    try {
      mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      const name = String((err && err.name) || "");
      showInlineError(name === "NotAllowedError" || name === "PermissionDeniedError" ? t("mic_denied") : t("mic_unsupported"));
      return;
    }

    recordedChunks = [];
    cancelRequested = false;
    recordSeconds = 0;
    recordingMime = pickSupportedRecorderMime();
    try {
      mediaRecorder = recordingMime ? new MediaRecorder(mediaStream, { mimeType: recordingMime }) : new MediaRecorder(mediaStream);
    } catch (_e) {
      mediaRecorder = new MediaRecorder(mediaStream);
    }

    mediaRecorder.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) recordedChunks.push(ev.data);
    };

    mediaRecorder.onstop = async () => {
      const durationUsed = recordSeconds;
      stopMicStream();
      el("voice-recorder-panel").classList.add("hidden");
      el("bol-kar-btn").classList.remove("is-listening");

      if (cancelRequested) {
        recordedChunks = [];
        return;
      }
      const rawBlob = new Blob(recordedChunks, { type: mediaRecorder.mimeType || recordingMime || "audio/webm" });
      recordedChunks = [];
      if (rawBlob.size < 250) {
        showInlineError(t("voice_empty"));
        return;
      }
      await uploadAndParseAudio(rawBlob, rawBlob.type, durationUsed);
    };

    el("voice-status-text").textContent = t("voice_recording_title");
    el("voice-timer").textContent = formatTimer(0);
    el("voice-recorder-panel").classList.remove("hidden");
    el("bol-kar-btn").classList.add("is-listening");

    mediaRecorder.start(250);
    recordTimer = setInterval(() => {
      recordSeconds += 1;
      el("voice-timer").textContent = formatTimer(recordSeconds);
      if (recordSeconds >= MAX_RECORD_SECONDS && mediaRecorder && mediaRecorder.state === "recording") {
        mediaRecorder.stop();
      }
    }, 1000);
  }

  function startBolKarFlow() {
    showInlineError("");
    if (!navigator.onLine) {
      showInlineError(t("offline_msg"));
      return;
    }
    if (isSpeechActive && speechRec) {
      speechRec.stop();
      return;
    }
    if (mediaRecorder && mediaRecorder.state === "recording") {
      mediaRecorder.stop();
      return;
    }
    if (!startWebSpeechDictation()) {
      startAudioRecorderFallback();
    }
  }

  function stopListening() {
    if (isSpeechActive && speechRec) {
      speechRec.stop();
    } else if (mediaRecorder && mediaRecorder.state === "recording") {
      el("voice-status-text").textContent = t("voice_processing");
      mediaRecorder.stop();
    }
  }

  function cancelListening() {
    cancelRequested = true;
    if (isSpeechActive && speechRec) {
      speechRec.abort();
      isSpeechActive = false;
      el("bol-kar-btn").classList.remove("is-listening");
      el("voice-recorder-panel").classList.add("hidden");
    } else if (mediaRecorder && mediaRecorder.state === "recording") {
      mediaRecorder.stop();
    } else {
      stopMicStream();
      el("voice-recorder-panel").classList.add("hidden");
      el("bol-kar-btn").classList.remove("is-listening");
    }
  }

  async function uploadAndParseAudio(rawBlob, rawMime, durationSec) {
    const appState = bridge.getState();
    const formData = new FormData();
    try {
      const { blob, mimeType } = await ensureCompatibleAudioBlob(rawBlob, rawMime);
      const ext = mimeType.split("/")[1] || "webm";
      formData.append("audio", blob, `voice.${ext}`);
      formData.append("mime_type", mimeType);
      formData.append("duration_seconds", String(durationSec));
      formData.append("lang", getLang());

      const response = await fetch("/api/voice/parse", {
        method: "POST",
        headers: { "X-CSRF-Token": appState.csrfToken },
        body: formData,
        credentials: "same-origin"
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        if (response.status === 403 && (data.code === "shop_closed" || data.code === "shop_closed_unpaid")) {
          bridge.handleShopClosed(data.code);
        }
        showInlineError(translateServerError(data));
        return;
      }
      openPreviewModal(data);
    } catch (_err) {
      showInlineError(navigator.onLine ? t("voice_generic_err") : t("offline_msg"));
    }
  }

  function openPreviewModal(data) {
    const escapeHtml = bridge.escapeHtml;
    const appState = bridge.getState();
    previewState.confirmToken = data.confirm_token || "";
    previewState.confirmInFlight = false;
    previewState.items = (data.items || []).map((item) => ({
      party_id: item.party_id || "",
      party_name: item.party_name || "",
      similar_parties: item.similar_parties || [],
      title: item.title || (getLang() === "ur" ? "Rozmarra Entry" : "General Item"),
      quantity_text: item.quantity_text || "",
      description: item.description || "",
      amount: item.amount_paisa ? String(item.amount_paisa / 100) : item.amount_text || "",
      direction: item.direction || "",
      mode: item.mode || "Udhar",
      entry_type: item.entry_type || "new_entry",
      entry_date: appState.karachiToday || "",
      open_entries: item.open_entries || [],
      target_entry_id: item.open_entries && item.open_entries.length === 1 ? String(item.open_entries[0].id) : ""
    }));

    el("voice-transcript-box").innerHTML =
      `<strong>${escapeHtml(t("voice_heard_label"))}</strong> ${escapeHtml(data.transcript || "—")}`;
    renderPreviewItems();
    bridge.openModal("voice-preview-modal");
  }

  function renderPreviewItems() {
    const escapeHtml = bridge.escapeHtml;
    const appState = bridge.getState();
    const container = el("voice-preview-items");
    const errBox = el("voice-preview-error");

    const hasClarify = previewState.items.some(
      (it) => !it.direction || !it.amount || (it.mode !== "Cash" && !it.party_id && !it.party_name)
    );
    if (hasClarify) {
      errBox.textContent = t("voice_clarify_note");
      errBox.classList.remove("hidden");
    } else {
      errBox.classList.add("hidden");
    }

    container.innerHTML = previewState.items
      .map((item, idx) => {
        const needsAttn =
          !item.direction ||
          !item.amount ||
          (item.mode !== "Cash" && !item.party_id && !item.party_name) ||
          (item.similar_parties && item.similar_parties.length > 1 && !item.party_id);

        const partyOptions = appState.parties
          .map(
            (p) =>
              `<option value="${p.id}" ${String(item.party_id) === String(p.id) ? "selected" : ""}>${escapeHtml(p.name)}</option>`
          )
          .join("");

        const similarHtml =
          item.similar_parties && item.similar_parties.length > 1 && !item.party_id
            ? `<div class="alert-box alert-error" style="margin-top:6px;">
                <div>${escapeHtml(t("voice_choose_similar"))}</div>
                <div class="voice-similar-chips">
                  ${item.similar_parties
                    .map(
                      (sp) =>
                        `<button type="button" class="voice-chip" data-v-pick-party="${idx}" data-party-id="${sp.id}" data-party-name="${escapeHtml(sp.name)}">${escapeHtml(sp.name)}</button>`
                    )
                    .join("")}
                </div>
              </div>`
            : "";

        return `
          <div class="voice-item-card ${needsAttn ? "needs-attention" : ""}" data-v-index="${idx}">
            <div class="label-with-action" style="margin-bottom:8px;">
              <strong>#${idx + 1}</strong>
              ${
                previewState.items.length > 1
                  ? `<button type="button" class="link-btn" style="color:var(--danger);" data-v-remove="${idx}">${escapeHtml(t("voice_remove_item"))}</button>`
                  : ""
              }
            </div>

            ${similarHtml}

            <div class="field-row-2">
              <div class="field-group">
                <label>${escapeHtml(t("party_label"))} <span class="muted-text">(${escapeHtml(t("party_optional_hint"))})</span></label>
                <select data-v-field="party_id" data-v-idx="${idx}">
                  <option value="">${escapeHtml(t("select_party_opt"))}</option>
                  ${partyOptions}
                </select>
              </div>
              <div class="field-group">
                <label>${escapeHtml(t("party_name_ph"))}</label>
                <input type="text" data-v-field="party_name" data-v-idx="${idx}" value="${escapeHtml(item.party_name)}" placeholder="${escapeHtml(t("select_party_opt"))}" />
              </div>
            </div>

            <div class="field-row-2">
              <div class="field-group">
                <label>${escapeHtml(t("mode_label"))}</label>
                <select data-v-field="mode" data-v-idx="${idx}">
                  <option value="Cash" ${item.mode === "Cash" ? "selected" : ""}>${escapeHtml(t("mode_cash"))}</option>
                  <option value="Udhar" ${item.mode === "Udhar" ? "selected" : ""}>${escapeHtml(t("mode_udhar"))}</option>
                </select>
              </div>
              <div class="field-group">
                <label>${escapeHtml(t("amount_label"))}</label>
                <input type="text" data-v-field="amount" data-v-idx="${idx}" value="${escapeHtml(item.amount)}" />
              </div>
            </div>

            <div class="field-group">
              <label>${escapeHtml(t("direction_label"))}</label>
              <div class="direction-toggle ${!item.direction ? "needs-attention" : ""}">
                <button type="button" class="dir-pill dir-lena ${item.direction === "LENA" ? "active" : ""}" data-v-dir="${idx}" data-dir="LENA">${escapeHtml(t("dir_lena_short"))}</button>
                <button type="button" class="dir-pill dir-dena ${item.direction === "DENA" ? "active" : ""}" data-v-dir="${idx}" data-dir="DENA">${escapeHtml(t("dir_dena_short"))}</button>
              </div>
            </div>

            <div class="field-row-2">
              <div class="field-group">
                <label>${escapeHtml(t("title_label"))}</label>
                <input type="text" data-v-field="title" data-v-idx="${idx}" value="${escapeHtml(item.title)}" />
              </div>
              <div class="field-group">
                <label>${escapeHtml(t("qty_label"))}</label>
                <input type="text" data-v-field="quantity_text" data-v-idx="${idx}" value="${escapeHtml(item.quantity_text)}" />
              </div>
            </div>
          </div>
        `;
      })
      .join("");
  }

  async function confirmVoiceEntries() {
    if (previewState.confirmInFlight) return;

    const errBox = el("voice-preview-error");
    errBox.classList.add("hidden");

    for (const it of previewState.items) {
      if (it.mode !== "Cash" && !it.party_id && !String(it.party_name || "").trim()) {
        errBox.textContent = t("ask_party");
        errBox.classList.remove("hidden");
        return;
      }
      if (!it.direction) {
        errBox.textContent = t("ask_direction");
        errBox.classList.remove("hidden");
        return;
      }
      if (!String(it.amount || "").trim()) {
        errBox.textContent = t("ask_amount");
        errBox.classList.remove("hidden");
        return;
      }
    }

    previewState.confirmInFlight = true;
    const btn = el("voice-confirm-btn");
    btn.disabled = true;

    try {
      await bridge.apiFetch("/api/voice/confirm", {
        method: "POST",
        body: {
          confirm_token: previewState.confirmToken,
          lang: getLang(),
          items: previewState.items.map((it) => ({
            party_id: it.party_id ? Number(it.party_id) : null,
            party_name: it.party_name || "",
            title: it.title,
            quantity_text: it.quantity_text,
            description: it.description,
            amount: it.amount,
            direction: it.direction,
            mode: it.mode,
            entry_type: it.entry_type,
            entry_date: it.entry_date,
            target_entry_id: it.target_entry_id ? Number(it.target_entry_id) : null
          }))
        }
      });
      el("smart-entry-text").value = "";
      bridge.closeModal("voice-preview-modal");
      bridge.showToast(t("voice_saved_toast"));
      await bridge.reloadData();
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    } finally {
      previewState.confirmInFlight = false;
      btn.disabled = false;
    }
  }

  function stopReadout() {
    if (readoutState.audio) {
      readoutState.audio.pause();
      readoutState.audio.currentTime = 0;
      readoutState.audio = null;
    }
    if (readoutState.objectUrl) {
      URL.revokeObjectURL(readoutState.objectUrl);
      readoutState.objectUrl = null;
    }
    if ("speechSynthesis" in window) {
      window.speechSynthesis.cancel();
    }
    readoutState.isPlaying = false;
    const btn = el("readout-toggle-btn");
    if (btn) btn.textContent = t("readout_play_btn");
  }

  function playBrowserFallbackSpeech(text) {
    if (!("speechSynthesis" in window)) return;
    window.speechSynthesis.cancel();
    const utter = new SpeechSynthesisUtterance(text);
    utter.lang = getLang() === "ur" ? "ur-PK" : "en-US";
    utter.onend = () => {
      readoutState.isPlaying = false;
      el("readout-toggle-btn").textContent = t("readout_play_btn");
    };
    readoutState.isPlaying = true;
    el("readout-toggle-btn").textContent = t("readout_stop_btn");
    window.speechSynthesis.speak(utter);
  }

  async function triggerReadout(scope, targetId = null) {
    stopReadout();
    showInlineError("");
    try {
      const data = await bridge.apiFetch("/api/voice/readout", {
        method: "POST",
        body: { scope, target_id: targetId, lang: getLang() }
      });
      readoutState.text = data.text || "";
      el("readout-text").textContent = readoutState.text;
      el("readout-bar").classList.remove("hidden");

      if (data.source === "gemini" && data.audio_base64) {
        el("readout-note").classList.add("hidden");
        const bin = atob(data.audio_base64);
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        const blob = new Blob([bytes], { type: data.mime_type || "audio/wav" });
        readoutState.objectUrl = URL.createObjectURL(blob);
        readoutState.audio = new Audio(readoutState.objectUrl);
        readoutState.audio.onended = () => {
          readoutState.isPlaying = false;
          el("readout-toggle-btn").textContent = t("readout_play_btn");
        };
        readoutState.isPlaying = true;
        el("readout-toggle-btn").textContent = t("readout_stop_btn");
        await readoutState.audio.play().catch(() => playBrowserFallbackSpeech(readoutState.text));
      } else {
        el("readout-note").textContent = t("readout_fallback_note");
        el("readout-note").classList.remove("hidden");
        playBrowserFallbackSpeech(readoutState.text);
      }
    } catch (err) {
      showInlineError(err.message);
    }
  }

  function bindVoiceEvents() {
    el("bol-kar-btn")?.addEventListener("click", startBolKarFlow);
    el("voice-stop-btn")?.addEventListener("click", stopListening);
    el("voice-cancel-btn")?.addEventListener("click", cancelListening);
    el("voice-confirm-btn")?.addEventListener("click", confirmVoiceEntries);

    el("smart-text-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      await parseSmartText(el("smart-entry-text").value);
    });

    el("sunayein-summary-btn")?.addEventListener("click", () => triggerReadout("summary", null));

    el("readout-toggle-btn")?.addEventListener("click", () => {
      if (readoutState.isPlaying) {
        stopReadout();
      } else if (readoutState.audio) {
        readoutState.isPlaying = true;
        el("readout-toggle-btn").textContent = t("readout_stop_btn");
        readoutState.audio.play().catch(() => {});
      } else if (readoutState.text) {
        playBrowserFallbackSpeech(readoutState.text);
      }
    });

    el("readout-close-btn")?.addEventListener("click", () => {
      stopReadout();
      el("readout-bar").classList.add("hidden");
    });

    const previewContainer = el("voice-preview-items");
    previewContainer?.addEventListener("input", (e) => {
      const idx = e.target.getAttribute("data-v-idx");
      const field = e.target.getAttribute("data-v-field");
      if (idx === null || !field) return;
      previewState.items[Number(idx)][field] = e.target.value;
      if (field === "party_name") previewState.items[Number(idx)].party_id = "";
    });

    previewContainer?.addEventListener("change", (e) => {
      const idx = e.target.getAttribute("data-v-idx");
      const field = e.target.getAttribute("data-v-field");
      if (idx === null || !field) return;
      const item = previewState.items[Number(idx)];
      item[field] = e.target.value;
      if (field === "party_id") {
        const found = bridge.getState().parties.find((p) => String(p.id) === String(e.target.value));
        item.party_name = found ? found.name : "";
        renderPreviewItems();
      } else if (field === "mode") {
        renderPreviewItems();
      }
    });

    previewContainer?.addEventListener("click", (e) => {
      const dirBtn = e.target.closest("button[data-v-dir]");
      if (dirBtn) {
        previewState.items[Number(dirBtn.getAttribute("data-v-dir"))].direction = dirBtn.getAttribute("data-dir");
        renderPreviewItems();
        return;
      }
      const pickBtn = e.target.closest("button[data-v-pick-party]");
      if (pickBtn) {
        const idx = Number(pickBtn.getAttribute("data-v-pick-party"));
        previewState.items[idx].party_id = pickBtn.getAttribute("data-party-id");
        previewState.items[idx].party_name = pickBtn.getAttribute("data-party-name");
        previewState.items[idx].similar_parties = [];
        renderPreviewItems();
        return;
      }
      const remBtn = e.target.closest("button[data-v-remove]");
      if (remBtn) {
        previewState.items.splice(Number(remBtn.getAttribute("data-v-remove")), 1);
        renderPreviewItems();
      }
    });
  }

  global.KhataVoice = {
    init(appBridge) {
      bridge = appBridge;
      bindVoiceEvents();
    },
    triggerReadout,
    stopReadout
  };
})(window);
