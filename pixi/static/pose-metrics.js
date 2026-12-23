/* PIXI AR pose metrics — pure math shared by the web smart box.
 * Mirrors pixi/app/pose_metrics.py (same indices, gates, formulas and names).
 * No segmentation, depth, re-id or 3D calibration: normalized/relative values only.
 */
(function (global) {
  "use strict";

  var VISIBILITY_THRESHOLD = 0.5;
  var EMA_ALPHA = 0.28;
  var PROXIMITY_NEAR = 0.18;

  var LANDMARKS = {
    nose: 0,
    leftShoulder: 11, rightShoulder: 12,
    leftElbow: 13, rightElbow: 14,
    leftWrist: 15, rightWrist: 16,
    leftHip: 23, rightHip: 24,
    leftKnee: 25, rightKnee: 26,
    leftAnkle: 27, rightAnkle: 28,
  };

  /* MediaPipe POSE_CONNECTIONS (33-point topology). */
  var CONNECTIONS = [
    [0, 1], [1, 2], [2, 3], [3, 7],
    [0, 4], [4, 5], [5, 6], [6, 8],
    [9, 10],
    [11, 12], [11, 13], [13, 15], [15, 17], [15, 19], [15, 21], [17, 19],
    [12, 14], [14, 16], [16, 18], [16, 20], [16, 22], [18, 20],
    [11, 23], [12, 24], [23, 24],
    [23, 25], [24, 26], [25, 27], [26, 28], [27, 29], [28, 30],
    [29, 31], [30, 32], [27, 31], [28, 32],
  ];

  function num(v, fallback) {
    return typeof v === "number" && isFinite(v) ? v : fallback;
  }
  function round(v, digits) {
    var p = Math.pow(10, digits);
    return Math.round(v * p) / p;
  }
  function visibilityOf(p) {
    if (!p) return 0;
    var vis = p.visibility == null ? 1 : num(p.visibility, 0);
    var pres = p.presence == null ? 1 : num(p.presence, 0);
    return Math.min(vis, pres);
  }
  function pointVisible(p) {
    return !!p && visibilityOf(p) >= VISIBILITY_THRESHOLD;
  }
  function clonePoint(p) {
    return {
      x: num(p && p.x, 0), y: num(p && p.y, 0), z: num(p && p.z, 0),
      visibility: num(p && p.visibility, 1),
      presence: num(p && p.presence, 1),
    };
  }

  function smoothPoints(prev, next, alpha) {
    if (!Array.isArray(next) || !next.length) return [];
    var a = typeof alpha === "number" ? alpha : EMA_ALPHA;
    if (!Array.isArray(prev) || prev.length !== next.length) {
      return next.map(clonePoint);
    }
    var out = new Array(next.length);
    for (var i = 0; i < next.length; i++) {
      var cur = next[i];
      var old = prev[i];
      if (!cur) { out[i] = old ? clonePoint(old) : clonePoint(cur); continue; }
      if (!old) { out[i] = clonePoint(cur); continue; }
      var cp = clonePoint(cur);
      out[i] = {
        x: num(old.x, 0) + (cp.x - num(old.x, 0)) * a,
        y: num(old.y, 0) + (cp.y - num(old.y, 0)) * a,
        z: num(old.z, 0) + (cp.z - num(old.z, 0)) * a,
        visibility: cp.visibility,
        presence: cp.presence,
      };
    }
    return out;
  }

  function pickSet(indices, image, world) {
    var sets = [["world", world], ["image", image]];
    for (var s = 0; s < sets.length; s++) {
      var name = sets[s][0], pts = sets[s][1];
      if (!Array.isArray(pts) || pts.length < 33) continue;
      var ok = true;
      for (var i = 0; i < indices.length; i++) {
        if (!pointVisible(pts[indices[i]])) { ok = false; break; }
      }
      if (ok) return { name: name, points: pts };
    }
    return null;
  }

  function angleDeg(a, b, c, use3d) {
    var ux = num(a.x, 0) - num(b.x, 0);
    var uy = num(a.y, 0) - num(b.y, 0);
    var uz = use3d ? num(a.z, 0) - num(b.z, 0) : 0;
    var vx = num(c.x, 0) - num(b.x, 0);
    var vy = num(c.y, 0) - num(b.y, 0);
    var vz = use3d ? num(c.z, 0) - num(b.z, 0) : 0;
    var dot = ux * vx + uy * vy + uz * vz;
    var cx = uy * vz - uz * vy;
    var cy = uz * vx - ux * vz;
    var cz = ux * vy - uy * vx;
    var cross = Math.sqrt(cx * cx + cy * cy + cz * cz);
    return Math.atan2(cross, dot) * 180 / Math.PI;
  }

  function midPoint(a, b) {
    return {
      x: (num(a.x, 0) + num(b.x, 0)) / 2,
      y: (num(a.y, 0) + num(b.y, 0)) / 2,
      z: (num(a.z, 0) + num(b.z, 0)) / 2,
    };
  }

  function dist(a, b, use3d) {
    var dx = num(a.x, 0) - num(b.x, 0);
    var dy = num(a.y, 0) - num(b.y, 0);
    var dz = use3d ? (num(a.z, 0) - num(b.z, 0)) : 0;
    return Math.sqrt(dx * dx + dy * dy + dz * dz);
  }

  function metric(value, ok, source, digits, extra) {
    var out = { ok: !!ok, value: ok ? round(value, digits) : null, source: source || null };
    if (extra) {
      for (var k in extra) if (Object.prototype.hasOwnProperty.call(extra, k)) out[k] = extra[k];
    }
    return out;
  }

  function angleMetric(indices, image, world) {
    var picked = pickSet(indices, image, world);
    if (!picked) return metric(null, false, null, 1);
    var p = picked.points;
    var v = angleDeg(p[indices[0]], p[indices[1]], p[indices[2]], picked.name === "world");
    return metric(v, true, picked.name, 1);
  }

  function torsoMetric(image, world) {
    var indices = [11, 12, 23, 24];
    var picked = pickSet(indices, image, world);
    if (!picked) return metric(null, false, null, 1);
    var p = picked.points;
    var ms = midPoint(p[11], p[12]);
    var mh = midPoint(p[23], p[24]);
    var dx = ms.x - mh.x;
    var dy = ms.y - mh.y;
    // Magnitude of lean away from image-vertical ("up" is -y).
    var v = Math.abs(Math.atan2(dx, -dy) * 180 / Math.PI);
    return metric(v, true, picked.name, 1);
  }

  function normalizerFor(setName, image, world) {
    var pts = setName === "world" ? world : image;
    if (!Array.isArray(pts) || pts.length < 33) return { value: 0, points: null };
    if (pointVisible(pts[11]) && pointVisible(pts[12])) {
      var sw = dist(pts[11], pts[12], setName === "world");
      if (sw > 1e-5) return { value: sw, points: pts };
    }
    if (pointVisible(pts[11]) && pointVisible(pts[12]) && pointVisible(pts[23]) && pointVisible(pts[24])) {
      var ms = midPoint(pts[11], pts[12]);
      var mh = midPoint(pts[23], pts[24]);
      var tl = dist(ms, mh, setName === "world");
      if (tl > 1e-5) return { value: tl, points: pts };
    }
    return { value: 0, points: pts };
  }

  function distanceMetric(indices, image, world) {
    var picked = pickSet(indices, image, world);
    if (!picked) return metric(null, false, null, 3, { raw: null });
    var p = picked.points;
    var raw = dist(p[indices[0]], p[indices[1]], picked.name === "world");
    var norm = normalizerFor(picked.name, image, world);
    if (!(norm.value > 1e-5)) {
      var other = picked.name === "world" ? "image" : "world";
      norm = normalizerFor(other, image, world);
    }
    var value = norm.value > 1e-5 ? (raw / norm.value) : 0;
    return metric(value, norm.value > 1e-5, picked.name, 3, { raw: round(raw, 4) });
  }

  function computeProximity(image, detections, width, height) {
    var fail = { ok: false, value: null, near: false, threshold: PROXIMITY_NEAR, anchor: null, label: null, type: null, bbox: null };
    if (!Array.isArray(image) || image.length < 33 || !Array.isArray(detections) || !detections.length) return fail;
    var w = num(width, 0), h = num(height, 0);
    if (w <= 0 || h <= 0) return fail;
    var anchors = [];
    if (pointVisible(image[15])) anchors.push({ name: "leftWrist", x: num(image[15].x, 0) * w, y: num(image[15].y, 0) * h });
    if (pointVisible(image[16])) anchors.push({ name: "rightWrist", x: num(image[16].x, 0) * w, y: num(image[16].y, 0) * h });
    if (pointVisible(image[23]) && pointVisible(image[24])) {
      anchors.push({
        name: "bodyCenter",
        x: (num(image[23].x, 0) + num(image[24].x, 0)) * 0.5 * w,
        y: (num(image[23].y, 0) + num(image[24].y, 0)) * 0.5 * h,
      });
    }
    if (!anchors.length) return fail;
    var diag = Math.sqrt(w * w + h * h);
    var best = null;
    for (var a = 0; a < anchors.length; a++) {
      var anchor = anchors[a];
      for (var d = 0; d < detections.length; d++) {
        var det = detections[d];
        var b = det && det.bbox;
        if (!Array.isArray(b) || b.length < 4) continue;
        var cx = (num(b[0], 0) + num(b[2], 0)) / 2;
        var cy = (num(b[1], 0) + num(b[3], 0)) / 2;
        var dd = Math.sqrt((anchor.x - cx) * (anchor.x - cx) + (anchor.y - cy) * (anchor.y - cy));
        if (!best || dd < best.px) {
          best = {
            px: dd, anchor: anchor.name, label: det.label || det.specific_identity || "object",
            type: det.type || det.source || null, bbox: [b[0], b[1], b[2], b[3]],
            anchorX: anchor.x, anchorY: anchor.y, cx: cx, cy: cy,
          };
        }
      }
    }
    if (!best) return fail;
    var value = best.px / diag;
    return {
      ok: true, value: round(value, 3), rawPx: round(best.px, 1), near: value <= PROXIMITY_NEAR,
      threshold: PROXIMITY_NEAR, anchor: best.anchor, label: best.label, type: best.type,
      bbox: best.bbox, anchorX: best.anchorX, anchorY: best.anchorY,
    };
  }

  function computeMetrics(input) {
    var opts = input || {};
    var image = Array.isArray(opts.image) && opts.image.length >= 33 ? opts.image : null;
    var world = Array.isArray(opts.world) && opts.world.length >= 33 ? opts.world : null;
    var detections = Array.isArray(opts.detections) ? opts.detections : [];
    var width = num(opts.width, 0), height = num(opts.height, 0);

    var visibleCount = 0;
    if (image) {
      for (var i = 0; i < image.length; i++) if (pointVisible(image[i])) visibleCount++;
    }
    var presence = visibleCount >= 5;

    var angles = {
      leftElbow: angleMetric([11, 13, 15], image, world),
      rightElbow: angleMetric([12, 14, 16], image, world),
      leftKnee: angleMetric([23, 25, 27], image, world),
      rightKnee: angleMetric([24, 26, 28], image, world),
      leftHip: angleMetric([11, 23, 25], image, world),
      rightHip: angleMetric([12, 24, 26], image, world),
      leftShoulder: angleMetric([23, 11, 13], image, world),
      rightShoulder: angleMetric([24, 12, 14], image, world),
      torsoLean: torsoMetric(image, world),
    };
    var distances = {
      wristToWrist: distanceMetric([15, 16], image, world),
      ankleStance: distanceMetric([27, 28], image, world),
      leftWristToHip: distanceMetric([15, 23], image, world),
      rightWristToHip: distanceMetric([16, 24], image, world),
    };
    var proximity = computeProximity(image, detections, width, height);
    return {
      presence: presence,
      angles: angles,
      distances: distances,
      proximity: proximity,
    };
  }

  global.PoseMetrics = {
    VISIBILITY_THRESHOLD: VISIBILITY_THRESHOLD,
    EMA_ALPHA: EMA_ALPHA,
    PROXIMITY_NEAR: PROXIMITY_NEAR,
    LANDMARKS: LANDMARKS,
    CONNECTIONS: CONNECTIONS,
    visibilityOf: visibilityOf,
    pointVisible: pointVisible,
    smoothPoints: smoothPoints,
    angleDeg: angleDeg,
    computeMetrics: computeMetrics,
  };
})(typeof window !== "undefined" ? window : globalThis);
