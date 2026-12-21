/* The terminal recordings (docs/assets/demos/*.gif).
 *
 * - Each one is a link to the file itself, so a tap on a phone opens it full size, where the
 *   terminal text is readable; a "full size" link under it says so on a small screen.
 * - Each one plays three times, then holds its last frame (the loop count is in the file:
 *   scripts/record_demos.py), and a button under it stops it: the recording is replaced by a still
 *   of its last frame (the whole session on screen), drawn on a canvas; a browser without the
 *   ImageDecoder interface gets the first frame. "Play" puts a fresh copy of the image back,
 *   which starts the recording again from its first frame.
 * - A reader whose system asks for reduced motion gets the still and the "Play" button first: the
 *   transcript next to each recording carries the same commands.
 * Without this script the recordings show as plain images, as before.
 */
(function () {
  "use strict";
  var fr = (document.documentElement.lang || "").slice(0, 2) === "fr";
  var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var LABELS = fr
    ? { stop: "Arrêter l'animation", play: "Lire l'animation", full: "Voir en grand", open: "Ouvrir en grand : " }
    : { stop: "Stop the animation", play: "Play the animation", full: "Full size", open: "Open full size: " };

  /* A still of the recording: the frame a canvas gets from an animated image (the first one in
     the browsers that follow the HTML standard), at the size the page shows the image. */
  function drawStill(img, canvas) {
    if (canvas.getAttribute("data-esp-last")) return true;      /* the last frame is drawn */
    if (!img.complete || !img.naturalWidth) return false;
    canvas.width = img.naturalWidth;
    canvas.height = img.naturalHeight;
    try {
      canvas.getContext("2d").drawImage(img, 0, 0);
    } catch (e) {
      return false;
    }
    return true;
  }

  /* The last frame, where the browser can decode a GIF frame by frame (ImageDecoder). Every
     recording now opens on its finished screen too (scripts/gif_still.py), so the first frame a
     browser without ImageDecoder draws is the same whole session, never an empty prompt. */
  function drawLast(img, canvas) {
    if (typeof window.ImageDecoder !== "function" || !window.fetch) return;
    fetch(img.currentSrc || img.src).then(function (r) { return r.arrayBuffer(); })
      .then(function (data) {
        var dec = new window.ImageDecoder({ data: data, type: "image/gif" });
        return dec.tracks.ready.then(function () {
          var n = dec.tracks.selectedTrack.frameCount;
          return dec.decode({ frameIndex: Math.max(0, n - 1) });
        }).then(function (res) {
          canvas.width = res.image.displayWidth;
          canvas.height = res.image.displayHeight;
          canvas.getContext("2d").drawImage(res.image, 0, 0);
          canvas.setAttribute("data-esp-last", "1");
          res.image.close();
          dec.close();
        });
      })
      .catch(function () { /* the first frame stays */ });
  }

  function setup() {
    var images = document.querySelectorAll('.md-typeset img[src$=".gif"]');
    Array.prototype.forEach.call(images, function (img) {
      if (img.closest(".esp-rec")) return;
      var box = document.createElement("figure");
      box.className = "esp-rec";
      var link = document.createElement("a");
      link.href = img.currentSrc || img.src;
      link.className = "esp-rec__link";
      link.setAttribute("aria-label", LABELS.open + img.alt);
      img.parentNode.insertBefore(box, img);
      link.appendChild(img);
      box.appendChild(link);

      var still = document.createElement("canvas");
      still.className = "esp-rec__still";
      still.setAttribute("role", "img");
      still.setAttribute("aria-label", img.alt);
      if (img.getAttribute("width")) still.style.width = img.getAttribute("width") + "px";
      still.hidden = true;
      box.appendChild(still);

      var caption = document.createElement("figcaption");
      caption.className = "esp-rec__caption";
      var toggle = document.createElement("button");
      toggle.type = "button";
      toggle.className = "esp-rec__toggle";
      caption.appendChild(toggle);
      var full = document.createElement("a");
      full.className = "esp-rec__full";
      full.href = link.href;
      full.textContent = LABELS.full;
      caption.appendChild(full);
      box.appendChild(caption);

      var playing = true;
      function show(play) {
        var current = link.querySelector("img");
        playing = play;
        if (play) {
          link.replaceChild(current.cloneNode(false), current);   /* a new copy starts again */
          still.hidden = true;
          link.hidden = false;
        } else {
          if (!drawStill(current, still)) {
            current.addEventListener("load", function () { drawStill(current, still); }, { once: true });
          }
          drawLast(current, still);
          link.hidden = true;
          still.hidden = false;
        }
        toggle.textContent = play ? LABELS.stop : LABELS.play;
      }
      toggle.addEventListener("click", function () { show(!playing); });
      if (reduce) {
        show(false);
      } else {
        toggle.textContent = LABELS.stop;
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", setup);
  } else {
    setup();
  }
})();
