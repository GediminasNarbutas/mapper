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
const tools = document.getElementById("solve-tools");
const viewport = document.getElementById("solve-viewport");
const zoomButton = document.getElementById("btn-zoom");
const moveButton = document.getElementById("btn-move");
const typeField = document.getElementById("solve-type");
const typeControls = [
  typeField,
  document.getElementById("btn-type-send"),
  document.getElementById("btn-type-enter"),
  document.getElementById("btn-type-backspace"),
];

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
    setToolsEnabled(true);
    // On a phone the whole remote screen is too small to use, so start at 1:1 on the middle of
    // the browser window. "Fit" shows everything.
    if (window.matchMedia(COMPACT_QUERY).matches) setZoom(true);
    message.textContent = "Connected. Solve the challenge, then press Done.";
  });
  rfb.addEventListener("disconnect", () => {
    screen.dataset.state = "disconnected";
    setToolsEnabled(false);
    if (!doneButton.disabled) message.textContent = "Display connection closed.";
  });
}

// ---- phone helpers: zoom, move, typing -------------------------------------------------------
// The remote browser window is fixed (scraping rule 5: never resize it). On a phone the whole
// remote screen shrinks to ~25%, so "Zoom in" only makes OUR box 1600px wide: noVNC rescales the
// picture into it, which is 1:1 with the remote screen. Nothing is sent to the remote side.

// Where the remote browser window sits on the remote screen: browser.WINDOW_ARGS puts a
// 1440x960 window at 0,0 on the 1600x1000 Xvfb screen (display.SCREEN). Zooming in scrolls to
// the middle of that window, where the challenge usually is.
const WINDOW_CENTER_X = 720;
const WINDOW_CENTER_Y = 480;
// Must be the same query as the "compact" block in app.css. (device.js has it too, but this page
// also works without a password, and only captcha.js is served that way.)
const COMPACT_QUERY = "(max-width: 900px), (max-height: 500px)";

function setToolsEnabled(on) {
  zoomButton.disabled = !on;
  for (const control of typeControls) control.disabled = !on;
  if (!on) setZoom(false);
}

function setMoving(on) {
  moveButton.setAttribute("aria-pressed", String(on));
  viewport.classList.toggle("moving", on); // CSS: the screen ignores touches, so they scroll
}

function setZoom(on) {
  screen.classList.toggle("zoomed", on);
  zoomButton.setAttribute("aria-pressed", String(on));
  zoomButton.textContent = on ? "Fit" : "Zoom in";
  moveButton.disabled = !on || zoomButton.disabled;
  if (!on) setMoving(false);
  if (on) {
    // 1 CSS pixel = 1 remote pixel now, so remote coordinates are scroll coordinates.
    viewport.scrollLeft = WINDOW_CENTER_X - viewport.clientWidth / 2;
    viewport.scrollTop = WINDOW_CENTER_Y - viewport.clientHeight / 2;
  }
}

zoomButton.addEventListener("click", () => setZoom(!screen.classList.contains("zoomed")));
moveButton.addEventListener("click", () =>
  setMoving(moveButton.getAttribute("aria-pressed") !== "true")
);

// X11 key symbols: Latin-1 characters are their own code; every other Unicode character is
// 0x01000000 + code point. Enter and Backspace have their own symbols.
const KEYSYM_RETURN = 0xff0d;
const KEYSYM_BACKSPACE = 0xff08;
function keysymOf(character) {
  const code = character.codePointAt(0);
  return code < 0x100 ? code : 0x01000000 + code;
}

// The text goes straight to the remote browser through the open display connection. It is never
// sent to our server, never logged, and the field is emptied right after.
function sendTyped() {
  if (!rfb) return;
  for (const character of typeField.value) {
    // A one-line field never holds a newline; control characters are skipped.
    if (character >= " ") rfb.sendKey(keysymOf(character), null);
  }
  typeField.value = "";
}

document.getElementById("btn-type-send").addEventListener("click", sendTyped);
typeField.addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    sendTyped();
  }
});
document.getElementById("btn-type-enter").addEventListener("click", () => {
  if (rfb) rfb.sendKey(KEYSYM_RETURN, "Enter");
});
document.getElementById("btn-type-backspace").addEventListener("click", () => {
  if (rfb) rfb.sendKey(KEYSYM_BACKSPACE, "Backspace");
});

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
    tools.hidden = false;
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
