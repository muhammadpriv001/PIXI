/* Ink / walkthrough overlay for PIXI.
Shows constrained drawing primitives (arrows, boxes, highlights, labels, cards, lists, tables)
or a step-by-step walkthrough on top of the user's screen.
All coordinates are normalised fractions 0..1; the overlay never blocks clicks.
*/
(function() {
  "use strict";

  // Configuration (do not change these unless you know what you're doing)
  var INK_TTL = 300; // seconds until auto-clear (0 = stays until cleared)
  var INK_NAV_STEP = 150; // ms between navigation steps during walkthrough

  // State
  var inkState = {
    active: false,
    mode: "draw", // "draw" or "walkthrough"
    title: "",
    actions: [], // [{kind, x, y, w, h, text, color, ...}]
    steps: [], // [{title, body, target: [x, y, w, h], action: {kind, ...}}]
    currentStep: 0,
    ttl: 0,
    timer: null,
    ws: null
  };

  // Renderer
  var renderer = {
    // Create the overlay canvas/SVG
    createOverlay: function() {
      var overlay = document.createElement("div");
      overlay.id = "ink-overlay";
      Object.assign(overlay.style, {
        position: "fixed",
        top: 0, left: 0, width: "100%", height: "100%",
        pointerEvents: "none", zIndex: 2100,
        background: "transparent", overflow: "visible"
      });
      var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("width", "100%");
        svg.setAttribute("height", "100%");
        svg.style.width = "100%";
        svg.style.height = "100%";
      overlay.appendChild(svg);
      document.body.appendChild(overlay);
      return {overlay: overlay, svg: svg};
    },

    // Clear the overlay
    clear: function() {
      var old = document.getElementById("ink-overlay");
      if (old) old.remove();
    },

    // Draw a single action
    drawAction: function(svg, action) {
      var kind = action.kind;
      var x = action.x * window.innerWidth;
      var y = action.y * window.innerHeight;
      var w = Math.max(0.1, action.w) * window.innerWidth;
      var h = Math.max(0.1, action.h) * window.innerHeight;
      var color = action.color || "teal";
      var text = action.text || "";

      switch (kind) {
        case "point": renderer.drawPoint(svg, x, y, color); break;
        case "target": renderer.drawTarget(svg, x, y, w, h, color); break;
        case "ring": renderer.drawRing(svg, x, y, w, h, color); break;
        case "frame": renderer.drawFrame(svg, x, y, w, h, color); break;
        case "underline": renderer.drawUnderline(svg, x, y, w, color); break;
        case "strike": renderer.drawStrike(svg, x, y, w, h, color); break;
        case "check": renderer.drawCheck(svg, x, y, w, h, color); break;
        case "cross": renderer.drawCross(svg, x, y, w, h, color); break;
        case "arrow": renderer.drawArrow(svg, action, color); break;
        case "line": renderer.drawLine(svg, action, color); break;
        case "circle": renderer.drawCircle(svg, x, y, Math.max(0.1, action.w) * window.innerWidth, color); break;
        case "rect": renderer.drawRect(svg, x, y, w, h, color); break;
        case "spotlight": renderer.drawSpotlight(svg, x, y, w, h, color); break;
        case "highlight": renderer.drawHighlight(svg, x, y, w, h, color); break;
        case "label": renderer.drawLabel(svg, x, y, w, h, text, color); break;
        case "write": renderer.drawWrite(svg, x, y, w, h, text, color); break;
        case "card": renderer.drawCard(svg, action, color); break;
        case "note": renderer.drawNote(svg, action, color); break;
        case "list": renderer.drawList(svg, action, color); break;
        case "timeline": renderer.drawTimeline(svg, action, color); break;
        case "table": renderer.drawTable(svg, action, color); break;
        case "flow": renderer.drawFlow(svg, action, color); break;
      }
    },

    drawPoint: function(svg, x, y, color) {
      var r = 4;
      var circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      circle.setAttribute("cx", x); circle.setAttribute("cy", y);
      circle.setAttribute("r", r); circle.setAttribute("fill", color);
      svg.appendChild(circle);
    },

    drawTarget: function(svg, x, y, w, h, color) {
      var rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      rect.setAttribute("x", x - w/2); rect.setAttribute("y", y - h/2);
      rect.setAttribute("width", w); rect.setAttribute("height", h);
      rect.setAttribute("fill", "none"); rect.setAttribute("stroke", color);
      rect.setAttribute("stroke-width", 2);
      svg.appendChild(rect);
      var cross = document.createElementNS("http://www.w3.org/2000/svg", "line");
      cross.setAttribute("x1", x - 10); cross.setAttribute("y1", y - 10);
      cross.setAttribute("x2", x + 10); cross.setAttribute("y2", y + 10);
      cross.setAttribute("stroke", color); cross.setAttribute("stroke-width", 2);
      svg.appendChild(cross);
      cross = document.createElementNS("http://www.w3.org/2000/svg", "line");
      cross.setAttribute("x1", x - 10); cross.setAttribute("y1", y + 10);
      cross.setAttribute("x2", x + 10); cross.setAttribute("y2", y - 10);
      cross.setAttribute("stroke", color); cross.setAttribute("stroke-width", 2);
      svg.appendChild(cross);
    },

    drawRing: function(svg, x, y, w, h, color) {
      var outer = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      outer.setAttribute("cx", x); outer.setAttribute("cy", y);
      outer.setAttribute("r", Math.max(0.1, Math.sqrt(w*w + h*h)/2));
      outer.setAttribute("fill", "none"); outer.setAttribute("stroke", color);
      outer.setAttribute("stroke-width", 2); svg.appendChild(outer);
      var inner = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      inner.setAttribute("cx", x); inner.setAttribute("cy", y);
      inner.setAttribute("r", Math.max(0.1, Math.sqrt(w*w + h*h)/3));
      inner.setAttribute("fill", "none"); inner.setAttribute("stroke", color);
      inner.setAttribute("stroke-width", 2); svg.appendChild(inner);
    },

    drawFrame: function(svg, x, y, w, h, color) {
      var rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      rect.setAttribute("x", x - w/2); rect.setAttribute("y", y - h/2);
      rect.setAttribute("width", w); rect.setAttribute("height", h);
      rect.setAttribute("fill", "none"); rect.setAttribute("stroke", color);
      rect.setAttribute("stroke-width", 2); svg.appendChild(rect);
    },

    drawUnderline: function(svg, x, y, w, color) {
      var line = document.createElementNS("http://www.w3.org/2000/svg", "line");
      line.setAttribute("x1", x); line.setAttribute("y1", y);
      line.setAttribute("x2", x + w); line.setAttribute("y2", y);
      line.setAttribute("stroke", color); line.setAttribute("stroke-width", 2);
      svg.appendChild(line);
    },

    drawStrike: function(svg, x, y, w, h, color) {
      var line = document.createElementNS("http://www.w3.org/2000/svg", "line");
      line.setAttribute("x1", x); line.setAttribute("y1", y + h/3);
      line.setAttribute("x2", x + w); line.setAttribute("y2", y + 2*h/3);
      line.setAttribute("stroke", color); line.setAttribute("stroke-width", 2);
      svg.appendChild(line);
    },

    drawCheck: function(svg, x, y, w, h, color) {
      var line1 = document.createElementNS("http://www.w3.org/2000/svg", "line");
      line1.setAttribute("x1", x + w*0.25); line1.setAttribute("y1", y + h*0.5);
      line1.setAttribute("x2", x + w*0.5); line1.setAttribute("y2", y + h*0.75);
      line1.setAttribute("stroke", color); line1.setAttribute("stroke-width", 3);
      svg.appendChild(line1);
      var line2 = document.createElementNS("http://www.w3.org/2000/svg", "line");
      line2.setAttribute("x1", x + w*0.5); line2.setAttribute("y1", y + h*0.75);
      line2.setAttribute("x2", x + w*0.75); line2.setAttribute("y2", y + h*0.5);
      line2.setAttribute("stroke", color); line2.setAttribute("stroke-width", 3);
      svg.appendChild(line2);
    },

    drawCross: function(svg, x, y, w, h, color) {
      var line1 = document.createElementNS("http://www.w3.org/2000/svg", "line");
      line1.setAttribute("x1", x); line1.setAttribute("y1", y);
      line1.setAttribute("x2", x + w); line1.setAttribute("y2", y + h);
      line1.setAttribute("stroke", color); line1.setAttribute("stroke-width", 2);
      svg.appendChild(line1);
      var line2 = document.createElementNS("http://www.w3.org/2000/svg", "line");
      line2.setAttribute("x1", x); line2.setAttribute("y1", y + h);
      line2.setAttribute("x2", x + w); line2.setAttribute("y2", y);
      line2.setAttribute("stroke", color); line2.setAttribute("stroke-width", 2);
      svg.appendChild(line2);
    },

    drawArrow: function(svg, action, color) {
      var x1 = action.x * window.innerWidth;
      var y1 = action.y * window.innerHeight;
      var x2 = (action.x2 || action.x + 0.1) * window.innerWidth;
      var y2 = (action.y2 || action.y + 0.1) * window.innerHeight;
      var headLen = 10;
      var dx = x2 - x1, dy = y2 - y1, angle = Math.atan2(dy, dx);
      var headX = x2 - headLen * Math.cos(angle - Math.PI/6);
      var headY = y2 - headLen * Math.sin(angle - Math.PI/6);
      var headX2 = x2 - headLen * Math.cos(angle + Math.PI/6);
      var headY2 = y2 - headLen * Math.sin(angle + Math.PI/6);

      var path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("d", "M" + x1 + "," + y1 + " L" + x2 + "," + y2);
      path.setAttribute("stroke", color); path.setAttribute("stroke-width", 2);
      path.setAttribute("fill", "none"); svg.appendChild(path);

      var head1 = document.createElementNS("http://www.w3.org/2000/svg", "path");
      head1.setAttribute("d", "M" + x2 + "," + y2 + " L" + headX + "," + headY);
      head1.setAttribute("stroke", color); head1.setAttribute("stroke-width", 2);
      head1.setAttribute("fill", "none"); svg.appendChild(head1);

      var head2 = document.createElementNS("http://www.w3.org/2000/svg", "path");
      head2.setAttribute("d", "M" + x2 + "," + y2 + " L" + headX2 + "," + headY2);
      head2.setAttribute("stroke", color); head2.setAttribute("stroke-width", 2);
      head2.setAttribute("fill", "none"); svg.appendChild(head2);
    },

    drawLine: function(svg, action, color) {
      var x1 = action.x * window.innerWidth;
      var y1 = action.y * window.innerHeight;
      var x2 = (action.x2 || action.x + 0.1) * window.innerWidth;
      var y2 = (action.y2 || action.y + 0.1) * window.innerHeight;
      var path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("d", "M" + x1 + " " + y1 + " L" + x2 + " " + y2);
      path.setAttribute("stroke", color); path.setAttribute("stroke-width", 2);
      path.setAttribute("fill", "none"); svg.appendChild(path);
    },

    drawCircle: function(svg, x, y, r, color) {
      var circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      circle.setAttribute("cx", x); circle.setAttribute("cy", y);
      circle.setAttribute("r", r); circle.setAttribute("fill", "none");
      circle.setAttribute("stroke", color); circle.setAttribute("stroke-width", 2);
      svg.appendChild(circle);
    },

    drawRect: function(svg, x, y, w, h, color) {
      var rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      rect.setAttribute("x", x - w/2); rect.setAttribute("y", y - h/2);
      rect.setAttribute("width", w); rect.setAttribute("height", h);
      rect.setAttribute("fill", "none"); rect.setAttribute("stroke", color);
      rect.setAttribute("stroke-width", 2); svg.appendChild(rect);
    },

    drawSpotlight: function(svg, x, y, w, h, color) {
      var grad = svg.createRadialGradient(x, y, 0, x, y, Math.max(w, h)/2);
      grad.addColorStop(0, "rgba(255,255,255,0.3)"); grad.addColorStop(1, "rgba(0,0,0,0.7)");
      var circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      circle.setAttribute("cx", x); circle.setAttribute("cy", y);
      circle.setAttribute("r", Math.max(w, h)/2); circle.setAttribute("fill", grad);
      svg.appendChild(circle);
    },

    drawHighlight: function(svg, x, y, w, h, color) {
      var rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      rect.setAttribute("x", x - w/2); rect.setAttribute("y", y - h/2);
      rect.setAttribute("width", w); rect.setAttribute("height", h);
      var grad = rect ownerDocument.createLinearGradient(0, 0, w, 0);
      grad.addColorStop(0, "rgba(255,255,255,0.1)"); grad.addColorStop(1, "rgba(0,0,0,0.5)");
      rect.setAttribute("fill", grad);
      rect.setAttribute("stroke", color); rect.setAttribute("stroke-width", 1);
      svg.appendChild(rect);
    },

    drawLabel: function(svg, x, y, w, h, text, color) {
      var rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      rect.setAttribute("x", x - w/2); rect.setAttribute("y", y - h/3);
      rect.setAttribute("width", w); rect.setAttribute("height", h/3);
      rect.setAttribute("fill", color); rect.setAttribute("opacity", 0.1);
      svg.appendChild(rect);
      var textEl = document.createElementNS("http://www.w3.org/2000/svg", "text");
      textEl.setAttribute("x", x); textEl.setAttribute("y", y + 4);
      textEl.setAttribute("fill", color); textEl.setAttribute("font-family", "Arial, sans-serif");
      textEl.setAttribute("font-size", 14); textEl.setAttribute("text-anchor", "middle");
      textEl.textContent = text; svg.appendChild(textEl);
    },

    drawWrite: function(svg, x, y, w, h, text, color) {
      var rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      rect.setAttribute("x", x - w/2); rect.setAttribute("y", y - h/3);
      rect.setAttribute("width", w); rect.setAttribute("height", h/3);
      rect.setAttribute("fill", color); rect.setAttribute("opacity", 0.1);
      svg.appendChild(rect);
      var textEl = document.createElementNS("http://www.w3.org/2000/svg", "text");
      textEl.setAttribute("x", x - w/2 + 4); textEl.setAttribute("y", y + 4);
      textEl.setAttribute("fill", color); textEl.setAttribute("font-family", "Arial, sans-serif");
      textEl.setAttribute("font-size", 14); textEl.setAttribute("white-space", "pre");
      textEl.textContent = text; svg.appendChild(textEl);
    },

    drawCard: function(svg, action, color) {
      var title = action.title || "";
      var body = action.body || "";
      var x = action.x * window.innerWidth;
      var y = action.y * window.innerHeight;
      var w = Math.max(1, action.w || 0.5) * window.innerWidth;
      var h = Math.max(1, action.h || 0.3) * window.innerHeight;
      var rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      rect.setAttribute("x", x - w/2); rect.setAttribute("y", y - h/2);
      rect.setAttribute("width", w); rect.setAttribute("height", h);
      rect.setAttribute("fill", color); rect.setAttribute("opacity", 0.9);
      svg.appendChild(rect);
      var textEl = document.createElementNS("http://www.w3.org/2000/svg", "text");
      textEl.setAttribute("x", x - w/2 + 4); textEl.setAttribute("y", y - h/4);
      textEl.setAttribute("fill", "white"); textEl.setAttribute("font-family", "Arial, sans-serif");
      textEl.setAttribute("font-size", 12); textEl.setAttribute("white-space", "pre");
      textEl.textContent = (title ? title + "\n" : "") + body; svg.appendChild(textEl);
    },

    drawNote: function(svg, action, color) {
      var text = action.text || "";
      var x = action.x * window.innerWidth;
      var y = action.y * window.innerHeight;
      var w = Math.max(1, action.w || 0.6) * window.innerWidth;
      var h = Math.max(1, action.h || 0.2) * window.innerHeight;
      var rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      rect.setAttribute("x", x - w/2); rect.setAttribute("y", y - h/2);
      rect.setAttribute("width", w); rect.setAttribute("height", h);
      rect.setAttribute("fill", color); rect.setAttribute("opacity", 0.9);
      svg.appendChild(rect);
      var textEl = document.createElementNS("http://www.w3.org/2000/svg", "text");
      textEl.setAttribute("x", x - w/2 + 4); textEl.setAttribute("y", y + 4);
      textEl.setAttribute("fill", "white"); textEl.setAttribute("font-family", "Arial, sans-serif");
      textEl.setAttribute("font-size", 11); textEl.setAttribute("white-space", "pre-wrap");
      textEl.textContent = text; svg.appendChild(textEl);
    },

    drawList: function(svg, action, color) {
      var items = action.items || [];
      var x = action.x * window.innerWidth;
      var y = action.y * window.innerHeight;
      var w = Math.max(1, action.w || 0.5) * window.innerWidth;
      var h = Math.max(1, action.h || 0.3) * window.innerHeight;
      var rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      rect.setAttribute("x", x - w/2); rect.setAttribute("y", y - h/2);
      rect.setAttribute("width", w); rect.setAttribute("height", h);
      rect.setAttribute("fill", color); rect.setAttribute("opacity", 0.9);
      svg.appendChild(rect);
      for (var i = 0; i < items.length; i++) {
        var textEl = document.createElementNS("http://www.w3.org/2000/svg", "text");
        textEl.setAttribute("x", x - w/2 + 4); textEl.setAttribute("y", y + (i+1)*h/(items.length+1) + 4);
        textEl.setAttribute("fill", "white"); textEl.setAttribute("font-family", "Arial, sans-serif");
        textEl.setAttribute("font-size", 12); textEl.setAttribute("white-space", "pre");
        textEl.textContent = items[i]; svg.appendChild(textEl);
      }
    },

    drawTimeline: function(svg, action, color) {
      var rows = action.rows || [];
      var x = action.x * window.innerWidth;
      var y = action.y * window.innerHeight;
      var w = Math.max(1, action.w || 0.8) * window.innerWidth;
      var h = Math.max(1, action.h || 0.15) * window.innerHeight;
      var rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      rect.setAttribute("x", x - w/2); rect.setAttribute("y", y - h/2);
      rect.setAttribute("width", w); rect.setAttribute("height", h);
      rect.setAttribute("fill", color); rect.setAttribute("opacity", 0.9);
      svg.appendChild(rect);
      for (var i = 0; i < rows.length; i++) {
        var textEl = document.createElementNS("http://www.w3.org/2000/svg", "text");
        textEl.setAttribute("x", x - w/2 + 4); textEl.setAttribute("y", y + (i+0.5)*h/(rows.length) + 4);
        textEl.setAttribute("fill", "white"); textEl.setAttribute("font-family", "Arial, sans-serif");
        textEl.setAttribute("font-size", 11); textEl.setAttribute("white-space", "pre");
        textEl.textContent = rows[i][0] || ""; svg.appendChild(textEl);
      }
    },

    drawTable: function(svg, action, color) {
      var rows = action.rows || [];
      var x = action.x * window.innerWidth;
      var y = action.y * window.innerHeight;
      var w = Math.max(1, action.w || 0.6) * window.innerWidth;
      var h = Math.max(1, action.h || 0.3) * window.innerHeight;
      var rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      rect.setAttribute("x", x - w/2); rect.setAttribute("y", y - h/2);
      rect.setAttribute("width", w); rect.setAttribute("height", h);
      rect.setAttribute("fill", color); rect.setAttribute("opacity", 0.9);
      svg.appendChild(rect);
      for (var i = 0; i < rows.length; i++) {
        var cells = rows[i] || [];
        for (var j = 0; j < cells.length; j++) {
          var textEl = document.createElementNS("http://www.w3.org/2000/svg", "text");
          textEl.setAttribute("x", x - w/2 + (j+0.2)*w/(rows[i].length+1) + 2);
          textEl.setAttribute("y", y + (i+0.5)*h/(rows.length+1) + 4);
          textEl.setAttribute("fill", "white"); textEl.setAttribute("font-family", "Arial, sans-serif");
          textEl.setAttribute("font-size", 11); textEl.setAttribute("white-space", "pre");
          textEl.textContent = cells[j] || ""; svg.appendChild(textEl);
        }
      }
    },

    drawFlow: function(svg, action, color) {
      var items = action.items || [];
      var x = action.x * window.innerWidth;
      var y = action.y * window.innerHeight;
      var w = Math.max(1, action.w || 0.5) * window.innerWidth;
      var h = Math.max(1, action.h || 0.3) * window.innerHeight;
      var rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      rect.setAttribute("x", x - w/2); rect.setAttribute("y", y - h/2);
      rect.setAttribute("width", w); rect.setAttribute("height", h);
      rect.setAttribute("fill", color); rect.setAttribute("opacity", 0.9);
      svg.appendChild(rect);
      for (var i = 0; i < items.length; i++) {
        var textEl = document.createElementNS("http://www.w3.org/2000/svg", "text");
        textEl.setAttribute("x", x - w/2 + 4); textEl.setAttribute("y", y + (i+1)*h/(items.length+1) + 4);
        textEl.setAttribute("fill", "white"); textEl.setAttribute("font-family", "Arial, sans-serif");
        textEl.setAttribute("font-size", 12); textEl.setAttribute("white-space", "pre");
        textEl.textContent = items[i]; svg.appendChild(textEl);
      }
    }
  };

  // Walkthrough navigation
  var walkthrough = {
    next: function() {
      inkState.currentStep++;
      if (inkState.currentStep >= inkState.steps.length) {
        renderer.clear();
        inkState.active = false;
        return;
      }
      var step = inkState.steps[inkState.currentStep];
      renderer.clear();
      if (step.target) {
        var target = step.target;
        renderer.drawTarget(target[0]*window.innerWidth, target[1]*window.innerHeight,
                          target[2]*window.innerWidth, target[3]*window.innerHeight, "cyan");
      }
      if (step.action) {
        renderer.drawAction(inkState.svg, step.action);
      }
      if (step.title) {
        var el = document.createElement("div");
        el.style.position = "fixed"; el.style.top = "20px"; el.style.left = "20px";
        el.style.background = "rgba(0,0,0,0.7)"; el.style.color = "white";
        el.style.padding = "8px"; el.style.zIndex = "2101"; el.style.fontFamily = "Arial, sans-serif";
        el.textContent = step.title; document.body.appendChild(el);
      }
    },

    prev: function() {
      if (inkState.currentStep <= 0) return;
      inkState.currentStep--;
      this.next();
    }
  };

  // Message handler from main thread
  window.addEventListener("message", function(e) {
    if (e.data && e.data.type === "ink-overlay") {
      var payload = e.data.payload;
      if (!payload) return;

      // Stop any existing timer
      if (inkState.timer) { clearTimeout(inkState.timer); inkState.timer = null; }
      renderer.clear();
      inkState = {
        active: true,
        mode: payload.mode || "draw",
        title: payload.title || "",
        actions: payload.actions || [],
        steps: payload.steps || [],
        currentStep: 0,
        ttl: payload.ttl || INK_TTL
      };

      if (inkState.mode === "walkthrough" && inkState.steps.length > 0) {
        inkState.active = true;
        renderer.clear();
        if (inkState.steps[inkState.currentStep]) {
          var step = inkState.steps[inkState.currentStep];
          if (step.target) {
            renderer.drawTarget(step.target[0]*window.innerWidth, step.target[1]*window.innerHeight,
                              step.target[2]*window.innerWidth, step.target[3]*window.innerHeight, "cyan");
          }
          if (step.action) {
            renderer.drawAction(inkState.svg, step.action);
          }
        }
        // Add navigation controls
        var controls = document.createElement("div");
        controls.style.position = "fixed"; controls.style.bottom = "20px"; controls.style.left = "50%";
        controls.style.transform = "translateX(-50%)"; controls.style.background = "rgba(0,0,0,0.7)";
        controls.style.color = "white"; controls.style.padding = "8px 16px"; controls.style.zIndex = "2101";
        controls.style.fontFamily = "Arial, sans-serif";
        var btnPrev = document.createElement("button"); btnPrev.textContent = "Prev"; btnPrev.style.marginRight = "8px";
        var btnNext = document.createElement("button"); btnNext.textContent = "Next";
        btnNext.disabled = inkState.steps.length <= 1;
        controls.appendChild(btnPrev); controls.appendChild(btnNext);
        document.body.appendChild(controls);
        btnPrev.onclick = walkthrough.prev; btnNext.onclick = walkthrough.next;
      } else {
        // Draw all actions
        var svg = renderer.createOverlay().svg;
        inkState.actions.forEach(function(action, i) {
          setTimeout(function() { renderer.drawAction(svg, action); }, i * 100);
        });
      }

      // Set TTL timer
      if (inkState.ttl > 0) {
        inkState.timer = setTimeout(function() {
          renderer.clear();
          inkState.active = false;
        }, inkState.ttl * 1000);
      }
    }
  });

  // Public API
  window.PIXI = window.PIXI || {};
  window.PIXI.ink = {
    show: function(payload) {
      window.postMessage({type: "ink-overlay", payload: payload}, "*");
    },
    hide: function() {
      renderer.clear();
      inkState.active = false;
      if (inkState.timer) { clearTimeout(inkState.timer); inkState.timer = null; }
      window.postMessage({type: "ink-overlay", payload: {mode: "clear"}}, "*");
    },
    next: function() { if (inkState.mode === "walkthrough" && inkState.active) walkthrough.next(); },
    prev: function() { if (inkState.mode === "walkthrough" && inkState.active) walkthrough.prev(); },
    clear: function() { renderer.clear(); inkState.active = false; }
  };

})();
