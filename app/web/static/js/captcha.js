// CAPTCHA solve page. Shows the headed browser of the blocked site through noVNC (in the
// container) or tells you to use the host window (local dev). Done / Cancel resolve the solve.
// All text comes from our own API and is set with textContent.
const site = decodeURIComponent(location.pathname.split("/").pop());
const siteLabel = document.getElementById("solve-site");
const countdown = document.getElementById("solve-countdown");
const message = document.getElementById("solve-message");
const help = document.getElementById("solve-help");
const screen = document.getElementById("solve-screen");
const doneButton = document.getElementById("btn-done");
const cancelButton = document.getElementById("btn-cancel-solve");

// Secret link token from the URL fragment (#t=...). Fragments are never sent to the server, so
// the token stays out of access logs; we send it ourselves as a header. Without it (desktop,
// logged in) the browser's Basic credentials authorize the calls instead.
const linkToken = new URLSearchParams(location.hash.slice(1)).get("t") || "";

let secondsLeft = 0;
let rfb = null;

siteLabel.textContent = site;

async function api(path, method = "GET") {
  const headers = linkToken ? { "X-Solve-Token": linkToken } : {};
  return fetch(path, { method, headers, credentials: "same-origin" });
}

async function findPending() {
  const response = await api("/api/captcha/" + encodeURIComponent(site));
  // 404: no solve waiting; 401: the link token died with its solve. Both mean "ended".
  if (response.status === 404 || response.status === 401) return null;
  if (!response.ok) throw new Error("Request failed (" + response.status + ")");
  return await response.json();
}

function showCountdown() {
  const m = Math.floor(secondsLeft / 60);
  const s = String(secondsLeft % 60).padStart(2, "0");
  countdown.textContent = "Time left: " + m + ":" + s;
}

function finished(text) {
  message.textContent = text;
  doneButton.disabled = true;
  cancelButton.disabled = true;
  if (rfb) rfb.disconnect();
}

async function connectVnc() {
  const tokenResponse = await api("/api/captcha/" + encodeURIComponent(site) + "/token", "POST");
  if (!tokenResponse.ok) throw new Error("Could not get a viewer token (" + tokenResponse.status + ")");
  const { token, vnc_password: vncPassword } = await tokenResponse.json();
  // Loaded only when needed: noVNC is not used in local mode.
  const { default: RFB } = await import("/static/vendor/novnc-1.7.0/core/rfb.js");
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const url = scheme + "://" + location.host + "/captcha/ws/" + encodeURIComponent(site);
  // The one-time token travels as a WebSocket subprotocol, not in the URL. The per-solve VNC
  // password stays in memory: it is given to noVNC for x11vnc's login and shown nowhere.
  rfb = new RFB(screen, url, {
    wsProtocols: ["mapper." + token],
    credentials: { password: vncPassword },
  });
  rfb.scaleViewport = true;
  rfb.addEventListener("connect", () => {
    screen.dataset.state = "connected";
    message.textContent = "Connected. Solve the challenge, then press Done.";
  });
  rfb.addEventListener("disconnect", () => {
    screen.dataset.state = "disconnected";
    if (!doneButton.disabled) message.textContent = "Display connection closed.";
  });
}

async function resolve(action) {
  doneButton.disabled = true;
  cancelButton.disabled = true;
  const response = await api("/api/captcha/" + encodeURIComponent(site) + "/" + action, "POST");
  if (response.ok) {
    finished(action === "done" ? "Thanks, the scrape continues." : "Cancelled, the site is skipped.");
  } else {
    finished("Nothing to resolve (" + response.status + "): the solve may have timed out.");
  }
}

doneButton.addEventListener("click", () => resolve("done"));
cancelButton.addEventListener("click", () => resolve("cancel"));

async function start() {
  const solve = await findPending();
  if (solve === null) {
    finished("This CAPTCHA is no longer waiting (it may have been solved or timed out).");
    return;
  }
  secondsLeft = solve.seconds_left;
  showCountdown();
  doneButton.disabled = false;
  cancelButton.disabled = false;
  if (solve.mode === "vnc") {
    screen.hidden = false;
    message.textContent = "Connecting to the browser display...";
    await connectVnc();
  } else {
    help.hidden = false;
    help.textContent =
      "A browser window opened on the host. Solve the challenge there, then press Done.";
  }
  // One tick per second; every 5 s ask the server whether the solve is still pending.
  let ticks = 0;
  const timer = setInterval(async () => {
    secondsLeft = Math.max(0, secondsLeft - 1);
    showCountdown();
    if (++ticks % 5 !== 0 || doneButton.disabled) return;
    try {
      if ((await findPending()) === null) {
        clearInterval(timer);
        finished("The solve has ended.");
      }
    } catch (e) {
      // transient; try again on the next tick
    }
  }, 1000);
}

start().catch((e) => {
  message.textContent = "Error: " + e.message;
});
