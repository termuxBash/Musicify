function showPopup(message) {
  // 1. Create the popup element
  const popup = document.createElement("div");
  popup.textContent = message;

  // 2. Beautiful minimalist styling
  Object.assign(popup.style, {
    position: "fixed",
    bottom: "20px",
    right: "20px",
    backgroundColor: "#1e1e24",
    color: "#fff",
    padding: "12px 24px",
    borderRadius: "8px",
    fontFamily: "system-ui, sans-serif",
    boxShadow: "0 4px 12px rgba(0,0,0,0.15)",
    zIndex: "9999",
    cursor: "pointer",
    transition: "opacity 0.3s ease, transform 0.3s ease",
    transform: "translateY(20px)",
    opacity: "0",
  });

  document.body.appendChild(popup);

  // 3. Trigger smooth slide-in animation
  requestAnimationFrame(() => {
    popup.style.transform = "translateY(0)";
    popup.style.opacity = "1";
  });

  // 4. Helper function to safely remove the popup
  const removePopup = () => {
    popup.style.opacity = "0";
    popup.style.transform = "translateY(10px)";
    setTimeout(() => popup.remove(), 300);
    window.removeEventListener("click", removePopup);
  };

  // 5. Dismiss hooks: Click anywhere OR wait 4 seconds
  setTimeout(removePopup, 4000);
  setTimeout(() => window.addEventListener("click", removePopup), 10);
}

const recommendationTheme = window.MUSICIFY_SEASONAL_THEME;
const recommendationToken = recommendationTheme
  ? encodeURIComponent(`${recommendationTheme.name}:${recommendationTheme.song}`)
  : "";
const recommendationPlayedKey = recommendationToken
  ? `musicify:recommendation:played:${recommendationToken}`
  : "";
const recommendationPendingKey = recommendationToken
  ? `musicify:recommendation:pending:${recommendationToken}`
  : "";
let pendingRecommendationVideoId = null;
let recommendationStorageWarningShown = false;

function getRecommendationStorage(key) {
  if (!key) return null;
  try {
    return window.localStorage.getItem(key);
  } catch (error) {
    if (!recommendationStorageWarningShown) {
      console.warn("Could not access seasonal song reminder storage:", error);
      recommendationStorageWarningShown = true;
    }
    return null;
  }
}

function setRecommendationStorage(key, value) {
  if (!key) return;
  try {
    window.localStorage.setItem(key, value);
  } catch (error) {
    if (!recommendationStorageWarningShown) {
      console.warn("Could not save seasonal song reminder state:", error);
      recommendationStorageWarningShown = true;
    }
  }
}

function removeRecommendationStorage(key) {
  if (!key) return;
  try {
    window.localStorage.removeItem(key);
  } catch (error) {
    if (!recommendationStorageWarningShown) {
      console.warn("Could not clear seasonal song reminder state:", error);
      recommendationStorageWarningShown = true;
    }
  }
}

function completeSongRecommendationIfPlaying(stats) {
  if (!recommendationTheme || !stats?.is_playing) return;
  const pendingId =
    pendingRecommendationVideoId ||
    getRecommendationStorage(recommendationPendingKey);
  if (
    !pendingId ||
    String(stats.now_playing?.videoId || "") !== pendingId
  ) {
    return;
  }

  setRecommendationStorage(recommendationPlayedKey, "1");
  removeRecommendationStorage(recommendationPendingKey);
  pendingRecommendationVideoId = null;
  document.querySelector(".song-recommendation-popup")?.remove();
}

async function playRecommendedSong(button, status) {
  if (
    getRecommendationStorage(recommendationPlayedKey) === "1" ||
    pendingRecommendationVideoId ||
    getRecommendationStorage(recommendationPendingKey)
  ) {
    return;
  }

  button.disabled = true;
  status.textContent = "Searching for the song...";
  try {
    const formData = new FormData();
    formData.set("query", recommendationTheme.song);
    const apiPrefix = window.MUSICIFY_YOUTUBE_API_PREFIX;
    const searchResponse = await fetch(`${apiPrefix}/search`, {
      method: "POST",
      body: formData,
    });
    const results = await searchResponse.json();
    if (!searchResponse.ok) {
      throw new Error(results.error || "Could not search for the recommended song.");
    }

    const song = Array.isArray(results)
      ? results.find(
          (result) =>
            typeof result.videoId === "string" &&
            result.videoId &&
            ["video", "song", "music_video"].includes(
              String(result.kind || result.resultType || "").toLowerCase(),
            ),
        ) ||
        results.find(
          (result) => typeof result.videoId === "string" && result.videoId,
        )
      : null;
    if (!song) {
      throw new Error("No playable result was found for the recommended song.");
    }

    const enqueueRoute = window.incogniMode
      ? "/enqueue_next_incognito"
      : "/enqueue_next";
    const queued = await enqueueSong(song, button, {
      enqueueUrl: `${apiPrefix}${enqueueRoute}`,
      acquireUrl: `${apiPrefix}/acquire`,
      payload: (track) => track,
      takeoverOwners: ["local", "playlist", "radio"],
    });
    if (!queued) {
      button.disabled = false;
      status.textContent = "The song wasn't queued. You can try again.";
      return;
    }

    pendingRecommendationVideoId = song.videoId;
    setRecommendationStorage(recommendationPendingKey, song.videoId);
    setStatusIndicator(button, "idle");
    button.disabled = true;
    button.textContent = "Queued — waiting for playback";
    status.textContent = "This reminder will stop after the song starts playing.";
    await updateStats();
  } catch (error) {
    console.error("Could not queue the recommended song:", error);
    button.disabled = false;
    status.textContent = error.message || "Could not play the recommended song.";
  }
}

function showSongRecommendation() {
  if (
    !recommendationTheme?.song ||
    getRecommendationStorage(recommendationPlayedKey) === "1"
  ) {
    return;
  }

  const popup = document.createElement("section");
  popup.className = "song-recommendation-popup";
  popup.setAttribute("role", "dialog");
  popup.setAttribute("aria-label", "Recommended song of the day");

  const heading = document.createElement("h2");
  heading.textContent = "Recommended Song of the Day";
  const songTitle = document.createElement("p");
  songTitle.textContent = recommendationTheme.song;
  const playButton = document.createElement("button");
  playButton.className = "song-recommendation-play";
  playButton.type = "button";
  playButton.textContent = "Play song";
  const dismissButton = document.createElement("button");
  dismissButton.className = "song-recommendation-dismiss";
  dismissButton.type = "button";
  dismissButton.textContent = "Not now";
  dismissButton.setAttribute("aria-label", "Dismiss song recommendation");
  const status = document.createElement("p");
  status.setAttribute("aria-live", "polite");
  status.hidden = true;

  const pendingId = getRecommendationStorage(recommendationPendingKey);
  if (pendingId) {
    pendingRecommendationVideoId = pendingId;
    playButton.disabled = true;
    playButton.textContent = "Queued — waiting for playback";
    status.hidden = false;
    status.textContent = "This reminder will stop after the song starts playing.";
  }

  playButton.addEventListener("click", () => {
    status.hidden = false;
    playRecommendedSong(playButton, status);
  });
  dismissButton.addEventListener("click", () => popup.remove());
  popup.append(heading, songTitle, playButton, dismissButton, status);
  document.body.appendChild(popup);
  updateStats();
}

function scheduleSongRecommendation() {
  if (!recommendationTheme?.song) return;
  window.setTimeout(showSongRecommendation, 3000);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", scheduleSongRecommendation, {
    once: true,
  });
} else {
  scheduleSongRecommendation();
}

function addAttributionBadge() {
  if (!document.body || document.getElementById("w")) return;

  const badge = document.createElement("div");
  badge.id = "w";
  badge.className = "attribution-badge";
  badge.textContent = "Crafted by Aaron";
  document.body.appendChild(badge);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", addAttributionBadge, {
    once: true,
  });
} else {
  addAttributionBadge();
}

const DEFAULT_MUSIC_ICON_URL = "/icons/music-note.svg";

function isVectorThumbnailSource(source) {
  return (
    /^data:image\/svg\+xml/i.test(source) || /\.svg(?:$|[?#])/i.test(source)
  );
}

function applyMusicIconFallback(img) {
  if (!img || img.dataset.fallbackApplied === "1") return;
  img.dataset.fallbackApplied = "1";
  if (img.getAttribute("src") !== DEFAULT_MUSIC_ICON_URL) {
    img.src = DEFAULT_MUSIC_ICON_URL;
  }
  img.classList.add("vector-thumbnail");
}

function setThumbnailWithFallback(img, source, options = {}) {
  if (!img) return;
  const fallback = options.fallback || DEFAULT_MUSIC_ICON_URL;
  const nextSource = source || fallback;
  delete img.dataset.fallbackApplied;
  img.dataset.requestedSrc = nextSource;
  if (img.getAttribute("src") !== nextSource) {
    img.src = nextSource;
  }
  img.classList.toggle("vector-thumbnail", isVectorThumbnailSource(nextSource));
  if (options.musicFallback !== false) {
    img.dataset.musicFallback = "true";
  }
}

document.addEventListener(
  "error",
  (event) => {
    const target = event.target;
    if (
      target instanceof HTMLImageElement &&
      target.dataset.musicFallback === "true"
    ) {
      applyMusicIconFallback(target);
    }
  },
  true,
);

function checkBrokenMusicThumbnails() {
  document
    .querySelectorAll('img[data-music-fallback="true"]')
    .forEach((img) => {
      const rawSrc = img.getAttribute("src");
      if (!rawSrc || (img.complete && img.naturalWidth === 0)) {
        applyMusicIconFallback(img);
      }
    });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", checkBrokenMusicThumbnails, {
    once: true,
  });
} else {
  checkBrokenMusicThumbnails();
}

function setPlayingThumbnail(source) {
  const thumbnail = document.getElementById("playing-thumb");
  if (!thumbnail) return;

  const isSpeaker = source === "/icons/speaker.svg";
  if (thumbnail.dataset.requestedSrc !== source) {
    thumbnail.dataset.requestedSrc = source;
    delete thumbnail.dataset.fallbackApplied;
    if (thumbnail.getAttribute("src") !== source) {
      thumbnail.src = source;
    }
    thumbnail.classList.toggle(
      "vector-thumbnail",
      isVectorThumbnailSource(source),
    );
  }
  thumbnail.dataset.musicFallback = isSpeaker ? "false" : "true";
}

function setExpandedThumbnail(source) {
  const thumbnail = document.getElementById("nowPlayingModalThumb");
  if (!thumbnail) return;

  const isSpeaker = source === "/icons/speaker.svg";
  if (thumbnail.dataset.requestedSrc !== source) {
    thumbnail.dataset.requestedSrc = source;
    delete thumbnail.dataset.fallbackApplied;
    if (thumbnail.getAttribute("src") !== source) {
      thumbnail.src = source;
    }
    thumbnail.classList.toggle(
      "vector-thumbnail",
      isVectorThumbnailSource(source),
    );
  }
  thumbnail.dataset.musicFallback = isSpeaker ? "false" : "true";
  thumbnail.classList.toggle("no-thumbnail", isSpeaker);
}

function queueButtonSvg() {
  return `
        <svg class="qi-play" width="14" height="14" viewBox="0 0 24 24" fill="white"><polygon points="6,3 20,12 6,21"/></svg>
        <img class="status-icon status-icon-spinner" src="/icons/spinner.svg" alt="">
        <img class="status-icon status-icon-check" src="/icons/checkmark.svg" alt="">
    `;
}

const STATUS_CHECK_DURATION_MS = 5000;
const statusIndicatorTimers = new WeakMap();

function setStatusIndicator(element, state, onDone) {
  if (!element) return;

  clearTimeout(statusIndicatorTimers.get(element));
  statusIndicatorTimers.delete(element);
  element.classList.add("status-indicator");
  element.classList.remove("status-loading", "status-done");

  if (state === "loading") {
    element.classList.add("status-loading");
    element.setAttribute("aria-label", "Updating");
  } else if (state === "done") {
    element.classList.add("status-done");
    element.setAttribute("aria-label", "Done");
    const timer = setTimeout(() => {
      setStatusIndicator(element, "idle");
      if (onDone) onDone();
    }, STATUS_CHECK_DURATION_MS);
    statusIndicatorTimers.set(element, timer);
  } else {
    element.removeAttribute("aria-label");
  }
}

