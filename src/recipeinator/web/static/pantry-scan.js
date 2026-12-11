/* Pantry page enhancements: copy prompt, checklist select/clear, device label sync, camera barcode scan. */
(function () {
  "use strict";

  var DEVICE_KEY = "recipeinator_device_label";
  var PROMPTED_KEY = "recipeinator_device_prompted";

  function readDeviceLabel() {
    var fromStorage = "";
    try {
      fromStorage = (localStorage.getItem(DEVICE_KEY) || "").trim();
    } catch (e) {}
    if (fromStorage) return fromStorage;
    var match = document.cookie.match(/(?:^|;\s*)device_label=([^;]*)/);
    if (match) {
      try {
        return decodeURIComponent(match[1]).trim();
      } catch (e) {
        return match[1].trim();
      }
    }
    return "";
  }

  function saveDeviceLabel(label) {
    var clean = (label || "").trim().slice(0, 60);
    try {
      if (clean) localStorage.setItem(DEVICE_KEY, clean);
      else localStorage.removeItem(DEVICE_KEY);
    } catch (e) {}
    if (clean) {
      document.cookie =
        "device_label=" +
        encodeURIComponent(clean) +
        "; path=/; max-age=" +
        String(60 * 60 * 24 * 365) +
        "; SameSite=Lax";
    }
    syncDeviceInputs(clean);
  }

  function syncDeviceInputs(label) {
    var inputs = document.querySelectorAll('input[name="device_label"]');
    inputs.forEach(function (el) {
      el.value = label;
    });
    var display = document.getElementById("pantry-device-name");
    if (display) {
      display.textContent = label || "unnamed device";
    }
  }

  function maybePromptDeviceLabel() {
    var current = readDeviceLabel();
    if (current) {
      syncDeviceInputs(current);
      return current;
    }
    var alreadyPrompted = false;
    try {
      alreadyPrompted = sessionStorage.getItem(PROMPTED_KEY) === "1";
    } catch (e) {}
    if (alreadyPrompted) return "";
    try {
      sessionStorage.setItem(PROMPTED_KEY, "1");
    } catch (e) {}
    if (typeof window.prompt === "function") {
      var answer = window.prompt(
        "Name this device once so pantry scans record which phone or computer logged them (for example, Kitchen phone). Leave blank to skip:",
        ""
      );
      if (answer && answer.trim()) {
        saveDeviceLabel(answer.trim());
        return answer.trim();
      }
    }
    return "";
  }

  // Initial sync of device label from localStorage / cookie
  var initialLabel = readDeviceLabel();
  if (initialLabel) {
    saveDeviceLabel(initialLabel);
  }

  // Copy prompt button
  var copyBtn = document.getElementById("copy-pantry-prompt-btn");
  var promptEl = document.getElementById("pantry-prompt-text");
  if (copyBtn && promptEl) {
    copyBtn.addEventListener("click", function () {
      var text = promptEl.value || "";
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(function () {
          copyBtn.textContent = "Copied";
          window.setTimeout(function () {
            copyBtn.textContent = "Copy prompt";
          }, 1800);
        });
      } else {
        promptEl.focus();
        promptEl.select();
        try {
          document.execCommand("copy");
          copyBtn.textContent = "Copied";
          window.setTimeout(function () {
            copyBtn.textContent = "Copy prompt";
          }, 1800);
        } catch (e) {}
      }
    });
  }

  // Preview checklist: select all / clear all
  var previewForm = document.getElementById("pantry-preview-form");
  var selectAllBtn = document.getElementById("pantry-select-all");
  var clearAllBtn = document.getElementById("pantry-clear-all");
  if (previewForm && selectAllBtn) {
    selectAllBtn.addEventListener("click", function () {
      previewForm.querySelectorAll('input[type="checkbox"]').forEach(function (cb) {
        cb.checked = true;
      });
    });
  }
  if (previewForm && clearAllBtn) {
    clearAllBtn.addEventListener("click", function () {
      previewForm.querySelectorAll('input[type="checkbox"]').forEach(function (cb) {
        cb.checked = false;
      });
    });
  }

  // Prompt once on manual barcode lookup if device is unnamed
  var lookupForm = document.getElementById("barcode-lookup-form");
  if (lookupForm) {
    lookupForm.addEventListener("submit", function () {
      maybePromptDeviceLabel();
    });
  }

  // Camera barcode scanning (HTTPS + BarcodeDetector)
  var scanBtn = document.getElementById("scan-barcode-btn");
  var stopBtn = document.getElementById("stop-barcode-btn");
  var cameraWrap = document.getElementById("barcode-camera-wrap");
  var videoEl = document.getElementById("barcode-video");
  var statusEl = document.getElementById("barcode-camera-status");
  var barcodeInput = document.getElementById("barcode-input");

  var activeStream = null;
  var scanTimer = null;

  function setStatus(msg) {
    if (statusEl) {
      statusEl.textContent = msg;
      statusEl.hidden = !msg;
    }
  }

  function stopCamera() {
    if (scanTimer !== null) {
      window.cancelAnimationFrame(scanTimer);
      scanTimer = null;
    }
    if (activeStream) {
      activeStream.getTracks().forEach(function (t) {
        t.stop();
      });
      activeStream = null;
    }
    if (videoEl) {
      videoEl.srcObject = null;
    }
    if (cameraWrap) {
      cameraWrap.hidden = true;
    }
  }

  if (stopBtn) {
    stopBtn.addEventListener("click", function () {
      stopCamera();
      setStatus("");
    });
  }

  if (scanBtn) {
    if (!window.isSecureContext) {
      setStatus(
        "Camera barcode scanning requires HTTPS. Open Recipeinator over HTTPS to use the camera, or type, paste, or use a USB scanner below."
      );
    }

    scanBtn.addEventListener("click", function () {
      maybePromptDeviceLabel();

      if (!window.isSecureContext) {
        setStatus(
          "Camera barcode scanning requires HTTPS. Open Recipeinator over HTTPS to use the camera, or type, paste, or use a USB scanner below."
        );
        return;
      }

      if (!("BarcodeDetector" in window)) {
        setStatus(
          "This browser does not support built-in camera barcode detection. Type or paste the barcode number below, or use a USB scanner."
        );
        return;
      }

      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        setStatus(
          "Camera access is not available in this browser. Type or paste the barcode number below."
        );
        return;
      }

      stopCamera();
      setStatus("Opening camera…");

      var detector = new window.BarcodeDetector({
        formats: ["ean_13", "ean_8", "upc_a", "upc_e", "code_128", "code_39", "itf"],
      });

      navigator.mediaDevices
        .getUserMedia({ video: { facingMode: { ideal: "environment" } }, audio: false })
        .then(function (stream) {
          activeStream = stream;
          if (videoEl) {
            videoEl.srcObject = stream;
            videoEl.play();
          }
          if (cameraWrap) {
            cameraWrap.hidden = false;
          }
          setStatus("Point the camera at a barcode…");

          var tick = function () {
            if (!activeStream || !videoEl) return;
            if (videoEl.readyState >= 2) {
              detector
                .detect(videoEl)
                .then(function (codes) {
                  if (codes && codes.length > 0 && codes[0].rawValue) {
                    var value = String(codes[0].rawValue).trim();
                    stopCamera();
                    setStatus("Scanned " + value + ".");
                    if (barcodeInput) barcodeInput.value = value;
                    if (lookupForm) lookupForm.submit();
                    return;
                  }
                  scanTimer = window.requestAnimationFrame(tick);
                })
                .catch(function () {
                  scanTimer = window.requestAnimationFrame(tick);
                });
            } else {
              scanTimer = window.requestAnimationFrame(tick);
            }
          };
          scanTimer = window.requestAnimationFrame(tick);
        })
        .catch(function () {
          stopCamera();
          setStatus(
            "Could not open the camera. Check browser camera permissions, or type the barcode below."
          );
        });
    });
  }
})();
