// Address of your FastAPI backend (change this when you deploy)
const API_URL = ["localhost", "127.0.0.1"].includes(window.location.hostname)
    ? "http://127.0.0.1:8000"
    : "https://sharekart-api.onrender.com";


/* =========================
   1. HELPERS
========================= */

// Draw Lucide icons (safe even if the icon library failed to load)
function renderIcons() {
    if (window.lucide) {
        lucide.createIcons();
    }
}

// Escape text before putting it inside HTML (prevents injected code)
function escapeHtml(text) {
    return String(text).replace(/[&<>"']/g, function (char) {
        return {
            "&": "&amp;",
            "<": "&lt;",
            ">": "&gt;",
            '"': "&quot;",
            "'": "&#39;"
        }[char];
    });
}

function showMessage(element, text, type) {
    element.textContent = text;
    element.className = "form-message" + (type ? " " + type : "");
}

renderIcons();
/* =========================
   1b. SHARED UX HELPERS
   Toasts, the "server waking up" notice, busy buttons,
   confirm wording, retry blocks and small form helpers.
   Every page uses these so feedback feels the same everywhere.
========================= */

// A toast is a small message that floats above the page (and above
// the mobile bottom bar), then disappears by itself. Unlike the old
// notice line at the top of a page, you see it wherever you scrolled.
let sessionExpiring = false;   // set once; suppresses follow-on error toasts
function toast(text, type) {
    if (!text) { return; }
    // After a 401 the redirect + login flash already explain it;
    // caller error toasts on top are just noise.
    if (sessionExpiring && type === "error") { return; }
    let box = document.getElementById("toastBox");
    if (!box) {
        box = document.createElement("div");
        box.id = "toastBox";
        box.className = "toast-box";
        document.body.appendChild(box);
    }
    const item = document.createElement("div");
    item.className = "toast " + (type || "");
    // Errors interrupt screen readers; successes are polite.
    item.setAttribute("role", type === "error" ? "alert" : "status");
    const label = document.createElement("span");
    label.textContent = text;
    const close = document.createElement("button");
    close.type = "button";
    close.className = "toast-close";
    close.setAttribute("aria-label", "Dismiss message");
    close.textContent = "\u00D7";
    close.addEventListener("click", function () { item.remove(); });
    item.append(label, close);
    box.appendChild(item);
    // Keep at most 3 toasts so they never cover the screen.
    while (box.children.length > 3) { box.firstChild.remove(); }
    setTimeout(function () { item.remove(); }, type === "error" ? 7000 : 4500);
}

// The free backend sleeps after ~15 idle minutes and needs up to a
// minute to wake. If any request is still running after 3 seconds,
// show one shared banner until the last slow request finishes.
// A counter (not a boolean) stops overlapping calls from hiding it
// early or stacking copies of it.
let slowRequests = 0;
function slowRequestStarted() {
    slowRequests += 1;
    if (slowRequests > 1) { return; }
    let banner = document.getElementById("wakingBanner");
    if (!banner) {
        banner = document.createElement("div");
        banner.id = "wakingBanner";
        banner.className = "waking-banner";
        banner.setAttribute("role", "status");
        banner.innerHTML = '<span class="spinner" aria-hidden="true"></span>' +
            '<span>Server is waking up\u2026 this can take up to a minute on first load. Hang tight.</span>';
        document.body.appendChild(banner);
    }
    banner.hidden = false;
}
function slowRequestFinished() {
    slowRequests = Math.max(0, slowRequests - 1);
    if (slowRequests === 0) {
        const banner = document.getElementById("wakingBanner");
        if (banner) { banner.hidden = true; }
    }
}

// Put a button into its busy state (disabled + spinner + label) and
// return a function that restores it. Prevents double-submits and
// always restores, including after errors, when used with finally.
function setBusy(button, label) {
    if (!button) { return function () {}; }
    if (button.dataset.busy) { return function () {}; }  // already busy: keep original label/state
    button.dataset.busy = "1";
    const original = button.innerHTML;
    const wasDisabled = button.disabled;
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    button.innerHTML = '<span class="spinner" aria-hidden="true"></span>' +
        escapeHtml(label || "Working\u2026");
    let restored = false;
    return function () {
        if (restored) { return; }
        restored = true;
        delete button.dataset.busy;
        button.disabled = wasDisabled;
        button.removeAttribute("aria-busy");
        button.innerHTML = original;
        renderIcons();
    };
}

// Optimistic UI: apply the expected result immediately, then ask
// the server. If the server says no (or is unreachable), roll the
// UI back to exactly how it was and rethrow so the caller can show
// the error. No optimistic state ever survives a failed request.
// `apply`/`rollback` are plain callbacks, so this is unit-checkable
// without a browser.
async function optimisticUpdate(apply, send, rollback) {
    apply();
    try {
        return await send();
    } catch (error) {
        rollback();
        throw error;
    }
}

// The status a borrow request will have if `action` succeeds.
// Mirrors the backend TRANSITIONS table (giveaway handover ends
// at "completed", not "active").
function predictedStatus(action, terms) {
    return {
        approve: "approved",
        decline: "declined",
        cancel: "cancelled",
        handover: terms === "giveaway" ? "completed" : "active",
        "return": "returned",
        mark_returned: "return_pending",
        confirm_return: "returned",
        // Extension actions keep the loan active.
        request_extension: "active",
        approve_extension: "active",
        decline_extension: "active",
        cancel_extension: "active"
    }[action];
}

// Confirm before actions that cannot be undone from the UI, saying
// plainly what will happen. Returns true when the user agrees.
function confirmAction(action, terms) {
    const wording = {
        decline: "Decline this request? The other person will see it as declined, and the item stays available for others.",
        cancel: "Cancel your request? The owner will see it as cancelled. You can request again later if the item is still available.",
        "return": "Mark this item as returned? Tracking will close and the item becomes available again.",
        mark_returned: "Mark this item as returned? The owner will be asked to confirm they received it.",
        confirm_return: "Confirm you received this item back? Tracking will close and the item becomes available again.",
        decline_extension: "Decline this extension request? The current due date stays.",
        handover: terms === "giveaway"
            ? "Mark this item as given away? This completes the giveaway and cannot be undone here."
            : "Mark this item as handed over? The due-date countdown starts now."
    };
    return !wording[action] || window.confirm(wording[action]);
}

// A load-failure block with a working Retry button, instead of a
// dead-end error line. `retry` is called when the button is pressed.
function showLoadError(container, message, retry) {
    container.innerHTML =
        '<div class="load-error" role="alert">' +
            '<p><strong>Could not load this.</strong></p>' +
            '<p class="note">' + escapeHtml(message || "Something went wrong.") + '</p>' +
            '<button type="button" class="mini-btn primary retry-btn">Retry</button>' +
        '</div>';
    const button = container.querySelector(".retry-btn");
    button.addEventListener("click", async function () {
        const restore = setBusy(button, "Retrying\u2026");
        try { await retry(); } finally { restore(); }
    });
}

// Mark a field invalid, show the message, and move focus to it so
// keyboard and screen-reader users land on the problem.
function markInvalid(input, messageEl, text) {
    if (messageEl) { showMessage(messageEl, text, "error"); }
    if (input) {
        input.setAttribute("aria-invalid", "true");
        input.addEventListener("input", function clear() {
            input.removeAttribute("aria-invalid");
            input.removeEventListener("input", clear);
        });
        input.focus();
    }
}

// "123 / 2000" under a textarea that has a maxlength.
function attachCounter(textarea) {
    if (!textarea || !textarea.maxLength || textarea.dataset.counted) { return; }
    textarea.dataset.counted = "1";
    const note = document.createElement("p");
    note.className = "note char-count";
    textarea.insertAdjacentElement("afterend", note);
    const update = function () {
        note.textContent = textarea.value.length + " / " + textarea.maxLength;
    };
    textarea.addEventListener("input", update);
    update();
}

// Session expired: remember why, so the login page can explain
// instead of silently dumping the user there.
function sessionExpired() {
    if (sessionExpiring) { return; }
    sessionExpiring = true;
    clearSignedIn();
    try {
        sessionStorage.setItem("flashMessage",
            "Your session expired. Please sign in again to continue.");
        // Come back to this page (chat, profile, #post) after login
        // instead of always landing on the home feed.
        sessionStorage.setItem("returnTo",
            (window.location.pathname.split("/").pop() || "index.html")
            + window.location.hash);
    } catch (error) { /* private mode: the redirect still works */ }
    window.location.href = "login.html";
}