document.querySelectorAll(".queue-icon-btn").forEach((button) => {
  button.classList.add("status-indicator");
  if (!button.querySelector(".qi-play")) {
    button.innerHTML = queueButtonSvg();
  }
});

async function enqueueSong(song, btn, options) {
  const request = () =>
    fetch(options.enqueueUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(options.payload(song)),
    });

  const markQueued = () =>
    setStatusIndicator(btn, "done", () => {
      btn.disabled = false;
    });

  setStatusIndicator(btn, "loading");
  btn.disabled = true;

  try {
    let response = await request();

    if (response.ok) {
      markQueued();
      return true;
    }

    if (response.status === 403) {
      const data = await response.json();
      if (options.takeoverOwners.includes(data.owner)) {
        setStatusIndicator(btn, "idle");
        btn.disabled = false;
        const takeOver = confirm(
          `${data.owner} player is currently controlling playback.\n\n` +
            "Taking ownership will clear its queue and stop playback.\n\n" +
            "Continue?",
        );
        if (!takeOver) return false;

        setStatusIndicator(btn, "loading");
        btn.disabled = true;

        const acquire = await fetch(options.acquireUrl, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ force: true }),
        });
        if (!acquire.ok) {
          showPopup("Failed to acquire ownership.");
          return false;
        }

        response = await request();
        if (!response.ok) {
          const data = await response.json().catch(() => ({}));
          showPopup(data.error || "Failed to queue song after takeover.");
          return false;
        }

        markQueued();
        return true;
      }

      showPopup(`Playback is controlled by '${data.owner}'.`);
      return false;
    }

    const data = await response.json().catch(() => ({}));
    showPopup(data.error || "Failed to queue song.");
    return false;
  } catch (error) {
    console.error("Failed to add song to queue:", error);
    showPopup("Failed to queue song.");
    return false;
  } finally {
    if (btn.classList.contains("status-loading")) {
      setStatusIndicator(btn, "idle");
      btn.disabled = false;
    }
  }
}

function toggleMenu() {
  const panel = document.getElementById("sidePanel");
  const overlay = document.getElementById("overlay");
  const main = document.getElementById("main");
  panel.classList.toggle("open");
  overlay.classList.toggle("show");
  syncNowPlayingBounds();
  if (!panel.classList.contains("open")) {
    closeSettingsMenu();
  }
  if (window.innerWidth >= 768 && main) {
    main.classList.toggle("shift");
  }
}

// --- Swipe-right-to-close sidebar on mobile ---
(function setupSidePanelSwipe() {
  const panel = document.getElementById("sidePanel");
  if (!panel || panel.dataset.swipeReady) return;

  let touchStart = null;
  let currentDeltaX = 0;
  const CLOSE_THRESHOLD = 80;

  panel.addEventListener(
    "touchstart",
    (e) => {
      if (e.touches.length !== 1) { touchStart = null; return; }
      // Only start swipe on blank space (not on buttons, links, inputs, etc.)
      const tag = e.target.tagName;
      if (
        e.target.closest("button, a, input, select, textarea, label, .queue-item-wrapper, .queue-item-drag-handle")
      ) {
        touchStart = null;
        return;
      }
      touchStart = { x: e.touches[0].clientX, y: e.touches[0].clientY };
      panel.style.transition = "none";
    },
    { passive: true },
  );

  panel.addEventListener(
    "touchmove",
    (e) => {
      if (!touchStart) return;
      const deltaX = e.touches[0].clientX - touchStart.x;
      const deltaY = e.touches[0].clientY - touchStart.y;

      // If vertical movement dominates, cancel the gesture (allow normal scroll)
      if (Math.abs(deltaY) > Math.abs(deltaX) && currentDeltaX === 0) {
        touchStart = null;
        return;
      }

      // Only track leftward swipes (negative deltaX) to push panel back
      if (deltaX < 0) {
        currentDeltaX = deltaX;
        panel.style.transform = `translateX(${deltaX}px)`;
        const overlay = document.getElementById("overlay");
        if (overlay) {
          overlay.style.opacity = Math.max(0, 1 - Math.abs(deltaX) / 300);
        }
        if (e.cancelable) e.preventDefault();
      }
    },
    { passive: false },
  );

  panel.addEventListener(
    "touchend",
    () => {
      if (!touchStart && currentDeltaX === 0) return;
      touchStart = null;

      panel.style.transition = "transform 0.25s cubic-bezier(0.4, 0, 0.2, 1)";
      const overlay = document.getElementById("overlay");

      if (Math.abs(currentDeltaX) > CLOSE_THRESHOLD) {
        // Slide fully off-screen to the left then close
        panel.style.transform = `translateX(-100%)`;
        if (overlay) {
          overlay.style.transition = "opacity 0.25s ease";
          overlay.style.opacity = "0";
        }
        setTimeout(() => {
          // Remove open state directly (no CSS transition) to avoid a bump
          panel.classList.remove("open");
          overlay?.classList.remove("show");
          const main = document.getElementById("main");
          if (main) main.classList.remove("shift");
          closeSettingsMenu();
          // Reset inline styles
          panel.style.transform = "";
          panel.style.transition = "";
          if (overlay) { overlay.style.opacity = ""; overlay.style.transition = ""; }
        }, 250);
      } else {
        // Snap back
        panel.style.transform = "";
        if (overlay) { overlay.style.opacity = ""; }
        setTimeout(() => { panel.style.transition = ""; }, 250);
      }

      currentDeltaX = 0;
    },
    { passive: true },
  );

  panel.addEventListener(
    "touchcancel",
    () => {
      touchStart = null;
      currentDeltaX = 0;
      panel.style.transform = "";
      panel.style.transition = "";
      const overlay = document.getElementById("overlay");
      if (overlay) { overlay.style.opacity = ""; overlay.style.transition = ""; }
    },
    { passive: true },
  );

  panel.dataset.swipeReady = "true";
})();

// --- Swipe-right from the left side of main content to open the panel ---
(function setupMainContentSwipe() {
  const panel = document.getElementById("sidePanel");
  const mainContent = document.querySelector(".main-content");
  if (!panel || !mainContent || mainContent.dataset.swipeReady) return;

  let touchStart = null;
  const OPEN_THRESHOLD = 60;

  mainContent.addEventListener(
    "touchstart",
    (event) => {
      if (
        window.innerWidth > 768 ||
        panel.classList.contains("open") ||
        event.touches.length !== 1 ||
        event.target.closest("button, a, select, textarea, label")
      ) {
        touchStart = null;
        return;
      }

      const touch = event.touches[0];
      if (touch.clientX > window.innerWidth / 4) {
        touchStart = null;
        return;
      }
      touchStart = { x: touch.clientX, y: touch.clientY };
    },
    { passive: true },
  );

  mainContent.addEventListener(
    "touchmove",
    (event) => {
      if (!touchStart || event.touches.length !== 1) return;
      const touch = event.touches[0];
      const deltaX = touch.clientX - touchStart.x;
      const deltaY = touch.clientY - touchStart.y;
      if (deltaX > 10 && deltaX > Math.abs(deltaY) && event.cancelable) {
        event.preventDefault();
      }
    },
    { passive: false },
  );

  mainContent.addEventListener(
    "touchend",
    (event) => {
      if (!touchStart) return;
      const start = touchStart;
      touchStart = null;

      const touch = event.changedTouches[0];
      const deltaX = touch.clientX - start.x;
      const deltaY = touch.clientY - start.y;
      if (
        window.innerWidth <= 768 &&
        !panel.classList.contains("open") &&
        deltaX >= OPEN_THRESHOLD &&
        deltaX > Math.abs(deltaY)
      ) {
        toggleMenu();
      }
    },
    { passive: true },
  );

  mainContent.addEventListener(
    "touchcancel",
    () => {
      touchStart = null;
    },
    { passive: true },
  );

  mainContent.dataset.swipeReady = "true";
})();

function toggleSettingsMenu(e) {
  if (e) e.stopPropagation();
  const overlay = document.getElementById("settingsModalOverlay");
  const menu = document.getElementById("settingsPopupMenu");
  const isOpen = overlay ? overlay.classList.contains("open") : (menu && menu.classList.contains("show"));
  if (isOpen) {
    closeSettingsMenu();
  } else {
    openSettingsMenu();
  }
}

function openSettingsMenu() {
  const overlay = document.getElementById("settingsModalOverlay");
  const menu = document.getElementById("settingsPopupMenu");
  if (overlay) overlay.classList.add("open");
  if (menu) menu.classList.add("show");
  document.body.classList.add("modal-open");
}

function closeSettingsMenu() {
  const overlay = document.getElementById("settingsModalOverlay");
  const menu = document.getElementById("settingsPopupMenu");
  if (overlay) overlay.classList.remove("open");
  if (menu) menu.classList.remove("show");
  document.body.classList.remove("modal-open");
}

async function playOnTV(withAudio = true) {
  showPopup("Connecting to TV...");
  try {
    const url = withAudio ? "/playOnTV" : "/playOnTV?tvm";
    const res = await fetch(url, { method: "POST" });
    const data = await res.json();
    if (res.ok) {
      showPopup(data.message || "Opening Musicify on the TV...");
    } else {
      showPopup(data.message || "Failed to connect to the TV.");
    }
  } catch (error) {
    showPopup("Failed to contact the server.");
  }
}

async function shutdownServer() {
  if (!confirm("Are you sure you want to shut down the Music Server?")) {
    return;
  }
  closeSettingsMenu();
  showPopup("Shutting down Music Server...");
  try {
    const res = await fetch("/shutdown", { method: "POST" });
    if (res.ok) {
      showPopup("Music Server has stopped.");
    } else {
      showPopup("Server stop requested.");
    }
  } catch (e) {
    showPopup("Music Server has stopped.");
  }
}

window.addEventListener("click", (e) => {
  const overlay = document.getElementById("settingsModalOverlay");
  const menu = document.getElementById("settingsPopupMenu");
  const btn = document.getElementById("settingsBtn");
  if (overlay && overlay.classList.contains("open")) {
    if (e.target === overlay) {
      closeSettingsMenu();
    }
  } else if (menu && menu.classList.contains("show")) {
    if (!menu.contains(e.target) && !btn?.contains(e.target)) {
      closeSettingsMenu();
    }
  }
});

window.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    closeSystemPromptEditor();
    closeSettingsMenu();
    toggleLyricsSearch(false);
  }
});

async function toggleLyrics() {
  await fetch("/toggle_lyrics", {
    method: "POST",
  });
}

async function setLyricsOffset(value, source = "online") {
  const inputId =
    source === "local" ? "lyricsOffsetLocalMs" : "lyricsOffsetOnlineMs";
  const input = document.getElementById(inputId);
  const offsetMs = Number(value);
  if (!Number.isSafeInteger(offsetMs)) {
    showPopup("Lyrics offset must be a whole number of milliseconds.");
    return;
  }

  try {
    const response = await fetch("/lyrics_offset", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ offset_ms: offsetMs, source }),
    });
    const data = await response.json();
    if (!response.ok) {
      throw new Error(data.message || "Failed to update lyrics offset.");
    }
    if (input) input.value = data[`lyrics_offset_${source}_ms`];
    await updateStats();
  } catch (error) {
    console.error("Failed to update lyrics offset:", error);
    showPopup(error.message || "Failed to update lyrics offset.");
  }
}

const LYRICS_EFFORTS = ["LRCLIB", "LYRICA", "GEMINI"];

function updateLyricsEffortLabel(value) {
  const effort = LYRICS_EFFORTS[Number(value) - 1];
  const output = document.getElementById("lyricsEffortValue");
  if (output && effort) output.value = effort;
}

