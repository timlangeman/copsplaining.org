(function () {
  "use strict";

  var apiPrefix = "/api/v1";
  var status = document.getElementById("admin-status");
  var loginSection = document.getElementById("login-section");
  var adminPanel = document.getElementById("admin-panel");
  var loginForm = document.getElementById("login-form");
  var csrfToken = "";

  function setStatus(message, isError) {
    status.textContent = message || "";
    status.dataset.error = isError ? "true" : "false";
  }

  function request(path, options) {
    var settings = options || {};
    settings.headers = Object.assign(
      { "Content-Type": "application/json" },
      settings.headers || {}
    );
    if (settings.method && settings.method !== "GET" && csrfToken) {
      settings.headers["X-CSRF-Token"] = csrfToken;
    }
    return fetch(apiPrefix + path, settings).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (body) {
        if (!response.ok) throw new Error(body.detail || "Request failed with HTTP " + response.status + ".");
        return body;
      });
    });
  }

  function makeText(tag, text) {
    var element = document.createElement(tag);
    element.textContent = text == null ? "" : String(text);
    return element;
  }

  function addActionButtons(card, type, id) {
    ["approve", "reject"].forEach(function (action) {
      var button = makeText("button", action === "approve" ? "Approve" : "Reject");
      button.type = "button";
      button.dataset.reviewType = type;
      button.dataset.reviewId = String(id);
      button.dataset.reviewAction = action;
      card.appendChild(button);
    });
  }

  function emptyMessage(container, text) {
    container.replaceChildren(makeText("p", text));
  }

  function renderPending(data) {
    var phraseContainer = document.getElementById("pending-phrases");
    phraseContainer.replaceChildren();
    (data.phrases || []).forEach(function (item) {
      var card = document.createElement("article");
      card.appendChild(makeText("h3", item.phrase));
      [
        ["Category", item.category],
        ["Translation", item.translation],
        ["Subtext", item.subtext],
        ["Impact", item.impact],
        ["Long-term trust", item.long_term_trust],
        ["Counter-response", item.counter_response]
      ].forEach(function (field) {
        var paragraph = document.createElement("p");
        paragraph.appendChild(makeText("strong", field[0] + ": "));
        paragraph.appendChild(document.createTextNode(field[1] || ""));
        card.appendChild(paragraph);
      });
      addActionButtons(card, "phrase", item.id);
      phraseContainer.appendChild(card);
    });
    if (!phraseContainer.children.length) emptyMessage(phraseContainer, "No pending phrases.");

    var videoContainer = document.getElementById("pending-videos");
    videoContainer.replaceChildren();
    (data.videos || []).forEach(function (item) {
      var card = document.createElement("article");
      card.appendChild(makeText("h3", item.phrase));
      var link = document.createElement("a");
      link.href = item.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = item.youtube_id;
      card.appendChild(link);
      addActionButtons(card, "video", item.id);
      videoContainer.appendChild(card);
    });
    if (!videoContainer.children.length) emptyMessage(videoContainer, "No pending video links.");

    var commentContainer = document.getElementById("pending-comments");
    commentContainer.replaceChildren();
    (data.comments || []).forEach(function (item) {
      var card = document.createElement("article");
      card.appendChild(makeText("h3", "Comment on " + item.video));
      card.appendChild(makeText("p", item.text));
      addActionButtons(card, "comment", item.id);
      commentContainer.appendChild(card);
    });
    if (!commentContainer.children.length) emptyMessage(commentContainer, "No pending site comments.");
  }

  function renderImportable(videos) {
    var container = document.getElementById("importable-videos");
    container.replaceChildren();
    (videos || []).forEach(function (video) {
      var card = document.createElement("article");
      card.appendChild(makeText("h3", video.title || video.youtube_id));
      var button = makeText("button", "Fetch comments once");
      button.type = "button";
      button.dataset.importVideoId = String(video.id);
      card.appendChild(button);
      container.appendChild(card);
    });
    if (!container.children.length) emptyMessage(container, "All approved videos have been imported.");
  }

  function renderHidden(items) {
    var container = document.getElementById("hidden-items");
    container.replaceChildren();
    (items || []).forEach(function (item) {
      var card = document.createElement("article");
      card.appendChild(makeText("h3", item.entity_type + ": " + item.label));
      card.appendChild(makeText("p", "Vote total: " + item.vote_total));
      var button = makeText("button", "Clear votes and restore");
      button.type = "button";
      button.dataset.restoreType = item.entity_type;
      button.dataset.restoreId = String(item.id);
      card.appendChild(button);
      container.appendChild(card);
    });
    if (!container.children.length) emptyMessage(container, "No items are hidden by vote totals.");
  }

  function renderSuspiciousLogins(items) {
    var container = document.getElementById("suspicious-logins");
    container.replaceChildren();
    (items || []).forEach(function (item) {
      var card = document.createElement("article");
      card.appendChild(makeText("h3", item.ip_address));
      card.appendChild(makeText("p", item.account_count + " accounts signed in from this exact IP."));
      card.appendChild(makeText("p", (item.emails || []).join(", ")));
      card.appendChild(makeText("p", "Review only; no automatic blocking or account linking."));
      container.appendChild(card);
    });
    if (!container.children.length) emptyMessage(container, "No shared-IP login signals.");
  }

  function loadAdminData() {
    return Promise.all([
      request("/admin/pending"),
      request("/admin/hidden"),
      request("/admin/importable-videos"),
      request("/auth/admin/suspicious-logins")
    ]).then(function (results) {
      renderPending(results[0]);
      renderHidden(results[1].items);
      renderImportable(results[2].videos);
      renderSuspiciousLogins(results[3].items);
    });
  }

  function updateSession() {
    return request("/admin/session").then(function (data) {
      csrfToken = data.csrf_token;
      loginSection.hidden = data.authenticated;
      adminPanel.hidden = !data.authenticated;
      if (data.authenticated) {
        return loadAdminData().catch(function (error) {
          setStatus("Could not load moderation data: " + error.message, true);
        });
      }
    });
  }

  loginForm.addEventListener("submit", function (event) {
    event.preventDefault();
    request("/admin/login", {
      method: "POST",
      body: JSON.stringify({
        username: loginForm.elements.username.value,
        password: loginForm.elements.password.value
      })
    }).then(function (data) {
      csrfToken = data.csrf_token;
      loginForm.reset();
      return updateSession();
    }).then(function () {
      setStatus("", false);
    }).catch(function (error) {
      setStatus("Sign in failed: " + error.message, true);
    });
  });

  document.getElementById("logout-button").addEventListener("click", function () {
    request("/admin/logout", { method: "POST", body: "{}" })
      .then(updateSession)
      .catch(function (error) { setStatus("Sign out failed: " + error.message, true); });
  });

  adminPanel.addEventListener("click", function (event) {
    if (!(event.target instanceof Element)) return;
    var reviewButton = event.target.closest("button[data-review-type]");
    if (reviewButton) {
      reviewButton.disabled = true;
      request(
        "/admin/review/" + reviewButton.dataset.reviewType + "/" + reviewButton.dataset.reviewId,
        {
          method: "POST",
          body: JSON.stringify({ action: reviewButton.dataset.reviewAction })
        }
      ).then(function (result) {
        setStatus(
          result.comments_imported === undefined
            ? "Submission " + result.status + "."
            : "Video link approved; imported " + result.comments_imported + " comments.",
          false
        );
        return loadAdminData();
      }).catch(function (error) {
        setStatus("Review action failed: " + error.message, true);
        reviewButton.disabled = false;
      });
      return;
    }

    var restoreButton = event.target.closest("button[data-restore-type]");
    if (restoreButton) {
      if (!window.confirm("Clear every vote for this item and restore it with a total of zero?")) return;
      restoreButton.disabled = true;
      request(
        "/admin/restore/" + restoreButton.dataset.restoreType + "/" + restoreButton.dataset.restoreId,
        { method: "POST", body: JSON.stringify({ confirm_vote_reset: true }) }
      ).then(function () {
        setStatus("Votes cleared and item restored.", false);
        return loadAdminData();
      }).catch(function (error) {
        setStatus("Restore failed: " + error.message, true);
        restoreButton.disabled = false;
      });
      return;
    }

    var importButton = event.target.closest("button[data-import-video-id]");
    if (importButton) {
      importButton.disabled = true;
      request("/admin/import-comments/" + importButton.dataset.importVideoId, {
        method: "POST",
        body: "{}"
      }).then(function (result) {
        setStatus("Imported " + result.comments_imported + " comments.", false);
        return loadAdminData();
      }).catch(function (error) {
        setStatus("Comment import failed: " + error.message, true);
        importButton.disabled = false;
      });
    }
  });

  updateSession().catch(function (error) {
    setStatus("Could not contact the backend: " + error.message, true);
  });
})();
