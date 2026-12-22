/* Live store status for the "Get the app" cards.
 *
 * Same logic as the I've Moved site (fillStatus / loadStatus): the page ships
 * every store card with a campaign-tagged badge link and the text "Checking
 * store listings…". /store-status.php reads the public store catalogues
 * (cached on the server for 12 minutes) and this script fills each card with
 * "Version X" when the app is listed there, or "Not listed yet" with the
 * badge disabled when it is not. Nothing here hard-codes a version.
 *
 * Labels come from data-label-* attributes on the list, so each language page
 * carries its own wording. A page can carry more than one list: the first is
 * #store-status and every list is marked data-store-status.
 */
(function () {
  "use strict";

  var STATUS_URL = "/store-status.php";

  function $(sel, root) {
    return (root || document).querySelector(sel);
  }

  function $$(sel, root) {
    return Array.prototype.slice.call((root || document).querySelectorAll(sel));
  }

  function roots() {
    return $$("#store-status, [data-store-status]").filter(function (el, i, all) {
      return all.indexOf(el) === i;
    });
  }

  function labelsFor(root) {
    return {
      listed: root.getAttribute("data-label-listed") || "Listed",
      coming: root.getAttribute("data-label-coming") || "Coming soon",
      notListed: root.getAttribute("data-label-not-listed") || "Not listed yet",
      version: root.getAttribute("data-label-version") || "Version {version}",
      error: root.getAttribute("data-label-error") || "Could not check right now",
    };
  }

  function disable(badge) {
    if (!badge) return;
    badge.classList.add("is-disabled");
    badge.setAttribute("aria-disabled", "true");
    badge.addEventListener("click", function (e) {
      e.preventDefault();
    });
  }

  function fillRoot(root, data) {
    var labels = labelsFor(root);

    $$("[data-store]", root).forEach(function (el) {
      var id = el.getAttribute("data-store");
      var store = null;
      for (var i = 0; i < data.stores.length; i++) {
        if (data.stores[i].id === id) {
          store = data.stores[i];
          break;
        }
      }
      var badge = $(".store-badge", el);
      var meta = $(".store-meta", el);
      if (!store) {
        if (meta) meta.textContent = labels.error;
        el.classList.add("is-unknown");
        if (badge) {
          badge.setAttribute("aria-disabled", "true");
          badge.removeAttribute("href");
        }
        return;
      }
      if (store.error && !store.listed) {
        if (meta) meta.textContent = labels.error;
        el.classList.add("is-unknown");
        return;
      }
      if (store.listed) {
        el.classList.add("is-listed");
        el.classList.remove("is-unlisted");
        if (meta) {
          meta.textContent = store.version
            ? labels.version.replace("{version}", store.version)
            : labels.listed;
        }
        /* The campaign-tagged href in the markup is kept as it is. */
      } else {
        el.classList.add("is-unlisted");
        el.classList.remove("is-listed");
        if (meta) meta.textContent = labels.notListed;
        disable(badge);
      }
    });
  }

  function fillFooter(data, labels) {
    data.stores.forEach(function (store) {
      if (store.listed || store.error) return;
      $$('[data-foot-store="' + store.id + '"]').forEach(function (foot) {
        var link = $("a", foot);
        if (!link) return;
        /* An unlisted store stays named but is not a link. */
        var plain = document.createElement("span");
        plain.textContent = link.textContent + " \u00b7 " + labels.notListed;
        plain.className = "foot-unlisted";
        foot.replaceChild(plain, link);
      });
    });
  }

  function fillStatus(data) {
    var all = roots();
    if (!all.length || !data || !data.stores) return;
    all.forEach(function (root) {
      fillRoot(root, data);
    });
    fillFooter(data, labelsFor(all[0]));
  }

  function loadStatus() {
    var all = roots();
    if (!all.length) return;
    fetch(STATUS_URL, { credentials: "same-origin", cache: "no-cache" })
      .then(function (r) {
        if (!r.ok) throw new Error("status " + r.status);
        return r.json();
      })
      .then(fillStatus)
      .catch(function () {
        all.forEach(function (root) {
          $$("[data-store] .store-meta", root).forEach(function (el) {
            el.textContent =
              root.getAttribute("data-label-error") || "Could not check right now";
          });
        });
      });
  }

  window.easypostFillStoreStatus = fillStatus;

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", loadStatus);
  } else {
    loadStatus();
  }
})();
