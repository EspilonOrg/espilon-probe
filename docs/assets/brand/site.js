/* Keyboard and scroll details of the header and the left navigation.
 *
 * - The search results panel is a scroll area the theme makes focusable, so Tab from the search
 *   field used to stop on an empty panel ("Type to start searching"). It is focusable only while
 *   it holds results.
 * - The light / dark switch is a pair of hidden radio buttons, the focus lands on the current one:
 *   Enter switched, Space did nothing. Space now switches too, and the focus follows to the new
 *   switch, where the theme draws the blue focus ring (assets/brand/board.css).
 * - The left navigation scrolls to keep the current page in view, which can leave the first or
 *   the last entry it shows cut in the middle: while it is scrolled, its top edge fades out
 *   (board.css, data-esp-scrolled), and while there is more below, its bottom edge
 *   (data-esp-more).
 * Without this script the site works as before.
 */
(function () {
  "use strict";

  function searchPanel() {
    var wrap = document.querySelector(".md-search__scrollwrap");
    var list = document.querySelector(".md-search-result__list");
    if (!wrap || !list) return;
    var update = function () { wrap.tabIndex = list.children.length ? 0 : -1; };
    new MutationObserver(update).observe(list, { childList: true });
    update();
  }

  function paletteSwitch() {
    var form = document.querySelector('[data-md-component="palette"]');
    if (!form) return;
    form.addEventListener("keydown", function (ev) {
      var input = ev.target;
      if (ev.key !== " " || !input.classList || !input.classList.contains("md-option")) return;
      /* the label that shows is the switch, whichever radio holds the focus: in the light
         palette the focus lands on the first radio, whose own label is the hidden one */
      var label = form.querySelector("label:not([hidden])");
      if (!label) return;
      ev.preventDefault();
      label.click();
      var next = document.getElementById(label.htmlFor);
      if (next) next.focus();
    });
  }

  function navigationEdge() {
    var wrap = document.querySelector(".md-sidebar--primary .md-sidebar__scrollwrap");
    if (!wrap) return;
    var update = function () {
      if (wrap.scrollTop > 0) {
        wrap.setAttribute("data-esp-scrolled", "");
      } else {
        wrap.removeAttribute("data-esp-scrolled");
      }
      /* more below the bottom edge: an entry cut there fades out too */
      if (wrap.scrollTop + wrap.clientHeight < wrap.scrollHeight - 1) {
        wrap.setAttribute("data-esp-more", "");
      } else {
        wrap.removeAttribute("data-esp-more");
      }
    };
    wrap.addEventListener("scroll", update, { passive: true });
    window.addEventListener("load", update);
    window.addEventListener("resize", update);
    update();
  }

  function setup() {
    searchPanel();
    paletteSwitch();
    navigationEdge();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", setup);
  } else {
    setup();
  }
})();