async function setLyricsEffort(value) {
  const input = document.getElementById("lyricsEffort");
  const lyricsEffort = LYRICS_EFFORTS[Number(value) - 1];
  if (!lyricsEffort) {
    showPopup("Choose LRCLIB, LYRICA, or GEMINI for lyrics effort.");
    return;
  }

  try {
    const response = await fetch("/lyrics_effort", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ lyrics_effort: lyricsEffort }),
    });
    const data = await response.json();
    if (!response.ok) {
      throw new Error(data.message || "Failed to update lyrics effort.");
    }
    if (input)
      input.value = String(LYRICS_EFFORTS.indexOf(data.lyrics_effort) + 1);
    updateLyricsEffortLabel(input?.value);
    await updateStats();
  } catch (error) {
    console.error("Failed to update lyrics effort:", error);
    showPopup(error.message || "Failed to update lyrics effort.");
  }
}

async function openSystemPromptEditor() {
  const modal = document.getElementById("systemPromptModal");
  const input = document.getElementById("systemPromptInput");
  if (!modal || !input) return;

  let currentPrompt = "";
  try {
    const response = await fetch("/system_prompt");
    const data = await response.json();
    if (response.ok) currentPrompt = data.systemprompt || "";
  } catch (error) {
    console.error("Failed to load AI system prompt:", error);
  }

  input.value = currentPrompt;
  modal.classList.add("open");
  input.focus();
  input.select();
}

function closeSystemPromptEditor() {
  document.getElementById("systemPromptModal")?.classList.remove("open");
}

document.getElementById("systemPromptForm")?.addEventListener("submit", async (event) => {
  event.preventDefault();

  const input = document.getElementById("systemPromptInput");
  const saveButton = document.getElementById("systemPromptSaveBtn");
  const updatedPrompt = input?.value || "";

  if (saveButton) saveButton.disabled = true;
  try {
    const response = await fetch("/system_prompt", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ systemprompt: updatedPrompt }),
    });
    const data = await response.json();
    if (!response.ok) {
      throw new Error(data.message || "Failed to update AI system prompt.");
    }
    closeSystemPromptEditor();
    showPopup("AI system prompt updated.");
  } catch (error) {
    console.error("Failed to update AI system prompt:", error);
    showPopup(error.message || "Failed to update AI system prompt.");
  } finally {
    if (saveButton) saveButton.disabled = false;
  }
});
/* 🛠️ FIXED: Removed Blueprint prefix overlap. Requests go straight to /stats/toggle_autoplay */
async function toggleAutoplay() {
  await fetch("/toggle_autoplay", {
    method: "POST",
  });
}
async function toggleIncogni() {
  const res = await fetch("/toggle_incogni", {
    method: "POST",
  });
  if (!res.ok) return;

  const data = await res.json();
  window.incogniMode = data.incogni_mode;
  const incogniToggle = document.getElementById("incogniToggle");
  if (incogniToggle) incogniToggle.checked = data.incogni_mode;
}

// Global state container to avoid collisions
window.playlistState = {
  song: null,
  button: null,
};

// --- CORE UTILITIES & CONTROLS ---
async function sendControl(cmd) {
  await fetch("/ctrl/" + cmd);
}
async function reconnectStream() {
  const response = await fetch("/ctrl/listen");
  if (response.ok) {
    showPopup("Stream reconnected");
  } else {
    showPopup("Stream reconnect failed");
  }
}

// Device audio playback testing Icecast stream
let deviceAudio = null;

function getIcecastStreamUrl() {
  const protocol = window.location.protocol;
  const hostname = window.location.hostname;
  return `${protocol}//${hostname}:8000/mpv.m4a`;
}

function updateDevicePlayPauseBtn(isPlaying) {
  const btn = document.getElementById("devicePlayPauseBtn");
  const playIcon = document.getElementById("devicePlayIcon");
  const pauseIcon = document.getElementById("devicePauseIcon");
  if (!btn) return;

  if (isPlaying) {
    if (playIcon) playIcon.style.display = "none";
    if (pauseIcon) pauseIcon.style.display = "block";
    btn.setAttribute("aria-label", "Stop playing stream on device");
    btn.setAttribute("title", "Stop playing stream on device");
  } else {
    if (playIcon) playIcon.style.display = "block";
    if (pauseIcon) pauseIcon.style.display = "none";
    btn.setAttribute("aria-label", "Play stream on device");
    btn.setAttribute("title", "Play stream on device");
  }
}

function toggleDevicePlayback() {
  if (deviceAudio && !deviceAudio.paused) {
    // Stop playing in the frontend without affecting backend/Icecast
    deviceAudio.pause();
    deviceAudio.removeAttribute("src");
    deviceAudio.load();
    deviceAudio = null;
    updateDevicePlayPauseBtn(false);
    showPopup("Device playback stopped");
  } else {
    if (!deviceAudio) {
      deviceAudio = new Audio();
      deviceAudio.addEventListener("error", (e) => {
        console.error("Device playback error:", e);
        showPopup("Device stream playback error");
        updateDevicePlayPauseBtn(false);
        if (deviceAudio) {
          deviceAudio.removeAttribute("src");
          deviceAudio.load();
          deviceAudio = null;
        }
      });
      deviceAudio.addEventListener("ended", () => {
        updateDevicePlayPauseBtn(false);
        deviceAudio = null;
      });
    }
    // Set stream URL with cache-buster timestamp to ensure connecting to live stream
    const streamUrl = `${getIcecastStreamUrl()}?t=${Date.now()}`;
    deviceAudio.src = streamUrl;
    deviceAudio
      .play()
      .then(() => {
        updateDevicePlayPauseBtn(true);
        showPopup("Playing stream on device");
      })
      .catch((err) => {
        console.error("Device audio play failed:", err);
        showPopup("Could not start device playback");
        updateDevicePlayPauseBtn(false);
      });
  }
}
async function power() {
  const powerStatus = await fetch("/is_on").then((res) => res.json());
  if (powerStatus.power_state === "disconnected") {
    await updateStats();
    return;
  }
  if (!powerStatus.is_on) {
    await fetch("/power", { method: "POST" });
  } else {
    if (!confirm("Are you sure you want to power off?")) return;
    await fetch("/power", { method: "POST" });
  }
  await updateStats();
}
let volumeDebounceTimer = null;

function setVolume(val) {
  document.querySelectorAll(".volume-cluster .vol-val").forEach((volVal) => {
    volVal.textContent = val + "%";
  });
  clearTimeout(volumeDebounceTimer);
  volumeDebounceTimer = setTimeout(async () => {
    try {
      const res = await fetch("/set_vol/" + val);
      if (res.ok) {
        const data = await res.json();
        const actualVol =
          data && typeof data.volume === "number" ? data.volume : val;
        document
          .querySelectorAll(".volume-cluster input[type='range']")
          .forEach((volSlider) => {
            volSlider.value = actualVol;
          });
        document
          .querySelectorAll(".volume-cluster .vol-val")
          .forEach((volVal) => {
            volVal.textContent = actualVol + "%";
          });
      }
    } catch (err) {
      console.error("Failed to set volume:", err);
    } finally {
      volumeDebounceTimer = null;
    }
  }, 150);
}

function openNowPlaying() {
  const modal = document.getElementById("nowPlayingModal");
  syncNowPlayingBounds();
  modal?.classList.add("open");
  document.body.classList.add("now-playing-modal-open");
  startSystemMonitorClock();
  setupNowPlayingSwipe();
}

let nowPlayingVideoUrl = "";
let nowPlayingVideoId = "";
let currentNowPlayingTrackKey = "";
let nowPlayingVideoTrackKey = "";
let nowPlayingVideoLoadingKey = "";
let currentPlaybackElapsed = 0;
let nowPlayingVideoRequest = 0;

function seekVideoToPlaybackPosition(video, elapsed) {
  const duration = video.duration;
  if (
    !Number.isFinite(elapsed) ||
    elapsed <= 0 ||
    !Number.isFinite(duration) ||
    duration <= 0
  ) {
    return;
  }

  try {
    video.currentTime = Math.min(elapsed, Math.max(0, duration - 0.1));
  } catch (error) {
    console.debug("Could not seek video to the current playback position:", error);
  }
}

async function playNowPlayingVideo() {
  const video = document.getElementById("nowPlayingModalVideo");
  const popover = document.getElementById("nowPlayingVideoPopover");
  const thumbButton = document.getElementById("nowPlayingModalThumbButton");
  const videoId = nowPlayingVideoId;
  const trackKey = currentNowPlayingTrackKey;
  if (
    !video ||
    !popover ||
    !thumbButton ||
    !videoId ||
    nowPlayingVideoLoadingKey === trackKey
  ) {
    return;
  }

  const requestId = ++nowPlayingVideoRequest;
  nowPlayingVideoLoadingKey = trackKey;
  thumbButton.disabled = true;
  thumbButton.title = "Loading video stream";
  try {
    if (!nowPlayingVideoUrl) {
      const response = await fetch("/youtube/video_stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ videoId }),
      });
      const result = await response.json();
      if (!response.ok || !result.video_url) {
        throw new Error(result.error || "Could not resolve the current video");
      }
      if (
        requestId !== nowPlayingVideoRequest ||
        trackKey !== currentNowPlayingTrackKey
      ) {
        return;
      }
      nowPlayingVideoUrl = result.video_url;
    }

    if (
      requestId !== nowPlayingVideoRequest ||
      trackKey !== currentNowPlayingTrackKey
    ) {
      return;
    }

    const elapsedAtClick = currentPlaybackElapsed;
    video.pause();
    video.removeAttribute("src");
    video.load();
    nowPlayingVideoTrackKey = trackKey;
    video.src = nowPlayingVideoUrl;
    if (elapsedAtClick > 0) {
      video.addEventListener(
        "loadedmetadata",
        () => {
          if (requestId === nowPlayingVideoRequest) {
            seekVideoToPlaybackPosition(video, elapsedAtClick);
          }
        },
        { once: true },
      );
      if (video.readyState >= HTMLMediaElement.HAVE_METADATA) {
        seekVideoToPlaybackPosition(video, elapsedAtClick);
      }
    }
    if (typeof popover.showPopover === "function") {
      if (!popover.matches(":popover-open")) popover.showPopover();
    } else {
      document.body.appendChild(popover);
      popover.classList.add("is-open");
    }
    video.play().catch((error) => {
      console.error("Could not play the now-playing video:", error);
      showPopup("Could not play this video.");
    });
  } catch (error) {
    if (requestId === nowPlayingVideoRequest) {
      console.error("Could not load the now-playing video:", error);
      showPopup("Could not load this video.");
    }
  } finally {
    if (nowPlayingVideoLoadingKey === trackKey) {
      nowPlayingVideoLoadingKey = "";
      if (trackKey === currentNowPlayingTrackKey) {
        thumbButton.disabled = !nowPlayingVideoId;
        thumbButton.title = nowPlayingVideoUrl
          ? "Play current track video"
          : "Load current track video";
      }
    }
  }
}

function resetNowPlayingVideoSource() {
  const video = document.getElementById("nowPlayingModalVideo");
  nowPlayingVideoRequest += 1;
  video?.pause();
  video?.removeAttribute("src");
  video?.load();
  nowPlayingVideoTrackKey = "";
}

function closeNowPlayingVideo() {
  const popover = document.getElementById("nowPlayingVideoPopover");
  resetNowPlayingVideoSource();
  if (popover) {
    if (
      typeof popover.hidePopover === "function" &&
      popover.matches(":popover-open")
    ) {
      popover.hidePopover();
    }
    popover.classList.remove("is-open");
  }
}

function isNowPlayingVideoOpen() {
  const popover = document.getElementById("nowPlayingVideoPopover");
  if (!popover) return false;
  return typeof popover.hidePopover === "function"
    ? popover.matches(":popover-open")
    : popover.classList.contains("is-open");
}