// Where to land after a successful sign-in: the page the session
// expired on, if it is one of ours, else the home feed.
function postLoginTarget() {
    try {
        const target = sessionStorage.getItem("returnTo");
        sessionStorage.removeItem("returnTo");
        if (target && /^[a-z]+\.html(#.*)?$/.test(target)
                && target.indexOf("login.html") !== 0
                && target.indexOf("register.html") !== 0) {
            return target;
        }
    } catch (error) { /* ignore */ }
    return "index.html";
}

// True once the user starts a sign-in attempt (form submit or Google
// credential); the login page's "already signed in" probe must not
// redirect as the previous user while a switch is in flight.
let authAttemptStarted = false;

// Hybrid session: the httpOnly cookie is preferred, but the
// frontend and API are different *sites* (onrender.com is a public
// suffix), so the cookie is third-party and Safari/iOS blocks it.
// When the cookie does not stick, fall back to the Bearer token the
// login response already returns, kept in localStorage and sent as
// an Authorization header. Token presence == fallback mode; cookie
// mode stores no token. (Proper fix: a custom domain so frontend
// and API are same-site subdomains -- see README "Sessions".)
let fallbackTokenMemory = null;
function fallbackToken() {
    try {
        return localStorage.getItem("sharekart_token") || fallbackTokenMemory;
    } catch (error) { return fallbackTokenMemory; }
}
function storeFallbackToken(token) {
    fallbackTokenMemory = token;
    try { localStorage.setItem("sharekart_token", token); }
    catch (error) { /* memory copy: works until reload */ }
}
function clearFallbackToken() {
    fallbackTokenMemory = null;
    try { localStorage.removeItem("sharekart_token"); }
    catch (error) { /* ignore */ }
}
// Authorization header for fetch options, only in fallback mode.
function authHeaders() {
    const token = fallbackToken();
    return token ? { "Authorization": "Bearer " + token } : {};
}

// After login/register/Google: probe /me with the cookie only. If
// the browser kept it, cookie mode (any stale fallback token is
// dropped). If not, store the returned token and confirm it works
// as Bearer. Sign-in simply succeeds either way; the user is never
// told to change browser settings. Returns true when signed in.
async function establishSession(token, messageEl) {
    try {
        const response = await fetchWithTimeout(API_URL + "/me", {
            credentials: "include"
        });
        if (response.ok) {
            clearFallbackToken();
            return true;
        }
    } catch (error) { /* try the token fallback below */ }
    if (token) {
        storeFallbackToken(token);
        try {
            const response = await fetchWithTimeout(API_URL + "/me", {
                credentials: "include",
                headers: authHeaders()
            });
            if (response.ok) {
                console.info("ShareKart: session cookie blocked; " +
                    "using Bearer-token fallback for this browser.");
                return true;
            }
        } catch (error) { /* fall through to the message below */ }
        clearFallbackToken();
    }
    const text = "Sign-in could not be completed. Please try again.";
    if (messageEl) { showMessage(messageEl, text, "error"); }
    else { toast(text, "error"); }
    return false;
}

// "Already signed in?" probe for the login/register pages. Uses the
// fallback token when present; an expired token is cleared and the
// cookie gets its own chance. Resolves true when signed in.
async function probeSession() {
    const hadToken = Boolean(fallbackToken());
    // No signed-in flag and no fallback token: this browser has no
    // session to resume, so do not spend a database round-trip (and
    // queue behind the wake-up) finding that out. The only case
    // this gives up is a live cookie whose local flag was cleared;
    // that user simply signs in manually.
    if (!hadToken && !isSignedIn()) { return false; }
    await wakeServer();
    try {
        const response = await fetchWithTimeout(API_URL + "/me", {
            credentials: "include",
            headers: authHeaders()
        });
        if (response.ok) { return true; }
        if (response.status === 401 && hadToken) {
            clearFallbackToken();
            clearSignedIn();
            const retry = await fetchWithTimeout(API_URL + "/me", {
                credentials: "include"
            });
            return retry.ok;
        }
    } catch (error) { /* stay on the form */ }
    return false;
}


/* =========================
   1d. PROFILE PICTURES
   A photo (uploaded data URL, or Google https URL) fills the
   same circle the initials used to. Every avatar in the app
   goes through avatarHtml()/setAvatarElement() so the fallback
   can never be forgotten on one page.
========================= */

// "AS" from "Aswanth S" (first letters of the first two words)
function initialsOf(name) {
    return String(name || "?")
        .split(" ")
        .map(function (part) { return part.charAt(0); })
        .join("")
        .slice(0, 2)
        .toUpperCase() || "?";
}

// Only ever render avatar values the server could legitimately have
// stored: an uploaded image data URL, or an https URL (Google). Any
// other value (javascript:, http:, garbage) falls back to initials,
// so a bad value can never become an injected src.
function safeAvatarSrc(avatar) {
    if (typeof avatar !== "string") { return null; }
    if (/^data:image\/(jpeg|png|webp);base64,[A-Za-z0-9+/=]+$/.test(avatar)) {
        return avatar;
    }
    if (/^https:\/\//.test(avatar)) { return avatar; }
    return null;
}

// Avatar circle markup: photo when there is one, initials otherwise.
// `classes` carries the size variant ("avatar", "avatar avatar-lg",
// "c-logo c-logo-lg avatar-round", ...).
function avatarHtml(name, avatar, classes) {
    const src = safeAvatarSrc(avatar);
    const cls = classes || "avatar";
    if (src) {
        return '<span class="' + cls + '">' +
            '<img src="' + escapeHtml(src) + '" alt="' +
            escapeHtml(name) + '\'s profile picture" loading="lazy" ' +
            'onerror="this.parentNode.textContent=\'' +
            escapeHtml(initialsOf(name)) + '\'">' +
            '</span>';
    }
    return '<span class="' + cls + '">' + escapeHtml(initialsOf(name)) + '</span>';
}

// Same, for an element that already exists in the page (topbar
// button, chat header). Keeps the element and its listeners.
function setAvatarElement(element, name, avatar) {
    if (!element) { return; }
    const src = safeAvatarSrc(avatar);
    element.textContent = "";
    if (src) {
        const img = document.createElement("img");
        img.src = src;
        img.alt = name + "'s profile picture";
        element.appendChild(img);
    } else {
        element.textContent = initialsOf(name);
    }
    element.title = name;
}

// Centre-crop maths for turning any photo into a square avatar:
// the largest centred square, scaled to `size` x `size` pixels.
// Pure function, so it can be unit-checked without a browser.
function avatarCropRect(width, height, size) {
    const side = Math.min(width, height);
    return {
        sx: Math.floor((width - side) / 2),
        sy: Math.floor((height - side) / 2),
        side: side,
        size: size || 256
    };
}

// Encode a canvas as WebP when the browser really supports it
// (Chrome/Edge/Firefox do; older Safari silently returns PNG when
// asked for WebP, which is why we check the prefix), else JPEG.
// WebP is typically 25-35% smaller at the same quality. The server
// accepts both and re-validates the actual bytes either way.
function canvasToDataUrl(canvas, quality) {
    const webp = canvas.toDataURL("image/webp", quality);
    return webp.startsWith("data:image/webp")
        ? webp
        : canvas.toDataURL("image/jpeg", quality);
}

// Turn a chosen file into a small square WebP/JPEG data URL
// (256x256, quality 0.85 -- typically 10-40 KB). Resizing here, in the browser,
// is what makes storing the photo in the database reasonable: the
// original phone photo might be 5 MB, the avatar never is.
// Rejects with a readable message for non-images / huge originals.
function fileToAvatarDataUrl(file) {
    return new Promise(function (resolve, reject) {
        if (!file || !/^image\//.test(file.type || "")) {
            reject(new Error("Please choose an image file (JPG, PNG or WebP)."));
            return;
        }
        if (file.size > 10 * 1024 * 1024) {
            reject(new Error("That image is over 10 MB. Please choose a smaller one."));
            return;
        }
        const url = URL.createObjectURL(file);
        const img = new Image();
        img.onload = function () {
            URL.revokeObjectURL(url);
            try {
                if (img.naturalWidth * img.naturalHeight > 40000000) {
                    throw new Error("too many pixels");
                }
                const crop = avatarCropRect(img.naturalWidth, img.naturalHeight, 256);
                const canvas = document.createElement("canvas");
                canvas.width = crop.size;
                canvas.height = crop.size;
                const ctx = canvas.getContext("2d");
                ctx.drawImage(img, crop.sx, crop.sy, crop.side, crop.side,
                              0, 0, crop.size, crop.size);
                resolve(canvasToDataUrl(canvas, 0.85));
            } catch (error) {
                reject(new Error("That image could not be read. Please try another."));
            }
        };
        img.onerror = function () {
            URL.revokeObjectURL(url);
            reject(new Error("That image could not be read. Please try another."));
        };
        img.src = url;
    });
}

/* =========================
   1e. ITEM PHOTOS
   One optional photo per item, resized in the browser to two
   WebP/JPEG data URLs: a thumbnail for cards and a full image the
   detail sheet fetches only when opened. Same storage reasoning
   as profile pictures (ephemeral free-tier disk, small data URLs
   in Postgres); the server re-validates type, size and bytes.
========================= */

// Item photos only ever come from uploads, so only data URLs are
// rendered -- never an arbitrary https src (see safeAvatarSrc).
function safeItemImageSrc(image) {
    if (typeof image !== "string") { return null; }
    return /^data:image\/(jpeg|png|webp);base64,[A-Za-z0-9+/=]+$/.test(image)
        ? image : null;
}

// Centre-crop maths for a 4:3 item photo: the largest centred 4:3
// rectangle inside the original. Pure function, unit-checkable.
function itemCropRect(width, height) {
    let cropW = width;
    let cropH = Math.floor(width * 3 / 4);
    if (cropH > height) {
        cropH = height;
        cropW = Math.floor(height * 4 / 3);
    }
    return {
        sx: Math.floor((width - cropW) / 2),
        sy: Math.floor((height - cropH) / 2),
        sw: cropW,
        sh: cropH
    };
}

// Turn a chosen file into {image, image_thumb} WebP/JPEG data URLs:
// full ~900x675 for the detail sheet, thumb ~400x300 for cards.
// Smaller originals are never upscaled beyond their crop size.
function fileToItemImages(file) {
    return new Promise(function (resolve, reject) {
        if (!file || !/^image\//.test(file.type || "")) {
            reject(new Error("Please choose an image file (JPG, PNG or WebP)."));
            return;
        }
        if (file.size > 10 * 1024 * 1024) {
            reject(new Error("That image is over 10 MB. Please choose a smaller one."));
            return;
        }
        const url = URL.createObjectURL(file);
        const img = new Image();
        img.onload = function () {
            URL.revokeObjectURL(url);
            try {
                if (img.naturalWidth * img.naturalHeight > 40000000) {
                    throw new Error("too many pixels");
                }
                const crop = itemCropRect(img.naturalWidth, img.naturalHeight);
                function render(width, quality) {
                    const w = Math.min(width, crop.sw);
                    const canvas = document.createElement("canvas");
                    canvas.width = w;
                    canvas.height = Math.round(w * 3 / 4);
                    const ctx = canvas.getContext("2d");
                    ctx.drawImage(img, crop.sx, crop.sy, crop.sw, crop.sh,
                                  0, 0, canvas.width, canvas.height);
                    return canvasToDataUrl(canvas, quality);
                }
                resolve({
                    image: render(900, 0.82),
                    image_thumb: render(400, 0.8)
                });
            } catch (error) {
                reject(new Error("That image could not be read. Please try another."));
            }
        };
        img.onerror = function () {
            URL.revokeObjectURL(url);
            reject(new Error("That image could not be read. Please try another."));
        };
        img.src = url;
    });
}

// Card thumbnail area: the photo when there is one (4:3, badge and
// price overlaid), otherwise the tinted icon tile exactly as before.
function postThumbHtml(post, info) {
    const badge = '<span class="badge">' + info.label + '</span>' +
        (post.price != null
            ? '<span class="price">\u20B9' + escapeHtml(post.price) + '/day</span>' : '');
    const src = safeItemImageSrc(post.image_thumb);
    if (src) {
        return '<div class="post-thumb has-photo">' +
            '<img src="' + escapeHtml(src) + '" alt="' +
                escapeHtml(post.title) + '" loading="lazy" onerror="this.style.display=\'none\'">' +
            badge + '</div>';
    }
    return '<div class="post-thumb">' +
        '<i data-lucide="' + info.icon + '"></i>' + badge + '</div>';
}

// Photo picker for the post forms. Markup + wiring are shared so
// home and community forms behave identically. `state` is the
// page's {image, image_thumb} object, mutated on pick/remove;
// the returned reset() clears both state and preview.
function itemPhotoFieldHtml(prefix, label) {
    return '<label>' + escapeHtml(label) + '</label>' +
        '<div class="item-photo-field" id="' + prefix + 'PhotoField">' +
            '<div class="item-photo-preview" id="' + prefix + 'PhotoPreview" hidden>' +
                '<img alt="Chosen item photo preview">' +
            '</div>' +
            '<div class="photo-edit-actions">' +
                '<button type="button" class="mini-btn" data-photo-pick>Add a photo</button>' +
                '<button type="button" class="mini-btn" data-photo-remove hidden>Remove photo</button>' +
                '<p class="note">Optional. Cropped and shrunk in your browser ' +
                'before upload, so any photo works. A photo showing the ' +
                'condition helps people trust the listing.</p>' +
            '</div>' +
            '<input type="file" accept="image/*" hidden ' +
                'aria-label="Choose an item photo">' +
        '</div>';
}

function attachItemPhotoPicker(field, state) {
    if (!field) { return function () {}; }
    const input = field.querySelector('input[type="file"]');
    const pick = field.querySelector("[data-photo-pick]");
    const remove = field.querySelector("[data-photo-remove]");
    const preview = field.querySelector(".item-photo-preview");
    const previewImg = preview.querySelector("img");

    function refresh() {
        const src = safeItemImageSrc(state.image_thumb);
        preview.hidden = !src;
        if (src) { previewImg.src = src; }
        pick.textContent = src ? "Change photo" : "Add a photo";
        remove.hidden = !src;
    }

    // Generation counter lives on the shared state object, not in
    // this closure: the community page re-attaches the picker on
    // every render, and a fresh closure counter would let a photo
    // that was still processing resurrect into the next form after
    // the user abandoned the previous one.
    if (state._gen === undefined) { state._gen = 0; }
    pick.addEventListener("click", function () { input.click(); });
    remove.addEventListener("click", function () {
        state._gen++;
        state.image = null;
        state.image_thumb = null;
        state.processing = false;
        input.value = "";
        refresh();
    });
    input.addEventListener("change", async function () {
        const file = input.files && input.files[0];
        if (!file) { return; }
        const gen = ++state._gen;
        state.processing = true;
        remove.disabled = true;
        const restore = setBusy(pick, "Preparing\u2026");
        try {
            const images = await fileToItemImages(file);
            if (gen === state._gen) {
                state.image = images.image;
                state.image_thumb = images.image_thumb;
            }
            refresh();
        } catch (error) {
            if (gen === state._gen) { toast(error.message, "error"); }
        } finally {
            if (gen === state._gen) { state.processing = false; }
            remove.disabled = false;
            restore();
            refresh();
            input.value = "";
        }
    });

    refresh();
    return function reset() {
        state._gen++;
        state.image = null;
        state.image_thumb = null;
        state.processing = false;
        input.value = "";
        refresh();
    };
}

// Google sign-in (login + register pages). The server decides whether
// this exists: GET /auth/config returns a client ID only when
// GOOGLE_CLIENT_ID is set. Until then nothing loads, no button shows,
// and the pages look exactly as before. When configured, Google's own
// button renders; Google hands us an ID token ("credential"), which
// the SERVER verifies -- we never decode or trust it here.
function setupGoogleSignIn(messageEl) {
    const box = document.getElementById("googleSignIn");
    const buttonHost = document.getElementById("googleButton");
    if (!box || !buttonHost) { return; }

    wakeServer()
        .then(function (config) {
            if (!config || !config.google_client_id) { return; }

            const script = document.createElement("script");
            script.src = "https://accounts.google.com/gsi/client";
            script.async = true;
            script.onload = function () {
                if (!window.google || !google.accounts) { return; }
                google.accounts.id.initialize({
                    client_id: config.google_client_id,
                    callback: function (response) {
                        handleGoogleCredential(response.credential, messageEl);
                    }
                });
                google.accounts.id.renderButton(buttonHost, {
                    type: "standard",
                    theme: "outline",
                    size: "large",
                    text: "continue_with",
                    shape: "pill",
                    width: Math.min(320, Math.max(200, window.innerWidth - 80))
                });
                box.hidden = false;
            };
            // If Google's script cannot load, the password form still
            // works and no broken button is shown.
            document.head.appendChild(script);
        })
        .catch(function () { /* server unreachable: password form only */ });
}

async function handleGoogleCredential(credential, messageEl) {
    authAttemptStarted = true;   // stop the login probe hijacking this
    try {
        const response = await authPost("/auth/google",
            { credential: credential }, true);
        const data = await response.json().catch(function () { return null; });
        if (response.ok && data && data.access_token) {
            // Cookie if the browser kept it, Bearer fallback if not.
            if (!(await establishSession(data.access_token, messageEl))) { return; }
            markSignedIn();
            window.location.href = postLoginTarget();
            return;
        }
        const text = response.status === 429
            ? "Too many sign-in attempts. Please wait a minute and try again."
            : (data && typeof data.detail === "string"
                ? data.detail
                : "Google sign-in failed. Please try again.");
        if (messageEl) { showMessage(messageEl, text, "error"); }
        else { toast(text, "error"); }
    } catch (error) {
        const text = error.name === "AbortError"
            ? "The server is taking too long to respond. It may be waking up - please try again in a moment."
            : "Cannot reach the server. Check your connection and try again.";
        if (messageEl) { showMessage(messageEl, text, "error"); }
        else { toast(text, "error"); }
    }
}

// Rent price must match the backend: above 0, at most 99,999,999.99,
// at most 2 decimal places, and a real finite number (1e999 typed
// into a number box becomes Infinity, which JSON sends as null).
function validRentPrice(value) {
    const price = Number(value);
    return value !== "" && isFinite(price) && price > 0
        && price <= 99999999.99
        && Math.round(price * 100) === price * 100;
}

// Search boxes get a clear (\u00D7) button that appears once you type.
// Clearing fires the same "input" event typing does, so each page's
// existing search handler refreshes the list by itself.
document.querySelectorAll(".search input").forEach(function (input) {
    input.setAttribute("enterkeyhint", "search");
    const clear = document.createElement("button");
    clear.type = "button";
    clear.className = "search-clear";
    clear.setAttribute("aria-label", "Clear search");
    clear.textContent = "\u00D7";
    clear.hidden = true;
    input.insertAdjacentElement("afterend", clear);
    input.addEventListener("input", function () { clear.hidden = !input.value; });
    clear.addEventListener("click", function () {
        input.value = "";
        clear.hidden = true;
        input.dispatchEvent(new Event("input", { bubbles: true }));
        input.focus();
    });
});

// The bell has no notifications backend yet; say so instead of
// being a dead "#" link. Updates live in Messages and Tracking.
document.querySelectorAll('.icon-button[aria-label="Notifications"]').forEach(function (bell) {
    bell.addEventListener("click", function (event) {
        event.preventDefault();
        toast("No notifications yet. New requests appear in Messages and Tracking.");
    });
});

// Tell assistive tech which nav link is the current page.
document.querySelectorAll(".bottom-nav a.active, .account-links a.active").forEach(function (link) {
    link.setAttribute("aria-current", "page");
});


/* =========================
   1c. ITEM DETAIL, GUIDELINES + BORROWING STEPPER
   Clicking an item card (home, community, profile) opens one
   shared detail sheet: full description, how borrowing works
   (icon stepper), the guidelines for that kind of sharing, and
   the request form. The same stepper, fed with real statuses,
   shows progress on Tracking cards. One implementation, so the
   three pages can never drift apart.
========================= */

const TERMS_INFO = {
    lend:     { label: "Lend",     action: "Request to borrow", icon: "repeat" },
    rent:     { label: "Rent",     action: "Request to rent",   icon: "tag"    },
    giveaway: { label: "Giveaway", action: "Claim",             icon: "gift"   }
};

// "2h ago", "Yesterday" ... (shared copy for the detail sheet)

/* =========================
   PROFILE LOCATION + DISTANCE
   Location lives on the profile, marketplace-style: a public
   area/city label the user types (shown on their profile and
   item cards), plus an optional approximate point for distance
   sorting. The point is opt-in only and only ever coarse:
   coordinates are rounded to a ~1 km grid here AND again on
   the server before storage. The browser is asked for location
   only when the user taps a button -- never on page load.
========================= */

function coarsenCoord(value) {
    const rounded = Math.round(Number(value) * 100) / 100;
    return rounded === 0 ? 0 : rounded;   // avoid -0
}

function coarsePoint(lat, lng) {
    return { lat: coarsenCoord(lat), lng: coarsenCoord(lng) };
}

// "~2.3 km away" / "under 1 km away"; null when unknown.
function formatDistance(km) {
    if (km === null || km === undefined || !isFinite(km)) { return null; }
    if (km < 1) { return "under 1 km away"; }
    return "~" + Number(km).toFixed(1) + " km away";
}

// OLX-style location line for an item card: owner's public
// area label and/or approximate distance. Empty string when
// neither is known, so cards stay uncluttered.
function locationLineHtml(post) {
    const label = post.author_location_label;
    const distance = formatDistance(post.distance_km);
    if (!label && !distance) { return ""; }
    // One flowing text span so label + distance wrap like a
    // sentence instead of flex children jumping to the edges.
    const text = [label ? escapeHtml(label) : "",
                  distance ? '<span class="distance-badge">' +
                             escapeHtml(distance) + '</span>' : ""]
        .filter(Boolean).join(" &middot; ");
    return '<p class="post-where"><i data-lucide="map-pin"></i>' +
        '<span>' + text + '</span></p>';
}

/* =========================
   TRUST SCORE
   Derived server-side from completed transactions (both
   sides confirmed): lending, borrowing, on-time returns and
   giveaways earn points; only the first transaction between
   a pair counts, so friends cannot farm each other. The
   badge shows the level; points are the detail. A new user
   is a "New member", never low-trust.
========================= */

const TRUST_ICONS = {
    "New member": "sprout",
    "Trusted": "star",
    "Highly trusted": "shield-check",
    "Community pillar": "crown"
};

function trustBadgeHtml(points, level) {
    const label = level || "New member";
    const icon = TRUST_ICONS[label] || "shield-check";
    const cls = "trust-badge trust-" +
        label.toLowerCase().replace(/[^a-z]+/g, "-");
    return '<span class="' + cls + '" title="' +
        escapeHtml(label) + " \u00b7 " + Number(points || 0) +
        ' trust points">' +
        '<i data-lucide="' + icon + '"></i>' +
        escapeHtml(label) + '</span>';
}

// Small badge for item cards, next to the owner's name.
function authorTrustHtml(post) {
    if (post.author_trust_level === undefined) { return ""; }
    return trustBadgeHtml(post.author_trust_points,
                          post.author_trust_level);
}

// Ask the browser for the device location (user tap only).
// Resolves with the COARSE point; rejects with a readable reason.
function browserLocation() {
    return new Promise(function (resolve, reject) {
        if (!navigator.geolocation) {
            reject(new Error("This browser does not support location. " +
                "You can still add your area on your profile."));
            return;
        }
        navigator.geolocation.getCurrentPosition(
            function (position) {
                resolve(coarsePoint(position.coords.latitude,
                                    position.coords.longitude));
            },
            function (error) {
                reject(new Error(error && error.code === 1
                    ? "Location permission was denied. You can still " +
                      "add your area on your profile."
                    : "Could not get your location. You can still " +
                      "add your area on your profile."));
            },
            { timeout: 15000, maximumAge: 300000 });
    });
}

function relativeTime(iso) {
    let text = String(iso);
    if (!/[zZ]|[+-]\d\d:?\d\d$/.test(text)) { text += "Z"; }
    const seconds = Math.max(0, (Date.now() - new Date(text).getTime()) / 1000);
    if (seconds < 60) { return "just now"; }
    const minutes = Math.floor(seconds / 60);
    if (minutes < 60) { return minutes + "m ago"; }
    const hours = Math.floor(minutes / 60);
    if (hours < 24) { return hours + "h ago"; }
    const days = Math.floor(hours / 24);
    return days === 1 ? "Yesterday" : days + " days ago";
}

// The guidelines shown before someone requests an item. The first
// three borrower rules are the core promise of the platform; the
// rest adapt to lend / rent / giveaway. Owners see their side.
function guidelinesFor(post) {
    if (post.is_mine) {
        return [
            { icon: "messages-square", text: "Agree the pickup time and place in chat before handing the item over." },
            { icon: "clipboard-check", text: "Check the item's condition together at handover" +
                (post.terms === "giveaway" ? "." : " and again when it comes back.") },
            { icon: "package-check", text: post.terms === "giveaway"
                ? "Mark it as given in Tracking once it is collected, so the giveaway closes cleanly."
                : "Mark handover and return in Tracking so the due date and history stay correct." },
            { icon: "triangle-alert", text: "If something goes wrong, message the other person first and keep the chat as your record." }
        ];
    }
    const rules = [
        { icon: "shield-check", text: "Return the item in the same condition you received it." },
        { icon: "messages-square", text: "Communicate with the owner about pickup and return." },
        { icon: "triangle-alert", text: "Report any damage or issues immediately." }
    ];
    if (post.terms === "rent") {
        rules.push({ icon: "wallet", text: "Agree the total rent and how you will pay before pickup." });
        rules.push({ icon: "calendar-clock", text: "Return it by the due date in Tracking, or request an extension there." });
    } else if (post.terms === "giveaway") {
        rules.push({ icon: "clock", text: "Collect it promptly once the owner approves, or let them know if you cannot." });
        rules.push({ icon: "heart-handshake", text: "It is yours to keep and use, not to resell." });
    } else {
        rules.push({ icon: "calendar-clock", text: "Return it by the due date in Tracking, or request an extension there." });
    }
    return rules;
}

// The borrowing journey as steps. `status` is a real request status
// on Tracking cards, or "preview" in the detail sheet (nothing has
// happened yet, so the first step is the current one).
// Each step ends up done, current, overdue, or upcoming.
function stepperSteps(terms, status, isOverdue) {
    const giveaway = terms === "giveaway";
    const steps = giveaway
        ? [
            { key: "requested", label: "Requested", icon: "send" },
            { key: "approved", label: "Owner approves", icon: "check" },
            { key: "handed", label: "Pickup", icon: "gift" }
        ]
        : [
            { key: "requested", label: "Requested", icon: "send" },
            { key: "approved", label: "Owner approves", icon: "check" },
            { key: "handed", label: "Handover", icon: "handshake" },
            { key: "returned", label: "Return", icon: "package-check" }
        ];

    // How many steps are fully finished for each status. The step
    // after that is where the request is waiting right now.
    const finished = {
        preview: 0,
        pending: 1,     // requested; waiting on the owner
        approved: 2,    // waiting for handover / pickup
        active: 3,      // with the borrower; waiting for return
        return_pending: 3,  // borrower marked returned; owner to confirm
        returned: 4,
        completed: 3
    }[status];

    steps.forEach(function (step, index) {
        if (finished === undefined || index < finished) {
            step.state = finished === undefined ? "upcoming" : "done";
        } else if (index === finished) {
            step.state = isOverdue ? "overdue" : "current";
        } else {
            step.state = "upcoming";
        }
    });
    return steps;
}

// The stepper card: navy header strip (status + expected date, like
// an order-tracking card), then icon circles joined by a line that
// fills in as steps complete. `dates` maps step key -> timestamp.
function stepperHtml(options) {
    const steps = stepperSteps(options.terms, options.status, options.isOverdue);
    const dates = options.dates || {};

    const items = steps.map(function (step) {
        const icon = step.state === "done" ? "check" : step.icon;
        const date = dates[step.key]
            ? '<span class="stepper-date">' + escapeHtml(formatDate(dates[step.key])) + '</span>'
            : '';
        return '<li class="stepper-step is-' + step.state + '">' +
            '<span class="stepper-icon"><i data-lucide="' + icon + '"></i></span>' +
            '<span class="stepper-label">' + escapeHtml(step.label) + '</span>' +
            date +
            '</li>';
    }).join("");

    return '<div class="stepper' + (options.isOverdue ? " is-overdue" : "") + '">' +
        '<div class="stepper-head">' +
            '<div><span class="stepper-head-label">' + escapeHtml(options.headLabel) + '</span>' +
            '<strong>' + escapeHtml(options.headValue) + '</strong></div>' +
            '<div class="stepper-head-right"><span class="stepper-head-label">' +
                escapeHtml(options.expectedLabel) + '</span>' +
            '<strong>' + escapeHtml(options.expectedValue) + '</strong></div>' +
        '</div>' +
        '<ol class="stepper-steps">' + items + '</ol>' +
        '</div>';
}

// Declined / cancelled requests get a quiet end state instead of a
// progress line that would imply they are still moving.
function terminalHtml(status) {
    const declined = status === "declined";
    return '<div class="stepper stepper-terminal">' +
        '<div class="stepper-head">' +
            '<div><span class="stepper-head-label">Status</span>' +
            '<strong>' + (declined ? "Declined" : "Cancelled") + '</strong></div>' +
            '<div class="stepper-head-right"><span class="stepper-head-label">Expected</span>' +
            '<strong>No further steps</strong></div>' +
        '</div>' +
        '<p class="stepper-terminal-note"><i data-lucide="' + (declined ? "circle-x" : "ban") + '"></i>' +
        (declined
            ? "The owner declined this request. The item stays available for others."
            : "This request was cancelled, so nothing is owed either way.") +
        '</p></div>';
}

/* ----- the item detail sheet ----- */

let itemModalTrigger = null;   // card/button focus returns here on close

// Full-size item photos fetched this session, by post id, so
// reopening a sheet never downloads the same image twice.
const fullImageCache = {};

function closeItemDetail() {
    const backdrop = document.getElementById("itemModalBackdrop");
    if (backdrop) { backdrop.remove(); }
    document.body.classList.remove("modal-open");
    document.removeEventListener("keydown", itemModalKeys, true);
    if (itemModalTrigger && document.contains(itemModalTrigger)) {
        // The trigger may have been disabled by a successful request;
        // fall back to the card title so focus is never lost.
        const card = itemModalTrigger.closest
            ? itemModalTrigger.closest(".post-card") : null;
        const fallback = card ? card.querySelector("[data-open-item]") : null;
        (itemModalTrigger.disabled && fallback ? fallback : itemModalTrigger).focus();
    }
    itemModalTrigger = null;
}

// Esc closes; Tab stays inside the sheet while it is open.
function itemModalKeys(event) {
    const modal = document.querySelector(".item-modal");
    if (!modal) { return; }
    if (event.key === "Escape") {
        event.preventDefault();
        closeItemDetail();
        return;
    }
    if (event.key !== "Tab") { return; }
    const focusable = modal.querySelectorAll(
        'button:not([disabled]), a[href], textarea, input:not([disabled]), [tabindex="-1"]');
    if (!focusable.length) { return; }
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
    }
}

// Open the detail sheet for one offer post. `trigger` is the card or
// button that opened it (focus returns there). With focusRequest,
// the view lands on the request form (borrow button behaviour).
function openItemDetail(post, trigger, focusRequest) {
    closeItemDetail();
    itemModalTrigger = trigger || null;

    const info = TERMS_INFO[post.terms] || TERMS_INFO.lend;
    const available = !post.status || post.status === "open";
    const price = post.price != null
        ? '<span class="item-price">₹' + escapeHtml(post.price) + '/day</span>' : '';
    const statusNote = available ? ""
        : '<span class="status status-' + escapeHtml(post.status) + '">' +
          escapeHtml(post.status) + '</span>';

    const guidelines = guidelinesFor(post).map(function (rule) {
        return '<li><i data-lucide="' + rule.icon + '"></i><span>' +
            escapeHtml(rule.text) + '</span></li>';
    }).join("");

    // Bottom section: request form, or why there is no form.
    let actionHtml;
    if (post.is_mine) {
        actionHtml = '<p class="note">This is your item. Requests for it appear in ' +
            'Messages and Tracking.</p>';
    } else if (post.i_requested) {
        actionHtml = '<p class="note"><strong>Request sent.</strong> ' +
            'Continue the conversation in Messages, and follow progress in Tracking.</p>';
    } else if (!available) {
        actionHtml = '<p class="note">This item is not available right now.</p>';
    } else {
        const daysHtml = post.terms === "giveaway" ? "" :
            '<label for="itemRequestDays">I need it for (days)</label>' +
            '<div class="request-days-row">' +
                '<input type="number" id="itemRequestDays" min="1" max="90" ' +
                    'value="7" inputmode="numeric">' +
                (post.terms === "rent" && post.price != null
                    ? '<span class="request-total" id="itemRequestTotal"></span>'
                    : '<span class="note">Owner can adjust when approving</span>') +
            '</div>';
        actionHtml =
            '<form class="item-request-form" id="itemRequestForm" novalidate>' +
                '<h3 id="itemRequestHeading" tabindex="-1">' + escapeHtml(info.action) + '</h3>' +
                daysHtml +
                '<label for="itemRequestMessage">Message for the owner (optional)</label>' +
                '<textarea id="itemRequestMessage" rows="3" maxlength="500" ' +
                    'placeholder="When you need it, when you can pick it up…"></textarea>' +
                '<label class="agree-row" for="itemAgree">' +
                    '<input type="checkbox" id="itemAgree">' +
                    '<span>I understand and agree to follow these guidelines</span>' +
                '</label>' +
                '<button type="submit" class="card-action" id="itemRequestSubmit" disabled>' +
                    'Send request</button>' +
            '</form>';
    }

    // Hero photo: thumbnail shows instantly (it came with the list),
    // then the full image swaps in once fetched. No photo, no hero --
    // the sheet looks exactly as it did before item photos.
    const thumbSrc = safeItemImageSrc(post.image_thumb);
    const heroHtml = thumbSrc
        ? '<div class="item-hero"><img src="' + escapeHtml(thumbSrc) +
          '" alt="' + escapeHtml(post.title) + '" onerror="this.parentNode.style.display=\'none\'"></div>'
        : '';

    const backdrop = document.createElement("div");
    backdrop.id = "itemModalBackdrop";
    backdrop.className = "item-modal-backdrop";
    backdrop.innerHTML =
        '<div class="item-modal" role="dialog" aria-modal="true" ' +
            'aria-labelledby="itemModalTitle">' +
            '<button type="button" class="item-modal-close" aria-label="Close details">' +
                '<i data-lucide="x"></i></button>' +
            '<div class="item-modal-scroll">' +
                heroHtml +
                '<div class="item-head type-' + escapeHtml(post.terms || "lend") + '">' +
                    (thumbSrc ? ''
                        : '<span class="item-head-icon"><i data-lucide="' + info.icon + '"></i></span>') +
                    '<div class="grow">' +
                        '<h2 id="itemModalTitle">' + escapeHtml(post.title) + '</h2>' +
                        '<p class="item-meta">' +
                            '<span class="badge item-badge">' + info.label + '</span>' + price + statusNote +
                        '</p>' +
                        '<p class="note item-author">' +
                            avatarHtml(post.author_name, post.author_avatar) +
                            '<span>' +
                            (post.is_mine ? "Shared by you"
                                          : "Shared by " + escapeHtml(post.author_name)) +
                            ' · ' + escapeHtml(relativeTime(post.created_at)) + '</span></p>' +
                        (post.author_trust_level !== undefined
                            ? '<p class="note item-trust">' +
                              authorTrustHtml(post) +
                              '<span>' + Number(post.author_trust_points || 0) +
                              ' trust points from completed shares</span></p>'
                            : '') +
                        (post.author_location_label || formatDistance(post.distance_km)
                            ? '<p class="note item-location">' +
                              '<i data-lucide="map-pin"></i><span>' +
                              (post.author_location_label
                                  ? escapeHtml(post.author_location_label)
                                  : '') +
                              (post.author_location_label &&
                               formatDistance(post.distance_km)
                                  ? ' &middot; ' : '') +
                              (formatDistance(post.distance_km)
                                  ? escapeHtml(formatDistance(post.distance_km))
                                  : '') +
                              '</span></p>'
                            : '') +
                    '</div>' +
                '</div>' +
                '<p class="item-desc">' +
                    escapeHtml(post.description || "The owner has not added any details yet. Ask in chat after requesting.") +
                '</p>' +
                stepperHtml({
                    terms: post.terms,
                    status: "preview",
                    headLabel: "How it works",
                    headValue: post.terms === "giveaway" ? "Claiming this item" : "Borrowing this item",
                    expectedLabel: post.terms === "giveaway" ? "Return" : "Due date",
                    expectedValue: post.terms === "giveaway"
                        ? "No return needed"
                        : "You propose days, owner confirms"
                }) +
                '<section class="guidelines" aria-labelledby="guidelinesHeading">' +
                    '<h3 id="guidelinesHeading"><i data-lucide="scroll-text"></i>' +
                    (post.is_mine ? "Owner guidelines" : "Borrowing guidelines") + '</h3>' +
                    '<ul>' + guidelines + '</ul>' +
                '</section>' +
                actionHtml +
            '</div>' +
        '</div>';

    document.body.appendChild(backdrop);
    document.body.classList.add("modal-open");
    document.addEventListener("keydown", itemModalKeys, true);
    renderIcons();

    // Swap the thumbnail for the full photo when it arrives. The
    // thumbnail is already a decent image, so a failed fetch (or a
    // closed sheet) silently keeps it -- never an error state.
    if (thumbSrc) {
        const heroImg = backdrop.querySelector(".item-hero img");
        const cached = safeItemImageSrc(fullImageCache[post.id]);
        if (cached) {
            heroImg.src = cached;
        } else {
            api("/posts/" + post.id + "/image").then(function (data) {
                const full = data && safeItemImageSrc(data.image);
                if (full) {
                    fullImageCache[post.id] = full;
                    if (document.contains(heroImg)) { heroImg.src = full; }
                }
            }).catch(function () { /* keep the thumbnail */ });
        }
    }

    backdrop.addEventListener("mousedown", function (event) {
        if (event.target === backdrop) { closeItemDetail(); }
    });
    backdrop.querySelector(".item-modal-close")
        .addEventListener("click", closeItemDetail);

    const form = backdrop.querySelector("#itemRequestForm");
    if (form) {
        const agree = form.querySelector("#itemAgree");
        const submit = form.querySelector("#itemRequestSubmit");
        const messageBox = form.querySelector("#itemRequestMessage");
        attachCounter(messageBox);
        const daysBox = form.querySelector("#itemRequestDays");
        const totalBox = form.querySelector("#itemRequestTotal");
        function refreshTotal() {
            if (!totalBox || !daysBox) { return; }
            const days = Number(daysBox.value);
            totalBox.textContent = Number.isInteger(days) && days >= 1 && days <= 90
                ? "Total ₹" + (Number(post.price) * days).toLocaleString("en-IN") +
                  " for " + days + (days === 1 ? " day" : " days")
                : "Enter 1-90 days";
        }
        if (daysBox) { daysBox.addEventListener("input", refreshTotal); refreshTotal(); }

        let sending = false;
        // The guidelines checkbox is the gate: no tick, no request.
        // While sending it must not re-enable the busy submit button.
        agree.addEventListener("change", function () {
            if (!sending) { submit.disabled = !agree.checked; }
        });

        form.addEventListener("submit", async function (event) {
            event.preventDefault();
            if (!agree.checked || sending) { return; }
            let requestedDays = null;
            if (daysBox) {
                requestedDays = Number(daysBox.value);
                if (!Number.isInteger(requestedDays) ||
                    requestedDays < 1 || requestedDays > 90) {
                    toast("Days must be between 1 and 90.", "error");
                    daysBox.focus(); daysBox.select();
                    return;
                }
            }
            sending = true;
            agree.disabled = true;
            const restore = setBusy(submit, "Sending…");
            try {
                const created = await api("/posts/" + post.id + "/requests", {
                    method: "POST",
                    body: JSON.stringify({
                        message: messageBox.value.trim() || null,
                        requested_duration_days: requestedDays
                    })
                });
                if (!created) { sending = false; agree.disabled = false; restore(); return; }
                post.i_requested = true;
                // Flip every borrow button for this item on the page
                // to its disabled "Request sent" state.
                document.querySelectorAll(
                    'button[data-act="borrow"][data-id="' + post.id + '"]'
                ).forEach(function (button) {
                    button.disabled = true;
                    button.removeAttribute("data-act");
                    button.textContent = "Request sent";
                });
                // Only close if THIS sheet is still the open one --
                // the user may have closed it while sending and
                // opened another item since.
                if (document.getElementById("itemModalBackdrop") === backdrop) {
                    closeItemDetail();
                }
                toast("Request sent. Chat with the owner in Messages; " +
                      "follow progress in Tracking.", "success");
            } catch (error) {
                // Includes the 409 "already have an open request":
                // reflect that on the card so it stops offering.
                if (/already have an open request/.test(error.message)) {
                    post.i_requested = true;
                }
                sending = false;
                agree.disabled = false;
                toast(error.message, "error");
                restore();
                submit.disabled = !agree.checked;
            }
        });

        if (focusRequest) {
            form.querySelector("#itemRequestHeading").scrollIntoView({ block: "start" });
            agree.focus();
        }
    }

    if (!focusRequest || !form) {
        backdrop.querySelector(".item-modal-close").focus();
    }
}

// Make offer cards in a container open the detail sheet: click
// anywhere except buttons/links/inputs, or Enter/Space on the
// focusable title. getPost(id) returns the page's post object.
function makeCardsClickable(container, getPost) {
    if (!container) { return; }

    container.addEventListener("click", function (event) {
        if (event.target.closest("button, a, input, textarea, select, label, .offer-list")) {
            return;
        }
        const card = event.target.closest(".post-card[data-post-id]");
        if (!card) { return; }
        const post = getPost(Number(card.dataset.postId));
        if (post && post.kind !== "request") {
            openItemDetail(post, card.querySelector("[data-open-item]") || card, false);
        }
    });

    container.addEventListener("keydown", function (event) {
        if (event.key !== "Enter" && event.key !== " ") { return; }
        const title = event.target.closest("[data-open-item]");
        if (!title) { return; }
        const card = title.closest(".post-card[data-post-id]");
        const post = card && getPost(Number(card.dataset.postId));
        if (post && post.kind !== "request") {
            event.preventDefault();
            openItemDetail(post, title, false);
        }
    });
}

// Card markup helpers so all three lists mark cards the same way.
function cardAttrs(post) {
    return post.kind === "request"
        ? ''
        : ' data-post-id="' + post.id + '"';
}
function cardTitle(post) {
    if (post.kind === "request") {
        return '<h3>' + escapeHtml(post.title) + '</h3>';
    }
    return '<h3 class="post-title" tabindex="0" role="button" data-open-item ' +
        'aria-label="View details for ' + escapeHtml(post.title) + '">' +
        escapeHtml(post.title) + '</h3>';
}


/* =========================
   2. PASSWORD VISIBILITY
   Works for every .password-toggle button on any page
========================= */

document.querySelectorAll(".password-toggle").forEach(function (button) {

    button.addEventListener("click", function () {

        const input = button.parentElement.querySelector("input");

        const isHidden = input.type === "password";

        input.type = isHidden ? "text" : "password";

        button.innerHTML = isHidden
            ? '<i data-lucide="eye-off"></i>'
            : '<i data-lucide="eye"></i>';

        button.setAttribute(
            "aria-label",
            isHidden ? "Hide password" : "Show password"
        );

        // Re-render the changed icon
        renderIcons();
    });

});


// "5 Dec 2026" (dates from the server may have no time zone; treat them as UTC)
function formatDate(iso) {
    let text = String(iso);
    if (!/[zZ]|[+-]\d\d:?\d\d$/.test(text)) { text += "Z"; }
    return new Date(text).toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" });
}


/* =========================
   AUTH: who is logged in?
========================= */

// The session is an httpOnly cookie the page cannot read, or --
// only where the browser blocks that cross-site cookie -- a Bearer
// token in localStorage (see establishSession). Either way we also
// keep a non-sensitive flag so protected pages know whether to
// bother loading or go straight to login; the server still checks
// the session on every request, so faking the flag gains nothing.
// Storage can throw where it is blocked (sandboxed iframe, some
// privacy modes); an unguarded throw here killed the whole script.
// Fall back to a memory flag -- the cookie is the real session.
let signedInMemory = false;
function isSignedIn() {
    try {
        return localStorage.getItem("sharekart_signed_in") === "1";
    } catch (error) { return signedInMemory; }
}
function markSignedIn() {
    signedInMemory = true;
    try {
        localStorage.setItem("sharekart_signed_in", "1");
        localStorage.removeItem("token");   // pre-cookie sessions
    } catch (error) { /* memory flag above still works */ }
}
function clearSignedIn() {
    signedInMemory = false;
    clearFallbackToken();
    try {
        localStorage.removeItem("sharekart_signed_in");
        localStorage.removeItem("token");
    } catch (error) { /* ignore */ }
}

// Fetch with a timeout, so a hung request cannot spin forever.
// The limit is generous (60s) because the free Render backend
// "sleeps" when idle and can take ~20s to wake up; a normal
// request finishes in well under a second once it is awake.
const API_TIMEOUT_MS = 60000;

async function fetchWithTimeout(url, options = {}, timeoutMs = API_TIMEOUT_MS) {
    const controller = new AbortController();
    const timer = setTimeout(function () { controller.abort(); }, timeoutMs);
    // Only slow requests show the waking banner; fast ones stay quiet.
    let slow = false;
    const slowTimer = setTimeout(function () {
        slow = true;
        slowRequestStarted();
    }, 3000);
    try {
        return await fetch(url, { ...options, signal: controller.signal });
    } finally {
        clearTimeout(timer);
        clearTimeout(slowTimer);
        if (slow) { slowRequestFinished(); }
    }
}

// One shared "wake the server" request for the auth pages. The free
// backend sleeps when idle and a cold start can take most of a
// minute; previously the login page fired /auth/config and a /me
// probe concurrently, and if the user submitted during wake-up the
// login POST queued behind them, burned its whole 60s timeout
// mid-cold-start, and failed -- then a manual retry stacked a
// second password check on the same throttled CPU. Now the first
// caller starts one wake-up request (which doubles as the Google
// config fetch), everyone else awaits the same promise, and the
// actual sign-in POST only starts once the server is answering, so
// it gets a fresh timeout of its own. The wake request itself gets
// 120s: it is the one expected to absorb the cold start.
let serverWakePromise = null;
let serverAwake = false;
function wakeServer() {
    if (!serverWakePromise) {
        serverWakePromise = fetchWithTimeout(API_URL + "/auth/config", {}, 120000)
            .then(function (response) {
                return response.ok ? response.json().catch(function () { return null; }) : null;
            })
            .catch(function () { return null; })
            .then(function (config) {
                serverAwake = true;
                return config;
            });
    }
    return serverWakePromise;
}

// POST to an auth endpoint, waiting for wake-up first. Login and
// Google sign-in are safe to retry once on a timeout/network error
// (repeating them changes nothing if the first attempt secretly
// succeeded), so do that instead of making the user retry by hand.
// Register passes retry=false: a lost response there could mean the
// account WAS created, and a blind retry would report a confusing
// "email already registered".
async function authPost(path, body, retry) {
    await wakeServer();
    const options = {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json",
                   "X-ShareKart-Client": "web" },
        body: JSON.stringify(body)
    };
    try {
        return await fetchWithTimeout(API_URL + path, options);
    } catch (error) {
        if (!retry) { throw error; }
        return fetchWithTimeout(API_URL + path, options);
    }
}

