(function () {
  "use strict";

  var root = document.getElementById("phrase-database-app");
  if (!root) return;

  var apiBase = (root.dataset.apiBase || "").replace(/\/+$/, "");
  var status = document.getElementById("database-status");
  var categoriesElement = document.getElementById("phrase-categories");
  var phraseForm = document.getElementById("phrase-submission-form");
  var categorySelect = phraseForm.elements.category_id;
  var undoRegion = document.getElementById("vote-undo");
  var undoMessage = document.getElementById("vote-undo-message");
  var undoButton = document.getElementById("vote-undo-button");
  var dialog = document.getElementById("database-video-modal");
  var player = dialog.querySelector("iframe");
  var closeButton = document.getElementById("database-video-close");
  var commentsStatus = document.getElementById("database-comments-status");
  var commentsList = document.getElementById("database-comments-list");
  var commentsMore = document.getElementById("database-comments-more");
  var commentForm = document.getElementById("comment-submission-form");
  var accountDialog = document.getElementById("account-dialog");
  var accountStatus = document.getElementById("account-status");
  var accountLabel = document.getElementById("account-label");
  var accountOpen = document.getElementById("account-open");
  var accountLogout = document.getElementById("account-logout");
  var csrfToken = "";
  var authState = { authenticated: false, providers: [], linked_providers: [] };
  var currentVideoId = null;
  var commentOffset = 0;
  var commentsHaveMore = false;
  var commentsLoading = false;
  var commentsController = null;
  var commentRequestVersion = 0;
  var undoState = null;
  var undoTimer = null;

  function setStatus(message, isError) {
    status.textContent = message || "";
    status.dataset.error = isError ? "true" : "false";
  }

  function api(path, options) {
    if (!apiBase) {
      return Promise.reject(new Error("The API URL is not configured for this build."));
    }
    var requestOptions = options || {};
    requestOptions.headers = Object.assign(
      { "Content-Type": "application/json" },
      requestOptions.headers || {}
    );
    requestOptions.credentials = "include";
    if (requestOptions.method && requestOptions.method !== "GET" && csrfToken) {
      requestOptions.headers["X-CSRF-Token"] = csrfToken;
    }
    return fetch(apiBase + path, requestOptions).then(function (response) {
      return response.json().catch(function () {
        return {};
      }).then(function (body) {
        if (!response.ok) {
          throw new Error(body.detail || "The server returned HTTP " + response.status + ".");
        }
        return body;
      });
    });
  }

  function makeText(tagName, className, value) {
    var element = document.createElement(tagName);
    if (className) element.className = className;
    element.textContent = value == null ? "" : String(value);
    return element;
  }

  function voteControls(entityType, itemId, total, myVote) {
    var controls = document.createElement("span");
    controls.className = "vote-controls";
    controls.dataset.voteControls = entityType + "-" + itemId;

    [-1, 1].forEach(function (value) {
      var button = document.createElement("button");
      button.type = "button";
      button.dataset.voteType = entityType;
      button.dataset.voteId = String(itemId);
      button.dataset.voteValue = String(value);
      button.setAttribute("aria-label", value === 1 ? "Thumbs up" : "Thumbs down");
      button.setAttribute("aria-pressed", String(myVote === value));
      button.textContent = value === 1 ? "👍" : "👎";
      controls.appendChild(button);
    });

    controls.appendChild(makeText("span", "vote-total", total + " votes"));
    return controls;
  }

  function addDefinition(container, label, value) {
    var paragraph = document.createElement("p");
    var strong = makeText("strong", "", label + ": ");
    paragraph.appendChild(strong);
    paragraph.appendChild(document.createTextNode(value || ""));
    container.appendChild(paragraph);
  }

  function buildVideoLink(video, position) {
    var row = document.createElement("li");
    row.className = "phrase-video";
    row.dataset.itemContainer = "video-" + video.id;

    var link = document.createElement("a");
    link.className = "phrase-video__link";
    link.href = video.url;
    link.dataset.videoId = String(video.id);
    link.dataset.youtubeId = video.youtube_id;
    link.title = video.title;
    link.textContent = String(position + 1) + ". " + video.title;
    row.appendChild(link);
    row.appendChild(voteControls("video", video.id, video.vote_total, video.my_vote));
    return row;
  }

  function buildPhrase(phrase) {
    var article = document.createElement("article");
    article.className = "phrase-card";
    article.dataset.itemContainer = "phrase-" + phrase.id;

    var heading = document.createElement("div");
    heading.className = "phrase-card__heading";
    if (phrase.videos.length) {
      var iconLink = document.createElement("a");
      iconLink.className = "video-icon-link";
      iconLink.href = phrase.videos[0].url;
      iconLink.dataset.videoId = String(phrase.videos[0].id);
      iconLink.dataset.youtubeId = phrase.videos[0].youtube_id;
      iconLink.setAttribute("aria-label", "Play the highest-ranked video for " + phrase.phrase);
      var icon = document.createElement("img");
      icon.src = "/assets/images/youtube_icon.png";
      icon.alt = "";
      iconLink.appendChild(icon);
      heading.appendChild(iconLink);
    }
    heading.appendChild(makeText("h3", "", phrase.phrase));
    heading.appendChild(voteControls("phrase", phrase.id, phrase.vote_total, phrase.my_vote));
    article.appendChild(heading);

    var definitions = document.createElement("div");
    definitions.className = "phrase-card__definitions";
    addDefinition(definitions, "Translation", phrase.translation);
    addDefinition(definitions, "Subtext", phrase.subtext);
    addDefinition(definitions, "Immediate impact", phrase.impact);
    addDefinition(definitions, "Long-term damage to trust", phrase.long_term_trust);
    addDefinition(definitions, "Counter-response", phrase.counter_response);
    article.appendChild(definitions);

    if (phrase.videos.length) {
      var videoList = document.createElement("ol");
      videoList.className = "phrase-videos";
      phrase.videos.forEach(function (video, position) {
        videoList.appendChild(buildVideoLink(video, position));
      });
      article.appendChild(videoList);
    } else {
      article.appendChild(makeText("p", "", "No videos are currently listed for this phrase."));
    }

    var videoForm = document.createElement("form");
    videoForm.className = "phrase-add-video";
    videoForm.dataset.phraseId = String(phrase.id);
    var videoLabel = document.createElement("label");
    videoLabel.textContent = "Suggest a YouTube video";
    var videoInput = document.createElement("input");
    videoInput.type = "url";
    videoInput.name = "url";
    videoInput.placeholder = "https://youtu.be/…";
    videoInput.required = true;
    videoInput.maxLength = 1000;
    videoLabel.appendChild(videoInput);
    videoForm.appendChild(videoLabel);
    var videoSubmit = document.createElement("button");
    videoSubmit.type = "submit";
    videoSubmit.textContent = "Submit video for moderation";
    videoForm.appendChild(videoSubmit);
    article.appendChild(videoForm);

    return article;
  }

  function renderCatalog(data) {
    categoriesElement.replaceChildren();
    (data.categories || []).forEach(function (category) {
      var section = document.createElement("section");
      section.className = "phrase-category";
      section.appendChild(makeText("h2", "", category.name));
      (category.phrases || []).forEach(function (phrase) {
        section.appendChild(buildPhrase(phrase));
      });
      categoriesElement.appendChild(section);
    });
  }

  function populateCategories(categories) {
    categorySelect.replaceChildren();
    categories.forEach(function (category) {
      var option = document.createElement("option");
      option.value = String(category.id);
      option.textContent = category.name;
      categorySelect.appendChild(option);
    });
  }

  function loadCatalog() {
    return api("/api/v1/phrases")
      .then(function (data) {
        renderCatalog(data);
        populateCategories(data.categories || []);
        setStatus("", false);
      })
      .catch(function (error) {
        setStatus("Could not load phrases: " + error.message, true);
      });
  }

  function accountMessage(message, isError) {
    accountStatus.textContent = message || "";
    accountStatus.dataset.error = isError ? "true" : "false";
  }

  function setAccountMode(mode) {
    accountDialog.querySelectorAll("[data-account-panel]").forEach(function (panel) {
      panel.hidden = panel.dataset.accountPanel !== mode;
    });
  }

  function renderAuthState(data) {
    authState = data;
    csrfToken = data.csrf_token || "";
    var signedIn = Boolean(data.authenticated && data.user);
    accountLabel.textContent = signedIn ? data.user.email : "Not signed in";
    accountOpen.textContent = signedIn ? "Account" : "Sign in";
    accountLogout.hidden = !signedIn;
    accountDialog.querySelector('[data-account-mode="manage"]').hidden = !signedIn;
    accountDialog.querySelectorAll("[data-oauth-options]").forEach(function (container) {
      container.replaceChildren();
      (data.providers || []).forEach(function (provider) {
        var link = document.createElement("a");
        link.className = "account-oauth-link";
        link.href = apiBase + "/api/v1/auth/oauth/" + encodeURIComponent(provider) +
          "/start" + (container.closest('[data-account-panel="manage"]') ? "?link=1" : "");
        link.textContent = (container.closest('[data-account-panel="manage"]') ? "Link " : "Continue with ") +
          (provider === "github" ? "GitHub" : "Google");
        container.appendChild(link);
      });
    });
    var linked = document.getElementById("linked-providers");
    linked.replaceChildren();
    (data.linked_providers || []).forEach(function (provider) {
      var button = makeText("button", "", "Unlink " + (provider === "github" ? "GitHub" : "Google"));
      button.type = "button";
      button.dataset.unlinkProvider = provider;
      linked.appendChild(button);
    });
    document.getElementById("account-email").textContent = signedIn ? "Signed in as " + data.user.email : "";
  }

  function refreshAuth() {
    return api("/api/v1/auth/session").then(renderAuthState);
  }

  function submitAccountForm(form, path, transform, successMessage) {
    var payload = {};
    new FormData(form).forEach(function (value, key) { payload[key] = value; });
    if (transform) payload = transform(payload);
    return api(path, {
      method: "POST",
      body: JSON.stringify(payload)
    }).then(function (result) {
      accountMessage(result.message || successMessage || "Request completed.", false);
      if (result.csrf_token) csrfToken = result.csrf_token;
      form.reset();
      return refreshAuth().then(function () {
        if (authState.authenticated) setAccountMode("manage");
      });
    }).catch(function (error) {
      accountMessage(error.message, true);
    });
  }

  function handleAccountHash() {
    var match = /^#(verify_email|change_email|password_reset)=([^&]+)$/.exec(window.location.hash);
    if (!match) return;
    var purpose = match[1];
    var token = decodeURIComponent(match[2]);
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
    accountDialog.showModal();
    if (purpose === "password_reset") {
      setAccountMode("reset");
      var resetForm = document.getElementById("password-reset-complete-form");
      resetForm.hidden = false;
      resetForm.elements.token.value = token;
      accountMessage("Choose a new password. This link can be used only once.", false);
      return;
    }
    var endpoint = purpose === "verify_email" ? "/api/v1/auth/verify-email" : "/api/v1/auth/email/confirm";
    api(endpoint, { method: "POST", body: JSON.stringify({ token: token }) })
      .then(function (result) {
        accountMessage(result.message, false);
        return refreshAuth();
      })
      .catch(function (error) { accountMessage(error.message, true); });
  }

  function showUndo(entityType, itemId, expiresAt) {
    if (undoTimer) window.clearTimeout(undoTimer);
    undoState = { entityType: entityType, itemId: itemId, expiresAt: expiresAt };
    undoMessage.textContent = "Vote saved. You can undo it for five seconds.";
    undoRegion.hidden = false;
    var remaining = Math.max(0, new Date(expiresAt).getTime() - Date.now());
    undoTimer = window.setTimeout(function () {
      undoState = null;
      undoRegion.hidden = true;
    }, remaining);
  }

  function clearUndo() {
    if (undoTimer) window.clearTimeout(undoTimer);
    undoTimer = null;
    undoState = null;
    undoRegion.hidden = true;
  }

  function vote(entityType, itemId, value) {
    return api("/api/v1/votes/" + entityType + "/" + itemId, {
      method: "POST",
      body: JSON.stringify({ vote: value })
    }).then(function (result) {
      showUndo(entityType, itemId, result.undo_expires_at);
      if (result.hidden) {
        setStatus("The item has a negative total and is now hidden for everyone. You can undo your vote for five seconds.", false);
        if (entityType === "video" && currentVideoId === Number(itemId)) dialog.close();
      }
      return loadCatalog().then(function () {
        if (currentVideoId !== null && dialog.open) return loadComments(true);
      });
    }).catch(function (error) {
      setStatus("Could not save vote: " + error.message, true);
    });
  }

  function undoLastVote() {
    if (!undoState) return Promise.resolve();
    var state = undoState;
    undoButton.disabled = true;
    return api(
      "/api/v1/votes/" + state.entityType + "/" + state.itemId + "/undo",
      { method: "POST", body: "{}" }
    ).then(function () {
      clearUndo();
      setStatus("Your vote was undone.", false);
      return loadCatalog().then(function () {
        if (currentVideoId !== null && dialog.open) return loadComments(true);
      });
    }).catch(function (error) {
      clearUndo();
      setStatus("Could not undo vote: " + error.message, true);
    }).finally(function () {
      undoButton.disabled = false;
    });
  }

  function parseStartTime(url) {
    var parsed = new URL(url, window.location.href);
    var value = parsed.searchParams.get("t") || parsed.searchParams.get("start");
    if (!value) return null;
    if (/^\d+$/.test(value)) return Number(value);
    var match;
    var pattern = /(\d+)(h|m|s)/gi;
    var consumed = "";
    var seconds = 0;
    while ((match = pattern.exec(value))) {
      consumed += match[0];
      var amount = Number(match[1]);
      if (match[2].toLowerCase() === "h") seconds += amount * 3600;
      if (match[2].toLowerCase() === "m") seconds += amount * 60;
      if (match[2].toLowerCase() === "s") seconds += amount;
    }
    return consumed.toLowerCase() === value.toLowerCase() ? seconds : null;
  }

  function openVideo(videoId, youtubeId, url) {
    currentVideoId = Number(videoId);
    var embed = new URL("https://www.youtube-nocookie.com/embed/" + encodeURIComponent(youtubeId));
    embed.searchParams.set("autoplay", "1");
    embed.searchParams.set("playsinline", "1");
    embed.searchParams.set("cc_load_policy", "1");
    var start = parseStartTime(url);
    if (start !== null) embed.searchParams.set("start", String(start));
    player.src = embed.toString();
    commentsList.replaceChildren();
    commentOffset = 0;
    commentsHaveMore = false;
    dialog.showModal();
    loadComments(true);
  }

  function commentElement(comment) {
    var item = document.createElement("li");
    item.className = "database-comment";
    item.dataset.itemContainer = "comment-" + comment.id;
    var header = document.createElement("div");
    header.className = "database-comment__header";
    header.appendChild(makeText("strong", "", comment.author));
    header.appendChild(makeText("span", "", comment.youtube_likes + " YouTube likes"));
    item.appendChild(header);
    item.appendChild(makeText("p", "database-comment__text", comment.text));
    item.appendChild(voteControls("comment", comment.id, comment.vote_total, comment.my_vote));
    return item;
  }

  function loadComments(reset) {
    if (currentVideoId === null) return Promise.resolve();
    if (reset) {
      if (commentsController) commentsController.abort();
      commentsController = null;
      commentsLoading = false;
      commentRequestVersion += 1;
      commentOffset = 0;
      commentsHaveMore = false;
      commentsList.replaceChildren();
    } else if (commentsLoading) {
      return Promise.resolve();
    }
    commentsLoading = true;
    var version = commentRequestVersion;
    commentsController = new AbortController();
    commentsStatus.textContent = commentOffset ? "Loading more comments…" : "Loading comments…";
    commentsMore.disabled = true;

    return api(
      "/api/v1/videos/" + currentVideoId + "/comments?offset=" + commentOffset + "&limit=50",
      { signal: commentsController.signal }
    ).then(function (data) {
      if (version !== commentRequestVersion || currentVideoId === null) return;
      (data.comments || []).forEach(function (comment) {
        commentsList.appendChild(commentElement(comment));
      });
      commentOffset = data.next_offset == null ? commentOffset : data.next_offset;
      commentsHaveMore = Boolean(data.has_more);
      commentsMore.hidden = !commentsHaveMore;
      commentsStatus.textContent = commentsList.children.length
        ? "Showing " + commentsList.children.length + " comments, ordered by community votes."
        : "No approved comments are available for this video.";
    }).catch(function (error) {
      if (error.name !== "AbortError" && version === commentRequestVersion) {
        commentsStatus.textContent = "Could not load comments: " + error.message;
      }
    }).finally(function () {
      if (version === commentRequestVersion) {
        commentsLoading = false;
        commentsController = null;
        commentsMore.disabled = false;
      }
    });
  }

  document.addEventListener("click", function (event) {
    if (!(event.target instanceof Element)) return;
    var modeButton = event.target.closest("button[data-account-mode]");
    if (modeButton) {
      setAccountMode(modeButton.dataset.accountMode);
      accountMessage("", false);
      accountDialog.showModal();
      return;
    }

    var unlinkButton = event.target.closest("button[data-unlink-provider]");
    if (unlinkButton) {
      api("/api/v1/auth/oauth/" + encodeURIComponent(unlinkButton.dataset.unlinkProvider) + "/unlink", {
        method: "POST",
        body: "{}"
      }).then(function (result) {
        accountMessage(result.message, false);
        return refreshAuth();
      }).catch(function (error) { accountMessage(error.message, true); });
      return;
    }

    var voteButton = event.target.closest("button[data-vote-type]");
    if (voteButton) {
      event.preventDefault();
      if (!authState.authenticated) {
        setAccountMode("login");
        accountMessage("Sign in with a verified account to vote.", false);
        accountDialog.showModal();
        return;
      }
      voteButton.disabled = true;
      vote(
        voteButton.dataset.voteType,
        voteButton.dataset.voteId,
        Number(voteButton.dataset.voteValue)
      ).finally(function () {
        voteButton.disabled = false;
      });
      return;
    }

    var videoLink = event.target.closest("a[data-video-id]");
    if (videoLink && root.contains(videoLink) && dialog && typeof dialog.showModal === "function") {
      event.preventDefault();
      openVideo(videoLink.dataset.videoId, videoLink.dataset.youtubeId, videoLink.href);
    }
  });

  root.addEventListener("submit", function (event) {
    var form = event.target;
    if (!(form instanceof HTMLFormElement) || !form.matches("[data-phrase-id]")) return;
    event.preventDefault();
    var input = form.elements.url;
    api("/api/v1/phrases/" + form.dataset.phraseId + "/videos", {
      method: "POST",
      body: JSON.stringify({ url: input.value })
    }).then(function () {
      form.reset();
      setStatus("Video submitted for moderation.", false);
    }).catch(function (error) {
      setStatus("Could not submit video: " + error.message, true);
    });
  });

  phraseForm.addEventListener("submit", function (event) {
    event.preventDefault();
    var formData = new FormData(phraseForm);
    var payload = {};
    formData.forEach(function (value, key) {
      payload[key] = key === "category_id" ? Number(value) : value;
    });
    api("/api/v1/submissions/phrases", {
      method: "POST",
      body: JSON.stringify(payload)
    }).then(function () {
      phraseForm.reset();
      setStatus("Phrase submitted for moderation.", false);
    }).catch(function (error) {
      setStatus("Could not submit phrase: " + error.message, true);
    });
  });

  commentForm.addEventListener("submit", function (event) {
    event.preventDefault();
    if (currentVideoId === null) return;
    var text = commentForm.elements.text.value;
    api("/api/v1/videos/" + currentVideoId + "/comments", {
      method: "POST",
      body: JSON.stringify({ text: text })
    }).then(function () {
      commentForm.reset();
      commentsStatus.textContent = "Comment submitted for moderation.";
    }).catch(function (error) {
      commentsStatus.textContent = "Could not submit comment: " + error.message;
    });
  });

  document.getElementById("account-login-form").addEventListener("submit", function (event) {
    event.preventDefault();
    submitAccountForm(event.currentTarget, "/api/v1/auth/login", null, "Signed in.")
      .then(function () { return loadCatalog(); });
  });
  document.getElementById("account-register-form").addEventListener("submit", function (event) {
    event.preventDefault();
    submitAccountForm(event.currentTarget, "/api/v1/auth/register", null, "Check your email for a verification link.");
  });
  document.getElementById("resend-verification-form").addEventListener("submit", function (event) {
    event.preventDefault();
    submitAccountForm(event.currentTarget, "/api/v1/auth/resend-verification", null, "Check your email.");
  });
  document.getElementById("password-reset-request-form").addEventListener("submit", function (event) {
    event.preventDefault();
    submitAccountForm(event.currentTarget, "/api/v1/auth/password-reset/request", null, "If the account exists, reset instructions will be sent.");
  });
  document.getElementById("password-reset-complete-form").addEventListener("submit", function (event) {
    event.preventDefault();
    submitAccountForm(event.currentTarget, "/api/v1/auth/password-reset/complete");
  });
  document.getElementById("account-email-form").addEventListener("submit", function (event) {
    event.preventDefault();
    submitAccountForm(event.currentTarget, "/api/v1/auth/email/change");
  });
  document.getElementById("account-password-form").addEventListener("submit", function (event) {
    event.preventDefault();
    submitAccountForm(event.currentTarget, "/api/v1/auth/password/change");
  });
  document.getElementById("account-delete-form").addEventListener("submit", function (event) {
    event.preventDefault();
    if (!window.confirm("Delete your account and login history? Your votes remain in anonymous totals.")) return;
    var payload = { password: event.currentTarget.elements.password.value || null };
    api("/api/v1/auth/account", { method: "DELETE", body: JSON.stringify(payload) })
      .then(function () {
        accountDialog.close();
        return refreshAuth();
      })
      .then(loadCatalog)
      .catch(function (error) { accountMessage(error.message, true); });
  });
  accountLogout.addEventListener("click", function () {
    api("/api/v1/auth/logout", { method: "POST", body: "{}" })
      .then(refreshAuth)
      .then(loadCatalog)
      .catch(function (error) { setStatus("Could not sign out: " + error.message, true); });
  });
  accountOpen.addEventListener("click", function () {
    setAccountMode(authState.authenticated ? "manage" : "login");
    accountMessage("", false);
    accountDialog.showModal();
  });
  document.getElementById("account-close").addEventListener("click", function () {
    accountDialog.close();
  });
  accountDialog.querySelectorAll("[data-account-mode]").forEach(function (button) {
    button.addEventListener("click", function () {
      if (button.dataset.accountMode === "manage" && !authState.authenticated) return;
      setAccountMode(button.dataset.accountMode);
      accountMessage("", false);
    });
  });

  undoButton.addEventListener("click", undoLastVote);
  commentsMore.addEventListener("click", function () { loadComments(false); });
  commentsList.addEventListener("scroll", function () {
    if (
      commentsHaveMore &&
      !commentsLoading &&
      commentsList.scrollTop > 0 &&
      commentsList.scrollTop + commentsList.clientHeight >= commentsList.scrollHeight - 120
    ) {
      loadComments(false);
    }
  });
  closeButton.addEventListener("click", function () { dialog.close(); });
  dialog.addEventListener("click", function (event) {
    if (event.target === dialog) dialog.close();
  });
  dialog.addEventListener("close", function () {
    if (commentsController) commentsController.abort();
    commentsController = null;
    commentRequestVersion += 1;
    commentsLoading = false;
    commentsHaveMore = false;
    commentsList.replaceChildren();
    commentsStatus.textContent = "";
    commentsMore.hidden = true;
    player.removeAttribute("src");
    currentVideoId = null;
  });

  refreshAuth().then(function () {
    if (new URLSearchParams(window.location.search).get("oauth") === "success") {
      accountMessage("Signed in successfully.", false);
      accountDialog.showModal();
      window.history.replaceState(null, "", window.location.pathname);
    }
    return loadCatalog();
  }).then(handleAccountHash).catch(function (error) {
    setStatus("Could not initialize account session: " + error.message, true);
  });
})();