function updateLyricsActionState(lyrics, nowPlaying, showLyrics) {
  const actions = document.getElementById("nowPlayingLyricsActions");
  const deleteButton = actions?.querySelector(".lyrics-delete-button");
  const searchButton = actions?.querySelector(".lyrics-search-button");
  const searchForm = document.getElementById("nowPlayingLyricsSearch");
  const hasLyrics = showLyrics && Array.isArray(lyrics) && lyrics.length > 0;
  const canSearch = showLyrics && Boolean(nowPlaying);
  if (actions) actions.hidden = !canSearch;
  if (deleteButton) deleteButton.hidden = !hasLyrics;
  if (searchButton) {
    const searchLabel = hasLyrics ? "Search different song" : "Search for lyrics";
    searchButton.setAttribute("aria-label", searchLabel);
    const label = searchButton.querySelector("span");
    if (label && label.textContent !== searchLabel) {
      label.textContent = searchLabel;
    }
  }
  const isHistorySearch = searchForm?.dataset.historySearch === "true";
  if (!canSearch && searchForm && !isHistorySearch) toggleLyricsSearch(false);
  if (!canSearch) return;

  const title = nowPlaying.title || "";
  const artists = Array.isArray(nowPlaying.artists)
    ? nowPlaying.artists
        .map((artist) =>
          typeof artist === "string" ? artist : artist?.name || "",
        )
        .filter(Boolean)
        .join(", ")
    : "";
  let artistName =
    nowPlaying.artist_name || nowPlaying.artist || artists || "";
  let trackName = nowPlaying.track_name || "";
  if (!trackName && artistName && title.startsWith(`${artistName} - `)) {
    trackName = title.slice(artistName.length + 3);
  }
  if (!trackName && !artistName && title.includes(" - ")) {
    [artistName, trackName] = title.split(" - ", 2);
  }
  if (!trackName) trackName = nowPlaying.song || title;

  const trackKey = nowPlaying.videoId || title;
  if (
    searchForm &&
    !isHistorySearch &&
    searchForm.dataset.trackKey !== trackKey
  ) {
    searchForm.dataset.trackKey = trackKey;
    const trackInput = document.getElementById("lyricsSearchTrack");
    const artistInput = document.getElementById("lyricsSearchArtist");
    if (trackInput) trackInput.value = trackName;
    if (artistInput) artistInput.value = artistName;
    toggleLyricsSearch(false);
  }
}

function toggleLyricsSearch(show = true) {
  const form = document.getElementById("nowPlayingLyricsSearch");
  const modal = document.getElementById("nowPlayingLyricsSearchModal");
  if (!form || !modal) return;
  modal.classList.toggle("open", show);
  if (!show) delete form.dataset.historySearch;
  if (show) document.getElementById("lyricsSearchTrack")?.focus();
}

async function deleteCurrentLyrics() {
  if (!confirm("Delete the cached lyrics for this song?")) return;
  try {
    const response = await fetch("/lyrics/delete", { method: "POST" });
    const data = await response.json();
    if (!response.ok) throw new Error(data.message || "Could not delete lyrics.");
    showPopup(data.message || "Lyrics deleted.");
    await updateStats();
  } catch (error) {
    console.error("Could not delete lyrics:", error);
    showPopup(error.message || "Could not delete lyrics.");
  }
}

async function searchLyrics(event) {
  event.preventDefault();
  const trackName = document.getElementById("lyricsSearchTrack")?.value.trim();
  const artistName = document.getElementById("lyricsSearchArtist")?.value.trim();
  const searchForm = document.getElementById("nowPlayingLyricsSearch");
  const historySearch = searchForm?.dataset.historySearch === "true";
  const historyTable = searchForm?.dataset.historyTable || "";
  const historyRecordId = searchForm?.dataset.historyRecordId || "";
  const previousCacheSignature =
    searchForm?.dataset.historyCacheSignature || "[]";
  if (!trackName || !artistName) {
    showPopup("Enter both a song name and artist.");
    return;
  }

  try {
    const response = await fetch("/lyrics/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        track_name: trackName,
        artist_name: artistName,
        history_search: historySearch,
        history_table: historySearch ? historyTable : undefined,
        history_record_id: historySearch ? historyRecordId : undefined,
      }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.message || "Could not search lyrics.");
    toggleLyricsSearch(false);
    showPopup(data.message || "Searching for lyrics...");
    await updateStats();
    if (historySearch) {
      window.waitForHistoryLyricsCache?.(previousCacheSignature);
    }
  } catch (error) {
    console.error("Could not search lyrics:", error);
    showPopup(error.message || "Could not search lyrics.");
  }
}

function closeNowPlaying() {
  closeNowPlayingVideo();
  document.getElementById("nowPlayingModal")?.classList.remove("open");
  document.body.classList.remove("now-playing-modal-open");
  stopSystemMonitorClock();
}

const systemMonitorTimeFormatter = new Intl.DateTimeFormat(undefined, {
  hour: "numeric",
  minute: "2-digit",
  second: "2-digit",
  hour12: true,
});
const systemMonitorWeekdayFormatter = new Intl.DateTimeFormat(undefined, {
  weekday: "long",
});

let systemMonitorClockTimer = null;

function stopSystemMonitorClock() {
  if (systemMonitorClockTimer !== null) {
    window.clearTimeout(systemMonitorClockTimer);
    systemMonitorClockTimer = null;
  }
}

function updateSystemMonitorClock() {
  systemMonitorClockTimer = null;
  const timeEl = document.getElementById("systemMonitorTime");
  const dateEl = document.getElementById("systemMonitorDate");
  if (!timeEl || !dateEl) return;
  if (
    document.hidden ||
    !document.documentElement.classList.contains("is-tv-layout") ||
    !document.body.classList.contains("now-playing-modal-open")
  ) {
    return;
  }

  const now = new Date();
  const time = systemMonitorTimeFormatter.format(now);
  const weekday = systemMonitorWeekdayFormatter.format(now);
  const day = String(now.getDate()).padStart(2, "0");
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const year = now.getFullYear();
  const date = `${weekday}, ${day}/${month}/${year}`;

  if (timeEl.textContent !== time) timeEl.textContent = time;
  if (dateEl.textContent !== date) dateEl.textContent = date;
  systemMonitorClockTimer = window.setTimeout(updateSystemMonitorClock, 1000);
}

function startSystemMonitorClock() {
  if (systemMonitorClockTimer === null) {
    updateSystemMonitorClock();
  }
}

function syncNowPlayingBounds() {
  const modal = document.getElementById("nowPlayingModal");
  const panel = document.getElementById("sidePanel");
  if (!modal || !panel) return;

  if (window.innerWidth < 1024) {
    modal.style.left = "";
    modal.style.width = "";
    modal.style.right = "";
    return;
  }

  const panelRect = panel.getBoundingClientRect();
  const panelVisibleWidth =
    panelRect.right > panelRect.left && panelRect.left < window.innerWidth
      ? Math.max(0, panelRect.right)
      : 0;

  if (panelVisibleWidth > 0) {
    modal.style.left = `${panelVisibleWidth}px`;
    modal.style.width = `calc(100% - ${panelVisibleWidth}px)`;
    modal.style.right = "0";
  } else {
    modal.style.left = "";
    modal.style.width = "";
    modal.style.right = "";
  }
}

window.addEventListener("resize", syncNowPlayingBounds);

function setupPlayerBarSwipe() {
  const playerBar = document.querySelector(".player-bar");
  if (!playerBar || playerBar.dataset.swipeUpReady) return;

  let touchStart = null;
  const SWIPE_UP_THRESHOLD = 40;

  playerBar.addEventListener(
    "touchstart",
    (event) => {
      if (event.touches.length !== 1) {
        touchStart = null;
        return;
      }

      // Avoid triggering when interacting with sliders or buttons
      if (event.target.closest("button, input, a")) {
        touchStart = null;
        return;
      }

      const touch = event.touches[0];
      touchStart = {
        x: touch.clientX,
        y: touch.clientY,
        time: Date.now(),
      };
    },
    { passive: true },
  );

  playerBar.addEventListener(
    "touchmove",
    (event) => {
      if (!touchStart || event.touches.length !== 1) return;
      if (event.cancelable) {
        event.preventDefault();
      }
    },
    { passive: false },
  );

  playerBar.addEventListener(
    "touchend",
    (event) => {
      if (!touchStart) return;

      const touch = event.changedTouches[0];
      const deltaX = touch.clientX - touchStart.x;
      const deltaY = touch.clientY - touchStart.y;
      const deltaTime = Date.now() - touchStart.time;

      touchStart = null;

      // Check if swipe was upwards and vertical movement was dominant
      if (deltaY < -SWIPE_UP_THRESHOLD && Math.abs(deltaY) > Math.abs(deltaX) && deltaTime < 600) {
        if (event.cancelable) {
          event.preventDefault();
        }
        openNowPlaying();
      }
    },
    { passive: false },
  );

  playerBar.dataset.swipeUpReady = "true";
}

// Automatically bind swipe-up on page load
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", setupPlayerBarSwipe);
} else {
  setupPlayerBarSwipe();
}

function setupNowPlayingSwipe() {
  const card = document.querySelector(".now-playing-modal-card");
  const modal = document.getElementById("nowPlayingModal");
  if (!card || card.dataset.swipeToCloseReady) return;

  let touchStart = null;
  let isInsideLyrics = false;
  let currentDeltaY = 0;

  card.addEventListener(
    "touchstart",
    (event) => {
      if (event.touches.length !== 1) {
        touchStart = null;
        return;
      }

      const touch = event.touches[0];
      const lyricsEl = event.target.closest(".now-playing-modal-lyrics");

      isInsideLyrics = !!lyricsEl;
      touchStart = {
        x: touch.clientX,
        y: touch.clientY,
      };

      // Disable CSS transition during active drag for instant response
      card.style.transition = "none";
    },
    { passive: true },
  );

  card.addEventListener(
    "touchmove",
    (event) => {
      if (!touchStart) return;
      const touch = event.touches[0];
      const deltaX = touch.clientX - touchStart.x;
      const deltaY = touch.clientY - touchStart.y;

      // If touching inside lyrics, handle normal scrolling logic
      if (isInsideLyrics) {
        const lyricsEl = card.querySelector(".now-playing-modal-lyrics");
        // If lyrics are scrolled down, or if dragging upwards, don't drag the modal
        if (lyricsEl && (lyricsEl.scrollTop > 0 || deltaY < 0)) {
          return;
        }
      }

      // Only allow dragging downwards (ignore upward or extreme sideways drags)
      if (deltaY > 0 && deltaY > Math.abs(deltaX)) {
        currentDeltaY = deltaY;
        card.style.transform = `translateY(${currentDeltaY}px)`;

        // Optionally fade out the background modal backdrop as you drag down
        if (modal) {
          const progress = Math.max(0, 1 - currentDeltaY / 300);
          modal.style.backgroundColor = `rgba(0, 0, 0, ${progress * 0.5})`;
        }

        // Prevent default scrolling/refresh behaviors while dragging the modal down
        if (event.cancelable) {
          event.preventDefault();
        }
      }
    },
    { passive: false },
  );

  card.addEventListener(
    "touchend",
    (event) => {
      if (!touchStart) return;
      touchStart = null;

      // Restore CSS transition for smooth snapping/closing
      card.style.transition =
        "transform 0.25s ease, background-color 0.25s ease";
      if (modal) modal.style.transition = "background-color 0.25s ease";

      // Check if dragged down far enough (> 100px) or fast enough
      if (currentDeltaY > 100) {
        // Snap off-screen and close
        card.style.transform = `translateY(100%)`;
        if (modal) modal.style.backgroundColor = `rgba(0, 0, 0, 0)`;

        setTimeout(() => {
          closeNowPlaying();
          // Reset styles after closing so it's fresh next time it opens
          card.style.transform = "";
          card.style.transition = "";
          if (modal) {
            modal.style.backgroundColor = "";
            modal.style.transition = "";
          }
        }, 250);
      } else {
        // Spring back to original position if not dragged far enough
        card.style.transform = "translateY(0)";
        if (modal) modal.style.backgroundColor = "";
      }

      currentDeltaY = 0;
      isInsideLyrics = false;
    },
    { passive: true },
  );

  card.addEventListener(
    "touchcancel",
    () => {
      touchStart = null;
      isInsideLyrics = false;
      currentDeltaY = 0;
      card.style.transform = "";
      card.style.transition = "";
      if (modal) {
        modal.style.backgroundColor = "";
        modal.style.transition = "";
      }
    },
    { passive: true },
  );

  card.dataset.swipeToCloseReady = "true";
}