// Pages that need a login
const protectedPages = ["index.html", "communities.html", "messages.html", "profile.html", "tracking.html"];
const currentPage = window.location.pathname.split("/").pop() || "index.html";

// Talk to the backend. Sends the session cookie, and turns errors
// into readable messages.
async function api(path, options = {}) {

    // Signed out on a protected page: the redirect to login is
    // already happening. Never fire doomed requests (whose 401s
    // would flash a misleading "session expired" at a visitor who
    // was never signed in); just never resolve.
    if (protectedPages.includes(currentPage) && !isSignedIn()) {
        return new Promise(function () {});
    }

    let response;

    try {
        response = await fetchWithTimeout(API_URL + path, {
            ...options,
            // Send the httpOnly session cookie cross-site, and the
            // custom header the server requires on cookie-authenticated
            // mutations (CSRF guard: cross-site forms cannot set it).
            credentials: "include",
            headers: {
                "Content-Type": "application/json",
                "X-ShareKart-Client": "web",
                ...authHeaders(),
                ...(options.headers || {})
            }
        });
    } catch (error) {
        if (error && error.name === "AbortError") {
            throw new Error("The server is taking too long to respond. It may be waking up - please try again in a moment.");
        }
        throw new Error("Cannot reach the server. Is the backend running?");
    }

    // Token expired or invalid: explain, go to login, and THROW so
    // callers cannot mistake it for success (the old null return
    // produced false "deleted"/"saved" toasts and TypeErrors).
    if (response.status === 401) {
        sessionExpired();
        const error = new Error("Your session expired. Please sign in again.");
        error.sessionExpired = true;
        throw error;
    }

    const data = await response.json().catch(function () { return null; });

    if (!response.ok) {
        let message = "Something went wrong";
        if (data && typeof data.detail === "string") {
            message = data.detail;
        } else if (data && Array.isArray(data.detail) && data.detail[0] && data.detail[0].msg) {
            message = data.detail[0].msg;
        }
        throw new Error(message);
    }

    return data;
}

if (protectedPages.includes(currentPage) && !isSignedIn()) {
    window.location.href = "login.html";
}

// Another tab signed out (or in as someone else): do not keep
// showing/acting on the old identity here.
window.addEventListener("storage", function (event) {
    if ((event.key === "sharekart_signed_in"
            || event.key === "sharekart_token")
            && protectedPages.includes(currentPage) && !isSignedIn()) {
        window.location.href = "login.html";
    }
});
// Back-button restore from bfcache after sign-out must not show a
// fully rendered protected page.
window.addEventListener("pageshow", function (event) {
    if (event.persisted && protectedPages.includes(currentPage)
            && !isSignedIn()) {
        window.location.href = "login.html";
    }
});

// Ask the backend who the token belongs to
async function loadCurrentUser() {
    if (!isSignedIn()) { return null; }

    try {
        const response = await fetchWithTimeout(API_URL + "/me", {
            credentials: "include",
            headers: authHeaders()
        });

        // Session expired or invalid: explain, then go to login
        if (response.status === 401) {
            sessionExpired();
            return null;
        }

        return response.ok ? await response.json() : null;
    } catch (error) {
        return null;
    }
}

if (protectedPages.includes(currentPage)) {

    // Show the first letter of the user's name in the top-right circle
    const avatar = document.querySelector(".topbar .avatar-lg");

    loadCurrentUser().then(function (user) {
        if (user && avatar) {
            setAvatarElement(avatar, user.name, user.avatar);
            document.getElementById("menuName").textContent = user.name;
            document.getElementById("menuEmail").textContent = user.email;
        }
    });

    // Sign out: ask the server to clear the session cookie, then
    // forget the local flag. Still signs out locally if the request
    // fails (offline) -- the cookie expires within the hour anyway.
    document.querySelectorAll('a[href="login.html"]').forEach(function (link) {
        link.addEventListener("click", async function (event) {
            // Ctrl/middle-click opens a new tab; that must not log out.
            if (event.metaKey || event.ctrlKey || event.shiftKey
                    || event.altKey || event.button === 1) { return; }
            event.preventDefault();
            if (link.dataset.signingOut) { return; }
            link.dataset.signingOut = "1";
            const hadFallbackToken = Boolean(fallbackToken());
            try {
                const response = await fetchWithTimeout(API_URL + "/auth/logout", {
                    method: "POST",
                    credentials: "include",
                    headers: { "X-ShareKart-Client": "web", ...authHeaders() }
                });
                if (!response.ok) { throw new Error("logout failed"); }
            } catch (error) {
                if (!hadFallbackToken) {
                    // Cookie still valid: going to login would bounce
                    // straight back via its /me probe. Stay and say so.
                    delete link.dataset.signingOut;
                    toast("Could not sign out. Check your connection and try again.", "error");
                    return;
                }
                // Fallback mode: dropping the local token below signs
                // out regardless; the cookie clear was best-effort.
            }
            clearSignedIn();
            window.location.href = "login.html?signedout=1";
        });
    });

    const menuButton = document.getElementById("userMenuButton");
    const menuPanel = document.getElementById("userMenuPanel");

    if (menuButton && menuPanel) {

        menuButton.addEventListener("click", function (event) {
            event.stopPropagation();
            const willOpen = menuPanel.hidden;
            menuPanel.hidden = !willOpen;
            menuButton.setAttribute("aria-expanded", String(willOpen));
        });

        // Clicking anywhere else closes the menu
        document.addEventListener("click", function () {
            menuPanel.hidden = true;
            menuButton.setAttribute("aria-expanded", "false");
        });
    }
}


/* =========================
   3. LOGIN FORM (login.html)
========================= */

const loginForm = document.getElementById("loginForm");

if (loginForm) {

    const message = document.getElementById("formMessage");

    wakeServer();   // start absorbing any cold start immediately
    setupGoogleSignIn(message);

    // A still-valid session cookie means no form needed. (Also
    // covers the flag being cleared while the cookie lives on.)
    // Skipped right after an explicit sign-out, and ignored once the
    // user starts typing/submitting (they may be switching accounts).
    let loginTouched = false;
    loginForm.addEventListener("input", function () { loginTouched = true; });
    loginForm.addEventListener("focusin", function () { loginTouched = true; });
    loginForm.addEventListener("submit", function () { loginTouched = true; });
    if (!/[?&]signedout=1/.test(window.location.search)) {
        probeSession().then(function (signedIn) {
            if (signedIn && !loginTouched && !authAttemptStarted) {
                markSignedIn();
                window.location.href = postLoginTarget();
            }
        });
    }

    // If we arrived here because a session expired, say so.
    try {
        const flash = sessionStorage.getItem("flashMessage");
        if (flash) {
            sessionStorage.removeItem("flashMessage");
            showMessage(message, flash, "error");
        }
    } catch (error) { /* ignore */ }

    loginForm.addEventListener("submit", async function (event) {

        // Prevent page refresh
        event.preventDefault();
        authAttemptStarted = true;

        const emailInput = document.getElementById("email");
        const passwordInput = document.getElementById("password");
        const email = emailInput.value.trim();
        const password = passwordInput.value;

        if (!email) {
            markInvalid(emailInput, message, "Please enter your email address.");
            return;
        }
        if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
            markInvalid(emailInput, message, "That email address does not look complete.");
            return;
        }
        if (!password) {
            markInvalid(passwordInput, message, "Please enter your password.");
            return;
        }

        const submitButton = loginForm.querySelector("button[type=submit]");
        const restore = setBusy(submitButton,
            serverAwake ? "Signing in\u2026" : "Waking server\u2026");
        if (!serverAwake) {
            // Swap the label once the server answers and the real
            // request starts, so the button tells the truth.
            wakeServer().then(function () {
                if (submitButton.dataset.busy) {
                    submitButton.innerHTML =
                        '<span class="spinner" aria-hidden="true"></span>' +
                        "Signing in\u2026";
                }
            });
        }
        try {
            const response = await authPost("/auth/login",
                { email: email, password: password }, true);

            const data = await response.json().catch(function () { return null; });

            if (response.ok) {
                // Cookie if the browser kept it, Bearer fallback if not.
                if (!(await establishSession(data && data.access_token, message))) { restore(); return; }
                markSignedIn();
                window.location.href = postLoginTarget();
                return; // keep the busy state while the page changes
            }
            const text = response.status === 429
                ? "Too many sign-in attempts. Please wait a minute and try again."
                : (data && typeof data.detail === "string"
                    ? data.detail
                    : "Please check your details and try again.");
            showMessage(message, text, "error");
            if (/Google sign-in/.test(text)) {
                // This account has no usable password (Google-linked):
                // point at the way in instead of leaving a dead end.
                const googleBox = document.getElementById("googleSignIn");
                if (googleBox && !googleBox.hidden) {
                    googleBox.classList.add("google-highlight");
                    googleBox.scrollIntoView({
                        behavior: "smooth", block: "center" });
                    setTimeout(function () {
                        googleBox.classList.remove("google-highlight");
                    }, 4000);
                }
            }
        } catch (error) {
            showMessage(message, error.name === "AbortError"
                ? "The server is taking too long to respond. It may be waking up - please try again in a moment."
                : "Cannot reach the server. Check your connection and try again.", "error");
        }
        restore();
    });
}


/* =========================
   4. REGISTER FORM (register.html)
========================= */

const registerForm = document.getElementById("registerForm");

if (registerForm) {

    const message = document.getElementById("formMessage");

    wakeServer();   // start absorbing any cold start immediately
    setupGoogleSignIn(message);

    // Already signed in? Registering would silently replace the
    // session. Send them home instead (sign out first to switch).
    let registerTouched = false;
    registerForm.addEventListener("input", function () { registerTouched = true; });
    registerForm.addEventListener("focusin", function () { registerTouched = true; });
    if (!/[?&]signedout=1/.test(window.location.search)) {
        probeSession().then(function (signedIn) {
            if (signedIn && !registerTouched && !authAttemptStarted) {
                markSignedIn();
                window.location.href = "index.html";
            }
        });
    }

    registerForm.addEventListener("submit", async function (event) {

        event.preventDefault();
        authAttemptStarted = true;

        const nameInput = document.getElementById("fullName");
        const emailInput = document.getElementById("email");
        const passwordInput = document.getElementById("password");
        const confirmInput = document.getElementById("confirmPassword");
        const name = nameInput.value.trim();
        const email = emailInput.value.trim();
        const password = passwordInput.value;
        const confirm = confirmInput.value;

        if (!name) {
            markInvalid(nameInput, message, "Please enter your name.");
            return;
        }
        if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
            markInvalid(emailInput, message, "Please enter a valid email address.");
            return;
        }
        if (password.length < 8) {
            markInvalid(passwordInput, message,
                "Password must be at least 8 characters (currently " + password.length + ").");
            return;
        }
        if (password !== confirm) {
            markInvalid(confirmInput, message, "Passwords do not match.");
            return;
        }

        const submitButton = registerForm.querySelector("button[type=submit]");
        const restore = setBusy(submitButton,
            serverAwake ? "Creating account\u2026" : "Waking server\u2026");
        if (!serverAwake) {
            // Swap the label once the server answers and the real
            // request starts, so the button tells the truth.
            wakeServer().then(function () {
                if (submitButton.dataset.busy) {
                    submitButton.innerHTML =
                        '<span class="spinner" aria-hidden="true"></span>' +
                        "Creating account\u2026";
                }
            });
        }
        try {
            const response = await authPost("/auth/register",
                { name: name, email: email, password: password }, false);

            const data = await response.json().catch(function () { return null; });
            if (response.ok) {
                // Registering signs you straight in; cookie if the
                // browser kept it, Bearer fallback if not.
                if (!(await establishSession(data && data.access_token, message))) { restore(); return; }
                markSignedIn();
                showMessage(message, "Account created. Welcome to ShareKart!", "success");
                setTimeout(function () { window.location.href = "index.html"; }, 800);
                return; // keep the busy state while the page changes
            }
            const text = response.status === 429
                ? "Too many attempts. Please wait a minute and try again."
                : (data && typeof data.detail === "string"
                    ? data.detail
                    : "Please check your details and try again.");
            showMessage(message, text, "error");
        } catch (error) {
            showMessage(message, error.name === "AbortError"
                ? "The server is taking too long to respond. It may be waking up - please try again in a moment."
                : "Cannot reach the server. Check your connection and try again.", "error");
        }
        restore();
    });
}


/* =========================
   5. HOME FEED (index.html)
   Public offers (lend, rent, giveaway) from the backend: GET /posts.
   Anyone logged in can post one: POST /posts.
   Requests stay inside communities.
========================= */

