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

function getToken() {
    return localStorage.getItem("token");
}

// Fetch with a timeout, so a hung request cannot spin forever.
// The limit is generous (60s) because the free Render backend
// "sleeps" when idle and can take ~20s to wake up; a normal
// request finishes in well under a second once it is awake.
const API_TIMEOUT_MS = 60000;

async function fetchWithTimeout(url, options = {}) {
    const controller = new AbortController();
    const timer = setTimeout(function () { controller.abort(); }, API_TIMEOUT_MS);
    try {
        return await fetch(url, { ...options, signal: controller.signal });
    } finally {
        clearTimeout(timer);
    }
}

// Talk to the backend. Adds your token, and turns errors into readable messages.
async function api(path, options = {}) {

    let response;

    try {
        response = await fetchWithTimeout(API_URL + path, {
            ...options,
            headers: {
                "Content-Type": "application/json",
                Authorization: "Bearer " + getToken(),
                ...(options.headers || {})
            }
        });
    } catch (error) {
        if (error && error.name === "AbortError") {
            throw new Error("The server is taking too long to respond. It may be waking up - please try again in a moment.");
        }
        throw new Error("Cannot reach the server. Is the backend running?");
    }

    // Token expired or invalid: log out
    if (response.status === 401) {
        localStorage.removeItem("token");
        window.location.href = "login.html";
        return null;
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

// Pages that need a login
const protectedPages = ["index.html", "communities.html", "messages.html", "profile.html", "tracking.html"];
const currentPage = window.location.pathname.split("/").pop() || "index.html";

if (protectedPages.includes(currentPage) && !getToken()) {
    window.location.href = "login.html";
}

// Ask the backend who the token belongs to
async function loadCurrentUser() {
    const token = getToken();
    if (!token) { return null; }

    try {
        const response = await fetchWithTimeout(API_URL + "/me", {
            headers: { Authorization: "Bearer " + token }
        });

        // Token expired or invalid: log out
        if (response.status === 401) {
            localStorage.removeItem("token");
            window.location.href = "login.html";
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
            avatar.textContent = user.name.charAt(0).toUpperCase();
            avatar.title = user.name;
            document.getElementById("menuName").textContent = user.name;
            document.getElementById("menuEmail").textContent = user.email;
        }
    });

    // Sign out: delete the token
    document.querySelectorAll('a[href="login.html"]').forEach(function (link) {
        link.addEventListener("click", function () {
            localStorage.removeItem("token");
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

    loginForm.addEventListener("submit", async function (event) {

        // Prevent page refresh
        event.preventDefault();

        const email = document.getElementById("email").value.trim();
        const password = document.getElementById("password").value;

        if (!email || !password) {
            showMessage(message, "Please fill in all fields.", "error");
            return;
        }

        // Send the email and password to the backend
        try {
            const response = await fetch(API_URL + "/auth/login", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ email: email, password: password })
            });

            const data = await response.json();

            if (response.ok) {
                // Keep the token so other pages can prove who you are
                localStorage.setItem("token", data.access_token);
                window.location.href = "index.html";
            } else {
                const text = typeof data.detail === "string"
                    ? data.detail
                    : "Please check your details and try again.";
                showMessage(message, text, "error");
            }
        } catch (error) {
            showMessage(message, "Cannot reach the server. Is the backend running?", "error");
        }
    });
}


/* =========================
   4. REGISTER FORM (register.html)
========================= */

const registerForm = document.getElementById("registerForm");

if (registerForm) {

    const message = document.getElementById("formMessage");

    registerForm.addEventListener("submit", async function (event) {

        event.preventDefault();

        const name = document.getElementById("fullName").value.trim();
        const email = document.getElementById("email").value.trim();
        const password = document.getElementById("password").value;
        const confirm = document.getElementById("confirmPassword").value;

        if (!name || !email || !password || !confirm) {
            showMessage(message, "Please fill in all fields.", "error");
            return;
        }

        if (!email.includes("@") || !email.includes(".")) {
            showMessage(message, "Please enter a valid email address.", "error");
            return;
        }

        if (password.length < 8) {
            showMessage(message, "Password must be at least 8 characters.", "error");
            return;
        }

        if (password !== confirm) {
            showMessage(message, "Passwords do not match.", "error");
            return;
        }

        // Send the new account details to the backend
        try {
            const response = await fetch(API_URL + "/auth/register", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ name: name, email: email, password: password })
            });

            if (response.ok) {
                showMessage(message, "Account created. Redirecting to sign in...", "success");
                setTimeout(function () { window.location.href = "login.html"; }, 1000);
            } else {
                const data = await response.json();
                const text = typeof data.detail === "string"
                    ? data.detail
                    : "Please check your details and try again.";
                showMessage(message, text, "error");
            }
        } catch (error) {
            showMessage(message, "Cannot reach the server. Is the backend running?", "error");
        }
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

    /* ----- small helpers ----- */

    function getInitials(name) {
        return name
            .split(" ")
            .map(function (part) { return part.charAt(0); })
            .join("")
            .slice(0, 2)
            .toUpperCase();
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

    /* ----- the "new post" form and the message line (built here, no HTML edits needed) ----- */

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
                '<input id="homePrice" type="number" min="0" step="1" placeholder="e.g. 50">' +
            '</div>' +
            '<p class="form-message" id="homeFormMessage" aria-live="polite"></p>' +
            '<div class="form-actions">' +
                '<button type="submit" class="mini-btn primary">Post</button>' +
                '<button type="button" class="mini-btn" id="homeCancel">Cancel</button>' +
            '</div>' +
        '</form>'
    );

    const notice = document.getElementById("homeNotice");
    const postForm = document.getElementById("homePostForm");

    function notify(text, type) {
        notice.textContent = text || "";
        notice.className = "community-notice " + (type || "");
        notice.hidden = !text;
    }

    function openForm() {
        notify("");
        postForm.hidden = false;
        window.scrollTo({ top: 0, behavior: "smooth" });
        document.getElementById("homeTitle").focus();
    }

    function closeForm() {
        postForm.reset();
        document.getElementById("homePriceField").hidden = true;
        document.getElementById("homeFormMessage").textContent = "";
        postForm.hidden = true;
    }

    /* ----- talking to the backend ----- */

    async function loadPosts() {
        const path = searchText.trim()
            ? "/posts?q=" + encodeURIComponent(searchText.trim())
            : "/posts";
        const data = await api(path);
        if (data) { posts = data; }
    }

    async function refreshFeed() {
        try {
            await loadPosts();
        } catch (error) {
            notify(error.message, "error");
        }
        renderFeed();
    }

    // Ask for an item -> POST /posts/{id}/requests, then open the chat
    async function requestItem(id) {
        const text = window.prompt("Add a short message for the owner (optional):", "");
        if (text === null) { return; }
        try {
            const created = await api("/posts/" + id + "/requests", {
                method: "POST",
                body: JSON.stringify({ message: text.trim() || null })
            });
            window.location.href = "messages.html#r" + created.id;
        } catch (error) {
            notify(error.message, "error");
            window.scrollTo({ top: 0, behavior: "smooth" });
        }
    }

    // Delete your own post -> DELETE /posts/{id}
    async function deletePost(id) {
        if (!window.confirm("Delete this post? This cannot be undone.")) { return; }
        try {
            await api("/posts/" + id, { method: "DELETE" });
            await loadPosts();
            renderFeed();
            notify("Post deleted.", "success");
        } catch (error) {
            notify(error.message, "error");
        }
        window.scrollTo({ top: 0, behavior: "smooth" });
    }

    // Share a new item -> POST /posts
    async function submitPost() {

        const message = document.getElementById("homeFormMessage");
        const title = document.getElementById("homeTitle").value.trim();
        const description = document.getElementById("homeDescription").value.trim();
        const terms = document.getElementById("homeTerms").value;

        if (title.length < 3) {
            showMessage(message, "Please enter a title of at least 3 characters.", "error");
            return;
        }

        const body = { title: title, description: description || null, terms: terms };

        if (terms === "rent") {
            const price = document.getElementById("homePrice").value;
            if (price === "" || Number(price) < 0) {
                showMessage(message, "Please enter the rental price.", "error");
                return;
            }
            body.price = Number(price);
        }

        const button = postForm.querySelector("button[type=submit]");
        button.disabled = true;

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
            button.disabled = false;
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
            '<article class="post-card type-' + escapeHtml(post.terms || "lend") + '">' +
                '<div class="post-thumb">' +
                    '<i data-lucide="' + info.icon + '"></i>' +
                    '<span class="badge">' + info.label + '</span>' +
                    (post.price != null ? '<span class="price">\u20B9' + escapeHtml(post.price) + '/day</span>' : '') +
                '</div>' +
                '<div class="post-body">' +
                    '<h3>' + escapeHtml(post.title) + '</h3>' +
                    '<p class="post-where"><i data-lucide="globe"></i>Public</p>' +
                    '<p class="post-desc">' + escapeHtml(post.description || "") + '</p>' +
                    '<div class="post-meta">' +
                        '<span class="avatar">' + escapeHtml(getInitials(post.author_name)) + '</span>' +
                        '<a class="user-link" href="profile.html#' + post.author_id + '">' + escapeHtml(post.is_mine ? "You" : post.author_name) + '</a>' +
                        '<span>&middot;</span>' +
                        '<span>' + escapeHtml(timeAgo(post.created_at)) + '</span>' +
                    '</div>' +
                    '<div class="card-actions">' + main + del + '</div>' +
                '</div>' +
            '</article>'
        );
    }

    function renderFeed() {

        const visible = posts.filter(function (post) {
            return activeType === "all" || post.terms === activeType;
        });

        feed.innerHTML = visible.map(buildCard).join("");

        emptyState.textContent = searchText.trim() || activeType !== "all"
            ? "No items match your search or filter."
            : "Nothing shared yet. Be the first to post something!";
        emptyState.hidden = visible.length !== 0;

        resultCount.textContent =
            visible.length + (visible.length === 1 ? " item" : " items");

        renderIcons();
    }

    /* ----- events ----- */

    feed.addEventListener("click", function (event) {
        const button = event.target.closest("button[data-act]");
        if (!button) { return; }
        const id = Number(button.dataset.id);
        if (button.dataset.act === "borrow") { requestItem(id); }
        if (button.dataset.act === "delete-post") { deletePost(id); }
    });

    filterButtons.forEach(function (button) {
        button.addEventListener("click", function () {
            activeType = button.dataset.filter;
            filterButtons.forEach(function (other) {
                const isActive = other === button;
                other.classList.toggle("active", isActive);
                other.setAttribute("aria-pressed", String(isActive));
            });
            renderFeed();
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
    refreshFeed();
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
    let searchTimer = null;
    let offersByPost = {};    // postId -> people who offered help (opened by the asker)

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
        notice.textContent = text || "";
        notice.className = "community-notice " + (type || "");
        notice.hidden = !text;
    }

    function setActiveTab(newTab) {
        tab = newTab;
        tabButtons.forEach(function (button) {
            const isActive = button.dataset.ctab === tab;
            button.classList.toggle("active", isActive);
            button.setAttribute("aria-pressed", String(isActive));
        });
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

    async function loadCommunities() {
        const path = query.trim()
            ? "/communities?q=" + encodeURIComponent(query.trim())
            : "/communities";
        const data = await api(path);
        if (data) { communities = data; }
    }

    async function loadDetailData() {
        const c = findCommunity(openId);
        try {
            posts = (await api("/communities/" + openId + "/posts")) || [];
            members = (await api("/communities/" + openId + "/members")) || [];
            joinRequests = (c && c.my_role === "admin")
                ? ((await api("/communities/" + openId + "/requests")) || [])
                : [];
        } catch (error) {
            posts = [];
            members = [];
            joinRequests = [];
            notify(error.message, "error");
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

    function renderList() {

        const q = query.trim();

        // While searching, show every match; otherwise show the chosen tab
        const items = communities.filter(function (c) {
            if (q !== "") { return true; }
            return tab === "mine" ? c.my_status === "active" : c.my_status !== "active";
        });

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
                                c.member_count.toLocaleString() + ' members</p>' +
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
        resultCount.textContent = items.length + (items.length === 1 ? " community" : " communities");

        renderIcons();
    }

    async function refreshList() {
        try {
            await loadCommunities();
        } catch (error) {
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
                    '<span class="avatar">' + escapeHtml(initials(o.helper_name)) + '</span>' +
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
            '<article class="post-card type-' + (post.terms || "lend") + '">' +
                '<div class="post-thumb">' +
                    '<i data-lucide="' + info.icon + '"></i>' +
                    '<span class="badge">' + info.label + '</span>' +
                    (post.price != null ? '<span class="price">\u20B9' + escapeHtml(post.price) + '/day</span>' : '') +
                '</div>' +
                '<div class="post-body">' +
                    '<h3>' + escapeHtml(post.title) + '</h3>' +
                    '<p class="post-desc">' + escapeHtml(post.description || "") + '</p>' +
                    '<div class="post-meta">' +
                        '<span class="avatar">' + escapeHtml(initials(post.author_name)) + '</span>' +
                        '<a class="user-link" href="profile.html#' + post.author_id + '">' + escapeHtml(post.is_mine ? "You" : post.author_name) + '</a>' +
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
                '<div class="post-thumb">' +
                    '<i data-lucide="hand-helping"></i>' +
                    '<span class="badge">Request</span>' +
                '</div>' +
                '<div class="post-body">' +
                    '<h3>' + escapeHtml(post.title) + '</h3>' +
                    '<p class="post-desc">' + escapeHtml(post.description || "") + '</p>' +
                    '<div class="post-meta">' +
                        '<span class="avatar">' + escapeHtml(initials(post.author_name)) + '</span>' +
                        '<a class="user-link" href="profile.html#' + post.author_id + '">' + escapeHtml(post.is_mine ? "You" : post.author_name) + '</a>' +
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
                    '<span class="avatar avatar-lg">' + escapeHtml(initials(person.name)) + '</span>' +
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
                          '<input id="postPrice" type="number" min="0" step="1" placeholder="e.g. 50">' +
                      '</div>'
                    : '') +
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
                    '<span class="avatar avatar-lg">' + escapeHtml(initials(m.name)) + '</span>' +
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

        const c = findCommunity(openId);

        if (!c) {
            showList();
            return;
        }

        const isAdmin = c.my_role === "admin";

        const offers = posts.filter(function (p) { return p.kind === "offer"; });
        const requests = posts.filter(function (p) { return p.kind === "request"; });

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
                        c.member_count.toLocaleString() + ' members</p>' +
                    '<p class="detail-desc">' + escapeHtml(c.description || "") + '</p>' +
                '</div>' +
            '</div>' +

            (isAdmin ? adminPanel() : '') +

            '<div class="tabs">' +
                '<button type="button" class="tab' + (detailTab === "offers" ? ' active' : '') +
                    '" data-dtab="offers">Offers (' + offers.length + ')</button>' +
                '<button type="button" class="tab' + (detailTab === "requests" ? ' active' : '') +
                    '" data-dtab="requests">Requests (' + requests.length + ')</button>' +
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

        renderIcons();
    }

    async function showDetail(id) {
        openId = id;
        detailTab = "offers";
        postFormOpen = false;
        offersByPost = {};
        notify("");
        showView("detail");
        detailView.innerHTML = '<p class="note">Loading...</p>';
        await loadDetailData();
        renderDetail();
        window.scrollTo(0, 0);
    }

    /* ----- actions ----- */

    async function joinCommunity(id) {
        try {
            const result = await api("/communities/" + id + "/join", { method: "POST" });
            if (!result) { return; }
            await loadCommunities();
            if (result.status === "active") {
                setActiveTab("mine");
                await showDetail(id);
                notify("You joined the community.", "success");
            } else {
                renderList();
                notify("Request sent. The admin will review it.", "success");
            }
        } catch (error) {
            notify(error.message, "error");
        }
    }

    async function decideRequest(userId, action) {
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
        }
    }

   // Ask for an item (lend / rent / giveaway) -> POST /posts/{id}/requests
async function requestItem(id) {
    const text = window.prompt("Add a short message for the owner (optional):", "");
    if (text === null) { return; }
    try {
        const created = await api("/posts/" + id + "/requests", {
            method: "POST",
            body: JSON.stringify({ message: text.trim() || null })
        });

        // Open the chat for this request (messages.html#12 opens request 12)
        window.location.href = "messages.html#r" + created.id;
        return;
    } catch (error) {
        notify(error.message, "error");
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
}

    // Offer help on someone's request -> POST /posts/{id}/offers
    async function offerHelp(id) {
        const text = window.prompt("Add a short message (optional):", "");
        if (text === null) { return; }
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
        }
        window.scrollTo({ top: 0, behavior: "smooth" });
    }

    // The asker opens/closes the list of helpers -> GET /posts/{id}/offers
    async function toggleOffers(id) {
        if (offersByPost[id]) {
            delete offersByPost[id];
            renderDetail();
            return;
        }
        try {
            offersByPost[id] = (await api("/posts/" + id + "/offers")) || [];
            renderDetail();
        } catch (error) {
            notify(error.message, "error");
            window.scrollTo({ top: 0, behavior: "smooth" });
        }
    }

    // Delete a post -> DELETE /posts/{id}
    async function deletePost(id) {
        if (!window.confirm("Delete this post? This cannot be undone.")) { return; }
        try {
            await api("/posts/" + id, { method: "DELETE" });
            delete offersByPost[id];
            await loadDetailData();
            renderDetail();
            notify("Post deleted.", "success");
        } catch (error) {
            notify(error.message, "error");
        }
        window.scrollTo({ top: 0, behavior: "smooth" });
    }

    async function submitCommunity(form) {

        const message = document.getElementById("communityFormMessage");
        const name = document.getElementById("cName").value.trim();
        const description = document.getElementById("cDescription").value.trim();

        if (name.length < 3) {
            showMessage(message, "Please enter a name of at least 3 characters.", "error");
            return;
        }

        const button = form.querySelector("button[type=submit]");
        button.disabled = true;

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
                notify("Community created. You are its admin.", "success");
            }
        } catch (error) {
            showMessage(message, error.message, "error");
        } finally {
            button.disabled = false;
        }
    }

    async function submitPost(form) {

        const message = document.getElementById("postFormMessage");
        const isOffer = detailTab === "offers";
        const title = document.getElementById("postTitle").value.trim();
        const description = document.getElementById("postDescription").value.trim();

        if (title.length < 3) {
            showMessage(message, "Please enter a title of at least 3 characters.", "error");
            return;
        }

        const body = {
            title: title,
            description: description || null,
            kind: isOffer ? "offer" : "request"
        };

        if (isOffer) {
            body.terms = document.getElementById("postTerms").value;
            if (body.terms === "rent") {
                const price = document.getElementById("postPrice").value;
                if (price === "" || Number(price) < 0) {
                    showMessage(message, "Please enter the rental price.", "error");
                    return;
                }
                body.price = Number(price);
            }
        }

        const button = form.querySelector("button[type=submit]");
        button.disabled = true;

        try {
            const created = await api("/communities/" + openId + "/posts", {
                method: "POST",
                body: JSON.stringify(body)
            });

            if (created) {
                postFormOpen = false;
                await loadDetailData();
                renderDetail();
                notify("Posted.", "success");
                window.scrollTo(0, 0);
            }
        } catch (error) {
            showMessage(message, error.message, "error");
            button.disabled = false;
        }
    }

    /* ----- events ----- */

    communityApp.addEventListener("click", function (event) {

        const tabButton = event.target.closest("[data-dtab]");
        if (tabButton) {
            detailTab = tabButton.dataset.dtab;
            postFormOpen = false;
            renderDetail();
            return;
        }

        const button = event.target.closest("button[data-act]");
        if (!button) { return; }

        const act = button.dataset.act;

        if (act === "open") { showDetail(Number(button.dataset.id)); }
        if (act === "join" || act === "request") { joinCommunity(Number(button.dataset.id)); }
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
            renderDetail();
        }

        if (act === "approve" || act === "decline") {
            decideRequest(Number(button.dataset.uid), act);
        }

        if (act === "borrow") { requestItem(Number(button.dataset.id)); }
        if (act === "help") { offerHelp(Number(button.dataset.id)); }
        if (act === "view-offers") { toggleOffers(Number(button.dataset.id)); }
        if (act === "delete-post") { deletePost(Number(button.dataset.id)); }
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

    grid.innerHTML = '<p class="note">Loading communities...</p>';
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
        cancel: "Request cancelled."
    };

    const list = document.getElementById("conversations");
    const noConversations = document.getElementById("noConversations");
    const searchInput = document.getElementById("searchInput");
    const threadEmpty = document.getElementById("threadEmpty");
    const threadBody = document.getElementById("threadBody");
    const threadAvatar = document.getElementById("threadAvatar");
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

    /* ----- small helpers ----- */

    function initials(name) {
        return name
            .split(" ")
            .map(function (part) { return part.charAt(0); })
            .join("")
            .slice(0, 2)
            .toUpperCase();
    }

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

    function notify(text, type) {
        chatNotice.textContent = text || "";
        chatNotice.className = "community-notice " + (type || "");
        chatNotice.hidden = !text;
    }

    /* ----- talking to the backend ----- */

    // Borrow requests and help offers you are part of, newest first
    async function loadConversations() {

        const results = await Promise.all([
            api("/me/requests"),
            api("/me/offers").catch(function () { return []; })   // older backend: no offers yet
        ]);

        const borrow = (results[0] || []).map(function (r) {
            return {
                key: "r" + r.id, kind: "borrow", id: r.id,
                name: r.other_name, about: r.post_title,
                status: r.status, owner: r.i_am_owner, terms: r.terms,
                message: r.message, createdAt: r.created_at
            };
        });

        const offers = (results[1] || []).map(function (o) {
            return {
                key: "o" + o.id, kind: "offer", id: o.id,
                name: o.other_name, about: o.post_title,
                status: "offer", owner: o.i_am_asker, terms: null,
                message: o.message, createdAt: o.created_at
            };
        });

        conversations = borrow.concat(offers).sort(function (a, b) {
            return toDate(b.createdAt) - toDate(a.createdAt);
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
            const changed = forceBottom || data.length !== messages.length || lastId(data) !== lastId(messages);

            messages = data;
            if (changed) { renderMessages(forceBottom); }
            notify("");
        } catch (error) {
            notify(error.message, "error");
        }
    }

    /* ----- drawing the page ----- */

    function previewText(c) {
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
            return (
                '<button type="button" class="conv' + (c.key === activeKey ? ' active' : '') + '" data-key="' + escapeHtml(c.key) + '">' +
                    '<span class="avatar">' + escapeHtml(initials(c.name)) + '</span>' +
                    '<span class="conv-main">' +
                        '<span class="conv-top"><strong>' + escapeHtml(c.name) + '</strong>' +
                            '<span>' + escapeHtml(statusLabel(c)) + '</span></span>' +
                        '<span class="conv-about">' + escapeHtml(c.about) + '</span>' +
                        '<span class="conv-last" style="display:block">' + escapeHtml(previewText(c)) + '</span>' +
                    '</span>' +
                '</button>'
            );
        }).join("");

        noConversations.textContent = q === ""
            ? "No conversations yet. When you request an item, offer help, or someone does the same with yours, it appears here."
            : "No conversations match your search.";
        noConversations.hidden = items.length !== 0;
    }

    function actionButton(action, label, primary) {
        return '<button type="button" class="mini-btn' + (primary ? ' primary' : '') +
               '" data-act="' + action + '">' + label + '</button>';
    }

    // The status badge plus the buttons that this person may press right now
    function renderContext(c) {

        let actions = "";

        // Help offers are chat only, so they have no buttons
        if (c.kind === "borrow") {
            if (c.owner && c.status === "pending") {
                actions = actionButton("approve", "Approve", true) + actionButton("decline", "Decline", false);
            }
            if (c.owner && c.status === "approved") {
                actions = actionButton("handover", c.terms === "giveaway" ? "Mark as given" : "Mark as handed over", true);
            }
            if (c.owner && c.status === "active" && c.terms !== "giveaway") {
                actions = actionButton("return", "Mark as returned", true);
            }
            if (!c.owner && (c.status === "pending" || c.status === "approved")) {
                actions = actionButton("cancel", "Cancel request", false);
            }
        }

        threadContext.innerHTML =
            '<strong>' + escapeHtml(c.about) + '</strong>' +
            '<span class="status status-' + escapeHtml(c.status) + '">' + escapeHtml(statusLabel(c)) + '</span>' +
            (actions ? '<span class="spacer"></span>' + actions : '');
    }

    function bubble(m) {
        return (
            '<div class="msg ' + (m.mine ? 'me' : 'them') + '">' +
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

        threadAvatar.textContent = initials(c.name);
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
        const row = event.target.closest(".conv");
        if (row) { openConversation(row.dataset.key, true); }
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
        button.disabled = true;

        try {
            await api("/requests/" + c.id, {
                method: "PATCH",
                body: JSON.stringify({ action: action })
            });
            await loadConversations();
            renderConversations();
            renderContext(findConversation(activeKey));
            notify(doneText[action], "success");
        } catch (error) {
            notify(error.message, "error");
            button.disabled = false;
        }
    });

    // Send a message
    chatForm.addEventListener("submit", async function (event) {

        event.preventDefault();

        const text = chatInput.value.trim();
        const c = findConversation(activeKey);
        if (!text || !c) { return; }

        const key = activeKey;
        const sendButton = chatForm.querySelector("button[type=submit]");
        sendButton.disabled = true;

        try {
            const sent = await api(messagesPath(c), {
                method: "POST",
                body: JSON.stringify({ body: text })
            });

            if (sent && key === activeKey) {
                messages.push(sent);
                chatInput.value = "";
                renderMessages(true);
                notify("");
            }
        } catch (error) {
            notify(error.message, "error");
        } finally {
            sendButton.disabled = false;
        }
    });

    searchInput.addEventListener("input", function () {
        query = searchInput.value;
        renderConversations();
    });

    // Every 4 seconds: look for new messages, new conversations and changed statuses
    setInterval(async function () {

        if (document.hidden) { return; }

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

    }, 4000);

    /* ----- start ----- */

    async function start() {

        list.innerHTML = '<p class="note" style="padding:16px">Loading conversations...</p>';

        try {
            await loadConversations();
        } catch (error) {
            list.innerHTML = "";
            noConversations.textContent = error.message;
            noConversations.hidden = false;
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
    let notice = { text: "", type: "" };

    /* ----- small helpers ----- */

    function initials(name) {
        return name
            .split(" ")
            .map(function (part) { return part.charAt(0); })
            .join("")
            .slice(0, 2)
            .toUpperCase();
    }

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
        return '<p class="community-notice ' + notice.type + '" role="status"' +
               (notice.text ? '' : ' hidden') + '>' + escapeHtml(notice.text) + '</p>';
    }

    function say(text, type) {
        notice = { text: text, type: type || "" };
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
        return (
            '<form class="inline-form" id="profileForm" novalidate>' +
                '<h2>Edit your profile</h2>' +
                '<label for="pName">Name</label>' +
                '<input id="pName" type="text" maxlength="100" value="' + escapeHtml(p.name) + '">' +
                '<label for="pLocation">Where are you? (college, hostel, area)</label>' +
                '<input id="pLocation" type="text" maxlength="100" value="' + escapeHtml(p.location || "") + '">' +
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
            '<article class="post-card type-' + escapeHtml(post.terms || "lend") + '">' +
                '<div class="post-thumb">' +
                    '<i data-lucide="' + info.icon + '"></i>' +
                    '<span class="badge">' + info.label + '</span>' +
                    (post.price != null ? '<span class="price">\u20B9' + escapeHtml(post.price) + '/day</span>' : '') +
                '</div>' +
                '<div class="post-body">' +
                    '<h3>' + escapeHtml(post.title) + '</h3>' +
                    '<p class="post-desc">' + escapeHtml(post.description || "") + '</p>' +
                    '<div class="post-meta"><span>' + escapeHtml(timeAgo(post.created_at)) + '</span></div>' +
                    '<div class="card-actions">' + main + del + '</div>' +
                '</div>' +
            '</article>'
        );
    }

    function render() {

        const p = profile;
        const firstName = p.name.split(" ")[0];

        const bio = p.bio
            ? escapeHtml(p.bio)
            : (p.is_me ? "Add a short bio so people know who you are." : "No bio yet.");

        const details = [];
        if (p.location) { details.push(escapeHtml(p.location)); }
        details.push("Member since " + escapeHtml(formatDate(p.member_since)));

        profileApp.innerHTML =
            noticeHtml() +

            '<section class="profile-card">' +
                '<span class="c-logo c-logo-lg avatar-round">' + escapeHtml(initials(p.name)) + '</span>' +
                '<div class="grow">' +
                    '<h1>' + escapeHtml(p.name) + (p.is_me ? '<span class="role-badge">You</span>' : '') + '</h1>' +
                    '<p class="c-meta">' + details.join(' &middot; ') + '</p>' +
                    '<p class="detail-desc">' + bio + '</p>' +
                    (p.is_me && p.email ? '<p class="note">' + escapeHtml(p.email) + ' (only you can see this)</p>' : '') +
                '</div>' +
                (p.is_me && !editing
                    ? '<button type="button" class="mini-btn primary" data-act="edit-profile">Edit profile</button>'
                    : '') +
            '</section>' +

            (editing ? editFormHtml(p) : '') +

            statsHtml(p) +

            '<h2 class="section-title">' + (p.is_me ? 'Your public items' : 'Shared by ' + escapeHtml(firstName)) + '</h2>' +

            (posts.length
                ? '<section class="feed" aria-label="Public items">' + posts.map(postCard).join("") + '</section>'
                : '<p class="empty-state">' + (p.is_me
                    ? 'You have not shared anything publicly yet. Post an item from the Home page.'
                    : 'Nothing shared publicly yet.') + '</p>');

        // character counter for the bio box
        const bioBox = document.getElementById("pBio");
        if (bioBox) {
            const count = document.getElementById("pBioCount");
            const update = function () { count.textContent = bioBox.value.length + " / 300"; };
            bioBox.addEventListener("input", update);
            update();
        }

        renderIcons();
    }

    /* ----- talking to the backend ----- */

    async function start() {

        editing = false;
        profileApp.innerHTML = '<p class="note">Loading profile...</p>';

        try {
            me = await api("/me");
            const wanted = Number(window.location.hash.slice(1)) || me.id;

            const results = await Promise.all([
                api("/users/" + wanted),
                api("/users/" + wanted + "/posts")
            ]);

            profile = results[0];
            posts = results[1] || [];
            document.title = profile.name + " | ShareKart";
            render();
        } catch (error) {
            profileApp.innerHTML = '<p class="community-notice error">' + escapeHtml(error.message) + '</p>';
        }
    }

    async function saveProfile(form) {

        const message = document.getElementById("profileFormMessage");
        const name = document.getElementById("pName").value.trim();

        if (!name) {
            showMessage(message, "Please enter your name.", "error");
            return;
        }

        const button = form.querySelector("button[type=submit]");
        button.disabled = true;

        try {
            const saved = await api("/me/profile", {
                method: "PATCH",
                body: JSON.stringify({
                    name: name,
                    location: document.getElementById("pLocation").value.trim() || null,
                    bio: document.getElementById("pBio").value.trim() || null
                })
            });

            if (saved) {
                profile = saved;
                editing = false;
                say("Profile saved.", "success");

                // update the name shown in the top-right menu straight away
                const menuButton = document.getElementById("userMenuButton");
                const menuName = document.getElementById("menuName");
                if (menuButton) { menuButton.textContent = saved.name.charAt(0).toUpperCase(); }
                if (menuName) { menuName.textContent = saved.name; }

                render();
                say("");
            }
        } catch (error) {
            showMessage(message, error.message, "error");
            button.disabled = false;
        }
    }

    async function requestItem(id) {
        const text = window.prompt("Add a short message for the owner (optional):", "");
        if (text === null) { return; }
        try {
            const created = await api("/posts/" + id + "/requests", {
                method: "POST",
                body: JSON.stringify({ message: text.trim() || null })
            });
            window.location.href = "messages.html#r" + created.id;
        } catch (error) {
            say(error.message, "error");
            render();
            window.scrollTo({ top: 0, behavior: "smooth" });
        }
    }

    async function deletePost(id) {
        if (!window.confirm("Delete this post? This cannot be undone.")) { return; }
        try {
            await api("/posts/" + id, { method: "DELETE" });
            posts = (await api("/users/" + profile.id + "/posts")) || [];
            profile = await api("/users/" + profile.id);
            say("Post deleted.", "success");
        } catch (error) {
            say(error.message, "error");
        }
        render();
        say("");
        window.scrollTo({ top: 0, behavior: "smooth" });
    }

    /* ----- events ----- */

    profileApp.addEventListener("click", function (event) {

        const button = event.target.closest("button[data-act]");
        if (!button) { return; }

        const act = button.dataset.act;

        if (act === "edit-profile") { editing = true; render(); document.getElementById("pName").focus(); }
        if (act === "cancel-edit") { editing = false; render(); }
        if (act === "borrow") { requestItem(Number(button.dataset.id)); }
        if (act === "delete-post") { deletePost(Number(button.dataset.id)); }
    });

    profileApp.addEventListener("submit", function (event) {
        event.preventDefault();
        if (event.target.id === "profileForm") { saveProfile(event.target); }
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
        noticeEl.textContent = text || "";
        noticeEl.className = "community-notice " + (type || "");
        noticeEl.hidden = !text;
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

    // One timeline step: label + date, or a dimmed "not yet" step
    function step(label, iso) {
        return '<li class="track-step' + (iso ? " done" : "") + '">' +
            '<span class="track-dot" aria-hidden="true"></span>' +
            '<span class="track-step-label">' + escapeHtml(label) + '</span>' +
            '<span class="track-step-date">' + (iso ? escapeHtml(formatDate(iso)) : "—") + '</span>' +
            '</li>';
    }

    function timeline(r) {
        let steps = step("Requested", r.created_at) +
            step("Approved", r.approved_at) +
            step("Handed over", r.handed_over_at);
        if (r.terms === "giveaway") {
            steps += step("Completed", r.completed_at);
        } else {
            steps += step("Due", r.due_at) + step("Returned", r.returned_at);
        }
        return '<ol class="track-timeline">' + steps + '</ol>';
    }

    // The buttons this person may press right now (same rules as the
    // backend TRANSITIONS table; the server still checks every action)
    function actions(r) {
        let html = "";

        if (r.i_am_owner && r.status === "pending") {
            if (r.terms === "lend" || r.terms === "rent") {
                html += '<label class="track-days">Days ' +
                    '<input type="number" min="1" max="90" value="7" ' +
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
        if (r.i_am_owner && r.status === "active" && r.terms !== "giveaway") {
            html += '<button type="button" class="mini-btn primary" data-act="return" data-id="' + r.id + '">Mark as returned</button>';
        }
        if (!r.i_am_owner && (r.status === "pending" || r.status === "approved")) {
            html += '<button type="button" class="mini-btn" data-act="cancel" data-id="' + r.id + '">Cancel request</button>';
        }

        html += '<a class="mini-btn" href="messages.html#r' + r.id + '">Chat</a>';
        return '<div class="track-actions">' + html + '</div>';
    }

    function card(r) {
        const who = r.i_am_owner
            ? "Requested by " + r.other_name
            : "Owner: " + r.other_name;

        let facts = "";
        if (r.due_at && r.status === "active") {
            facts += '<span>Due back <strong>' + escapeHtml(formatDate(r.due_at)) + '</strong></span>';
        }
        if (r.duration_days) {
            facts += '<span>Period <strong>' + r.duration_days + (r.duration_days === 1 ? " day" : " days") + '</strong></span>';
        }
        if (r.total_price !== null && r.total_price !== undefined) {
            facts += '<span>Total <strong>' + escapeHtml(money(r.total_price)) + '</strong></span>';
        }

        return '<article class="track-card">' +
            '<div class="track-head">' +
                '<div class="grow">' +
                    '<h2>' + escapeHtml(r.post_title) + '</h2>' +
                    '<p class="note">' + escapeHtml(termsText[r.terms] || r.terms || "") +
                        ' · ' + escapeHtml(who) + '</p>' +
                '</div>' +
                '<span class="status status-' + escapeHtml(r.status) + '">' + escapeHtml(statusLabel(r)) + '</span>' +
                (r.is_overdue ? '<span class="status status-overdue">Overdue</span>' : '') +
            '</div>' +
            (r.is_overdue
                ? '<p class="track-overdue">This item is past its due date' +
                  (r.due_at ? ' (' + escapeHtml(formatDate(r.due_at)) + ')' : '') +
                  '. ' + (r.i_am_owner ? 'Follow up with the borrower.' : 'Please return it or message the owner.') + '</p>'
                : '') +
            (facts ? '<div class="track-facts">' + facts + '</div>' : '') +
            timeline(r) +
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
        requests = (await api("/me/requests")) || [];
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
        const body = { action: action };

        if (action === "approve") {
            const daysInput = listEl.querySelector('[data-days-for="' + id + '"]');
            if (daysInput) {
                const days = Number(daysInput.value);
                if (!Number.isInteger(days) || days < 1 || days > 90) {
                    notify("Borrow period must be between 1 and 90 days.", "error");
                    daysInput.focus();
                    return;
                }
                body.duration_days = days;
            }
        }

        button.disabled = true;
        try {
            await api("/requests/" + id, {
                method: "PATCH",
                body: JSON.stringify(body)
            });
            await load();
            notify(doneText[action], "success");
        } catch (error) {
            notify(error.message, "error");
            button.disabled = false;
        }
    });

    listEl.innerHTML = '<p class="note">Loading your requests...</p>';
    load().catch(function (error) {
        listEl.innerHTML = "";
        notify(error.message, "error");
    });
}