function renderModalLyrics(
  element,
  lyrics,
  currentIndex,
  trackTitle,
  radioUrl = "",
) {
  if (!element) return;

  const lines = Array.isArray(lyrics) ? lyrics : [];
  const validRadioUrl = /^https?:\/\//i.test(radioUrl) ? radioUrl : "";
  const signature = `${trackTitle}\n${JSON.stringify(lines)}\n${validRadioUrl}`;
  if (element.dataset.lyricsSignature !== signature) {
    const lyricNodes = lines.map(({ text }) => {
      const line = document.createElement("div");
      line.className = "now-playing-lyric-line";
      renderLyricText(line, text);
      return line;
    });

    if (lyricNodes.length === 0) {
      const emptyMessage = document.createElement(validRadioUrl ? "a" : "div");
      emptyMessage.className = "now-playing-lyrics-empty";
      if (validRadioUrl) {
        emptyMessage.href = validRadioUrl;
        emptyMessage.target = "_blank";
        emptyMessage.rel = "noopener noreferrer";
        emptyMessage.textContent = validRadioUrl;
      } else {
        emptyMessage.textContent = "No lyrics available";
      }
      lyricNodes.push(emptyMessage);
    }

    element.replaceChildren(...lyricNodes);
    element.dataset.lyricsSignature = signature;
    element.dataset.activeLyricIndex = "";
  }

  const activeIndex = Number.isInteger(currentIndex) ? currentIndex : null;
  const activeIndexValue = activeIndex === null ? "" : String(activeIndex);
  if (element.dataset.activeLyricIndex === activeIndexValue) return;

  element.querySelectorAll(".now-playing-lyric-line").forEach((line, index) => {
    const isActive = index === activeIndex;
    line.classList.toggle("active", isActive);
    if (isActive) {
      line.setAttribute("aria-current", "true");
    } else {
      line.removeAttribute("aria-current");
    }
  });

  element.dataset.activeLyricIndex = activeIndexValue;
  if (
    activeIndex !== null &&
    document.getElementById("nowPlayingModal")?.classList.contains("open")
  ) {
    element.children[activeIndex]?.scrollIntoView({
      block: "center",
      behavior: "smooth",
    });
  }
}

function renderLyricText(element, text) {
  if (
    element.id === "live-lyrics" &&
    element.dataset.renderedLyricText === text
  ) {
    return;
  }
  if (element.id === "live-lyrics") {
    element.dataset.renderedLyricText = text;
  }

  const separatorIndex = text.indexOf("|");
  if (separatorIndex === -1) {
    element.textContent = text;
    if (element.id === "live-lyrics") {
      element.classList.remove("lyrics-translated");
      const playerBar = element.closest(".player-bar");
      if (playerBar) {
        playerBar.classList.remove("has-translated-lyrics", "lyrics-translated");
      }
    }
    return;
  }

  const romanized = document.createElement("span");
  romanized.textContent = text.slice(0, separatorIndex).trim();
  const translated = document.createElement("span");
  translated.className = "lyric-translation";
  translated.textContent = text.slice(separatorIndex + 1).trim();
  element.replaceChildren(romanized, translated);

  if (element.id === "live-lyrics") {
    element.classList.add("lyrics-translated");
    const playerBar = element.closest(".player-bar");
    if (playerBar) {
      playerBar.classList.add("has-translated-lyrics", "lyrics-translated");
    }
  }
}

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    if (isNowPlayingVideoOpen()) {
      closeNowPlayingVideo();
      event.stopPropagation();
      return;
    }
    closeNowPlaying();
  }
});

async function skipTrack() {
  await fetch("/skip", { method: "POST" });
}

async function clearQueue() {
  await fetch("/stop", { method: "POST" });
}

let queueItemBeingDragged = null;
let queueMutationInProgress = false;
let activeQueueGesture = null;

async function runQueueMutation(request, errorMessage) {
  queueMutationInProgress = true;
  const status = document.getElementById("queueUpdateStatus");
  setStatusIndicator(status, "loading");
  let succeeded = false;

  try {
    const response = await request();
    if (!response.ok)
      throw new Error(`Queue update failed with status ${response.status}`);
    succeeded = true;
  } catch (error) {
    console.error(errorMessage, error);
    showPopup(errorMessage);
  } finally {
    queueMutationInProgress = false;
    await updateStats();
    setStatusIndicator(status, succeeded ? "done" : "idle");
  }
}

async function removeFromQueue(index) {
  await runQueueMutation(
    () =>
      fetch("/remove_from_queue", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ index }),
      }),
    "Failed to remove song from queue.",
  );
}

async function playNextInQueue(index) {
  await runQueueMutation(
    () =>
      fetch("/play_next", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ index }),
      }),
    "Failed to move song to the front of the queue.",
  );
}

async function reorderQueue(sourceIndex, targetIndex) {
  await runQueueMutation(
    () =>
      fetch("/reorder_queue", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source_index: sourceIndex, target_index: targetIndex }),
      }),
    "Failed to reorder queue.",
  );
}

function startQueueGesture(event) {
  if (activeQueueGesture || event.target.closest(".queue-item-delete")) return;
  if (event.button !== 0) return;

  const wrapper = event.currentTarget;
  const row = wrapper.querySelector(".queue-item");
  const handle = event.target.closest(".queue-item-drag-handle");
  if (handle) {
    startQueueReorder(event, wrapper, row);
  } else if (event.pointerType === "mouse") {
    activeQueueGesture = {
      mode: "pending-reorder",
      pointerId: event.pointerId,
      wrapper,
      row,
      startX: event.clientX,
      startY: event.clientY,
    };
    document.addEventListener("pointermove", moveQueueGesture);
    document.addEventListener("pointerup", endQueueGesture);
    document.addEventListener("pointercancel", cancelQueueGesture);
  } else {
    startQueueSwipe(event, wrapper, row);
  }
}

function startQueueSwipe(event, wrapper, row) {
  const blueBackground = wrapper.querySelector(".queue-swipe-bg-play-next");
  const redBackground = wrapper.querySelector(".queue-swipe-bg-delete");
  activeQueueGesture = {
    mode: "swipe",
    pointerId: event.pointerId,
    wrapper,
    row,
    startX: event.clientX,
    startY: event.clientY,
    currentX: event.clientX,
    isHorizontalSwipe: false,
    blueBackground,
    redBackground,
  };
  try {
    wrapper.setPointerCapture(event.pointerId);
  } catch (error) {
    console.debug("Pointer capture unavailable for queue swipe.", error);
  }
  document.addEventListener("pointermove", moveQueueGesture);
  document.addEventListener("pointerup", endQueueGesture);
  document.addEventListener("pointercancel", cancelQueueGesture);
}

function startQueueReorder(event, wrapper, row, pointerStartY = event.clientY) {
  event.preventDefault();
  const rect = row.getBoundingClientRect();
  const list = wrapper.parentElement;
  const placeholder = document.createElement("div");
  placeholder.className = "queue-item-placeholder";
  placeholder.style.height = `${wrapper.getBoundingClientRect().height}px`;
  list.insertBefore(placeholder, wrapper);

  wrapper.classList.add("dragging");
  wrapper.style.position = "fixed";
  wrapper.style.zIndex = "2000";
  wrapper.style.top = `${rect.top}px`;
  wrapper.style.left = `${rect.left}px`;
  wrapper.style.width = `${rect.width}px`;
  wrapper.style.margin = "0";
  queueItemBeingDragged = wrapper;
  activeQueueGesture = {
    mode: "reorder",
    pointerId: event.pointerId,
    wrapper,
    row,
    list,
    placeholder,
    sourceIndex: Number(wrapper.dataset.queueIndex),
    pointerOffsetY: pointerStartY - rect.top,
  };
  document.addEventListener("pointermove", moveQueueGesture);
  document.addEventListener("pointerup", endQueueGesture);
  document.addEventListener("pointercancel", cancelQueueGesture);
}

function moveQueueGesture(event) {
  const gesture = activeQueueGesture;
  if (!gesture || event.pointerId !== gesture.pointerId) return;

  if (gesture.mode === "pending-reorder") {
    const deltaX = event.clientX - gesture.startX;
    const deltaY = event.clientY - gesture.startY;
    if (Math.abs(deltaY) < 8 || Math.abs(deltaY) <= Math.abs(deltaX)) return;

    startQueueReorder(event, gesture.wrapper, gesture.row, gesture.startY);
    window.getSelection()?.removeAllRanges();
    moveQueueGesture(event);
    return;
  }

  if (gesture.mode === "swipe") {
    const deltaX = event.clientX - gesture.startX;
    const deltaY = event.clientY - gesture.startY;
    if (Math.abs(deltaX) < 8 || Math.abs(deltaX) < Math.abs(deltaY)) return;

    event.preventDefault();
    gesture.currentX = event.clientX;
    gesture.isHorizontalSwipe = true;
    gesture.row.style.transition = "none";
    gesture.row.style.transform = `translateX(${deltaX}px)`;
    const opacity = Math.min(Math.abs(deltaX) / 100, 1);
    gesture.blueBackground.style.opacity = deltaX > 0 ? opacity : 0;
    gesture.redBackground.style.opacity = deltaX < 0 ? opacity : 0;
    return;
  }

  event.preventDefault();
  gesture.wrapper.style.top = `${event.clientY - gesture.pointerOffsetY}px`;
  const siblings = Array.from(
    gesture.list.querySelectorAll(".queue-item-wrapper:not(.dragging)"),
  );
  const nextWrapper = siblings.find((candidate) => {
    const bounds = candidate.getBoundingClientRect();
    return event.clientY < bounds.top + bounds.height / 2;
  });
  gesture.list.insertBefore(gesture.placeholder, nextWrapper || null);
}

function removeQueueGestureListeners() {
  document.removeEventListener("pointermove", moveQueueGesture);
  document.removeEventListener("pointerup", endQueueGesture);
  document.removeEventListener("pointercancel", cancelQueueGesture);
}

function endQueueGesture(event) {
  const gesture = activeQueueGesture;
  if (!gesture || event.pointerId !== gesture.pointerId) return;

  removeQueueGestureListeners();
  activeQueueGesture = null;
  if (gesture.mode === "pending-reorder") return;
  if (gesture.mode === "swipe") {
    const deltaX = event.clientX - gesture.startX;
    const threshold = 110;
    gesture.row.style.transition = "transform 0.25s ease";
    gesture.blueBackground.style.opacity = 0;
    gesture.redBackground.style.opacity = 0;

    if (gesture.isHorizontalSwipe && deltaX > threshold) {
      gesture.row.style.transform = `translateX(${window.innerWidth}px)`;
      queueMutationInProgress = true;
      setStatusIndicator(
        document.getElementById("queueUpdateStatus"),
        "loading",
      );
      setTimeout(
        () => playNextInQueue(Number(gesture.wrapper.dataset.queueIndex)),
        250,
      );
    } else if (gesture.isHorizontalSwipe && deltaX < -threshold) {
      gesture.row.style.transform = `translateX(-${window.innerWidth}px)`;
      queueMutationInProgress = true;
      setStatusIndicator(
        document.getElementById("queueUpdateStatus"),
        "loading",
      );
      setTimeout(
        () => removeFromQueue(Number(gesture.wrapper.dataset.queueIndex)),
        250,
      );
    } else {
      gesture.row.style.transform = "";
      setTimeout(() => {
        if (gesture.row.isConnected) gesture.row.style.transition = "";
      }, 250);
    }
    return;
  }

  gesture.list.insertBefore(gesture.wrapper, gesture.placeholder);
  gesture.placeholder.remove();
  gesture.wrapper.classList.remove("dragging");
  gesture.wrapper.style.position = "";
  gesture.wrapper.style.zIndex = "";
  gesture.wrapper.style.top = "";
  gesture.wrapper.style.left = "";
  gesture.wrapper.style.width = "";
  gesture.wrapper.style.margin = "";
  queueItemBeingDragged = null;
  const targetIndex = Array.from(
    gesture.list.querySelectorAll(".queue-item-wrapper"),
  ).indexOf(gesture.wrapper);
  if (targetIndex !== gesture.sourceIndex) {
    reorderQueue(gesture.sourceIndex, targetIndex);
  }
}