const feed = document.getElementById("feed");

if (feed) {

    const typeInfo = {
        lend:     { label: "Lend",     action: "Request to borrow", icon: "repeat" },
        rent:     { label: "Rent",     action: "Request to rent",   icon: "tag"    },
        giveaway: { label: "Giveaway", action: "Claim",             icon: "gift"   }
    };

    const searchInput = document.getElementById("searchInput");
    const resultCount = document.getElementById("resultCount");
    const emptyState = document.getElementById("emptyState");
    const filterButtons = document.querySelectorAll(".filter");

    let posts = [];            // from GET /posts
    let activeType = "all";    // All / lend / rent / giveaway
    let searchText = "";
    let searchTimer = null;
    const PAGE_SIZE = 50;
    let feedHasMore = false;   // a full page came back: older items exist
    let feedSort = "newest";   // see SORT_OPTIONS below
    let myPoint = null;        // coarse {lat, lng} once known

    /* ----- small helpers ----- */

    // "2h ago", "Yesterday" ...
    function timeAgo(iso) {
        let text = String(iso);
        if (!/[zZ]|[+-]\d\d:?\d\d$/.test(text)) { text += "Z"; }
        const seconds = Math.max(0, (Date.now() - new Date(text).getTime()) / 1000);
        if (seconds < 60) { return "just now"; }
        const minutes = Math.floor(seconds / 60);
        if (minutes < 60) { return minutes + "m ago"; }
        const hours = Math.floor(minutes / 60);
        if (hours < 24) { return hours + "h ago"; }
        const days = Math.floor(hours / 24);
        return days === 1 ? "Yesterday" : days + " days ago";
    }

    /* ----- the "new post" form and the message line (built here, no HTML edits needed) ----- */

    // Sort, Flipkart/Amazon style: Sort is just another chip in
    // the All/Lend/Rent/Giveaway row -- same size and family,
    // icon + "Sort" only, with a dot when a non-default sort or
    // item type is active. Tapping it opens a bottom sheet on
    // phones, a dropdown on desktop, with two sections: item
    // type (All/Lend/Rent/Giveaway, synced with the chips) and
    // sort order. The chips stay for one-tap filtering; the
    // sheet is the one place that shows everything at once.
    const SORT_OPTIONS = [
        { key: "newest", label: "Newest", short: "Newest",
          icon: "clock", desc: "Recently shared first" },
        { key: "nearest", label: "Nearest", short: "Nearest",
          icon: "map-pin", desc: "Closest owners first" },
        { key: "trusted", label: "Most trusted", short: "Trusted",
          icon: "shield-check",
          desc: "Highest owner trust score first" },
        { key: "price_asc", label: "Price: Low to High",
          short: "Price \u2191", icon: "arrow-up-narrow-wide",
          desc: "Free items first" },
        { key: "price_desc", label: "Price: High to Low",
          short: "Price \u2193", icon: "arrow-down-wide-narrow",
          desc: "Priciest rentals first" }
    ];

    const TYPE_OPTIONS = [
        { key: "all", label: "All items", icon: "layout-grid",
          desc: "Lend, rent and giveaways together" },
        { key: "lend", label: "Lend", icon: "repeat",
          desc: "Borrow it, return it" },
        { key: "rent", label: "Rent", icon: "tag",
          desc: "Paid per day" },
        { key: "giveaway", label: "Giveaway", icon: "gift",
          desc: "Free to claim" }
    ];

    const filtersNav = document.querySelector(".filters");
    const filterSortRow = document.createElement("div");
    filterSortRow.className = "filter-sort-row";
    filtersNav.parentNode.insertBefore(filterSortRow, filtersNav);
    filterSortRow.appendChild(filtersNav);
    // Sort chip sits in the chip row itself, right after "All",
    // so it is always visible without scrolling and reads as
    // part of the same family as Lend/Rent/Giveaways.
    const sortChip = document.createElement("button");
    sortChip.type = "button";
    sortChip.className = "filter sort-chip";
    sortChip.id = "sortButton";
    sortChip.setAttribute("aria-haspopup", "dialog");
    sortChip.setAttribute("aria-expanded", "false");
    sortChip.setAttribute("aria-label", "Sort items");
    sortChip.innerHTML =
        '<i data-lucide="arrow-up-down"></i>' +
        '<span>Sort</span>' +
        '<span class="sort-dot" id="sortDot" hidden></span>';
    filtersNav.insertBefore(sortChip, filtersNav.children[1] || null);
    filterSortRow.insertAdjacentHTML(
        "beforeend",
        '<div class="sort-backdrop" id="sortBackdrop" hidden></div>' +
        '<div class="sort-sheet" id="sortSheet" role="dialog" ' +
            'aria-modal="true" aria-label="Sort and filter items" hidden>' +
            '<div class="sort-sheet-handle" aria-hidden="true"></div>' +
            '<h2 class="sort-sheet-title">Sort &amp; show</h2>' +
            '<p class="sort-section-label">Item type</p>' +
            '<div class="sort-options" role="radiogroup" ' +
                'aria-label="Item type">' +
            TYPE_OPTIONS.map(function (option) {
                return '<button type="button" class="sort-option" ' +
                    'role="radio" aria-checked="false" ' +
                    'data-type-option="' + option.key + '">' +
                    '<i data-lucide="' + option.icon + '"></i>' +
                    '<span class="sort-option-text">' +
                        '<span class="sort-option-label">' +
                            option.label + '</span>' +
                        '<span class="sort-option-desc">' +
                            option.desc + '</span>' +
                    '</span>' +
                    '<i data-lucide="check" class="sort-check"></i>' +
                '</button>';
            }).join("") +
            '</div>' +
            '<p class="sort-section-label">Sort by</p>' +
            '<div class="sort-options" role="radiogroup" ' +
                'aria-label="Sort order">' +
            SORT_OPTIONS.map(function (option) {
                return '<button type="button" class="sort-option" ' +
                    'role="radio" aria-checked="false" ' +
                    'data-sort-option="' + option.key + '">' +
                    '<i data-lucide="' + option.icon + '"></i>' +
                    '<span class="sort-option-text">' +
                        '<span class="sort-option-label">' +
                            option.label + '</span>' +
                        '<span class="sort-option-desc">' +
                            option.desc + '</span>' +
                    '</span>' +
                    '<i data-lucide="check" class="sort-check"></i>' +
                '</button>';
            }).join("") +
            '</div>' +
        '</div>');
    feed.insertAdjacentHTML(
        "beforebegin",
        '<p id="homeNotice" class="community-notice" role="status" hidden></p>' +
        '<form class="inline-form" id="homePostForm" hidden novalidate>' +
            '<h2>Share something with everyone</h2>' +
            '<p class="note">Public posts can be seen by every ShareKart member.</p>' +
            '<label for="homeTitle">What is it?</label>' +
            '<input id="homeTitle" type="text" maxlength="150" placeholder="e.g. Canon DSLR camera">' +
            '<label for="homeDescription">Details</label>' +
            '<textarea id="homeDescription" rows="3" maxlength="2000" placeholder="Condition, when it is available, where to pick it up"></textarea>' +
            '<label for="homeTerms">What do you want to do with it?</label>' +
            '<select id="homeTerms">' +
                '<option value="lend">Lend it</option>' +
                '<option value="rent">Rent it out</option>' +
                '<option value="giveaway">Give it away</option>' +
            '</select>' +
            '<div id="homePriceField" hidden>' +
                '<label for="homePrice">Price per day (\u20B9)</label>' +
                '<input id="homePrice" type="number" min="0" step="1" inputmode="decimal" placeholder="e.g. 50">' +
            '</div>' +
            itemPhotoFieldHtml("home", "Photo of the item") +
            '<p class="form-message" id="homeFormMessage" aria-live="polite"></p>' +
            '<div class="form-actions">' +
                '<button type="submit" class="mini-btn primary">Post</button>' +
                '<button type="button" class="mini-btn" id="homeCancel">Cancel</button>' +
            '</div>' +
        '</form>'
    );

    const notice = document.getElementById("homeNotice");
    const postForm = document.getElementById("homePostForm");
    // Chosen item photo (data URLs), filled by the shared picker.
    const homePhoto = { image: null, image_thumb: null };
    const resetHomePhoto = attachItemPhotoPicker(
        document.getElementById("homePhotoField"), homePhoto);

    function notify(text, type) {
        // Toasts float above the page, so feedback is visible
        // wherever the user has scrolled to.
        notice.hidden = true;
        if (text) { toast(text, type); }
    }

    function openForm() {
        notify("");
        postForm.hidden = false;
        window.scrollTo({ top: 0, behavior: "smooth" });
        document.getElementById("homeTitle").focus();
    }

    function closeForm() {
        postForm.reset();
        resetHomePhoto();
        document.getElementById("homePriceField").hidden = true;
        document.getElementById("homeFormMessage").textContent = "";
        postForm.hidden = true;
    }

    /* ----- talking to the backend ----- */

    async function loadPosts(append) {
        const asked = searchText.trim();
        const type = activeType;
        const sort = feedSort;
        const point = myPoint;
        // Filter on the SERVER: filtering page 1 in the browser hid
        // older rentals/giveaways behind newer lends.
        const params = new URLSearchParams({
            limit: String(PAGE_SIZE),
            offset: String(append ? posts.length : 0)
        });
        if (asked) { params.set("q", asked); }
        if (type !== "all") { params.set("terms", type); }
        if (sort !== "newest") { params.set("sort", sort); }
        if (sort === "nearest" && point) {
            params.set("lat", String(point.lat));
            params.set("lng", String(point.lng));
        }
        const data = await api("/posts?" + params.toString());
        // A slower earlier search must not overwrite newer results.
        if (data && asked === searchText.trim() && type === activeType
                && sort === feedSort) {
            posts = append ? posts.concat(data) : data;
            feedHasMore = data.length === PAGE_SIZE;
        }
    }

    async function refreshFeed() {
        try {
            await loadPosts();
        } catch (error) {
            // A retry button beats a dead-end error, especially
            // while the free server is still waking up.
            if (!posts.length) {
                emptyState.hidden = true;
                resultCount.textContent = "";
                showLoadError(feed, error.message, refreshFeed);
                return;
            }
            notify(error.message, "error");
        }
        renderFeed();
    }

    // Requesting an item happens in the shared detail sheet
    // (openItemDetail), which shows the guidelines first.

    // Delete your own post -> DELETE /posts/{id}
    async function deletePost(id, button) {
        if (!window.confirm("Delete this post? This cannot be undone.\n\nIts requests, chats and tracking history will also be removed.")) { return; }
        const restore = setBusy(button, "Deleting\u2026");
        try {
            await api("/posts/" + id, { method: "DELETE" });
            await loadPosts();
            renderFeed();
            notify("Post deleted.", "success");
        } catch (error) {
            notify(error.message, "error");
            restore();
        }
    }

    // Share a new item -> POST /posts
    async function submitPost() {

        const message = document.getElementById("homeFormMessage");
        const title = document.getElementById("homeTitle").value.trim();
        const description = document.getElementById("homeDescription").value.trim();
        const terms = document.getElementById("homeTerms").value;

        if (title.length < 3) {
            markInvalid(document.getElementById("homeTitle"), message,
                "Please enter a title of at least 3 characters.");
            return;
        }

        if (homePhoto.processing) {
            showMessage(message, "Your photo is still preparing. Give it a second, then post.", "error");
            return;
        }
        const body = { title: title, description: description || null, terms: terms };
        if (homePhoto.image) {
            body.image = homePhoto.image;
            body.image_thumb = homePhoto.image_thumb;
        }

        if (terms === "rent") {
            const priceInput = document.getElementById("homePrice");
            if (!validRentPrice(priceInput.value)) {
                markInvalid(priceInput, message,
                    "Enter a price per day above \u20B90 (at most 2 decimal places). Choose Lend or Giveaway if it is free.");
                return;
            }
            body.price = Number(priceInput.value);
        }

        const restore = setBusy(postForm.querySelector("button[type=submit]"), "Posting\u2026");

        try {
            const created = await api("/posts", { method: "POST", body: JSON.stringify(body) });
            if (created) {
                closeForm();
                searchText = "";
                searchInput.value = "";
                await loadPosts();
                renderFeed();
                notify("Posted. Everyone can see it now.", "success");
                window.scrollTo({ top: 0, behavior: "smooth" });
            }
        } catch (error) {
            showMessage(message, error.message, "error");
        } finally {
            restore();
        }
    }

    /* ----- drawing the feed ----- */

    function buildCard(post) {

        const info = typeInfo[post.terms] || typeInfo.lend;
        const id = post.id;

        let main = "";
        if (post.is_mine) {
            main = "";
        } else if (post.i_requested) {
            main = '<button type="button" class="card-action" disabled>Request sent</button>';
        } else {
            main = '<button type="button" class="card-action" data-act="borrow" data-id="' + id + '">' +
                   info.action + '</button>';
        }

        const del = post.is_mine
            ? '<button type="button" class="card-action danger" data-act="delete-post" data-id="' + id +
              '" aria-label="Delete post"><i data-lucide="trash-2"></i><span>Delete</span></button>'
            : '';

        return (
            '<article class="post-card clickable type-' + escapeHtml(post.terms || "lend") + '"' + cardAttrs(post) + '>' +
                postThumbHtml(post, info) +
                '<div class="post-body">' +
                    cardTitle(post) +
                    locationLineHtml(post) +
                    '<p class="post-desc">' + escapeHtml(post.description || "") + '</p>' +
                    '<div class="post-meta">' +
                        avatarHtml(post.author_name, post.author_avatar) +
                        '<a class="user-link" href="profile.html#' + post.author_id + '">' + escapeHtml(post.is_mine ? "You" : post.author_name) + '</a>' +
                        authorTrustHtml(post) +
                        '<span>&middot;</span>' +
                        '<span>' + escapeHtml(timeAgo(post.created_at)) + '</span>' +
                    '</div>' +
                    '<div class="card-actions">' + main + del + '</div>' +
                '</div>' +
            '</article>'
        );
    }

    // "Load more" sits under the feed; shown only when a full page
    // came back, so the count never silently truncates at 50.
    feed.insertAdjacentHTML("afterend",
        '<p class="load-more-row"><button type="button" class="mini-btn" ' +
        'id="feedLoadMore" hidden>Load more items</button></p>');
    const feedLoadMore = document.getElementById("feedLoadMore");
    feedLoadMore.addEventListener("click", async function () {
        const restore = setBusy(feedLoadMore, "Loading\u2026");
        try {
            await loadPosts(true);
            renderFeed();
        } catch (error) {
            notify(error.message, "error");
        } finally {
            restore();
        }
    });

    function renderFeed() {

        feed.innerHTML = posts.map(buildCard).join("");

        emptyState.textContent = searchText.trim() || activeType !== "all"
            ? "No items match your search or filter. Try clearing the search."
            : (window.matchMedia("(max-width: 900px)").matches
                ? "Nothing shared yet. Tap + to share the first item, or join a community to see items shared there."
                : "Nothing shared yet. Tap Post to share the first item, or join a community to see items shared there.");
        emptyState.hidden = posts.length !== 0;

        resultCount.textContent =
            posts.length + (posts.length === 1 ? " item" : " items") +
            (feedHasMore ? " (more below)" : "");
        feedLoadMore.hidden = !feedHasMore;

        renderIcons();
    }

    /* ----- events ----- */

    feed.addEventListener("click", function (event) {
        const button = event.target.closest("button[data-act]");
        if (!button) { return; }
        const id = Number(button.dataset.id);
        if (button.dataset.act === "borrow") {
            const post = posts.find(function (p) { return p.id === id; });
            if (post) { openItemDetail(post, button, true); }
        }
        if (button.dataset.act === "delete-post") { deletePost(id, button); }
    });

    makeCardsClickable(feed, function (id) {
        return posts.find(function (p) { return p.id === id; });
    });

    // Sort sheet logic. "Nearest" uses the saved coarse point
    // if sharing is on, otherwise asks the browser (choosing it
    // is the permission moment). Nothing is stored by sorting
    // alone; only the sort choice is remembered.
    const sortButton = document.getElementById("sortButton");
    // Re-queried in paintSort: setBusy rewrites the button's
    // innerHTML while locating, detaching the old dot span.
    const sortSheet = document.getElementById("sortSheet");
    const sortBackdrop = document.getElementById("sortBackdrop");
    const sortOptionButtons = sortSheet.querySelectorAll(
        "[data-sort-option]");
    const typeOptionButtons = sortSheet.querySelectorAll(
        "[data-type-option]");

    function paintSort() {
        const active = SORT_OPTIONS.find(function (option) {
            return option.key === feedSort;
        }) || SORT_OPTIONS[0];
        const activeTypeOption = TYPE_OPTIONS.find(function (option) {
            return option.key === activeType;
        }) || TYPE_OPTIONS[0];
        // Dot = something non-default is shaping the feed, whether
        // it was chosen in the sheet or via the chips.
        const shaped = feedSort !== "newest" || activeType !== "all";
        const sortDot = document.getElementById("sortDot");
        if (sortDot) { sortDot.hidden = !shaped; }
        sortButton.classList.toggle("sort-active", shaped);
        sortButton.setAttribute(
            "aria-label", "Sort and filter items, showing " +
            activeTypeOption.label + ", sorted by " + active.label);
        sortOptionButtons.forEach(function (button) {
            const isActive = button.dataset.sortOption === feedSort;
            button.classList.toggle("active", isActive);
            button.setAttribute("aria-checked", String(isActive));
        });
        typeOptionButtons.forEach(function (button) {
            const isActive = button.dataset.typeOption === activeType;
            button.classList.toggle("active", isActive);
            button.setAttribute("aria-checked", String(isActive));
        });
    }

    // One place that changes the item type, so the chips and the
    // sheet can never disagree.
    function chooseType(type) {
        activeType = type;
        filterButtons.forEach(function (button) {
            const isActive = button.dataset.filter === type;
            button.classList.toggle("active", isActive);
            button.setAttribute("aria-pressed", String(isActive));
        });
        paintSort();
        refreshFeed();   // terms filter runs on the server
    }

    function openSortSheet() {
        sortBackdrop.hidden = false;
        sortSheet.hidden = false;
        sortButton.setAttribute("aria-expanded", "true");
        document.body.classList.add("modal-open");
        renderIcons();
        const selected = sortSheet.querySelector(
            '[data-sort-option="' + feedSort + '"]');
        if (selected) { selected.focus(); }
    }

    function closeSortSheet() {
        if (sortSheet.hidden) { return; }
        sortBackdrop.hidden = true;
        sortSheet.hidden = true;
        sortButton.setAttribute("aria-expanded", "false");
        document.body.classList.remove("modal-open");
        sortButton.focus();
    }

    sortButton.addEventListener("click", function () {
        if (sortSheet.hidden) { openSortSheet(); }
        else { closeSortSheet(); }
    });
    sortBackdrop.addEventListener("click", closeSortSheet);
    document.addEventListener("keydown", function (event) {
        if (event.key === "Escape") { closeSortSheet(); }
    });

    function rememberSort() {
        try {
            localStorage.setItem("sharekart_feed_sort", feedSort);
        } catch (error) { /* private mode: choice lasts the visit */ }
    }

    function chooseSort(sort) {
        feedSort = sort;
        paintSort();
        rememberSort();
        refreshFeed();
    }

    async function savedPoint() {
        const saved = await api("/me/location").catch(function () {
            return null;
        });
        return (saved && saved.share_location)
            ? { lat: saved.approx_lat, lng: saved.approx_lng }
            : null;
    }

    sortOptionButtons.forEach(function (button) {
        button.addEventListener("click", async function () {
            const sort = button.dataset.sortOption;
            closeSortSheet();
            if (sort === feedSort) { return; }
            if (sort !== "nearest") { chooseSort(sort); return; }
            const restore = setBusy(sortButton, "Locating\u2026");
            try {
                if (!myPoint) { myPoint = await savedPoint(); }
                if (!myPoint) { myPoint = await browserLocation(); }
                chooseSort("nearest");
            } catch (error) {
                toast(error.message +
                    " Add your area in your profile, or allow " +
                    "location permission and choose Nearest again.",
                    "error");
            } finally {
                restore();
                paintSort();
            }
        });
    });

    // Restore last visit's sort choice. Price/trusted/newest
    // restore directly; Nearest only from a saved sharing
    // point -- never prompt for location on page load; without
    // a saved point the feed stays Newest and choosing Nearest
    // in the sheet asks.
    paintSort();
    let wantedSort = "newest";
    try {
        const saved = localStorage.getItem("sharekart_feed_sort");
        if (SORT_OPTIONS.some(function (o) { return o.key === saved; })) {
            wantedSort = saved;
        }
    } catch (error) { /* ignore */ }
    let sortReady = Promise.resolve();
    if (wantedSort === "nearest") {
        sortReady = savedPoint().then(function (point) {
            if (point) {
                myPoint = point;
                feedSort = "nearest";
                paintSort();
            }
        });
    } else if (wantedSort !== "newest") {
        feedSort = wantedSort;
        paintSort();
    }

    filterButtons.forEach(function (button) {
        button.addEventListener("click", function () {
            chooseType(button.dataset.filter);
        });
    });

    typeOptionButtons.forEach(function (button) {
        button.addEventListener("click", function () {
            closeSortSheet();
            if (button.dataset.typeOption !== activeType) {
                chooseType(button.dataset.typeOption);
            }
        });
    });

    // Search the backend 0.25 seconds after you stop typing
    searchInput.addEventListener("input", function () {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(function () {
            searchText = searchInput.value;
            refreshFeed();
        }, 250);
    });

    // The "Post" button in the top bar and the round + button on phones
    document.querySelectorAll(".topbar .post-button, .bottom-post").forEach(function (button) {
        button.addEventListener("click", function (event) {
            event.preventDefault();
            openForm();
        });
    });

    postForm.addEventListener("submit", function (event) {
        event.preventDefault();
        submitPost();
    });

    document.getElementById("homeCancel").addEventListener("click", closeForm);

    // Show the price box only when "Rent it out" is chosen
    document.getElementById("homeTerms").addEventListener("change", function (event) {
        document.getElementById("homePriceField").hidden = event.target.value !== "rent";
    });

    attachCounter(document.getElementById("homeDescription"));

    // Other pages link to index.html#post to start a post.
    if (window.location.hash === "#post") { openForm(); }

    // Skeleton cards while the first load runs: they hold the same
    // shape as real cards, so the page does not jump when data lands.
    // aria-hidden because screen readers get the status text instead.
    feed.innerHTML =
        '<p class="visually-hidden" role="status">Loading items...</p>' +
        Array(6).fill(
            '<article class="post-card skeleton-card" aria-hidden="true">' +
                '<div class="post-thumb skeleton-block"></div>' +
                '<div class="post-body">' +
                    '<div class="skeleton-line skeleton-title"></div>' +
                    '<div class="skeleton-line"></div>' +
                    '<div class="skeleton-line skeleton-short"></div>' +
                '</div>' +
            '</article>'
        ).join("");
    sortReady.then(refreshFeed);
}