function cancelQueueGesture(event) {
  const gesture = activeQueueGesture;
  if (!gesture || event.pointerId !== gesture.pointerId) return;

  removeQueueGestureListeners();
  activeQueueGesture = null;
  if (gesture.mode === "pending-reorder") return;
  if (gesture.mode === "swipe") {
    gesture.row.style.transition = "";
    gesture.row.style.transform = "";
    gesture.blueBackground.style.opacity = 0;
    gesture.redBackground.style.opacity = 0;
    return;
  }

  gesture.placeholder.remove();
  gesture.wrapper.classList.remove("dragging");
  gesture.wrapper.style.position = "";
  gesture.wrapper.style.zIndex = "";
  gesture.wrapper.style.top = "";
  gesture.wrapper.style.left = "";
  gesture.wrapper.style.width = "";
  gesture.wrapper.style.margin = "";
  queueItemBeingDragged = null;
  updateStats();
}

function keyboardReorderQueue(event) {
  if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
  event.preventDefault();
  const wrapper = event.currentTarget.closest(".queue-item-wrapper");
  if (!wrapper) return;

  const rows = Array.from(
    wrapper.parentElement.querySelectorAll(".queue-item-wrapper"),
  );
  const sourceIndex = rows.indexOf(wrapper);
  const targetIndex = sourceIndex + (event.key === "ArrowUp" ? -1 : 1);
  if (targetIndex < 0 || targetIndex >= rows.length) return;
  reorderQueue(sourceIndex, targetIndex);
}

// --- UNIVERSAL PLAYLIST MODAL MANAGEMENT ---

async function enqueueSelectedPlaylist() {
  const playlist = document.getElementById("playlistQueueSelect").value;

  if (!playlist) {
    showPopup("Please pick a playlist first.");
    return;
  }

  // Adjusting to target your basic GET /playlist/<no> route dynamically
  // base URL evaluates to your blueprint prefix, e.g., '/youtube'
  const res = await fetch(`/playlist/${playlist}`, {
    method: "GET",
  });

  const data = await res.json();

  if (!res.ok) {
    showPopup(data.error || "Failed to load playlist");
    return;
  }

  showPopup(
    `Successfully processed! ${data.count} songs appended to the queue.`,
  );

  // Smooth UI: Close the slide panel layout on successful activation
  toggleMenu();
}

function openPlaylistMenu(song, btn) {
  playlistState.song = song;
  playlistState.button = btn;

  const titleEl = document.getElementById("playlistSongTitle");
  const inputEl = document.getElementById("playlistComboInput");

  if (titleEl) titleEl.textContent = song.title || "";
  if (inputEl) inputEl.value = "";

  document
    .querySelectorAll(".playlist-digit-btn")
    .forEach((b) => b.classList.remove("active"));
  document.getElementById("playlistModal")?.classList.add("open");
}

function closePlaylistMenu() {
  document.getElementById("playlistModal")?.classList.remove("open");
  playlistState.song = null;
  playlistState.button = null;
}

function togglePlaylistDigit(digit) {
  const input = document.getElementById("playlistComboInput");
  if (!input) return;

  let value = input.value.replace(/[^1-6]/g, "").split("");
  if (value.includes(digit)) {
    value = value.filter((v) => v !== digit);
  } else {
    value.push(digit);
  }
  value.sort();
  input.value = value.join("");
  syncPlaylistComboInput();
}

function syncPlaylistComboInput() {
  const input = document.getElementById("playlistComboInput");
  if (!input) return;

  const value = input.value
    .replace(/[^1-6]/g, "")
    .split("")
    .filter((v, i, a) => a.indexOf(v) === i)
    .sort()
    .join("");

  input.value = value;

  document.querySelectorAll(".playlist-digit-btn").forEach((btn) => {
    btn.classList.toggle("active", value.includes(btn.dataset.digit));
  });
}

async function confirmPlaylistAdd() {
  const playlist = document.getElementById("playlistComboInput")?.value.trim();
  if (!playlist) {
    showPopup("Select at least one playlist.");
    return;
  }

  const res = await fetch("/add_to_playlist", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ playlist, song: playlistState.song }),
  });

  const data = await res.json();
  if (!res.ok) {
    showPopup(data.error || "Failed");
    return;
  }

  showPopup("Added to playlist");
  closePlaylistMenu();
}

async function selectPlaylistCombination() {
  const playlist = document.getElementById("addtoPlaylistSelect").value;
  if (!playlist) {
    showPopup("Please select a playlist first.");
    return;
  }
  try {
    const digits = Array.from(String(playlist), Number);
    for (const digit of digits) {
      togglePlaylistDigit(digit);
      await new Promise((res) => setTimeout(res, 200)); // Small delay for UX
    }
  } catch (err) {
    console.error("Error processing playlist selection:", err);
    showPopup("Invalid playlist format.");
  }
}
// --- GLOBAL DROPDOWNS ---
async function refreshPlaylistDropdown() {
  const selects = document.querySelectorAll(".queue-playlist-select");
  if (!selects.length) return;

  try {
    const res = await fetch("/playlists");
    const playlists = await res.json();

    selects.forEach((select) => {
      const current = select.value;
      const options = document.createDocumentFragment();
      const placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = "Select Playlist";
      options.appendChild(placeholder);

      playlists.forEach((name) => {
        const option = document.createElement("option");
        option.value = name;
        option.textContent = name;
        options.appendChild(option);
      });

      select.replaceChildren(options);
      select.value = current;
    });
  } catch (err) {
    console.error(err);
  }
}
document.addEventListener("DOMContentLoaded", refreshPlaylistDropdown);
// --- SAFE GLOBAL POLING MONITORS ---