/* =========================
   6. COMMUNITIES PAGE (communities.html)
   Real data from the FastAPI backend.
========================= */

const communityApp = document.getElementById("communityApp");

if (communityApp) {

    const listView = document.getElementById("communityList");
    const detailView = document.getElementById("communityDetail");
    const grid = document.getElementById("communityGrid");
    const emptyState = document.getElementById("communityEmpty");
    const resultCount = document.getElementById("resultCount");
    const searchInput = document.getElementById("searchInput");
    const tabButtons = document.querySelectorAll("[data-ctab]");

    // Labels and icons for the three kinds of offers
    const typeInfo = {
        lend:     { label: "Lend",     action: "Request to borrow", icon: "repeat" },
        rent:     { label: "Rent",     action: "Request to rent",   icon: "tag"    },
        giveaway: { label: "Giveaway", action: "Claim",             icon: "gift"   }
    };

    // What the page remembers while you use it
    let communities = [];     // from GET /communities
    let posts = [];           // from GET /communities/{id}/posts
    let joinRequests = [];    // from GET /communities/{id}/requests (admins only)
    let tab = "mine";         // "mine" or "discover"
    let query = "";           // what is typed in the search box
    let openId = null;        // which community is open (null = the list)
    let detailTab = "offers"; // "offers", "requests" or "members"
    let members = [];         // from GET /communities/{id}/members
    let postFormOpen = false;
    const communityPhoto = { image: null, image_thumb: null };
    function clearCommunityPhoto() {
        communityPhoto._gen = (communityPhoto._gen || 0) + 1;
        communityPhoto.image = null;
        communityPhoto.image_thumb = null;
        communityPhoto.processing = false;
    }
    let searchTimer = null;
    let offersByPost = {};    // postId -> people who offered help (opened by the asker)
    let detailError = null;   // set when a community fails to load (shows Retry)

    /* ----- small helpers ----- */

    function findCommunity(id) {
        return communities.find(function (c) { return c.id === id; });
    }

    function initials(name) {
        return name
            .split(" ")
            .map(function (part) { return part.charAt(0); })
            .join("")
            .slice(0, 2)
            .toUpperCase();
    }

    function prettyKind(kind) {
        return kind.charAt(0).toUpperCase() + kind.slice(1);
    }

    // "2h ago", "Yesterday" ...
    function timeAgo(iso) {
        let text = String(iso);
        if (!/[zZ]|[+-]\d\d:?\d\d$/.test(text)) { text += "Z"; }
        const seconds = Math.max(0, (Date.now() - new Date(text).getTime()) / 1000);
        if (seconds < 60) { return "just now"; }
        const minutes = Math.floor(seconds / 60);
        if (minutes < 60) { return minutes + "m ago"; }
        const hours = Math.floor(minutes / 60);
        if (hours < 24) { return hours + "h ago"; }
        const days = Math.floor(hours / 24);
        return days === 1 ? "Yesterday" : days + " days ago";
    }

    // The coloured message line at the top of the page
    communityApp.insertAdjacentHTML(
        "afterbegin",
        '<p id="communityNotice" class="community-notice" role="status" hidden></p>'
    );
    const notice = document.getElementById("communityNotice");

    function notify(text, type) {
        // Toasts float above the page, so feedback is visible
        // wherever the user has scrolled to.
        notice.hidden = true;
        if (text) { toast(text, type); }
    }

    const communitySwitch = document.querySelector(".community-switch");

    function setActiveTab(newTab) {
        tab = newTab;
        // The sliding thumb follows via CSS transform only.
        if (communitySwitch) {
            communitySwitch.dataset.active = tab;
        }
        tabButtons.forEach(function (button) {
            const isActive = button.dataset.ctab === tab;
            button.classList.toggle("active", isActive);
            button.setAttribute("aria-pressed", String(isActive));
        });
    }

    // Count badges on the switch. One light request per side
    // (server-cached); a full page reads as "100+".
    async function loadCommunityCounts() {
        try {
            const results = await Promise.all([
                api("/communities?mine=true&limit=100"),
                api("/communities?discover=true&limit=100")
            ]);
            [["mine", results[0]], ["discover", results[1]]]
                .forEach(function (pair) {
                    const badge = document.querySelector(
                        '[data-count="' + pair[0] + '"]');
                    if (!badge || !pair[1]) { return; }
                    badge.textContent = pair[1].length >= 100
                        ? "100+" : String(pair[1].length);
                    badge.hidden = false;
                });
        } catch (error) { /* badges are decoration; list still works */ }
    }

    // The page shows one of three views at a time
    function showView(name) {
        listView.hidden = name !== "list";
        detailView.hidden = name !== "detail";
        document.getElementById("communityForm").hidden = name !== "form";
    }

    /* ----- the "create community" form (built here, no HTML edits needed) ----- */

    communityApp.insertAdjacentHTML(
        "beforeend",
        '<section id="communityForm" hidden>' +
            '<button type="button" class="back-link" data-act="back">' +
                '<i data-lucide="arrow-left"></i> Communities</button>' +
            '<form class="inline-form" id="newCommunityForm" novalidate>' +
                '<h2>Create a community</h2>' +
                '<p class="note">You become its admin and can approve people who want to join.</p>' +
                '<label for="cName">Name</label>' +
                '<input id="cName" type="text" maxlength="150" placeholder="e.g. XYZ College">' +
                '<label for="cKind">Type</label>' +
                '<select id="cKind">' +
                    '<option value="college">College</option>' +
                    '<option value="hostel">Hostel</option>' +
                    '<option value="department">Department</option>' +
                    '<option value="club">Club</option>' +
                    '<option value="neighborhood">Neighborhood</option>' +
                '</select>' +
                '<label for="cDescription">Description</label>' +
                '<textarea id="cDescription" rows="3" maxlength="1000" ' +
                    'placeholder="Who is this community for?"></textarea>' +
                '<label for="cJoin">Who can join?</label>' +
                '<select id="cJoin">' +
                    '<option value="open">Anyone, instantly</option>' +
                    '<option value="approval">Only people I approve</option>' +
                '</select>' +
                '<p class="form-message" id="communityFormMessage" aria-live="polite"></p>' +
                '<div class="form-actions">' +
                    '<button type="submit" class="mini-btn primary">Create community</button>' +
                    '<button type="button" class="mini-btn" data-act="back">Cancel</button>' +
                '</div>' +
            '</form>' +
        '</section>'
    );

    listView.querySelector(".content-head").insertAdjacentHTML(
        "beforeend",
        '<button type="button" class="mini-btn primary" data-act="new-community">+ Create community</button>'
    );

    /* ----- talking to the backend ----- */

    const COMM_PAGE = 50;
    let commHasMore = false;
    async function loadCommunities(append) {
        const asked = query.trim();
        const forTab = tab;
        // Mine/Discover filter on the SERVER before pagination;
        // filtering page 1 in the browser hid joined communities
        // that sorted beyond the first 50.
        const params = new URLSearchParams({
            limit: String(COMM_PAGE),
            offset: String(append ? communities.length : 0)
        });
        if (asked) { params.set("q", asked); }
        else if (forTab === "mine") { params.set("mine", "true"); }
        else { params.set("discover", "true"); }
        const data = await api("/communities?" + params.toString());
        if (data && asked === query.trim() && forTab === tab) {
            communities = append ? communities.concat(data) : data;
            commHasMore = data.length === COMM_PAGE;
        }
    }

    async function loadDetailData() {
        const id = openId;   // discard results if user moved on
        const c = findCommunity(id);
        detailError = null;
        try {
            const loadedPosts = (await api(
                "/communities/" + id + "/posts?limit=100")) || [];
            const loadedMembers = (await api("/communities/" + id + "/members")) || [];
            const loadedRequests = (c && c.my_role === "admin")
                ? ((await api("/communities/" + id + "/requests")) || [])
                : [];
            if (id !== openId) { return; }
            posts = loadedPosts;
            members = loadedMembers;
            joinRequests = loadedRequests;
        } catch (error) {
            if (id !== openId) { return; }
            posts = [];
            members = [];
            joinRequests = [];
            detailError = error.message;
        }
    }

    /* ----- list view ----- */

    function actionButton(c) {
        if (c.my_status === "active") {
            return '<button type="button" class="card-action" data-act="open" data-id="' + c.id + '">Open</button>';
        }
        if (c.my_status === "pending") {
            return '<button type="button" class="card-action" disabled>Request pending</button>';
        }
        return c.join_mode === "open"
            ? '<button type="button" class="card-action" data-act="join" data-id="' + c.id + '">Join</button>'
            : '<button type="button" class="card-action" data-act="request" data-id="' + c.id + '">Request to join</button>';
    }

    grid.insertAdjacentHTML("afterend",
        '<p class="load-more-row"><button type="button" class="mini-btn" ' +
        'id="commLoadMore" hidden>Load more communities</button></p>');
    const commLoadMore = document.getElementById("commLoadMore");
    commLoadMore.addEventListener("click", async function () {
        const restore = setBusy(commLoadMore, "Loading\u2026");
        try {
            await loadCommunities(true);
            renderList();
        } catch (error) {
            notify(error.message, "error");
        } finally {
            restore();
        }
    });

    function renderList() {

        const q = query.trim();
        const items = communities;   // already filtered server-side

        grid.innerHTML = items.map(function (c) {
            return (
                '<article class="community-card">' +
                    '<div class="c-top">' +
                        '<span class="c-logo">' + escapeHtml(initials(c.name)) + '</span>' +
                        '<div>' +
                            '<h3>' + escapeHtml(c.name) +
                                (c.my_role === "admin" ? '<span class="role-badge">Admin</span>' : '') +
                            '</h3>' +
                            '<p class="c-meta">' + escapeHtml(prettyKind(c.kind)) + ' &middot; ' +
                                (c.member_count || 0).toLocaleString() + ' members</p>' +
                        '</div>' +
                    '</div>' +
                    '<p class="c-desc">' + escapeHtml(c.description || "") + '</p>' +
                    actionButton(c) +
                '</article>'
            );
        }).join("");

        if (q !== "") {
            emptyState.textContent = "No communities match your search.";
        } else if (tab === "mine") {
            emptyState.textContent = "You have not joined a community yet. Open the Discover tab, or create your own.";
        } else {
            emptyState.textContent = "No other communities yet. Create the first one!";
        }

        emptyState.hidden = items.length !== 0;
        // Restart the entrance transition so switching tabs feels
        // like the content follows the thumb.
        grid.classList.remove("community-grid-enter");
        void grid.offsetWidth;
        grid.classList.add("community-grid-enter");
        resultCount.textContent = items.length +
            (items.length === 1 ? " community" : " communities") +
            (commHasMore ? " (more below)" : "");
        commLoadMore.hidden = !commHasMore;

        renderIcons();
    }

    async function refreshList() {
        try {
            await loadCommunities();
        } catch (error) {
            if (!communities.length) {
                emptyState.hidden = true;
                resultCount.textContent = "";
                showLoadError(grid, error.message, refreshList);
                return;
            }
            notify(error.message, "error");
        }
        renderList();
    }

    function showList() {
        openId = null;
        postFormOpen = false;
        showView("list");
        refreshList();
    }

    /* ----- one community ----- */

    // Buttons at the bottom of a post card. What you see depends on who you are.
    function postButtons(post, c) {

        const id = post.id;
        const canDelete = post.is_mine || (c && c.my_role === "admin");
        let main = "";

        if (post.kind === "offer") {
            const info = typeInfo[post.terms] || typeInfo.lend;
            if (post.is_mine) {
                main = "";
            } else if (post.i_requested) {
                main = '<button type="button" class="card-action" disabled>Request sent</button>';
            } else {
                main = '<button type="button" class="card-action" data-act="borrow" data-id="' + id + '">' +
                    info.action + '</button>';
            }
        } else {
            if (post.is_mine) {
                main = post.offer_count > 0
                    ? '<button type="button" class="card-action" data-act="view-offers" data-id="' + id + '">' +
                        (offersByPost[id] ? 'Hide offers' : 'View offers (' + post.offer_count + ')') + '</button>'
                    : '<button type="button" class="card-action" disabled>No offers yet</button>';
            } else if (post.i_offered) {
                main = '<button type="button" class="card-action" disabled>Offer sent</button>';
            } else {
                main = '<button type="button" class="card-action" data-act="help" data-id="' + id + '">Offer help</button>';
            }
        }

        const del = canDelete
            ? '<button type="button" class="card-action danger" data-act="delete-post" data-id="' + id +
              '" aria-label="Delete post"><i data-lucide="trash-2"></i><span>Delete</span></button>'
            : '';

        return '<div class="card-actions">' + main + del + '</div>';
    }

    // The list of people who offered help (only the asker can open it)
    function offersList(post) {
        const offers = offersByPost[post.id];
        if (!offers) { return ""; }
        return '<div class="offer-list">' + offers.map(function (o) {
            return (
                '<div class="offer-row">' +
                    avatarHtml(o.helper_name, o.helper_avatar) +
                    '<div class="grow"><strong>' + escapeHtml(o.helper_name) + '</strong>' +
                        '<p class="note">' + escapeHtml(o.message || "Happy to help!") + '</p></div>' +
                    '<a class="mini-btn" href="messages.html#o' + o.id + '">Chat</a>' +
                '</div>'
            );
        }).join("") + '</div>';
    }

    function offerCard(post, c) {

        const info = typeInfo[post.terms] || typeInfo.lend;

        return (
            '<article class="post-card clickable type-' + escapeHtml(post.terms || "lend") + '"' + cardAttrs(post) + '>' +
                postThumbHtml(post, info) +
                '<div class="post-body">' +
                    cardTitle(post) +
                    locationLineHtml(post) +
                    '<p class="post-desc">' + escapeHtml(post.description || "") + '</p>' +
                    '<div class="post-meta">' +
                        avatarHtml(post.author_name, post.author_avatar) +
                        '<a class="user-link" href="profile.html#' + post.author_id + '">' + escapeHtml(post.is_mine ? "You" : post.author_name) + '</a>' +
                        authorTrustHtml(post) +
                        '<span>&middot;</span><span>' + escapeHtml(timeAgo(post.created_at)) + '</span>' +
                    '</div>' +
                    postButtons(post, c) +
                '</div>' +
            '</article>'
        );
    }

    function requestCard(post, c) {
        return (
            '<article class="post-card type-request">' +
                postThumbHtml(post, { label: "Request", icon: "hand-helping" }) +
                '<div class="post-body">' +
                    '<h3>' + escapeHtml(post.title) + '</h3>' +
                    locationLineHtml(post) +
                    '<p class="post-desc">' + escapeHtml(post.description || "") + '</p>' +
                    '<div class="post-meta">' +
                        avatarHtml(post.author_name, post.author_avatar) +
                        '<a class="user-link" href="profile.html#' + post.author_id + '">' + escapeHtml(post.is_mine ? "You" : post.author_name) + '</a>' +
                        authorTrustHtml(post) +
                        '<span>&middot;</span><span>' + escapeHtml(timeAgo(post.created_at)) + '</span>' +
                    '</div>' +
                    postButtons(post, c) +
                    offersList(post) +
                '</div>' +
            '</article>'
        );
    }

    function adminPanel() {

        const rows = joinRequests.map(function (person) {
            return (
                '<div class="member-row">' +
                    avatarHtml(person.name, person.avatar, "avatar avatar-lg") +
                    '<div class="grow"><strong>' + escapeHtml(person.name) + '</strong><br>' +
                        '<span class="note">' + escapeHtml(person.email) + '</span></div>' +
                    '<button type="button" class="mini-btn primary" data-act="approve" data-uid="' + person.user_id + '">Approve</button>' +
                    '<button type="button" class="mini-btn" data-act="decline" data-uid="' + person.user_id + '">Decline</button>' +
                '</div>'
            );
        }).join("");

        return (
            '<section class="admin-panel">' +
                '<h2>Admin: join requests (' + joinRequests.length + ')</h2>' +
                (rows || '<p class="note">No one is waiting for approval.</p>') +
            '</section>'
        );
    }

    function postFormHtml() {

        const isOffer = detailTab === "offers";

        return (
            '<form class="inline-form" id="postForm" novalidate>' +
                '<h2>' + (isOffer ? 'New offer' : 'New request') + '</h2>' +
                '<label for="postTitle">Title</label>' +
                '<input id="postTitle" type="text" maxlength="150" placeholder="' +
                    (isOffer ? 'e.g. Canon DSLR camera' : 'e.g. Need a drafter for Friday') + '">' +
                '<label for="postDescription">Description</label>' +
                '<textarea id="postDescription" rows="3" maxlength="2000" placeholder="Add any details"></textarea>' +
                (isOffer
                    ? '<label for="postTerms">What do you want to do with it?</label>' +
                      '<select id="postTerms">' +
                          '<option value="lend">Lend it</option>' +
                          '<option value="rent">Rent it out</option>' +
                          '<option value="giveaway">Give it away</option>' +
                      '</select>' +
                      '<div id="priceField" hidden>' +
                          '<label for="postPrice">Price per day (\u20B9)</label>' +
                          '<input id="postPrice" type="number" min="0" step="1" inputmode="decimal" placeholder="e.g. 50">' +
                      '</div>'
                    : '') +
                itemPhotoFieldHtml("post", isOffer ? "Photo of the item" : "Photo (optional)") +
                '<p class="form-message" id="postFormMessage" aria-live="polite"></p>' +
                '<div class="form-actions">' +
                    '<button type="submit" class="mini-btn primary">Post</button>' +
                    '<button type="button" class="mini-btn" data-act="cancel-post">Cancel</button>' +
                '</div>' +
            '</form>'
        );
    }

    // The people in this community (admins first)
    function membersHtml() {

        if (!members.length) {
            return '<p class="empty-state">No members yet.</p>';
        }

        return '<section class="member-list" aria-label="Members">' + members.map(function (m) {
            return (
                '<div class="member-row">' +
                    avatarHtml(m.name, m.avatar, "avatar avatar-lg") +
                    '<div class="grow">' +
                        '<a class="user-link" href="profile.html#' + m.user_id + '"><strong>' +
                            escapeHtml(m.is_me ? m.name + " (you)" : m.name) + '</strong></a><br>' +
                        '<span class="note">Joined ' + escapeHtml(formatDate(m.joined_at)) + '</span>' +
                    '</div>' +
                    (m.role === "admin" ? '<span class="role-badge">Admin</span>' : '') +
                '</div>'
            );
        }).join("") + '</section>';
    }

    function renderDetail() {

        // Preserve an in-progress post draft: approving a join
        // request or toggling offers re-renders the whole view and
        // used to discard typed title/description/terms/price.
        const draft = {};
        ["postTitle", "postDescription", "postTerms", "postPrice"].forEach(function (id) {
            const el = document.getElementById(id);
            if (el) { draft[id] = el.value; }
        });

        const c = findCommunity(openId);

        if (!c) {
            showList();
            return;
        }

        const isAdmin = c.my_role === "admin";

        const offers = posts.filter(function (p) { return p.kind === "offer"; });
        const requests = posts.filter(function (p) { return p.kind === "request"; });

        if (detailError) {
            detailView.innerHTML =
                '<button type="button" class="back-link" data-act="back">' +
                    '<i data-lucide="arrow-left"></i> Communities</button>' +
                '<div id="detailErrorBox"></div>';
            renderIcons();
            showLoadError(document.getElementById("detailErrorBox"), detailError,
                async function () { await loadDetailData(); renderDetail(); });
            return;
        }

        const shown = detailTab === "offers" ? offers : requests;
        const feedHtml = shown.length
            ? shown.map(function (p) {
                return (detailTab === "offers" ? offerCard : requestCard)(p, c);
            }).join("")
            : '<p class="empty-state">Nothing here yet. Be the first to post!</p>';

        detailView.innerHTML =
            '<button type="button" class="back-link" data-act="back">' +
                '<i data-lucide="arrow-left"></i> Communities</button>' +

            '<div class="detail-head">' +
                '<span class="c-logo c-logo-lg">' + escapeHtml(initials(c.name)) + '</span>' +
                '<div class="grow">' +
                    '<h1>' + escapeHtml(c.name) +
                        (isAdmin ? '<span class="role-badge">Admin</span>' : '') + '</h1>' +
                    '<p class="c-meta">' + escapeHtml(prettyKind(c.kind)) + ' &middot; ' +
                        (c.member_count || 0).toLocaleString() + ' members</p>' +
                    '<p class="detail-desc">' + escapeHtml(c.description || "") + '</p>' +
                '</div>' +
            '</div>' +

            (isAdmin ? adminPanel() : '') +

            '<div class="tabs">' +
                '<button type="button" class="tab' + (detailTab === "offers" ? ' active' : '') +
                    '" data-dtab="offers">Offers (' + offers.length +
                    (posts.length >= 100 ? "+" : "") + ')</button>' +
                '<button type="button" class="tab' + (detailTab === "requests" ? ' active' : '') +
                    '" data-dtab="requests">Requests (' + requests.length +
                    (posts.length >= 100 ? "+" : "") + ')</button>' +
                '<button type="button" class="tab' + (detailTab === "members" ? ' active' : '') +
                    '" data-dtab="members">Members (' + c.member_count + ')</button>' +
                (detailTab === "members" ? '' :
                    '<button type="button" class="post-button" data-act="new-post"><i data-lucide="plus"></i><span>' +
                        (detailTab === "offers" ? 'New offer' : 'New request') + '</span></button>') +
            '</div>' +

            (postFormOpen && detailTab !== "members" ? postFormHtml() : '') +

            (detailTab === "members"
                ? membersHtml()
                : '<section class="feed" aria-label="Community posts">' + feedHtml + '</section>');

        Object.keys(draft).forEach(function (id) {
            const el = document.getElementById(id);
            if (el) {
                el.value = draft[id];
                if (id === "postTerms") {
                    const priceField = document.getElementById("priceField");
                    if (priceField) { priceField.hidden = el.value !== "rent"; }
                }
            }
        });
        attachCounter(document.getElementById("postDescription"));
        attachItemPhotoPicker(
            document.getElementById("postPhotoField"), communityPhoto);
        renderIcons();
    }

    async function showDetail(id) {
        openId = id;
        detailTab = "offers";
        postFormOpen = false;
        clearCommunityPhoto();
        offersByPost = {};
        notify("");
        showView("detail");
        detailView.innerHTML = '<p class="note">Loading...</p>';
        await loadDetailData();
        if (openId !== id) { return; }
        renderDetail();
        window.scrollTo(0, 0);
    }

    /* ----- actions ----- */

    async function joinCommunity(id, button) {
        const restore = setBusy(button, "Joining\u2026");
        try {
            const result = await api("/communities/" + id + "/join", { method: "POST" });
            if (!result) { restore(); return; }
            if (result.status === "active") {
                // Switch tab BEFORE reloading: the list is filtered
                // server-side, and the just-joined community is no
                // longer in Discover -- showDetail needs it in Mine.
                setActiveTab("mine");
                query = "";
                searchInput.value = "";
                await loadCommunities();
                await showDetail(id);
                loadCommunityCounts();
                notify("You joined the community.", "success");
            } else {
                await loadCommunities();
                renderList();
                notify("Request sent. The admin will review it.", "success");
            }
        } catch (error) {
            notify(error.message, "error");
            restore();
        }
    }

    async function decideRequest(userId, action, button) {
        if (action === "decline" &&
            !window.confirm("Decline this join request? They can request again later.")) { return; }
        const restore = setBusy(button, action === "approve" ? "Approving\u2026" : "Declining\u2026");
        try {
            await api("/communities/" + openId + "/requests/" + userId, {
                method: "PATCH",
                body: JSON.stringify({ action: action })
            });
            await loadCommunities();
            await loadDetailData();
            renderDetail();
            notify(action === "approve" ? "Member approved." : "Request declined.", "success");
        } catch (error) {
            notify(error.message, "error");
            restore();
        }
    }

    // Requesting an item happens in the shared detail sheet
    // (openItemDetail), which shows the guidelines first.

    // Offer help on someone's request -> POST /posts/{id}/offers
    async function offerHelp(id, button) {
        const text = window.prompt("Add a short message (optional, up to 500 characters):", "");
        if (text === null) { return; }
        if (text.trim().length > 500) {
            notify("That message is over 500 characters. Shorten it and try again.", "error");
            return;
        }
        const restore = setBusy(button, "Sending\u2026");
        try {
            const created = await api("/posts/" + id + "/offers", {
                method: "POST",
                body: JSON.stringify({ message: text.trim() || null })
            });

            // Open the chat with the person who asked (messages.html#o5 opens offer 5)
            window.location.href = "messages.html#o" + created.id;
            return;
        } catch (error) {
            notify(error.message, "error");
            restore();
        }
    }

    // The asker opens/closes the list of helpers -> GET /posts/{id}/offers
    async function toggleOffers(id, button) {
        if (offersByPost[id]) {
            delete offersByPost[id];
            renderDetail();
            return;
        }
        const restore = setBusy(button, "Loading\u2026");
        try {
            offersByPost[id] = (await api("/posts/" + id + "/offers")) || [];
            renderDetail();
        } catch (error) {
            notify(error.message, "error");
            restore();
        }
    }

    // Delete a post -> DELETE /posts/{id}
    async function deletePost(id, button) {
        if (!window.confirm("Delete this post? This cannot be undone.\n\nIts requests, chats and tracking history will also be removed.")) { return; }
        const restore = setBusy(button, "Deleting\u2026");
        try {
            await api("/posts/" + id, { method: "DELETE" });
            delete offersByPost[id];
            await loadDetailData();
            renderDetail();
            notify("Post deleted.", "success");
        } catch (error) {
            notify(error.message, "error");
            restore();
        }
    }

    async function submitCommunity(form) {

        const message = document.getElementById("communityFormMessage");
        const name = document.getElementById("cName").value.trim();
        const description = document.getElementById("cDescription").value.trim();

        if (name.length < 3) {
            markInvalid(document.getElementById("cName"), message,
                "Please enter a name of at least 3 characters.");
            return;
        }

        const restore = setBusy(form.querySelector("button[type=submit]"), "Creating\u2026");

        try {
            const created = await api("/communities", {
                method: "POST",
                body: JSON.stringify({
                    name: name,
                    kind: document.getElementById("cKind").value,
                    description: description || null,
                    join_mode: document.getElementById("cJoin").value
                })
            });

            if (created) {
                form.reset();
                showMessage(message, "", "");
                query = "";
                searchInput.value = "";
                setActiveTab("mine");
                await loadCommunities();
                await showDetail(created.id);
                loadCommunityCounts();
                notify("Community created. You are its admin.", "success");
            }
        } catch (error) {
            showMessage(message, error.message, "error");
        } finally {
            restore();
        }
    }

    async function submitPost(form) {

        const message = document.getElementById("postFormMessage");
        const isOffer = detailTab === "offers";
        const title = document.getElementById("postTitle").value.trim();
        const description = document.getElementById("postDescription").value.trim();

        if (title.length < 3) {
            markInvalid(document.getElementById("postTitle"), message,
                "Please enter a title of at least 3 characters.");
            return;
        }

        if (communityPhoto.processing) {
            showMessage(message, "Your photo is still preparing. Give it a second, then post.", "error");
            return;
        }
        const body = {
            title: title,
            description: description || null,
            kind: isOffer ? "offer" : "request"
        };
        if (communityPhoto.image) {
            body.image = communityPhoto.image;
            body.image_thumb = communityPhoto.image_thumb;
        }

        if (isOffer) {
            body.terms = document.getElementById("postTerms").value;
            if (body.terms === "rent") {
                const priceInput = document.getElementById("postPrice");
                if (!validRentPrice(priceInput.value)) {
                    markInvalid(priceInput, message,
                        "Enter a price per day above \u20B90 (at most 2 decimal places). Choose Lend or Giveaway if it is free.");
                    return;
                }
                body.price = Number(priceInput.value);
            }
        }

        const restore = setBusy(form.querySelector("button[type=submit]"), "Posting\u2026");

        try {
            const created = await api("/communities/" + openId + "/posts", {
                method: "POST",
                body: JSON.stringify(body)
            });

            if (created) {
                postFormOpen = false;
                clearCommunityPhoto();
                await loadDetailData();
                renderDetail();
                notify("Posted.", "success");
                window.scrollTo(0, 0);
            }
        } catch (error) {
            showMessage(message, error.message, "error");
        } finally {
            restore();
        }
    }

    /* ----- events ----- */

    communityApp.addEventListener("click", function (event) {

        const tabButton = event.target.closest("[data-dtab]");
        if (tabButton) {
            detailTab = tabButton.dataset.dtab;
            postFormOpen = false;
            clearCommunityPhoto();
            renderDetail();
            return;
        }

        const button = event.target.closest("button[data-act]");
        if (!button) { return; }

        const act = button.dataset.act;

        if (act === "open") { showDetail(Number(button.dataset.id)); }
        if (act === "join" || act === "request") { joinCommunity(Number(button.dataset.id), button); }
        if (act === "back") { notify(""); showList(); }

        if (act === "new-community") {
            notify("");
            showView("form");
            document.getElementById("cName").focus();
            renderIcons();
        }

        if (act === "new-post") {
            postFormOpen = true;
            renderDetail();
            document.getElementById("postTitle").focus();
        }

        if (act === "cancel-post") {
            postFormOpen = false;
            clearCommunityPhoto();
            renderDetail();
        }

        if (act === "approve" || act === "decline") {
            decideRequest(Number(button.dataset.uid), act, button);
        }

        if (act === "borrow") {
            const post = posts.find(function (p) { return p.id === Number(button.dataset.id); });
            if (post) { openItemDetail(post, button, true); }
        }
        if (act === "help") { offerHelp(Number(button.dataset.id), button); }
        if (act === "view-offers") { toggleOffers(Number(button.dataset.id), button); }
        if (act === "delete-post") { deletePost(Number(button.dataset.id), button); }
    });

    makeCardsClickable(communityApp, function (id) {
        return posts.find(function (p) { return p.id === id; });
    });

    communityApp.addEventListener("submit", async function (event) {
        event.preventDefault();
        if (event.target.id === "newCommunityForm") { await submitCommunity(event.target); }
        if (event.target.id === "postForm") { await submitPost(event.target); }
    });

    // Show the price box only when "Rent it out" is chosen
    communityApp.addEventListener("change", function (event) {
        if (event.target.id === "postTerms") {
            document.getElementById("priceField").hidden = event.target.value !== "rent";
        }
    });

    tabButtons.forEach(function (button) {
        button.addEventListener("click", function () {
            setActiveTab(button.dataset.ctab);
            notify("");
            showList();
        });
    });

    // Search the backend 0.25 seconds after you stop typing
    searchInput.addEventListener("input", function () {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(function () {
            query = searchInput.value;
            notify("");
            showList();
        }, 250);
    });

    attachCounter(document.getElementById("cDescription"));
    grid.innerHTML = '<p class="note">Loading communities...</p>';
    setActiveTab(tab);
    loadCommunityCounts();
    refreshList();
}


/* =========================
   7. MESSAGES PAGE (messages.html)
   Real conversations. Two kinds:
     "borrow" = a request to borrow / rent / claim an item (has stages and buttons)
     "offer"  = someone offering to help with a request (chat only)
========================= */

const chatApp = document.getElementById("chatApp");

if (chatApp) {

    // How each stage of a request is shown to the user
    const statusText = {
        pending: "Pending approval",
        approved: "Approved",
        active: "Handed over",
        return_pending: "Return pending",
        returned: "Returned",
        completed: "Completed",
        declined: "Declined",
        cancelled: "Cancelled",
        offer: "Offer to help"
    };

    // Message shown after each action succeeds
    const doneText = {
        approve: "Request approved.",
        decline: "Request declined.",
        handover: "Marked as handed over.",
        return: "Marked as returned.",
        mark_returned: "Marked as returned. Waiting for the owner to confirm.",
        confirm_return: "Return confirmed.",
        cancel: "Request cancelled."
    };

    const list = document.getElementById("conversations");
    const noConversations = document.getElementById("noConversations");
    const searchInput = document.getElementById("searchInput");
    const threadEmpty = document.getElementById("threadEmpty");
    const threadBody = document.getElementById("threadBody");
    const threadAvatar = document.getElementById("threadAvatar");
    const threadProfile = document.getElementById("threadProfile");
    const threadName = document.getElementById("threadName");
    const threadAbout = document.getElementById("threadAbout");
    const threadContext = document.getElementById("threadContext");
    const threadMessages = document.getElementById("threadMessages");
    const chatForm = document.getElementById("chatForm");
    const chatInput = document.getElementById("chatInput");
    const chatBack = document.getElementById("chatBack");

    // What the page remembers while you use it
    let conversations = [];   // borrow requests + help offers, newest first
    let messages = [];        // messages of the open chat
    let activeKey = null;     // "r12" = borrow request 12, "o5" = help offer 5
    let query = "";
    let lastChatError = "";   // stops polling from repeating the same error toast

    /* ----- small helpers ----- */

    function findConversation(key) {
        return conversations.find(function (c) { return c.key === key; });
    }

    // Dates from the server may have no time zone; treat them as UTC
    function toDate(iso) {
        let text = String(iso);
        if (!/[zZ]|[+-]\d\d:?\d\d$/.test(text)) { text += "Z"; }
        return new Date(text);
    }

    // A giveaway is never "returned", so its last stage reads "Given"
    function statusLabel(c) {
        if (c.status === "active" && c.terms === "giveaway") { return "Given"; }
        return statusText[c.status] || c.status;
    }

    // "14:05" for today, "5 Dec, 14:05" for older messages
    function formatTime(iso) {
        const date = toDate(iso);
        const time = date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
        if (date.toDateString() === new Date().toDateString()) { return time; }
        return date.toLocaleDateString([], { day: "numeric", month: "short" }) + ", " + time;
    }

    // Where this conversation's messages live on the server
    function messagesPath(c) {
        return (c.kind === "offer" ? "/offers/" : "/requests/") + c.id + "/messages";
    }

    // messages.html#12 and #r12 open borrow request 12; #o5 opens help offer 5
    function keyFromHash() {
        const raw = window.location.hash.slice(1);
        return /^\d+$/.test(raw) ? "r" + raw : raw;
    }

    // A coloured message line above the chat (built here, no HTML edits needed)
    threadContext.insertAdjacentHTML(
        "beforebegin",
        '<p id="chatNotice" class="community-notice" role="status" hidden></p>'
    );
    const chatNotice = document.getElementById("chatNotice");
    // Optimistic actions in flight, keyed by conversation. Lives
    // outside the conversation objects because polling replaces
    // those every 4s (which used to re-enable the buttons mid-action).
    const pendingActions = new Map();   // key -> optimistic status

    function notify(text, type) {
        // Toasts float above the page, so feedback is visible
        // wherever the user has scrolled to.
        chatNotice.hidden = true;
        if (text) { toast(text, type); }
    }

    /* ----- talking to the backend ----- */

    // Borrow requests and help offers you are part of, newest first
    async function loadConversations() {

        const results = await Promise.all([
            api("/me/requests?limit=200"),
            api("/me/offers?limit=200").catch(function () { return []; })
        ]);

        const borrow = (results[0] || []).map(function (r) {
            return {
                key: "r" + r.id, kind: "borrow", id: r.id,
                name: r.other_name, avatar: r.other_avatar, otherId: r.other_id,
                about: r.post_title,
                status: r.status, owner: r.i_am_owner, terms: r.terms,
                message: r.message, createdAt: r.created_at,
                lastMessage: r.last_message, lastAt: r.last_message_at,
                lastMine: r.last_message_mine
            };
        });

        const offers = (results[1] || []).map(function (o) {
            return {
                key: "o" + o.id, kind: "offer", id: o.id,
                name: o.other_name, avatar: o.other_avatar, otherId: o.other_id,
                about: o.post_title,
                status: "offer", owner: o.i_am_asker, terms: null,
                message: o.message, createdAt: o.created_at,
                lastMessage: o.last_message, lastAt: o.last_message_at,
                lastMine: o.last_message_mine
            };
        });

        // Keep the optimistic status while its action is in flight;
        // the server copy still shows the old one until it lands.
        borrow.forEach(function (c) {
            if (pendingActions.has(c.key)) {
                c.status = pendingActions.get(c.key);
            }
        });
        // Sort by real chat activity, not request creation time.
        conversations = borrow.concat(offers).sort(function (a, b) {
            return toDate(b.lastAt || b.createdAt)
                 - toDate(a.lastAt || a.createdAt);
        });
    }

    // The messages of the open chat
    async function loadMessages(forceBottom) {

        const key = activeKey;
        const c = findConversation(key);
        if (!c) { return; }

        try {
            const data = await api(messagesPath(c));
            if (!data || key !== activeKey) { return; }   // you switched chats meanwhile

            const lastId = function (rows) { return rows.length ? rows[rows.length - 1].id : 0; };
            // Keep not-yet-confirmed optimistic messages: a poll
            // landing mid-send must not make your message vanish.
            // Drop a pending bubble only when the server has MORE
            // copies of that text than we already show confirmed --
            // sending "ok" twice must not let the first server copy
            // swallow the second pending one.
            const confirmed = messages.filter(function (m) { return !m.pending; });
            const pending = messages.filter(function (m) {
                if (!m.pending) { return false; }
                const serverCopies = data.filter(function (row) {
                    return row.mine && row.body === m.body
                        && Math.abs(toDate(row.created_at) - toDate(m.created_at)) < 120000;
                }).length;
                const shownCopies = confirmed.filter(function (row) {
                    return row.mine && row.body === m.body;
                }).length;
                if (serverCopies > shownCopies) {
                    confirmed.push(m);   // account for this twin
                    return false;
                }
                return true;
            });
            const merged = data.concat(pending);
            const changed = forceBottom || merged.length !== messages.length || lastId(data) !== lastId(messages.filter(function (m) { return !m.pending; }));

            messages = merged;
            if (changed) { renderMessages(forceBottom); }
            lastChatError = "";
        } catch (error) {
            if (error.message !== lastChatError) {
                lastChatError = error.message;
                notify(error.message, "error");
            }
        }
    }

    /* ----- drawing the page ----- */

    function previewText(c) {
        if (c.lastMessage) {
            return (c.lastMine ? "You: " : "") + c.lastMessage;
        }
        if (c.message) { return c.message; }
        if (c.kind === "offer") { return c.owner ? "Offered to help" : "You offered to help"; }
        return c.owner ? "Wants to borrow this" : "You asked for this";
    }

    function renderConversations() {

        const q = query.trim().toLowerCase();

        const items = conversations.filter(function (c) {
            return q === "" ||
                c.name.toLowerCase().includes(q) ||
                c.about.toLowerCase().includes(q);
        });

        list.innerHTML = items.map(function (c) {
            // Avatar and name open the person's profile (like
            // WhatsApp/Instagram); tapping anywhere else on the
            // row opens the chat.
            const profileHref = 'profile.html#' + c.otherId;
            const profileLabel = 'View ' + c.name + "'s profile";
            return (
                '<div class="conv' + (c.key === activeKey ? ' active' : '') +
                    '" data-key="' + escapeHtml(c.key) + '" role="button" tabindex="0" ' +
                    'aria-label="Open chat with ' + escapeHtml(c.name) + '">' +
                    '<a class="conv-profile" href="' + profileHref + '" ' +
                        'aria-label="' + escapeHtml(profileLabel) + '">' +
                        avatarHtml(c.name, c.avatar) + '</a>' +
                    '<span class="conv-main">' +
                        '<span class="conv-top">' +
                            '<a class="conv-name" href="' + profileHref + '" ' +
                                'aria-label="' + escapeHtml(profileLabel) + '">' +
                                '<strong>' + escapeHtml(c.name) + '</strong></a>' +
                            '<span>' + escapeHtml(statusLabel(c)) + '</span></span>' +
                        '<span class="conv-about">' + escapeHtml(c.about) + '</span>' +
                        '<span class="conv-last" style="display:block">' + escapeHtml(previewText(c)) + '</span>' +
                    '</span>' +
                '</div>'
            );
        }).join("");

        noConversations.textContent = q === ""
            ? "No conversations yet. When you request an item, offer help, or someone does the same with yours, it appears here."
            : "No conversations match your search.";
        noConversations.hidden = items.length !== 0;
    }

    function actionButton(action, label, primary, disabled) {
        return '<button type="button" class="mini-btn' + (primary ? ' primary' : '') +
               '" data-act="' + action + '"' + (disabled ? ' disabled aria-busy="true"' : '') +
               '>' + label + '</button>';
    }

    // The status badge plus the buttons that this person may press right now
    function renderContext(c) {

        let actions = "";

        // Help offers are chat only, so they have no buttons
        if (c.kind === "borrow") {
            if (c.owner && c.status === "pending") {
                actions = actionButton("approve", "Approve", true, pendingActions.has(c.key)) + actionButton("decline", "Decline", false, pendingActions.has(c.key));
            }
            if (c.owner && c.status === "approved") {
                actions = actionButton("handover", c.terms === "giveaway" ? "Mark as given" : "Mark as handed over", true, pendingActions.has(c.key));
            }
            if (c.owner && c.status === "active" && c.terms !== "giveaway") {
                actions = actionButton("return", "Mark as returned", true, pendingActions.has(c.key));
            }
            if (c.owner && c.status === "return_pending") {
                actions = actionButton("confirm_return", "Confirm return", true, pendingActions.has(c.key));
            }
            if (!c.owner && c.status === "active" && c.terms !== "giveaway") {
                actions = actionButton("mark_returned", "Mark returned", true, pendingActions.has(c.key));
            }
            if (!c.owner && (c.status === "pending" || c.status === "approved")) {
                actions = actionButton("cancel", "Cancel request", false, pendingActions.has(c.key));
            }
        }

        // One plain sentence: whose move is it next?
        let nextStep = "";
        if (c.kind === "borrow") {
            if (c.status === "pending") {
                nextStep = c.owner ? "Next: approve or decline this request."
                                   : "Waiting for the owner to approve your request.";
            } else if (c.status === "approved") {
                nextStep = c.owner ? "Next: arrange the handover, then mark it handed over."
                                   : "Approved. Arrange pickup with the owner.";
            } else if (c.status === "active" && c.terms !== "giveaway") {
                nextStep = c.owner ? "With the borrower now. Mark returned when you get it back."
                                   : "You have this item. Return it by the due date in Tracking.";
            } else if (c.status === "return_pending") {
                nextStep = c.owner ? "Borrower marked it returned. Confirm when you have it."
                                   : "Waiting for the owner to confirm the return.";
            }
        }

        threadContext.innerHTML =
            '<strong>' + escapeHtml(c.about) + '</strong>' +
            '<span class="status status-' + escapeHtml(c.status) + '">' + escapeHtml(statusLabel(c)) + '</span>' +
            (actions ? '<span class="spacer"></span>' + actions : '') +
            (nextStep ? '<span class="next-step">' + escapeHtml(nextStep) + '</span>' : '');
    }

    function bubble(m) {
        return (
            '<div class="msg ' + (m.mine ? 'me' : 'them') +
                (m.pending ? ' pending' : '') + '">' +
                (m.label ? '<strong>' + escapeHtml(m.label) + '</strong><br>' : '') +
                escapeHtml(m.body) +
                '<small>' + escapeHtml(formatTime(m.created_at)) + '</small>' +
            '</div>'
        );
    }

    function renderMessages(forceBottom) {

        const c = findConversation(activeKey);
        if (!c) { return; }

        // Only jump to the newest message if you were already at the bottom
        const nearBottom =
            threadMessages.scrollHeight - threadMessages.scrollTop - threadMessages.clientHeight < 80;

        // The first message (sent with the request or offer) opens the chat.
        // It is "mine" when I am the one who sent it: the borrower, or the helper.
        const first = c.message
            ? bubble({
                mine: !c.owner,
                label: c.kind === "offer" ? "Offer" : "Request",
                body: c.message,
                created_at: c.createdAt
            })
            : "";

        const html = first + messages.map(bubble).join("");

        threadMessages.innerHTML = html || '<p class="note">No messages yet. Say hello!</p>';

        if (forceBottom || nearBottom) {
            threadMessages.scrollTop = threadMessages.scrollHeight;
        }
    }

    async function openConversation(key, showOnMobile) {

        const c = findConversation(key);
        if (!c) { return; }

        activeKey = key;
        messages = [];

        if (showOnMobile) { document.body.classList.add("thread-open"); }

        threadEmpty.hidden = true;
        threadBody.hidden = false;

        setAvatarElement(threadAvatar, c.name, c.avatar);
        if (threadProfile) {
            threadProfile.href = "profile.html#" + c.otherId;
            threadProfile.setAttribute(
                "aria-label", "View " + c.name + "'s profile");
        }
        threadName.textContent = c.name;
        threadAbout.textContent = c.about;

        notify("");
        renderContext(c);
        threadMessages.innerHTML = '<p class="note">Loading...</p>';
        renderConversations();

        await loadMessages(true);
    }

    /* ----- events ----- */

    list.addEventListener("click", function (event) {
        if (event.target.closest("a")) { return; }  // profile link
        const row = event.target.closest(".conv");
        if (row) { openConversation(row.dataset.key, true); }
    });

    list.addEventListener("keydown", function (event) {
        if (event.key !== "Enter" && event.key !== " ") { return; }
        if (event.target.closest("a")) { return; }
        const row = event.target.closest(".conv");
        if (row) {
            event.preventDefault();
            openConversation(row.dataset.key, true);
        }
    });

    chatBack.addEventListener("click", function () {
        document.body.classList.remove("thread-open");
    });

    // Approve / decline / hand over / return / cancel (borrow requests only)
    threadContext.addEventListener("click", async function (event) {

        const button = event.target.closest("button[data-act]");
        const c = findConversation(activeKey);
        if (!button || !c || c.kind !== "borrow") { return; }

        const action = button.dataset.act;
        if (pendingActions.has(c.key)) { return; }   // one at a time, poll-proof
        if (!confirmAction(action, c.terms)) { return; }

        const previousStatus = c.status;
        try {
            await optimisticUpdate(
                function () {
                    // Show the new status (and its next-step/buttons)
                    // immediately; the server confirms behind it.
                    c.status = predictedStatus(action, c.terms);
                    pendingActions.set(c.key, c.status);
                    renderConversations();
                    renderContext(c);
                },
                function () {
                    return api("/requests/" + c.id, {
                        method: "PATCH",
                        body: JSON.stringify({ action: action })
                    });
                },
                function () {
                    pendingActions.delete(c.key);
                    const current = findConversation(c.key) || c;
                    current.status = previousStatus;
                    renderConversations();
                    // Only redraw the context bar if this chat is
                    // still open; the user may have switched chats.
                    if (c.key === activeKey) { renderContext(current); }
                }
            );
            pendingActions.delete(c.key);
            await loadConversations();
            renderConversations();
            const openNow = findConversation(activeKey);
            if (openNow) { renderContext(openNow); }
            notify(doneText[action], "success");
        } catch (error) {
            pendingActions.delete(c.key);
            notify(error.message, "error");
        }
    });

    // Send a message
    chatForm.addEventListener("submit", async function (event) {

        event.preventDefault();

        const text = chatInput.value.trim();
        const c = findConversation(activeKey);
        if (!text || !c) { return; }

        const key = activeKey;
        const restore = setBusy(chatForm.querySelector("button[type=submit]"), "Sending\u2026");
        // Optimistic bubble: your message appears at once (dimmed
        // while pending), is replaced by the server's copy on
        // success, and is removed + text restored on failure.
        const temp = {
            id: -Date.now(), body: text, mine: true, pending: true,
            sender_name: "You", created_at: new Date().toISOString()
        };

        try {
            const sent = await optimisticUpdate(
                function () {
                    if (key === activeKey) {
                        messages.push(temp);
                        chatInput.value = "";
                        renderMessages(true);
                    }
                },
                function () {
                    return api(messagesPath(c), {
                        method: "POST",
                        body: JSON.stringify({ body: text })
                    });
                },
                function () {
                    messages = messages.filter(function (m) { return m !== temp; });
                    if (key === activeKey) {
                        // Restore the failed text, but never clobber
                        // something newer the user already typed.
                        if (!chatInput.value) { chatInput.value = text; }
                        renderMessages(true);
                    }
                }
            );
            if (sent && key === activeKey) {
                messages = messages.map(function (m) { return m === temp ? sent : m; });
                renderMessages(true);
                notify("");
            }
        } catch (error) {
            notify(error.message, "error");
        } finally {
            restore();
        }
    });

    chatInput.maxLength = 1000;
    chatInput.setAttribute("enterkeyhint", "send");

    searchInput.addEventListener("input", function () {
        query = searchInput.value;
        renderConversations();
    });

    // Every 4 seconds: look for new messages, new conversations and changed statuses
    let pollRunning = false;
    setInterval(async function () {

        if (document.hidden || pollRunning) { return; }
        pollRunning = true;
        try { await pollOnce(); } finally { pollRunning = false; }
    }, 4000);

    async function pollOnce() {

        try {
            const before = JSON.stringify(conversations);
            await loadConversations();

            if (JSON.stringify(conversations) !== before) {
                renderConversations();
                const open = findConversation(activeKey);
                if (open) { renderContext(open); }
            }
        } catch (error) {
            // a short network problem: try again at the next tick
        }

        await loadMessages(false);
    }

    /* ----- start ----- */

    async function start() {

        list.innerHTML = '<p class="note" style="padding:16px">Loading conversations...</p>';

        try {
            await loadConversations();
        } catch (error) {
            noConversations.hidden = true;
            showLoadError(list, error.message, start);
            return;
        }

        renderConversations();

        // messages.html#r12 / #o5 opens that chat; on a big screen the newest chat opens by itself
        const wanted = keyFromHash();

        if (wanted && findConversation(wanted)) {
            openConversation(wanted, true);
        } else if (conversations.length && window.matchMedia("(min-width: 901px)").matches) {
            openConversation(conversations[0].key, false);
        }
    }

    start();
}