function formatPlaybackTime(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "--:--";
  const totalSeconds = Math.max(0, Math.floor(seconds));
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const secs = totalSeconds % 60;
  if (hours > 0) {
    return `${hours}:${String(minutes).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }
  return `${String(minutes).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

let playbackTimeline = null;
const PLAYBACK_TIMELINE_UPDATE_INTERVAL_MS = 1000;
let renderedQueueSignature = null;
let cachedLyricsLines = [];
let cachedStatsState = {};
let cachedStatsHash = null;

function getLyricIndexAtTime(lines, elapsedSeconds) {
  let activeIndex = null;
  if (!Array.isArray(lines)) return activeIndex;

  for (let index = 0; index < lines.length; index += 1) {
    const rawTime = lines[index]?.time;
    const timestamp =
      rawTime === null || rawTime === undefined || rawTime === ""
        ? NaN
        : Number(rawTime);
    if (Number.isFinite(timestamp) && elapsedSeconds >= timestamp) {
      activeIndex = index;
    }
  }
  return activeIndex;
}

function getEstimatedLyricIndex(lines, elapsedSeconds, durationSeconds) {
  if (
    !Array.isArray(lines) ||
    lines.length === 0 ||
    !Number.isFinite(elapsedSeconds) ||
    !Number.isFinite(durationSeconds) ||
    durationSeconds <= 0
  ) {
    return null;
  }

  const progress = Math.min(1, Math.max(0, elapsedSeconds / durationSeconds));
  return Math.min(lines.length - 1, Math.floor(progress * lines.length));
}

function updateNowPlayingTimeline(elapsed, duration, isPlaying) {
  const modalProgress = document.querySelector(".now-playing-modal-progress");
  const modalProgressFill = document.getElementById("nowPlayingModalProgressFill");
  const modalEta = document.getElementById("nowPlayingModalEta");
  const playerBar = document.querySelector(".player-bar");
  const playbackEta = document.getElementById("playbackEta");

  if (!Number.isFinite(elapsed) || !Number.isFinite(duration) || duration <= 0) {
    if (modalProgress) modalProgress.setAttribute("aria-valuenow", "0");
    if (modalProgressFill) modalProgressFill.style.width = "0%";
    if (modalEta) modalEta.textContent = "--:-- / --:-- / --:--";
    if (playerBar) playerBar.style.setProperty("--playback-progress-scale", "0s");
    if (playbackEta) playbackEta.textContent = "--:-- / --:-- / --:--";
    return;
  }

  const safeElapsed = Math.min(duration, Math.max(0, elapsed));
  const remaining = Math.max(0, duration - safeElapsed);
  const progress = Math.min(100, Math.max(0, (safeElapsed / duration) * 100));

  if (modalProgress) modalProgress.setAttribute("aria-valuenow", String(Math.round(progress)));
  if (modalProgressFill) modalProgressFill.style.width = `${progress}%`;
  if (playerBar) {
    const scale = progress / 100;
    playerBar.style.setProperty("--playback-progress-scale", scale.toFixed(4));
  }
  const formattedEta =
    `${formatPlaybackTime(safeElapsed)} / ` +
    `${formatPlaybackTime(remaining)} / ` +
    formatPlaybackTime(duration);

  if (modalEta) modalEta.textContent = formattedEta;
  if (playbackEta) playbackEta.textContent = formattedEta;

  if (playbackTimeline) {
    const modalLyrics = document.getElementById("nowPlayingModalLyrics");
    const liveLyrics = document.getElementById("live-lyrics");
    const lines = Array.isArray(playbackTimeline.lines)
      ? playbackTimeline.lines
      : [];
    const offsetSeconds = Number(playbackTimeline.lyricsOffsetMs || 0) / 1000;
    const lyricIndex = playbackTimeline.hasTimedLyrics
      ? getLyricIndexAtTime(lines, safeElapsed + offsetSeconds)
      : getEstimatedLyricIndex(lines, safeElapsed + offsetSeconds, playbackTimeline.duration);
    if (playbackTimeline.lastRenderedLyricIndex !== lyricIndex) {
      renderModalLyrics(
        modalLyrics,
        lines,
        lyricIndex,
        playbackTimeline.title,
        playbackTimeline.radioUrl,
      );
      playbackTimeline.lastRenderedLyricIndex = lyricIndex;
    }
    if (liveLyrics) {
      const activeLine =
        lyricIndex !== null && lines[lyricIndex]
          ? lines[lyricIndex].text || ""
          : "";
      renderLyricText(liveLyrics, activeLine);
    }
  }

  void isPlaying;
}

function startPlaybackTimelineTicker() {
  if (
    window.playbackTimelineTicker ||
    !playbackTimeline?.isPlaying ||
    document.hidden
  ) {
    return;
  }

  const tick = () => {
    window.playbackTimelineTicker = null;
    if (!playbackTimeline?.isPlaying || document.hidden) return;

    const elapsed =
      playbackTimeline.elapsed +
      Math.max(0, performance.now() - playbackTimeline.updatedAt) / 1000;
    updateNowPlayingTimeline(
      elapsed,
      playbackTimeline.duration,
      playbackTimeline.isPlaying,
    );
    window.playbackTimelineTicker = window.setTimeout(
      tick,
      PLAYBACK_TIMELINE_UPDATE_INTERVAL_MS,
    );
  };

  window.playbackTimelineTicker = window.setTimeout(
    tick,
    PLAYBACK_TIMELINE_UPDATE_INTERVAL_MS,
  );
}

function updatePlayingTitleTicker(
  title,
  titleEl,
  titleTrackEl,
  titleTextEl,
) {
  if (
    !titleEl ||
    !titleTrackEl ||
    !titleTextEl ||
    (titleTextEl.textContent === title &&
      titleEl.dataset.tickerTitle === title)
  ) {
    return;
  }

  titleEl.dataset.tickerTitle = title;
  titleTextEl.textContent = title;
  titleTrackEl.querySelector(".ticker-item[aria-hidden='true']")?.remove();
  titleEl.classList.remove("ticker");

  requestAnimationFrame(() => {
    const shouldTicker = titleTextEl.scrollWidth > titleEl.clientWidth;
    if (shouldTicker) {
      const clone = titleTextEl.cloneNode(true);
      clone.removeAttribute("id");
      clone.setAttribute("aria-hidden", "true");
      titleTrackEl.appendChild(clone);
      const duration = Math.max(9, +(titleTextEl.scrollWidth / 40).toFixed(1));
      titleTrackEl.style.animationDuration = `${duration}s`;
    } else {
      titleTrackEl.style.animationDuration = "";
    }
    titleEl.classList.toggle("ticker", shouldTicker);
  });
}

function refreshPlayingTitleTicker() {
  const titleEl = document.getElementById("playing-title");
  const titleTrackEl = document.getElementById("playing-title-track");
  const titleTextEl = document.getElementById("playing-title-text");
  if (!titleEl || !titleTrackEl || !titleTextEl) return;

  delete titleEl.dataset.tickerTitle;
  updatePlayingTitleTicker(
    titleTextEl.textContent,
    titleEl,
    titleTrackEl,
    titleTextEl,
  );
}

window.addEventListener("resize", refreshPlayingTitleTicker);

async function updateStats() {
  try {
    const statsUrl = new URL("/stats", window.location.origin);
    if (cachedStatsHash) {
      statsUrl.searchParams.set("statshash", cachedStatsHash);
    }
    const res = await fetch(statsUrl);
    if (!res.ok) {
      throw new Error(`Stats request failed with status ${res.status}`);
    }
    const responseData = await res.json();
    const stableStatsFields = [
      "volume",
      "owner",
      "is_radio",
      "radio_playback_error",
      "bose_is_on",
      "bose_power_state",
      "queue",
      "now_playing",
      "is_playing",
      "autoplay_enabled",
      "incogni_mode",
      "show_lyrics",
      "lyrics_source",
      "lyrics_offset_ms",
      "lyrics_offset_online_ms",
      "lyrics_offset_local_ms",
      "lyrics_effort",
    ];
    for (const field of stableStatsFields) {
      if (Object.prototype.hasOwnProperty.call(responseData, field)) {
        cachedStatsState[field] = responseData[field];
      }
    }
    if (typeof responseData.stats_hash === "string") {
      cachedStatsHash = responseData.stats_hash;
    }
    const data = { ...responseData, ...cachedStatsState };
    completeSongRecommendationIfPlaying(data);

    const elapsed = typeof data.playback_elapsed === "number" ? data.playback_elapsed : null;
    currentPlaybackElapsed =
      elapsed !== null && Number.isFinite(elapsed) ? Math.max(0, elapsed) : 0;
    const duration = typeof data.current_duration === "number" ? data.current_duration : null;
    const remaining =
      typeof data.playback_remaining === "number"
        ? data.playback_remaining
        : duration !== null && elapsed !== null
          ? Math.max(0, duration - elapsed)
          : null;
    let lines = cachedLyricsLines;
    if (Array.isArray(data.lyrics)) {
      cachedLyricsLines = data.lyrics;
      lines = cachedLyricsLines;
    }
    playbackTimeline = {
      elapsed: typeof elapsed === "number" ? elapsed : 0,
      duration: typeof duration === "number" ? duration : 0,
      isPlaying: Boolean(data.is_playing),
      updatedAt: performance.now(),
      lyricsOffsetMs:
        typeof data.lyrics_offset_ms === "number" ? data.lyrics_offset_ms : 0,
      lines,
      hasTimedLyrics: lines.some((line) => {
        const rawTime = line?.time;
        return (
          rawTime !== null &&
          rawTime !== undefined &&
          rawTime !== "" &&
          Number.isFinite(Number(rawTime))
        );
      }),
      title:
        data.now_playing?.title ||
        document.getElementById("nowPlayingModalTitleText")?.textContent ||
        "",
      radioUrl:
        data.is_radio || data.owner === "radio"
          ? data.now_playing?.url || ""
          : "",
    };
    updateLyricsActionState(lines, data.now_playing, data.show_lyrics);
    startPlaybackTimelineTicker();
    updateNowPlayingTimeline(
      playbackTimeline.elapsed,
      playbackTimeline.duration,
      playbackTimeline.isPlaying,
    );

    const cpuLoadEl = document.getElementById("cpu-load");
    if (cpuLoadEl) {
      const hasCpuLoad =
        typeof data.cpu === "number" && Number.isFinite(data.cpu);
      const cpuText = hasCpuLoad ? data.cpu + "%" : "🚫️";
      const cpuTitle = hasCpuLoad ? "" : "CPU status unavailable";
      const cpuLabel = hasCpuLoad
        ? `CPU usage: ${data.cpu}%`
        : "CPU status unavailable";
      if (cpuLoadEl.textContent !== cpuText) cpuLoadEl.textContent = cpuText;
      if (cpuLoadEl.title !== cpuTitle) cpuLoadEl.title = cpuTitle;
      if (cpuLoadEl.getAttribute("aria-label") !== cpuLabel) {
        cpuLoadEl.setAttribute("aria-label", cpuLabel);
      }
    }

    const powerButton = document.getElementById("powerButton");
    if (powerButton) {
      const powerState =
        data.bose_power_state || (data.bose_is_on ? "on" : "off");
      const isDisconnected = powerState === "disconnected";
      if (powerButton.dataset.powerState !== powerState) {
        powerButton.dataset.powerState = powerState;
        powerButton.classList.toggle("is-on", powerState === "on");
        powerButton.classList.toggle("is-off", powerState === "off");
        powerButton.classList.toggle("is-disconnected", isDisconnected);
        const powerIcon = `<img src="/icons/power-off-solid-full.svg" alt="Power" width="18" height="18" style="vertical-align: middle; margin-left: 5px; filter: brightness(0) invert(1);" />`;
        powerButton.innerHTML = isDisconnected ? "🚫️" : `POWER ${powerIcon}`;
        powerButton.disabled = isDisconnected;
        powerButton.setAttribute(
          "aria-label",
          isDisconnected
            ? "Bose speaker status unavailable"
            : `Bose speaker power status: ${powerState}`,
        );
      }
    }

    if (!volumeDebounceTimer) {
      document
        .querySelectorAll(".volume-cluster input[type='range']")
        .forEach((volSlider) => {
          if (document.activeElement !== volSlider) {
            const volume = String(data.volume);
            if (volSlider.value !== volume) volSlider.value = volume;
          }
        });
      document
        .querySelectorAll(".volume-cluster .vol-val")
        .forEach((volVal) => {
          const volumeText = data.volume + "%";
          if (volVal.textContent !== volumeText) volVal.textContent = volumeText;
        });
    }

    const titleEl = document.getElementById("playing-title");
    const titleTrackEl = document.getElementById("playing-title-track");
    const titleTextEl = document.getElementById("playing-title-text");
    const thumbEl = document.getElementById("playing-thumb");
    const statusEl = document.getElementById("playing-status");
    const lyricsEl = document.getElementById("live-lyrics");
    const modalThumbEl = document.getElementById("nowPlayingModalThumb");
    const modalTitleEl = document.getElementById("nowPlayingModalTitleText");
    const modalLyricsSourceEl = document.getElementById(
      "nowPlayingModalLyricsSource",
    );
    const modalStatusEl = document.getElementById("nowPlayingModalStatus");
    const modalLyricsEl = document.getElementById("nowPlayingModalLyrics");
    const modalThumbButton = document.getElementById(
      "nowPlayingModalThumbButton",
    );
    const defaultSpeakerThumb = "/icons/speaker.svg";

    if (data.now_playing) {
      const title = data.now_playing.title || "Unknown track";
      const videoKey = data.now_playing.videoId || title;
      const trackChanged =
        currentNowPlayingTrackKey && currentNowPlayingTrackKey !== videoKey;
      const videoPopoverOpen = isNowPlayingVideoOpen();
      if (trackChanged && videoPopoverOpen) {
        resetNowPlayingVideoSource();
      }
      currentNowPlayingTrackKey = videoKey;
      nowPlayingVideoId = data.now_playing.videoId || "";
      nowPlayingVideoUrl = data.now_playing.video_url || "";
      if (
        videoPopoverOpen &&
        trackChanged &&
        nowPlayingVideoId
      ) {
        playNowPlayingVideo();
      }
      if (modalThumbButton) {
        modalThumbButton.disabled =
          !nowPlayingVideoId || nowPlayingVideoLoadingKey === videoKey;
        modalThumbButton.title = nowPlayingVideoUrl
          ? "Play current track video"
          : nowPlayingVideoId
            ? "Load current track video"
            : "Video is not available";
      }
      const thumbnail = data.now_playing.thumbnail || "/icons/music-note.svg";
      const modalThumbnail =
        data.now_playing.thumbnail || "/icons/music-note.svg";
      const playbackStatus =
        data.is_radio || data.owner === "radio"
          ? data.radio_playback_error
            ? "PLAYBACK FAILED"
            : data.is_playing
              ? data.now_playing.station ||
                data.now_playing.name ||
                "LIVE RADIO"
              : "CONNECTING"
          : data.is_playing
            ? "BROADCASTING"
            : "PAUSED";

      if (titleEl && titleTrackEl && titleTextEl) {
        updatePlayingTitleTicker(title, titleEl, titleTrackEl, titleTextEl);
      }

      if (thumbEl) {
        setPlayingThumbnail(thumbnail);
      }
      if (statusEl && statusEl.textContent !== playbackStatus) {
        statusEl.textContent = playbackStatus;
      }
      if (modalThumbEl) {
        setExpandedThumbnail(modalThumbnail);
      }
      if (modalTitleEl && modalTitleEl.textContent !== title) {
        modalTitleEl.textContent = title;
      }
      if (modalLyricsSourceEl) {
        const source = data.lyrics_source;
        const sourceText = source ? `[${source}]` : "";
        if (modalLyricsSourceEl.textContent !== sourceText) {
          modalLyricsSourceEl.textContent = sourceText;
        }
        const sourceIsHidden = !source;
        if (modalLyricsSourceEl.hidden !== sourceIsHidden) {
          modalLyricsSourceEl.hidden = sourceIsHidden;
        }
      }
      if (modalStatusEl && modalStatusEl.textContent !== playbackStatus) {
        modalStatusEl.textContent = playbackStatus;
      }
    } else {
      nowPlayingVideoUrl = "";
      nowPlayingVideoId = "";
      currentNowPlayingTrackKey = "";
      closeNowPlayingVideo();
      if (modalThumbButton) modalThumbButton.disabled = true;
      if (titleTextEl && titleTextEl.textContent !== "Ready to stream") {
        titleTextEl.textContent = "Ready to stream";
      }
      if (titleTrackEl) {
        const existingClone = titleTrackEl.querySelector(
          ".ticker-item[aria-hidden='true']",
        );
        if (existingClone) existingClone.remove();
        if (titleTrackEl.style.animationDuration) {
          titleTrackEl.style.animationDuration = "";
        }
      }
      if (titleEl) {
        delete titleEl.dataset.tickerTitle;
        titleEl.classList.remove("ticker");
      }
      if (thumbEl) setPlayingThumbnail(defaultSpeakerThumb);
      if (statusEl && statusEl.textContent !== "IDLE") {
        statusEl.textContent = "IDLE";
      }
      if (lyricsEl) {
        if (lyricsEl.textContent) lyricsEl.textContent = "";
        lyricsEl.classList.remove("lyrics-translated");
        const playerBar = lyricsEl.closest(".player-bar");
        if (playerBar) {
          playerBar.classList.remove("has-translated-lyrics", "lyrics-translated");
        }
      }

      if (modalThumbEl) {
        setExpandedThumbnail("/icons/speaker.svg");
      }
      if (modalTitleEl && modalTitleEl.textContent !== "Ready to stream") {
        modalTitleEl.textContent = "Ready to stream";
      }
      if (modalLyricsSourceEl) {
        if (modalLyricsSourceEl.textContent) {
          modalLyricsSourceEl.textContent = "";
        }
        if (!modalLyricsSourceEl.hidden) modalLyricsSourceEl.hidden = true;
      }
      if (modalStatusEl && modalStatusEl.textContent !== "IDLE") {
        modalStatusEl.textContent = "IDLE";
      }
      renderModalLyrics(modalLyricsEl, [], null, "");
    }

    const qList = document.getElementById("queueList");
    if (
      qList &&
      !queueItemBeingDragged &&
      !activeQueueGesture &&
      !queueMutationInProgress
    ) {
      const queue = Array.isArray(data.queue) ? data.queue : [];
      const queueSignature = JSON.stringify(
        queue.map((song) => [song.title, song.thumbnail, song._precache_status]),
      );
      if (queue.length === 0 && queueSignature !== renderedQueueSignature) {
        qList.textContent = "No songs queued";
      } else if (queueSignature !== renderedQueueSignature) {
        qList.replaceChildren(
          ...queue.map((song, index) => {
            const wrapper = document.createElement("div");
            wrapper.className = "queue-item-wrapper";
            wrapper.dataset.queueIndex = index;
            wrapper.addEventListener("pointerdown", startQueueGesture);

            const playNextBackground = document.createElement("div");
            playNextBackground.className =
              "queue-swipe-bg queue-swipe-bg-play-next";
            const playNextIcon = document.createElement("img");
            playNextIcon.src = "/icons/forward-fast-solid-full.svg";
            playNextIcon.alt = "";
            const playNextLabel = document.createElement("span");
            playNextLabel.textContent = "Play next";
            playNextBackground.append(playNextIcon, playNextLabel);

            const deleteBackground = document.createElement("div");
            deleteBackground.className = "queue-swipe-bg queue-swipe-bg-delete";
            const deleteIcon = document.createElement("img");
            deleteIcon.src = "/icons/delete.svg";
            deleteIcon.alt = "";
            const deleteLabel = document.createElement("span");
            deleteLabel.textContent = "Remove";
            deleteBackground.append(deleteIcon, deleteLabel);

            const item = document.createElement("div");
            item.className = "queue-item";

            const dragHandle = document.createElement("button");
            dragHandle.type = "button";
            dragHandle.className = "queue-item-drag-handle";
            dragHandle.textContent = "=";
            dragHandle.title = "Drag to reorder; use arrow keys to move";
            dragHandle.setAttribute(
              "aria-label",
              `Reorder ${song.title || "song"}`,
            );
            dragHandle.addEventListener("keydown", keyboardReorderQueue);

            const thumbnail = document.createElement("img");
            setThumbnailWithFallback(thumbnail, song.thumbnail);
            thumbnail.alt = "Thumbnail";

            const title = document.createElement("p");
            title.textContent = song.title || "Unknown track";

            if (song._precache_status === "ready") {
              const readyIcon = document.createElement("img");
              readyIcon.src = "/icons/checkmark.svg";
              readyIcon.alt = "Ready";
              readyIcon.title = "Downloaded and ready";
              readyIcon.className = "queue-precache-status queue-precache-ready";
              title.append(document.createTextNode(" "), readyIcon);
            } else if (song._precache_status === "error") {
              const errorIcon = document.createElement("span");
              errorIcon.textContent = "🚫";
              errorIcon.title = "Could not resolve or download";
              errorIcon.className = "queue-precache-status queue-precache-error";
              title.append(document.createTextNode(" "), errorIcon);
            } else if (song._precache_status === "downloading") {
              const spinner = document.createElement("img");
              spinner.src = "/icons/spinner.svg";
              spinner.alt = "Downloading";
              spinner.title = "Downloading";
              spinner.className = "queue-precache-status queue-precache-downloading";
              title.append(document.createTextNode(" "), spinner);
            }

            const removeButton = document.createElement("button");
            removeButton.type = "button";
            removeButton.className = "queue-item-delete";
            removeButton.setAttribute(
              "aria-label",
              `Remove ${song.title || "song"} from queue`,
            );
            removeButton.textContent = "✕";
            removeButton.addEventListener("pointerdown", (event) =>
              event.stopPropagation(),
            );
            removeButton.addEventListener("click", () =>
              removeFromQueue(index),
            );

            item.append(dragHandle, thumbnail, title, removeButton);
            wrapper.append(playNextBackground, deleteBackground, item);
            return wrapper;
          }),
        );
      }
      renderedQueueSignature = queueSignature;
    }

    const lyricsToggle = document.getElementById("lyricsToggle");
    if (lyricsToggle && lyricsToggle.checked !== data.show_lyrics) {
      lyricsToggle.checked = data.show_lyrics;
    }

    const lyricsOffsetOnlineInput = document.getElementById(
      "lyricsOffsetOnlineMs",
    );
    if (
      lyricsOffsetOnlineInput &&
      document.activeElement !== lyricsOffsetOnlineInput
    ) {
      lyricsOffsetOnlineInput.value = data.lyrics_offset_online_ms;
    }

    const lyricsOffsetLocalInput = document.getElementById(
      "lyricsOffsetLocalMs",
    );
    if (
      lyricsOffsetLocalInput &&
      document.activeElement !== lyricsOffsetLocalInput
    ) {
      lyricsOffsetLocalInput.value = data.lyrics_offset_local_ms;
    }

    const lyricsEffortInput = document.getElementById("lyricsEffort");
    if (lyricsEffortInput && document.activeElement !== lyricsEffortInput) {
      lyricsEffortInput.value = String(
        LYRICS_EFFORTS.indexOf(data.lyrics_effort) + 1,
      );
      updateLyricsEffortLabel(lyricsEffortInput.value);
    }

    const autoplayToggle = document.getElementById("autoplayToggle");
    if (autoplayToggle) autoplayToggle.checked = data.autoplay_enabled;

    window.incogniMode = data.incogni_mode;
    const incogniToggle = document.getElementById("incogniToggle");
    if (incogniToggle) incogniToggle.checked = data.incogni_mode;
  } catch (e) {
    console.error("Poller encountered an error fetching stats:", e);
    const cpuLoadEl = document.getElementById("cpu-load");
    if (cpuLoadEl) {
      cpuLoadEl.textContent = "🚫️";
      cpuLoadEl.title = "CPU status unavailable";
      cpuLoadEl.setAttribute("aria-label", "CPU status unavailable");
    }
  }
}

// --- FOCUS-AWARE POLLING MANAGER ---
let statsTimeout = null;
let statsPollingActive = false;
let statsPollInProgress = false;
const STATS_POLL_INTERVAL_MS = 2000;

function scheduleStatsPolling(delay = 0) {
  if (
    !statsPollingActive ||
    statsTimeout !== null ||
    statsPollInProgress
  ) {
    return;
  }

  statsTimeout = window.setTimeout(async () => {
    statsTimeout = null;
    statsPollInProgress = true;
    try {
      await updateStats();
    } finally {
      statsPollInProgress = false;
      scheduleStatsPolling(STATS_POLL_INTERVAL_MS);
    }
  }, delay);
}

function startStatsPolling() {
  if (!statsPollingActive) {
    statsPollingActive = true;
    scheduleStatsPolling();
  }
}

function stopStatsPolling() {
  statsPollingActive = false;
  if (statsTimeout !== null) {
    window.clearTimeout(statsTimeout);
    statsTimeout = null;
  }
}

// Automatically pause polling when tab is hidden or window loses focus
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    stopStatsPolling();
    stopSystemMonitorClock();
  } else {
    startStatsPolling();
    startSystemMonitorClock();
  }
});

window.addEventListener("blur", () => {
  stopStatsPolling();
  stopSystemMonitorClock();
});

window.addEventListener("focus", () => {
  if (!document.hidden) {
    startStatsPolling();
    startSystemMonitorClock();
  }
});

// Start loop only if tab is initially active
if (!document.hidden) {
  startStatsPolling();
}

// --- URL PARAMETER ACTIONS ---
function detectDeviceEnvironment() {
  const ua = navigator.userAgent || "";
  const appVersion = navigator.appVersion || "";
  const platform = navigator.platform || "";
  const combinedDeviceInfo = `${ua} ${appVersion} ${platform}`;

  const hasFinePointer = window.matchMedia?.("(pointer: fine)").matches ?? false;
  const hasHoverSupport = window.matchMedia?.("(hover: hover)").matches ?? false;
  const isTouchDevice = (navigator.maxTouchPoints || 0) > 0;
  const isAndroid = /Android/i.test(ua);
  const isTclTv = /(TCL TV|TCL Google TV|TCLSmartTV)/i.test(ua);
  const isGenericAndroidTv =
    /(Android TV|GoogleTV|SmartTV|BRAVIA|MiTV|SHIELD Android TV)/i.test(ua);
  const isSmartTv = /(?:SMART[\s-]?TV|Smart TV|Thano\/|Tizen|Web0S|AFT[A-Z]*|BRAVIA)/i.test(combinedDeviceInfo);

  if (isAndroid && isTclTv) {
    return { device: "TV", brand: "TCL", os: "Android/Google TV" };
  }
  if (isAndroid && isGenericAndroidTv) {
    return { device: "TV", brand: "Generic/Other", os: "Android TV" };
  }
  if (isSmartTv) {
    const brand = /Thano\/|SMART-TV/i.test(combinedDeviceInfo)
      ? "Thano/Generic Smart TV"
      : "Generic/Other";
    return { device: "TV", brand, os: "Smart TV" };
  }
  if (!hasFinePointer && !hasHoverSupport && !isTouchDevice) {
    return { device: "TV", brand: "Unknown", os: "TV Environment" };
  }
  return { device: "Laptop/Desktop", brand: "Generic", os: "Desktop OS" };
}

(function handleUrlParams() {
  const params = new URLSearchParams(window.location.search);
  const isEnabledParam = (...names) =>
    names.some((name) =>
      params.has(name) &&
      ["", "1", "true", "on"].includes(params.get(name))
    );
  const diagnostic = detectDeviceEnvironment();
  const tvParamEnabled = isEnabledParam("tv");
  const tvMinimalParamEnabled = isEnabledParam("tvm");
  const tvModeEnabled =
    tvParamEnabled || tvMinimalParamEnabled || diagnostic.device === "TV";
  const playbackStartingEnabled = !tvMinimalParamEnabled;

  if (diagnostic.device === "TV") {
    document.documentElement.classList.add("is-tv-layout");
  }
  if (tvModeEnabled) {
    document.documentElement.classList.add("is-tv-layout");
  }

  // 1. Turning on lyrics: ?lyrics or ?lyrics=1 / ?lyrics=true
  if (isEnabledParam("lyrics") || tvModeEnabled) {
    fetch("/stats")
      .then((res) => res.json())
      .then((data) => {
        if (!data.show_lyrics) {
          toggleLyrics();
        }
      })
      .catch((err) => console.error("Failed to check lyrics state for URL param:", err));
  }

  // 2. Opening now playing modal: ?openModal or ?nowPlaying / ?openModal=1
  if (isEnabledParam("openModal", "nowPlaying") || tvModeEnabled) {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", () => openNowPlaying());
    } else {
      openNowPlaying();
    }
  }

  // 3. Turning on auto-play after a delay of 5 seconds: ?autoplayOn or ?autoplay
  if (
    (isEnabledParam("autoplayOn", "autoplay") || tvModeEnabled) &&
    playbackStartingEnabled
  ) {
    setTimeout(() => {
      fetch("/stats")
        .then((res) => res.json())
        .then((data) => {
          if (!data.autoplay_enabled) {
            toggleAutoplay();
          }
        })
        .catch((err) => console.error("Failed to check autoplay state for URL param:", err));
    }, 5000);
  }

  // 4. Turning on device playback: ?playOnDevice or ?playStream
  if (
    (isEnabledParam("playOnDevice", "playStream") || tvModeEnabled) &&
    playbackStartingEnabled
  ) {
    const triggerDevicePlay = () => {
      if (!deviceAudio || deviceAudio.paused) {
        toggleDevicePlayback();
      }
    };

    // Try playing immediately
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", triggerDevicePlay);
    } else {
      triggerDevicePlay();
    }

    // If autoplay was blocked by the browser policy, attach a one-time gesture listener
    const unlockOnFirstInteraction = () => {
      if (!deviceAudio || deviceAudio.paused) {
        toggleDevicePlayback();
      }
      window.removeEventListener("pointerdown", unlockOnFirstInteraction);
      window.removeEventListener("keydown", unlockOnFirstInteraction);
    };

    window.addEventListener("pointerdown", unlockOnFirstInteraction, { once: true });
    window.addEventListener("keydown", unlockOnFirstInteraction, { once: true });
  }
})();