/* =========================
   8. PROFILE PAGE (profile.html)
   profile.html          = your own profile
   profile.html#5        = the profile of user 5
========================= */

const profileApp = document.getElementById("profileApp");

if (profileApp) {

    const typeInfo = {
        lend:     { label: "Lend",     action: "Request to borrow", icon: "repeat" },
        rent:     { label: "Rent",     action: "Request to rent",   icon: "tag"    },
        giveaway: { label: "Giveaway", action: "Claim",             icon: "gift"   }
    };

    let me = null;          // who is logged in: from GET /me
    let profile = null;     // whose profile is open: from GET /users/{id}
    let posts = [];         // their public posts: from GET /users/{id}/posts
    let editing = false;
    let accountOpen = false;
    let notice = { text: "", type: "" };
    // Photo chosen in the edit form but not saved yet:
    // undefined = unchanged, a data URL = new photo, null = remove.
    let pendingAvatar = undefined;
    let avatarGen = 0;          // stale photo processing must not win
    let avatarProcessing = false;
    let profileMap = null;      // Leaflet instance, when shown
    let leafletPromise = null;  // lazy CDN load, profile page only
    let mapGen = 0;             // stale map loads must not win

    /* ----- small helpers ----- */

    function timeAgo(iso) {
        let text = String(iso);
        if (!/[zZ]|[+-]\d\d:?\d\d$/.test(text)) { text += "Z"; }
        const seconds = Math.max(0, (Date.now() - new Date(text).getTime()) / 1000);
        if (seconds < 60) { return "just now"; }
        const minutes = Math.floor(seconds / 60);
        if (minutes < 60) { return minutes + "m ago"; }
        const hours = Math.floor(minutes / 60);
        if (hours < 24) { return hours + "h ago"; }
        const days = Math.floor(hours / 24);
        return days === 1 ? "Yesterday" : days + " days ago";
    }

    function noticeHtml() {
        // Feedback goes through toasts now; this stays as an anchor.
        return '<p class="community-notice" role="status" hidden></p>';
    }

    function say(text, type) {
        notice = { text: text, type: type || "" };
        if (text) { toast(text, type); }
    }

    /* ----- pieces of the page ----- */

    function statsHtml(p) {
        return (
            '<div class="stat-grid">' +
                '<div class="stat"><strong>' + p.posts_count + '</strong><span>Public items</span></div>' +
                '<div class="stat"><strong>' + p.lent_count + '</strong><span>Lent out</span></div>' +
                '<div class="stat"><strong>' + p.borrowed_count + '</strong><span>Borrowed</span></div>' +
            '</div>'
        );
    }

    function editFormHtml(p) {
        const shownAvatar = pendingAvatar !== undefined ? pendingAvatar : p.avatar;
        return (
            '<form class="inline-form" id="profileForm" novalidate>' +
                '<h2>Edit your profile</h2>' +
                '<div class="photo-edit">' +
                    '<span id="pAvatarPreview">' +
                        avatarHtml(p.name, shownAvatar, "c-logo c-logo-lg avatar-round") +
                    '</span>' +
                    '<div class="photo-edit-actions">' +
                        '<button type="button" class="mini-btn" data-act="change-photo">' +
                            (shownAvatar ? "Change photo" : "Add a photo") + '</button>' +
                        (shownAvatar
                            ? '<button type="button" class="mini-btn" data-act="remove-photo">Remove photo</button>'
                            : '') +
                        '<p class="note">Square-cropped and shrunk in your browser ' +
                        'before upload, so any photo works.</p>' +
                    '</div>' +
                    '<input type="file" id="pAvatarFile" accept="image/*" hidden ' +
                        'aria-label="Choose a profile picture">' +
                '</div>' +
                '<label for="pName">Name</label>' +
                '<input id="pName" type="text" maxlength="100" value="' + escapeHtml(p.name) + '">' +
                '<label for="pBio">About you</label>' +
                '<textarea id="pBio" rows="4" maxlength="300" placeholder="A few words so people know who you are">' +
                    escapeHtml(p.bio || "") + '</textarea>' +
                '<p class="note" id="pBioCount"></p>' +
                '<p class="form-message" id="profileFormMessage" aria-live="polite"></p>' +
                '<div class="form-actions">' +
                    '<button type="submit" class="mini-btn primary">Save</button>' +
                    '<button type="button" class="mini-btn" data-act="cancel-edit">Cancel</button>' +
                '</div>' +
            '</form>'
        );
    }


    // Mini map of the approximate area, shown only when the
    // profile owner opted into distance sharing. The point is
    // the coarse ~1 km grid value; a circle (not a pin) shows
    // that it is an area, not an exact place. Leaflet loads
    // lazily from the CDN only when a map is actually needed;
    // if it fails, the card is removed and the label line in
    // the header still tells the story.
    function profileMapHtml(p) {
        if (!p.share_location || p.approx_lat == null ||
                p.approx_lng == null) {
            return "";
        }
        const label = p.location_label || p.location;
        const distance = p.is_me ? null : formatDistance(p.distance_km);
        const extra = [label ? escapeHtml(label) : "",
                       distance ? escapeHtml(distance) : ""]
            .filter(Boolean).join(" &middot; ");
        return (
            '<section class="profile-map-card" id="profileMapCard">' +
                '<div id="profileMap" role="img" ' +
                    'aria-label="Map showing the approximate area"></div>' +
                '<p class="note profile-map-caption">' +
                'Approximate area \u2014 exact location is never shared.' +
                (extra ? ' ' + extra + '.' : '') +
                '</p>' +
            '</section>'
        );
    }

    function loadLeaflet() {
        if (window.L) { return Promise.resolve(); }
        if (leafletPromise) { return leafletPromise; }
        leafletPromise = new Promise(function (resolve, reject) {
            const css = document.createElement("link");
            css.rel = "stylesheet";
            css.href = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css";
            css.integrity =
                "sha384-sHL9NAb7lN7rfvG5lfHpm643Xkcjzp4jFvuavGOndn6pjVqS6ny56CAt3nsEVT4H";
            css.crossOrigin = "anonymous";
            document.head.appendChild(css);
            const script = document.createElement("script");
            script.src = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js";
            script.integrity =
                "sha384-cxOPjt7s7Iz04uaHJceBmS+qpjv2JkIHNVcuOrM+YHwZOmJGBXI00mdUXEq65HTH";
            script.crossOrigin = "anonymous";
            script.onload = function () { resolve(); };
            script.onerror = function () {
                leafletPromise = null;
                reject(new Error("Leaflet failed to load"));
            };
            document.head.appendChild(script);
        });
        return leafletPromise;
    }

    function initProfileMap(p) {
        const el = document.getElementById("profileMap");
        if (!el) { return; }
        const gen = ++mapGen;
        const lat = Number(p.approx_lat);
        const lng = Number(p.approx_lng);
        loadLeaflet().then(function () {
            if (gen !== mapGen || !document.body.contains(el)) {
                return;
            }
            if (profileMap) {
                profileMap.remove();
                profileMap = null;
            }
            profileMap = L.map(el, { scrollWheelZoom: false })
                .setView([lat, lng], 13);
            L.tileLayer(
                "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
                { maxZoom: 19,
                  attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' }
            ).addTo(profileMap);
            L.circle([lat, lng], {
                radius: 800, color: "#1e3a5f", weight: 2,
                fillColor: "#3b82f6", fillOpacity: 0.18
            }).addTo(profileMap);
            L.circleMarker([lat, lng], {
                radius: 4, color: "#1e3a5f", weight: 2,
                fillColor: "#3b82f6", fillOpacity: 0.9
            }).addTo(profileMap);
        }).catch(function () {
            // CDN unreachable: drop the map, keep the label line.
            const card = document.getElementById("profileMapCard");
            if (card && gen === mapGen) { card.remove(); }
        });
    }

    // One Location card, own profile only, marketplace-style:
    // a public area/city label the user types (shown on their
    // profile and item cards), plus an optional approximate
    // point that powers distance badges and Nearest sorting.
    // The point is rounded to a ~1 km grid in the browser and
    // again on the server; turning it off deletes it.
    function locationCardHtml(p) {
        if (!p.is_me) { return ""; }
        const on = Boolean(p.share_location);
        const label = p.location_label || p.location || "";
        return (
            '<section class="location-card">' +
                '<h2 class="section-title">Location</h2>' +
                '<label for="pLocationLabel">Your area (shown publicly)</label>' +
                '<div class="location-label-row">' +
                    '<input id="pLocationLabel" type="text" maxlength="80" ' +
                        'placeholder="e.g. Naduvannur, Kozhikode" ' +
                        'value="' + escapeHtml(label) + '">' +
                    '<button type="button" class="mini-btn primary" ' +
                        'data-act="location-label-save">' +
                        (label ? 'Update' : 'Add location') + '</button>' +
                '</div>' +
                '<p class="note">Shown on your profile and items. ' +
                'Area or city only \u2014 clear and save to remove.</p>' +
                '<p class="note">' + (on
                    ? 'Distance on: members see your approximate ' +
                      'area on a map on your profile and roughly ' +
                      'how far your items are (~1 km accuracy, ' +
                      'never exact). Preview below.'
                    : 'Optional: share your approximate area ' +
                      '(~1 km, never exact) to show it on a map ' +
                      'on your profile, plus distance and ' +
                      'Nearest sort.') +
                '</p>' +
                (on ? profileMapHtml(p) : '') +
                '<div class="form-actions">' +
                    (on
                        ? '<button type="button" class="mini-btn" ' +
                              'data-act="location-off">Stop sharing distance</button>' +
                          '<button type="button" class="mini-btn" ' +
                              'data-act="location-update">Update my area</button>'
                        : '<button type="button" class="mini-btn" ' +
                              'data-act="location-on">' +
                              'Use my current location</button>') +
                '</div>' +
            '</section>'
        );
    }


    // Account settings, own profile only: a collapsed row at the
    // very bottom, closed by default, so the profile reads as a
    // public profile, not account admin. Expanding reveals the
    // set/change password form. Google-created accounts start
    // with no usable password; this is how they add manual
    // email/password sign-in. Accounts that registered with a
    // password keep it when Google is linked, so for them this
    // is just a change-password form.
    function accountSettingsHtml(p) {
        if (!p.is_me) { return ""; }
        const open = accountOpen ||
            window.location.hash === "#account-settings";
        return (
            '<details class="account-settings" id="accountSettings"' +
                (open ? ' open' : '') + '>' +
                '<summary><span>Account settings</span>' +
                    '<i data-lucide="chevron-down"></i></summary>' +
                '<div class="account-settings-body">' +
                    '<h3>Password sign-in</h3>' +
                    '<p class="note">' + (!p.has_password
                        ? 'Your account uses Google sign-in. Set a ' +
                          'password to also sign in with email.'
                        : p.uses_google
                            ? 'You can sign in with Google or with ' +
                              'your email and password.'
                            : 'Change your password for email ' +
                              'sign-in.') +
                    '</p>' +
                    '<form id="passwordForm" novalidate>' +
                        '<label for="newPassword">New password</label>' +
                        '<input id="newPassword" type="password" ' +
                            'maxlength="128" ' +
                            'autocomplete="new-password" ' +
                            'placeholder="At least 8 characters">' +
                        '<label for="confirmNewPassword">' +
                            'Confirm password</label>' +
                        '<input id="confirmNewPassword" ' +
                            'type="password" maxlength="128" ' +
                            'autocomplete="new-password" ' +
                            'placeholder="Type it again">' +
                        '<p class="form-message" ' +
                            'id="passwordFormMessage" ' +
                            'aria-live="polite"></p>' +
                        '<div class="form-actions">' +
                            '<button type="submit" ' +
                                'class="mini-btn primary">' +
                                (p.has_password ? 'Change password'
                                                : 'Set password') +
                                '</button>' +
                        '</div>' +
                    '</form>' +
                '</div>' +
            '</details>'
        );
    }

    function postCard(post) {

        const info = typeInfo[post.terms] || typeInfo.lend;

        let main = "";
        if (!post.is_mine) {
            main = post.i_requested
                ? '<button type="button" class="card-action" disabled>Request sent</button>'
                : '<button type="button" class="card-action" data-act="borrow" data-id="' + post.id + '">' + info.action + '</button>';
        }

        const del = post.is_mine
            ? '<button type="button" class="card-action danger" data-act="delete-post" data-id="' + post.id +
              '" aria-label="Delete post"><i data-lucide="trash-2"></i><span>Delete</span></button>'
            : '';

        return (
            '<article class="post-card clickable type-' + escapeHtml(post.terms || "lend") + '"' + cardAttrs(post) + '>' +
                postThumbHtml(post, info) +
                '<div class="post-body">' +
                    cardTitle(post) +
                    locationLineHtml(post) +
                    '<p class="post-desc">' + escapeHtml(post.description || "") + '</p>' +
                    '<div class="post-meta"><span>' + escapeHtml(timeAgo(post.created_at)) + '</span></div>' +
                    '<div class="card-actions">' + main + del + '</div>' +
                '</div>' +
            '</article>'
        );
    }

    function render() {

        if (profileMap) {
            profileMap.remove();
            profileMap = null;
        }
        mapGen += 1;

        const p = profile;
        const firstName = p.name.split(" ")[0];

        const bio = p.bio
            ? escapeHtml(p.bio)
            : (p.is_me ? "Add a short bio so people know who you are." : "No bio yet.");

        const details = ["Member since " +
                         escapeHtml(formatDate(p.member_since))];
        const label = p.location_label || p.location;
        const distance = p.is_me ? null : formatDistance(p.distance_km);
        const locationLine = (label || distance)
            ? '<p class="profile-location"><i data-lucide="map-pin"></i>' +
              '<span>' + escapeHtml(label || "") +
              (distance
                  ? (label ? ' <span class="distance-badge">&middot;&nbsp;' +
                             escapeHtml(distance) + '</span>'
                           : '<span class="distance-badge">' +
                             escapeHtml(distance) + '</span>')
                  : "") + '</span></p>'
            : (p.is_me
                ? '<p class="profile-location muted">' +
                  '<i data-lucide="map-pin"></i><span>Add your area ' +
                  'below so people know where you are from.</span></p>'
                : '');

        // Trust: badge + points + the record behind them, so
        // the score is explainable at a glance.
        const trustBits = [
            Number(p.trust_points || 0) + " trust points",
            Number(p.completed_count || 0) + " completed " +
                (p.completed_count === 1 ? "share" : "shares")
        ];
        if (p.on_time_rate !== null && p.on_time_rate !== undefined) {
            trustBits.push(p.on_time_rate + "% on-time returns");
        }
        const trustLine =
            '<p class="profile-trust">' +
            trustBadgeHtml(p.trust_points, p.trust_level) +
            '<span>' + escapeHtml(trustBits.join(" \u00b7 ")) +
            '</span></p>';

        profileApp.innerHTML =
            noticeHtml() +

            '<section class="profile-card">' +
                avatarHtml(p.name, p.avatar, "c-logo c-logo-lg avatar-round") +
                '<div class="grow">' +
                    '<h1>' + escapeHtml(p.name) + (p.is_me ? '<span class="role-badge">You</span>' : '') + '</h1>' +
                    trustLine +
                    locationLine +
                    '<p class="c-meta">' + details.join(' &middot; ') + '</p>' +
                    '<p class="detail-desc">' + bio + '</p>' +
                    (p.is_me && p.email ? '<p class="note">' + escapeHtml(p.email) + ' (only you can see this)</p>' : '') +
                '</div>' +
                (p.is_me && !editing
                    ? '<button type="button" class="mini-btn primary" data-act="edit-profile">Edit profile</button>'
                    : '') +
            '</section>' +

            (p.is_me ? '' : profileMapHtml(p)) +

            (editing ? editFormHtml(p) : '') +

            statsHtml(p) +

            locationCardHtml(p) +

            '<h2 class="section-title">' + (p.is_me ? 'Your public items' : 'Shared by ' + escapeHtml(firstName)) + '</h2>' +

            (posts.length
                ? '<section class="feed" aria-label="Public items">' + posts.map(postCard).join("") + '</section>'
                : '<p class="empty-state">' + (p.is_me
                    ? 'You have not shared anything publicly yet. Post an item from the Home page.'
                    : 'Nothing shared publicly yet.') + '</p>') +

            accountSettingsHtml(p);

        // character counter for the bio box
        const bioBox = document.getElementById("pBio");
        if (bioBox) {
            const count = document.getElementById("pBioCount");
            const update = function () { count.textContent = bioBox.value.length + " / 300"; };
            bioBox.addEventListener("input", update);
            update();
        }

        renderIcons();
        initProfileMap(p);

        if (window.location.hash === "#account-settings") {
            const box = document.getElementById("accountSettings");
            if (box) { box.scrollIntoView({ block: "start" }); }
        }
    }

    // Re-draw the page (e.g. after choosing a photo) without losing
    // what was typed into the edit form but not saved yet.
    function renderKeepingEdits() {
        const fields = ["pName", "pBio", "pLocationLabel"];
        const values = {};
        fields.forEach(function (id) {
            const el = document.getElementById(id);
            if (el) { values[id] = el.value; }
        });
        render();
        fields.forEach(function (id) {
            const el = document.getElementById(id);
            if (el && values[id] !== undefined) {
                el.value = values[id];
                el.dispatchEvent(new Event("input"));
            }
        });
    }

    /* ----- talking to the backend ----- */

    async function start() {

        const wantedHash = window.location.hash;
        editing = false;
        pendingAvatar = undefined;
        profileApp.innerHTML = '<p class="note">Loading profile...</p>';

        try {
            me = await api("/me");
            const wanted = Number(window.location.hash.slice(1)) || me.id;

            const results = await Promise.all([
                api("/users/" + wanted),
                api("/users/" + wanted + "/posts?limit=100")
            ]);

            if (window.location.hash !== wantedHash) { return; }  // moved on
            profile = results[0];
            posts = results[1] || [];
            document.title = profile.name + " | ShareKart";
            render();
        } catch (error) {
            showLoadError(profileApp, error.message, start);
        }
    }

    async function saveProfile(form) {

        const message = document.getElementById("profileFormMessage");
        const name = document.getElementById("pName").value.trim();

        if (!name) {
            markInvalid(document.getElementById("pName"), message, "Please enter your name.");
            return;
        }

        if (avatarProcessing) {
            showMessage(message, "Your photo is still preparing. Give it a second, then save.", "error");
            return;
        }
        const restore = setBusy(form.querySelector("button[type=submit]"), "Saving\u2026");

        try {
            // Photo first: if the upload is rejected, nothing is saved
            // and the form stays open with the reason showing.
            if (pendingAvatar !== undefined) {
                await api("/me/avatar", {
                    method: "PUT",
                    body: JSON.stringify({ avatar: pendingAvatar })
                });
            }
            const saved = await api("/me/profile", {
                method: "PATCH",
                body: JSON.stringify({
                    name: name,
                    bio: document.getElementById("pBio").value.trim() || null
                })
            });

            if (saved) {
                profile = saved;
                editing = false;
                pendingAvatar = undefined;
                say("Profile saved.", "success");

                // update the name shown in the top-right menu straight away
                const menuButton = document.getElementById("userMenuButton");
                const menuName = document.getElementById("menuName");
                if (menuButton) { setAvatarElement(menuButton, saved.name, saved.avatar); }
                if (menuName) { menuName.textContent = saved.name; }

                render();
                say("");
            }
        } catch (error) {
            showMessage(message, error.message, "error");
        } finally {
            restore();
        }
    }

    // Requesting an item happens in the shared detail sheet
    // (openItemDetail), which shows the guidelines first.

    async function deletePost(id, button) {
        if (!window.confirm("Delete this post? This cannot be undone.\n\nIts requests, chats and tracking history will also be removed.")) { return; }
        const restore = setBusy(button, "Deleting\u2026");
        try {
            await api("/posts/" + id, { method: "DELETE" });
            posts = (await api("/users/" + profile.id + "/posts")) || [];
            profile = await api("/users/" + profile.id);
            say("Post deleted.", "success");
        } catch (error) {
            say(error.message, "error");
            restore();
            return;
        }
        render();
        say("");
    }

    /* ----- events ----- */

    profileApp.addEventListener("click", function (event) {

        const button = event.target.closest("button[data-act]");
        if (!button) { return; }

        const act = button.dataset.act;

        if (act === "edit-profile") { editing = true; pendingAvatar = undefined; avatarGen++; render(); document.getElementById("pName").focus(); }
        if (act === "cancel-edit") { editing = false; pendingAvatar = undefined; avatarGen++; avatarProcessing = false; render(); }
        if (act === "change-photo") { document.getElementById("pAvatarFile").click(); }
        if (act === "remove-photo") {
            avatarGen++;   // a still-processing photo must not reappear
            avatarProcessing = false;
            pendingAvatar = null;
            renderKeepingEdits();
            say("Photo will be removed when you save.");
        }
        if (act === "borrow") {
            const post = posts.find(function (p) { return p.id === Number(button.dataset.id); });
            if (post) { openItemDetail(post, button, true); }
        }
        if (act === "delete-post") { deletePost(Number(button.dataset.id), button); }

        if (act === "location-label-save") {
            const input = document.getElementById("pLocationLabel");
            const restore = setBusy(button, "Saving\u2026");
            api("/me/profile", {
                method: "PATCH",
                body: JSON.stringify({
                    name: profile.name,
                    bio: profile.bio || null,
                    location_label: input.value.trim()
                })
            }).then(function (saved) {
                profile = saved;
                render();
                say(saved.location_label
                    ? "Location saved. It now shows on your profile and items."
                    : "Location removed.", "success");
            }).catch(function (error) {
                toast(error.message, "error");
            }).finally(restore);
        }
        if (act === "location-on" || act === "location-update") {
            const restore = setBusy(button, "Locating\u2026");
            browserLocation()
                .then(function (point) {
                    return api("/me/location", {
                        method: "PUT",
                        body: JSON.stringify({ share: true,
                                               lat: point.lat,
                                               lng: point.lng })
                    });
                })
                .then(function (saved) {
                    Object.assign(profile, saved);
                    render();
                    say("Distance sharing is on. Members can now see your approximate area on a map on your profile and roughly how far your items are.", "success");
                })
                .catch(function (error) { toast(error.message, "error"); })
                .finally(restore);
        }
        if (act === "location-off") {
            const restore = setBusy(button, "Turning off\u2026");
            api("/me/location", {
                method: "PUT",
                body: JSON.stringify({ share: false })
            }).then(function (saved) {
                Object.assign(profile, saved);
                render();
                say("Distance sharing is off and the stored area " +
                    "was deleted. Your area label stays until you " +
                    "clear it above.", "success");
            }).catch(function (error) {
                toast(error.message, "error");
            }).finally(restore);
        }
    });

    makeCardsClickable(profileApp, function (id) {
        return posts.find(function (p) { return p.id === id; });
    });

    profileApp.addEventListener("change", async function (event) {
        if (event.target.id !== "pAvatarFile") { return; }
        const file = event.target.files && event.target.files[0];
        event.target.value = "";   // same file can be re-chosen after an error
        if (!file) { return; }
        const gen = ++avatarGen;
        avatarProcessing = true;
        try {
            const dataUrl = await fileToAvatarDataUrl(file);
            if (!editing || gen !== avatarGen) { return; }
            pendingAvatar = dataUrl;
            renderKeepingEdits();
            say("Photo ready. Save to apply it.");
        } catch (error) {
            if (gen === avatarGen) { toast(error.message, "error"); }
        } finally {
            if (gen === avatarGen) { avatarProcessing = false; }
        }
    });

    async function savePassword(form) {
        const message = document.getElementById("passwordFormMessage");
        const password = document.getElementById("newPassword").value;
        const confirm =
            document.getElementById("confirmNewPassword").value;
        if (password.length < 8) {
            markInvalid(document.getElementById("newPassword"), message,
                "Password must be at least 8 characters (currently " +
                password.length + ").");
            return;
        }
        if (password !== confirm) {
            markInvalid(document.getElementById("confirmNewPassword"),
                        message, "Passwords do not match.");
            return;
        }
        const restore = setBusy(
            form.querySelector("button[type=submit]"), "Setting\u2026");
        try {
            const saved = await api("/me/password", {
                method: "POST",
                body: JSON.stringify({
                    password: password,
                    confirm_password: confirm
                })
            });
            form.reset();
            if (profile) { profile.has_password = true; }
            showMessage(message,
                (saved && saved.detail) ||
                "Password set. You can now sign in with your " +
                "email and password.", "success");
            toast("Password set. Manual sign-in is on.", "success");
        } catch (error) {
            showMessage(message, error.message, "error");
        } finally {
            restore();
        }
    }

    // Remember whether Account settings is expanded, so a
    // re-render (photo change, save) does not snap it shut.
    profileApp.addEventListener("toggle", function (event) {
        if (event.target.id === "accountSettings") {
            accountOpen = event.target.open;
        }
    }, true);

    profileApp.addEventListener("submit", function (event) {
        event.preventDefault();
        if (event.target.id === "profileForm") { saveProfile(event.target); }
        if (event.target.id === "passwordForm") { savePassword(event.target); }
    });

    // Opening another profile from a link only changes the part after the #
    window.addEventListener("hashchange", start);

    start();
}


/* =========================
   9. TRACKING PAGE (tracking.html)
   One list from GET /me/requests, split into three tabs:
     Borrowing = I asked for the item, still in progress
     Lending   = someone asked me, still in progress
     History   = returned / completed / declined / cancelled
   Each card shows the timeline and the next action for my role.
========================= */

const trackingApp = document.getElementById("trackingApp");

if (trackingApp) {

    const statusText = {
        pending: "Pending approval",
        approved: "Approved",
        active: "Handed over",
        return_pending: "Return pending confirmation",
        returned: "Returned",
        completed: "Completed",
        declined: "Declined",
        cancelled: "Cancelled"
    };

    const termsText = { lend: "Lend", rent: "Rent", giveaway: "Giveaway" };

    const doneText = {
        approve: "Request approved.",
        decline: "Request declined.",
        handover: "Marked as handed over.",
        return: "Marked as returned.",
        mark_returned: "Marked as returned. Waiting for the owner to confirm.",
        confirm_return: "Return confirmed. Item is available again.",
        request_extension: "Extension requested. Waiting for the owner.",
        approve_extension: "Extension approved. Due date updated.",
        decline_extension: "Extension declined.",
        cancel_extension: "Extension request cancelled.",
        cancel: "Request cancelled."
    };

    const historyStatuses = ["returned", "completed", "declined", "cancelled"];

    const tabsEl = document.getElementById("trackingTabs");
    const listEl = document.getElementById("trackingList");
    const emptyEl = document.getElementById("trackingEmpty");
    const noticeEl = document.getElementById("trackingNotice");
    const countEl = document.getElementById("trackingCount");

    let requests = [];        // everything from GET /me/requests
    let activeTab = "borrowing";

    function notify(text, type) {
        // Toasts float above the page, so feedback is visible
        // wherever the user has scrolled to.
        noticeEl.hidden = true;
        if (text) { toast(text, type); }
    }

    function tabOf(r) {
        if (historyStatuses.includes(r.status)) { return "history"; }
        return r.i_am_owner ? "lending" : "borrowing";
    }

    function statusLabel(r) {
        // A finished giveaway reads "Given" rather than "Completed"
        if (r.status === "completed" && r.terms === "giveaway") { return "Given"; }
        if (r.status === "active" && r.terms === "giveaway") { return "Given"; }
        return statusText[r.status] || r.status;
    }

    function money(amount) {
        return "₹" + Number(amount).toLocaleString("en-IN", {
            minimumFractionDigits: Number(amount) % 1 ? 2 : 0,
            maximumFractionDigits: 2
        });
    }

    // The borrowing stepper for this request: header strip with the
    // current status and expected return, icon steps with the real
    // dates under the finished ones. Declined/cancelled requests get
    // a muted end state instead of a progress line.
    function progress(r) {
        if (r.status === "declined" || r.status === "cancelled") {
            return terminalHtml(r.status);
        }

        let expectedLabel = "Expected return";
        let expectedValue;
        if (r.terms === "giveaway") {
            expectedLabel = "Return";
            expectedValue = "No return needed";
        } else if (r.status === "returned") {
            expectedLabel = "Returned";
            expectedValue = r.returned_at ? formatDate(r.returned_at) : "Done";
        } else if (r.due_at) {
            expectedValue = formatDate(r.due_at) +
                (r.status === "active" || r.status === "return_pending"
                    ? " · " + relativeDue(r) : "");
        } else if (r.requested_duration_days) {
            expectedValue = r.requested_duration_days +
                (r.requested_duration_days === 1 ? " day requested" : " days requested");
        } else {
            expectedValue = "Set at approval";
        }

        return stepperHtml({
            terms: r.terms,
            status: r.status,
            isOverdue: r.is_overdue,
            headLabel: "Status",
            headValue: r.is_overdue && r.status === "active" ? "Overdue" : statusLabel(r),
            expectedLabel: expectedLabel,
            expectedValue: expectedValue,
            dates: {
                requested: r.created_at,
                approved: r.approved_at,
                handed: r.handed_over_at,
                returned: r.returned_at
            }
        });
    }

    const pendingIds = new Set();   // requests with an optimistic action in flight

    // The buttons this person may press right now (same rules as the
    // backend TRANSITIONS table; the server still checks every action)
    function actions(r) {
        let html = "";

        if (r.i_am_owner && r.status === "pending") {
            if (r.terms === "lend" || r.terms === "rent") {
                // Pre-filled with the borrower's proposal; owner may counter.
                html += '<label class="track-days">Days ' +
                    '<input type="number" min="1" max="90" value="' +
                    (r.requested_duration_days || 7) + '" inputmode="numeric" ' +
                    'data-days-for="' + r.id + '" aria-label="Borrow period in days">' +
                    '</label>';
            }
            html += '<button type="button" class="mini-btn primary" data-act="approve" data-id="' + r.id + '">Approve</button>' +
                '<button type="button" class="mini-btn" data-act="decline" data-id="' + r.id + '">Decline</button>';
        }
        if (r.i_am_owner && r.status === "approved") {
            html += '<button type="button" class="mini-btn primary" data-act="handover" data-id="' + r.id + '">' +
                (r.terms === "giveaway" ? "Mark as given" : "Mark as handed over") + '</button>';
        }
        if (r.status === "active" && r.terms !== "giveaway") {
            if (r.pending_extension_days) {
                if (r.i_am_owner) {
                    html += '<button type="button" class="mini-btn primary" data-act="approve_extension" data-id="' + r.id + '">Approve +' + r.pending_extension_days + 'd</button>' +
                        '<button type="button" class="mini-btn" data-act="decline_extension" data-id="' + r.id + '">Decline extension</button>';
                } else {
                    html += '<button type="button" class="mini-btn" data-act="cancel_extension" data-id="' + r.id + '">Cancel extension</button>';
                }
            } else if (!r.i_am_owner) {
                html += '<label class="track-days">+Days ' +
                    '<input type="number" min="1" max="90" value="3" inputmode="numeric" ' +
                    'data-ext-for="' + r.id + '" aria-label="Extension days">' +
                    '</label>' +
                    '<button type="button" class="mini-btn" data-act="request_extension" data-id="' + r.id + '">Request extension</button>';
            }
            if (r.i_am_owner) {
                html += '<button type="button" class="mini-btn primary" data-act="return" data-id="' + r.id + '">Mark as returned</button>';
            } else {
                html += '<button type="button" class="mini-btn primary" data-act="mark_returned" data-id="' + r.id + '">Mark returned</button>';
            }
        }
        if (r.i_am_owner && r.status === "return_pending") {
            html += '<button type="button" class="mini-btn primary" data-act="confirm_return" data-id="' + r.id + '">Confirm return</button>';
        }
        if (!r.i_am_owner && (r.status === "pending" || r.status === "approved")) {
            html += '<button type="button" class="mini-btn" data-act="cancel" data-id="' + r.id + '">Cancel request</button>';
        }

        html += '<a class="mini-btn" href="messages.html#r' + r.id + '">Chat</a>';
        if (pendingIds.has(r.id)) {
            html = html.replace(/<button /g, '<button disabled aria-busy="true" ');
        }
        return '<div class="track-actions">' + html + '</div>';
    }

    // "Due today", "Due in 3 days", "2 days overdue" - calendar days,
    // so it matches how people actually think about return dates.
    function relativeDue(r) {
        if (!r.due_at || (r.status !== "active" && r.status !== "return_pending")) { return ""; }
        let text = String(r.due_at);
        if (!/[zZ]|[+-]\d\d:?\d\d$/.test(text)) { text += "Z"; }
        const due = new Date(text);
        const startOfDay = function (d) {
            return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
        };
        const days = Math.round((startOfDay(due) - startOfDay(new Date())) / 86400000);
        if (days < 0) {
            const n = -days;
            return n + (n === 1 ? " day overdue" : " days overdue");
        }
        if (days === 0) { return "Due today"; }
        if (days === 1) { return "Due tomorrow"; }
        return "Due in " + days + " days";
    }

    // One plain sentence: whose move is it next?
    function nextStep(r) {
        if (r.status === "pending") {
            return r.i_am_owner ? "Next: approve or decline this request."
                                : "Waiting for the owner to approve your request.";
        }
        if (r.status === "approved") {
            return r.i_am_owner ? "Next: arrange the handover, then mark it handed over."
                                : "Approved. Arrange pickup with the owner.";
        }
        if (r.status === "return_pending") {
            return r.i_am_owner
                ? "Borrower marked it returned. Confirm when you have it back."
                : "You marked it returned. Waiting for the owner to confirm.";
        }
        if (r.status === "active" && r.terms !== "giveaway") {
            if (r.pending_extension_days) {
                return r.i_am_owner
                    ? "Extension requested: +" + r.pending_extension_days +
                      " days. Approve or decline."
                    : "Extension of +" + r.pending_extension_days +
                      " days requested. Waiting for the owner.";
            }
            if (r.is_overdue) {
                return r.i_am_owner ? "Overdue. Follow up with the borrower in chat."
                                    : "Overdue. Please return it or message the owner.";
            }
            return r.i_am_owner ? "With the borrower now. Mark returned when you get it back."
                                : "You have this item. Return it by the due date, or request an extension.";
        }
        return "";
    }

    function card(r) {
        const who = r.i_am_owner
            ? "Requested by " + r.other_name
            : "Owner: " + r.other_name;

        let facts = "";
        if (r.status === "pending" && r.requested_duration_days) {
            facts += '<span>Requested <strong>' + r.requested_duration_days +
                (r.requested_duration_days === 1 ? " day" : " days") + '</strong></span>';
        }
        if (r.duration_days) {
            facts += '<span>Agreed <strong>' + r.duration_days + (r.duration_days === 1 ? " day" : " days") + '</strong></span>';
            if (r.requested_duration_days &&
                r.requested_duration_days !== r.duration_days &&
                (r.status === "approved" || r.status === "active" ||
                 r.status === "return_pending")) {
                facts += '<span class="track-note">owner adjusted from ' +
                    r.requested_duration_days + 'd</span>';
            }
        }
        if ((r.status === "active" || r.status === "return_pending") && r.due_at) {
            facts += '<span class="' + (r.is_overdue ? "track-overdue" : "") +
                '">' + escapeHtml(relativeDue(r)) + '</span>';
        }
        if (r.pending_extension_days) {
            facts += '<span class="track-note">Extension +' +
                r.pending_extension_days + 'd pending</span>';
        }
        if (r.total_price !== null && r.total_price !== undefined) {
            facts += '<span>Total <strong>' + escapeHtml(money(r.total_price)) + '</strong></span>';
        }

        const thumbSrc = safeItemImageSrc(r.post_image_thumb);
        return '<article class="track-card">' +
            '<div class="track-head">' +
                (thumbSrc
                    ? '<img class="track-thumb" src="' + escapeHtml(thumbSrc) +
                      '" alt="' + escapeHtml(r.post_title) + '" loading="lazy" onerror="this.style.display=\'none\'">'
                    : '') +
                '<div class="grow">' +
                    '<h2>' + escapeHtml(r.post_title) + '</h2>' +
                    '<p class="note">' + escapeHtml(termsText[r.terms] || r.terms || "") +
                        ' · ' + escapeHtml(who) + '</p>' +
                '</div>' +
            '</div>' +
            progress(r) +
            (nextStep(r) ? '<p class="next-step">' + escapeHtml(nextStep(r)) + '</p>' : '') +
            (facts ? '<div class="track-facts">' + facts + '</div>' : '') +
            actions(r) +
            '</article>';
    }

    function render() {
        const counts = { borrowing: 0, lending: 0, history: 0 };
        requests.forEach(function (r) { counts[tabOf(r)] += 1; });

        tabsEl.innerHTML = ["borrowing", "lending", "history"].map(function (tab) {
            const label = tab.charAt(0).toUpperCase() + tab.slice(1);
            return '<button type="button" role="tab" class="tab' + (tab === activeTab ? " active" : "") +
                '" data-tab="' + tab + '" aria-selected="' + (tab === activeTab) + '">' +
                label + ' (' + counts[tab] + ')</button>';
        }).join("");

        const visible = requests.filter(function (r) { return tabOf(r) === activeTab; });
        // Overdue first, then the rest in the server's newest-first order
        visible.sort(function (a, b) { return (b.is_overdue ? 1 : 0) - (a.is_overdue ? 1 : 0); });

        listEl.innerHTML = visible.map(card).join("");
        countEl.textContent = visible.length
            ? visible.length + (visible.length === 1 ? " item" : " items")
            : "";

        emptyEl.textContent = {
            borrowing: "Nothing here yet. When you request an item, it shows up here until it is returned.",
            lending: "Nothing here yet. When someone requests one of your items, it shows up here.",
            history: "No finished requests yet. Returned, given, declined and cancelled items land here."
        }[activeTab];
        emptyEl.hidden = visible.length !== 0;
        renderIcons();
    }

    async function load() {
        requests = (await api("/me/requests?limit=200")) || [];
        render();
    }

    tabsEl.addEventListener("click", function (event) {
        const button = event.target.closest("button[data-tab]");
        if (!button) { return; }
        activeTab = button.dataset.tab;
        notify("");
        render();
    });

    // Approve / decline / hand over / return / cancel
    listEl.addEventListener("click", async function (event) {
        const button = event.target.closest("button[data-act]");
        if (!button) { return; }

        const action = button.dataset.act;
        const id = Number(button.dataset.id);
        const request = requests.find(function (r) { return r.id === id; });
        if (!request || pendingIds.has(id)) { return; }
        if (!confirmAction(action, request && request.terms)) { return; }
        const body = { action: action };

        if (action === "request_extension") {
            const extInput = listEl.querySelector('[data-ext-for="' + id + '"]');
            const extDays = extInput ? Number(extInput.value) : NaN;
            if (!Number.isInteger(extDays) || extDays < 1 || extDays > 90) {
                notify("Extension must be between 1 and 90 days.", "error");
                if (extInput) { extInput.focus(); extInput.select(); }
                return;
            }
            body.extension_days = extDays;
        }
        if (action === "approve") {
            const daysInput = listEl.querySelector('[data-days-for="' + id + '"]');
            if (daysInput) {
                const days = Number(daysInput.value);
                if (!Number.isInteger(days) || days < 1 || days > 90) {
                    notify("Borrow period must be between 1 and 90 days.", "error");
                    daysInput.setAttribute("aria-invalid", "true");
                    daysInput.focus();
                    daysInput.select();
                    return;
                }
                body.duration_days = days;
            }
        }

        // Optimistic: the card moves to its new state/tab at once;
        // the server's response replaces the guess, and any failure
        // restores the exact previous card.
        const snapshot = { ...request };
        const daysValue = body.duration_days;
        try {
            const updated = await optimisticUpdate(
                function () {
                    pendingIds.add(id);
                    request.status = predictedStatus(action, request.terms) || request.status;
                    if (action === "approve" && body.duration_days) {
                        request.duration_days = body.duration_days;
                    }
                    if (action === "request_extension") {
                        request.pending_extension_days = body.extension_days;
                    }
                    if (action === "approve_extension" && request.pending_extension_days) {
                        request.duration_days = (request.duration_days || 0) +
                            request.pending_extension_days;
                        request.pending_extension_days = null;
                    }
                    if (action === "decline_extension" ||
                        action === "cancel_extension" ||
                        action === "mark_returned" || action === "return") {
                        request.pending_extension_days = null;
                    }
                    render();
                },
                function () {
                    return api("/requests/" + id, {
                        method: "PATCH",
                        body: JSON.stringify(body)
                    });
                },
                function () {
                    // Delete BEFORE render, or the rolled-back card
                    // renders with permanently disabled buttons.
                    pendingIds.delete(id);
                    Object.assign(request, snapshot);
                    render();
                    if (daysValue) {
                        const input = listEl.querySelector(
                            '[data-days-for="' + id + '"]');
                        if (input) { input.value = daysValue; }
                    }
                }
            );
            pendingIds.delete(id);
            if (updated) {
                const index = requests.findIndex(function (r) { return r.id === id; });
                if (index !== -1) { requests[index] = updated; }
                render();
            } else {
                await load();
            }
            notify(doneText[action], "success");
        } catch (error) {
            // Rollback already re-rendered with buttons enabled and
            // the days input restored; rendering again would wipe it.
            pendingIds.delete(id);
            notify(error.message, "error");
        }
    });

    async function start() {
        listEl.innerHTML = '<p class="note">Loading your requests...</p>';
        try {
            await load();
        } catch (error) {
            emptyEl.hidden = true;
            showLoadError(listEl, error.message, start);
        }
    }
    start();
}

