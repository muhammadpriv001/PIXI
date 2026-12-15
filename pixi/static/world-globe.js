/* Your World — Holo Globe: dot-matrix continents, fresnel globe, orbiting
   satellites with dotted trails, drag/hover interaction and satellite readouts.
   Adapted for the compact world panel; orbit radii are kept close to the globe. */
const host = document.getElementById("world-globe");

const CDN_URLS = [
  "https://cdn.jsdelivr.net/npm/three@0.160.0/build/three.module.js",
  "https://unpkg.com/three@0.160.0/build/three.module.js",
];

function showFallback(target) {
  if (!target || target.querySelector(".globe-fallback")) return;
  const el = document.createElement("div");
  el.className = "globe-fallback";
  target.appendChild(el);
}

async function loadThree() {
  for (const url of CDN_URLS) {
    try {
      return await import(url);
    } catch (err) {
      console.warn("[world-globe] Three.js load failed from", url, err);
    }
  }
  return null;
}

function buildHoloGlobe(THREE, stage) {
  /* ------------------------------------------------------------------ *
   *  CONFIG
   * ------------------------------------------------------------------ */
  const CONFIG = {
    dotRows: 165,
    cameraZ: 4.6,
    startLon: 22, startLat: 8,
    swing: 0.32, swingSpeed: 0.13, spin: 0.0,
    hoverRadius: 14,
    colors: { dot: "#33d6d0", dotHot: "#d9ffff", base: "#031319", rim: "#2fd0d6" },
    // Orbits sit between the globe surface (radius 1.0) and the panel edges,
    // leaving room for the enlarged satellite models to stay fully in view.
    // Each satellite is themed for the source whose summary it opens.
    satellites: [
      { id: "GMAIL", name: "Gmail", role: "Inbox summary", source: "gmail",
        radius: 1.29, inc: 28, node: 10, speed: 0.30, phase: 0.0,
        colors: { primary: "#ea4335", glow: "#ff6b5e", panel: "#ea4335", emissive: "#b3261e", led: "#fbbc04", trail: "#ff8a80", bg: "rgba(40, 8, 8, 0.72)" } },
      { id: "CALENDAR", name: "Google Calendar", role: "Upcoming events", source: "calendar",
        radius: 1.35, inc: 64, node: 125, speed: -0.23, phase: 2.1,
        colors: { primary: "#4285f4", glow: "#6ea8ff", panel: "#4285f4", emissive: "#1a56c4", led: "#fbbc04", trail: "#8ab8ff", bg: "rgba(8, 18, 44, 0.72)" } },
      { id: "SYSTEM", name: "System", role: "Machine status", source: "system",
        radius: 1.32, inc: 104, node: 240, speed: 0.20, phase: 0.8,
        colors: { primary: "#2dd4bf", glow: "#5eead4", panel: "#2dd4bf", emissive: "#0f766e", led: "#a7f3d0", trail: "#7de8dd", bg: "rgba(4, 30, 30, 0.72)" } },
    ],
  };

  /* ------------------------------------------------------------------ *
   *  LAND MASK (downloaded texture, with an offline fallback)
   * ------------------------------------------------------------------ */
  const MASK_URLS = [
    "https://cdn.jsdelivr.net/npm/three-globe/example/img/earth-water.png",
    "https://unpkg.com/three-globe/example/img/earth-water.png",
    "https://threejs.org/examples/textures/planets/earth_specular_2048.jpg",
  ];

  function loadImage(url) {
    return new Promise((res, rej) => {
      const im = new Image();
      im.crossOrigin = "anonymous";
      const t = setTimeout(() => rej(new Error("timeout")), 5000);
      im.onload = () => { clearTimeout(t); res(im); };
      im.onerror = () => { clearTimeout(t); rej(new Error("load")); };
      im.src = url;
    });
  }

  const POLYS = [
    [[-17,21],[-10,30],[-5,36],[10,37],[11,33],[20,31],[32,31],[34,28],[43,12],[51,12],[40,-3],[40,-15],[35,-25],[32,-29],[20,-35],[17,-30],[12,-17],[13,-5],[9,3],[-8,4],[-15,11]],
    [[-9,37],[-9,43],[-2,44],[-4,48],[2,51],[8,54],[10,57],[5,60],[5,62],[15,69],[28,71],[40,67],[60,69],[80,73],[110,77],[140,72],[170,70],[180,66],[160,60],[155,52],[140,52],[135,43],[127,40],[122,40],[121,31],[110,21],[106,10],[100,13],[100,2],[104,1],[98,8],[93,20],[88,22],[80,15],[77,8],[73,17],[67,25],[57,25],[56,27],[48,30],[50,26],[56,24],[59,22],[52,16],[43,13],[35,28],[34,31],[36,36],[27,37],[26,40],[23,38],[20,40],[16,38],[18,40],[12,44],[8,44],[3,43],[-2,37]],
    [[-168,66],[-160,71],[-140,70],[-125,70],[-95,72],[-80,68],[-62,60],[-55,52],[-66,45],[-70,42],[-76,35],[-81,30],[-80,25],[-83,29],[-90,29],[-97,26],[-97,20],[-90,21],[-87,16],[-83,10],[-78,8],[-80,7],[-86,12],[-92,15],[-105,20],[-110,24],[-115,30],[-124,40],[-125,49],[-135,58],[-150,60],[-165,60]],
    [[-78,8],[-72,12],[-62,10],[-52,5],[-35,-5],[-39,-15],[-48,-26],[-58,-36],[-66,-46],[-70,-54],[-75,-50],[-73,-38],[-71,-18],[-81,-5],[-80,0]],
    [[114,-22],[122,-18],[130,-12],[137,-12],[142,-11],[146,-19],[153,-27],[150,-37],[141,-38],[130,-32],[115,-34]],
    [[-55,60],[-45,60],[-20,70],[-20,82],[-60,82],[-70,76]],
  ];
  function inPoly(lon, lat, poly) {
    let c = false;
    for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
      const [xi, yi] = poly[i], [xj, yj] = poly[j];
      if ((yi > lat) !== (yj > lat) && lon < (xj - xi) * (lat - yi) / (yj - yi) + xi) c = !c;
    }
    return c;
  }
  function fallbackMask(lat, lon) {
    if (lat < -72) return true;
    for (const p of POLYS) if (inPoly(lon, lat, p)) return true;
    return false;
  }

  async function getLandMask() {
    for (const url of MASK_URLS) {
      try {
        const im = await loadImage(url);
        const w = im.naturalWidth, h = im.naturalHeight;
        const cv = document.createElement("canvas");
        cv.width = w; cv.height = h;
        const cx = cv.getContext("2d", { willReadFrequently: true });
        cx.drawImage(im, 0, 0);
        const data = cx.getImageData(0, 0, w, h).data; // throws if tainted
        let dark = 0, n = 0;
        for (let i = 0; i < data.length; i += 4 * 37) { n++; if (data[i] < 128) dark++; }
        const landIsDark = dark / n < 0.5;
        return (lat, lon) => {
          const x = Math.min(w - 1, Math.floor((lon + 180) / 360 * w));
          const y = Math.min(h - 1, Math.floor((90 - lat) / 180 * h));
          const v = data[(y * w + x) * 4];
          return landIsDark ? v < 128 : v >= 128;
        };
      } catch (e) { /* try next */ }
    }
    console.warn("Land texture unavailable – using coarse built-in continents.");
    return fallbackMask;
  }

  /* ------------------------------------------------------------------ *
   *  RENDERER / SCENE
   * ------------------------------------------------------------------ */
  stage.innerHTML = "";
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setClearColor(0x000000, 0);
  stage.appendChild(renderer.domElement);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(40, 1, 0.1, 100);
  camera.position.set(0, 0, CONFIG.cameraZ);

  scene.add(new THREE.AmbientLight(0xffffff, 1.1));
  const sun = new THREE.DirectionalLight(0xbff6ff, 2.2);
  sun.position.set(3, 2, 5);
  scene.add(sun);

  const deg = Math.PI / 180;
  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  function latLonToVec(lat, lon, r = 1) {
    const la = lat * deg, lo = lon * deg;
    return new THREE.Vector3(Math.cos(la) * Math.sin(lo) * r, Math.sin(la) * r, Math.cos(la) * Math.cos(lo) * r);
  }

  const globe = new THREE.Group();
  scene.add(globe);

  /* dark base sphere with fresnel rim */
  const baseMat = new THREE.ShaderMaterial({
    uniforms: {
      uBase: { value: new THREE.Color(CONFIG.colors.base) },
      uRim: { value: new THREE.Color(CONFIG.colors.rim) },
      uHover: { value: new THREE.Vector3(0, 0, 1) },
      uStrength: { value: 0 },
    },
    vertexShader: `
      varying vec3 vN; varying vec3 vV; varying vec3 vObj;
      void main(){
        vObj = normalize(position);
        vN = normalize(normalMatrix * normal);
        vec4 mv = modelViewMatrix * vec4(position,1.0);
        vV = normalize(-mv.xyz);
        gl_Position = projectionMatrix * mv;
      }`,
    fragmentShader: `
      uniform vec3 uBase, uRim, uHover; uniform float uStrength;
      varying vec3 vN; varying vec3 vV; varying vec3 vObj;
      void main(){
        float f = 1.0 - clamp(dot(normalize(vN), normalize(vV)), 0.0, 1.0);
        float rim = pow(f, 2.6);
        float d = acos(clamp(dot(vObj, uHover), -1.0, 1.0));
        float spot = exp(-d*d*6.0) * uStrength * 0.10;
        vec3 col = uBase + uRim * rim * 0.85 + uRim * spot;
        gl_FragColor = vec4(col, 1.0);
      }`,
  });
  globe.add(new THREE.Mesh(new THREE.SphereGeometry(0.985, 96, 64), baseMat));

  /* soft outer halo */
  const haloMat = new THREE.ShaderMaterial({
    transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
    uniforms: { uEdge: { value: 0.56 }, uTime: { value: 0 }, uColor: { value: new THREE.Color(CONFIG.colors.rim) } },
    vertexShader: `varying vec2 vUv; void main(){ vUv = uv; gl_Position = projectionMatrix*modelViewMatrix*vec4(position,1.0); }`,
    fragmentShader: `
      varying vec2 vUv; uniform float uEdge, uTime; uniform vec3 uColor;
      void main(){
        float r = length(vUv - 0.5) * 2.0;
        float k = max(r - uEdge + 0.012, 0.0);
        float breathe = 0.92 + 0.08 * sin(uTime * 0.9);
        float g = exp(-k * 11.0) * 0.55 * breathe + exp(-k * 38.0) * 0.35;
        g *= 1.0 - smoothstep(0.82, 1.0, r);
        gl_FragColor = vec4(uColor * g, g);
      }`,
  });
  const halo = new THREE.Mesh(new THREE.PlaneGeometry(4.4, 4.4), haloMat);
  halo.position.z = -1.0;
  scene.add(halo);

  /* invisible blocker/hit sphere */
  const hitGlobe = new THREE.Mesh(new THREE.SphereGeometry(1.0, 32, 24), new THREE.MeshBasicMaterial({ visible: false }));
  scene.add(hitGlobe);

  /* dot-matrix continents */
  const dotMat = new THREE.ShaderMaterial({
    transparent: true, depthWrite: false,
    uniforms: {
      uTime: { value: 0 }, uStrength: { value: 0 }, uHover: { value: new THREE.Vector3(0, 0, 1) },
      uSize: { value: 2.0 }, uPR: { value: renderer.getPixelRatio() },
      uSharp: { value: CONFIG.hoverRadius },
      uColor: { value: new THREE.Color(CONFIG.colors.dot) },
      uHot: { value: new THREE.Color(CONFIG.colors.dotHot) },
    },
    vertexShader: `
      uniform float uTime, uStrength, uSize, uPR, uSharp;
      uniform vec3 uHover;
      attribute float aSeed;
      varying float vA; varying float vGlow;
      void main(){
        vec3 dir = normalize(position);
        float d  = acos(clamp(dot(dir, uHover), -1.0, 1.0));
        float f  = exp(-d*d*uSharp) * uStrength;
        float wave = sin(d*34.0 - uTime*6.0) * exp(-d*2.6) * uStrength;

        vec3 tang = dir - uHover * dot(dir, uHover);
        float tl = length(tang);
        tang = tl > 1e-4 ? tang / tl : vec3(0.0);
        dir = normalize(dir + tang * f * 0.085);
        float a = f * 0.35, c = cos(a), s = sin(a);
        dir = dir*c + cross(uHover, dir)*s + uHover*dot(uHover, dir)*(1.0 - c);

        float idle = sin(uTime*0.9 + aSeed*6.2831 + dir.y*4.0) * 0.004;
        float r = 1.004 + f*0.17 + wave*0.028 + idle;
        vec4 mv = modelViewMatrix * vec4(dir * r, 1.0);
        gl_Position = projectionMatrix * mv;

        vec3 n = normalize(normalMatrix * dir);
        float facing = dot(n, normalize(-mv.xyz));
        float tw = 0.78 + 0.22 * sin(uTime*1.6 + aSeed*40.0);
        vA = smoothstep(0.0, 0.38, facing) * tw;
        vGlow = f + max(wave, 0.0) * 0.5;
        gl_PointSize = uSize * uPR * (4.6 / -mv.z) * (1.0 + f*0.9) * (0.6 + 0.4*smoothstep(0.0, 0.6, facing));
      }`,
    fragmentShader: `
      uniform vec3 uColor, uHot;
      varying float vA; varying float vGlow;
      void main(){
        vec2 c = gl_PointCoord - 0.5;
        float a = smoothstep(0.5, 0.26, length(c));
        vec3 col = mix(uColor, uHot, clamp(vGlow * 1.5, 0.0, 1.0));
        gl_FragColor = vec4(col, a * vA);
        if (gl_FragColor.a < 0.01) discard;
      }`,
  });

  function buildDots(isLand) {
    const rows = CONFIG.dotRows, s = Math.PI / rows;
    const pos = [], seed = [];
    for (let i = 0; i <= rows; i++) {
      const phi = -Math.PI / 2 + i * s;
      const n = Math.max(1, Math.round(2 * Math.PI * Math.cos(phi) / s));
      for (let j = 0; j < n; j++) {
        const lam = -Math.PI + (j + (i % 2 ? 0.5 : 0)) / n * 2 * Math.PI;
        if (!isLand(phi / deg, lam / deg)) continue;
        pos.push(Math.cos(phi) * Math.sin(lam), Math.sin(phi), Math.cos(phi) * Math.cos(lam));
        seed.push(Math.random());
      }
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
    g.setAttribute("aSeed", new THREE.Float32BufferAttribute(seed, 1));
    const pts = new THREE.Points(g, dotMat);
    pts.frustumCulled = false;
    return pts;
  }

  /* glow / ring textures */
  function makeGlowTexture(inner = 0.0) {
    const c = document.createElement("canvas"); c.width = c.height = 128;
    const x = c.getContext("2d");
    const g = x.createRadialGradient(64, 64, inner * 64, 64, 64, 64);
    g.addColorStop(0, "rgba(255,255,255,1)");
    g.addColorStop(0.2, "rgba(160,255,250,.65)");
    g.addColorStop(1, "rgba(40,220,215,0)");
    x.fillStyle = g; x.fillRect(0, 0, 128, 128);
    return new THREE.CanvasTexture(c);
  }
  function makeRingTexture() {
    const c = document.createElement("canvas"); c.width = c.height = 128;
    const x = c.getContext("2d");
    x.strokeStyle = "rgba(120,255,248,1)"; x.lineWidth = 4;
    x.beginPath(); x.arc(64, 64, 56, 0, Math.PI * 2); x.stroke();
    return new THREE.CanvasTexture(c);
  }
  const glowTex = makeGlowTexture();
  const ringTex = makeRingTexture();

  /* ------------------------------------------------------------------ *
   *  SATELLITES
   * ------------------------------------------------------------------ */
  const sats = [];
  const hitMeshes = [];

  function makeSatelliteModel(theme) {
    const g = new THREE.Group();
    const metal = new THREE.MeshStandardMaterial({ color: 0xe8eef2, metalness: 0.55, roughness: 0.35 });
    const panel = new THREE.MeshStandardMaterial({
      color: new THREE.Color(theme.panel), emissive: new THREE.Color(theme.emissive),
      emissiveIntensity: 0.85, metalness: 0.3, roughness: 0.4,
    });
    const dark = new THREE.MeshStandardMaterial({ color: 0x223038, metalness: 0.6, roughness: 0.4 });
    const body = new THREE.Mesh(new THREE.BoxGeometry(0.065, 0.075, 0.09), metal);
    const cap = new THREE.Mesh(new THREE.BoxGeometry(0.07, 0.018, 0.095), dark);
    cap.position.y = 0.045;
    // Vertical solar wings so they read from every orbit angle.
    const pL = new THREE.Mesh(new THREE.BoxGeometry(0.135, 0.075, 0.01), panel); pL.position.x = -0.105;
    const pR = pL.clone(); pR.position.x = 0.105;
    const arm = new THREE.Mesh(new THREE.CylinderGeometry(0.007, 0.007, 0.16, 8), metal); arm.rotation.z = Math.PI / 2;
    const dish = new THREE.Mesh(new THREE.ConeGeometry(0.034, 0.03, 20, 1, true),
      new THREE.MeshStandardMaterial({ color: 0xf2fffd, metalness: 0.5, roughness: 0.25, side: THREE.DoubleSide }));
    dish.rotation.x = -Math.PI / 2; dish.position.z = 0.062;
    const led = new THREE.Mesh(new THREE.SphereGeometry(0.012, 10, 8), new THREE.MeshBasicMaterial({ color: new THREE.Color(theme.led) }));
    led.position.set(0, 0.062, 0.045);
    const mast = new THREE.Mesh(new THREE.CylinderGeometry(0.004, 0.004, 0.05, 6), metal);
    mast.position.y = 0.055;
    g.add(body, cap, pL, pR, arm, dish, led, mast);
    g.scale.setScalar(1.7);
    return g;
  }

  function hexA(hex, a) {
    const n = parseInt(String(hex).replace("#", ""), 16);
    if (isNaN(n)) return hex;
    return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${a})`;
  }
  function themeVars(el, colors) {
    el.style.setProperty("--g-accent", colors.primary);
    el.style.setProperty("--g-glow", colors.glow);
    el.style.setProperty("--g-bg", colors.bg);
    el.style.setProperty("--g-border", hexA(colors.primary, 0.62));
  }

  CONFIG.satellites.forEach((cfg, i) => {
    const group = new THREE.Group();
    group.add(makeSatelliteModel(cfg.colors));

    const glow = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTex, color: new THREE.Color(cfg.colors.glow),
      blending: THREE.AdditiveBlending, depthWrite: false, transparent: true, opacity: 0.6,
    }));
    glow.scale.setScalar(0.66);
    const ring = new THREE.Sprite(new THREE.SpriteMaterial({
      map: ringTex, color: new THREE.Color(cfg.colors.glow),
      blending: THREE.AdditiveBlending, depthWrite: false, depthTest: false, transparent: true, opacity: 0,
    }));
    ring.scale.setScalar(0.54);
    const hit = new THREE.Mesh(new THREE.SphereGeometry(0.34, 12, 10), new THREE.MeshBasicMaterial({ visible: false }));
    hit.userData.index = i;
    group.add(glow, ring, hit);
    scene.add(group);
    hitMeshes.push(hit);

    const qY = new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), cfg.node * deg);
    const qX = new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(1, 0, 0), cfg.inc * deg);
    const q = new THREE.Quaternion().multiplyQuaternions(qY, qX);

    const el = document.createElement("div");
    el.className = "globe-label";
    el.textContent = cfg.id;
    themeVars(el, cfg.colors);
    el.addEventListener("pointerdown", (e) => e.stopPropagation());
    el.addEventListener("click", (e) => { e.stopPropagation(); select(i); });
    stage.appendChild(el);

    sats.push({ cfg, group, ring, q, angle: cfg.phase, label: el, hover: 0 });
  });

  function satPosition(s, angle, out) {
    return out.set(Math.cos(angle), 0, Math.sin(angle)).applyQuaternion(s.q).multiplyScalar(s.cfg.radius);
  }

  /* light dotted orbit paths with a trail behind each satellite */
  const ORBIT_DOTS = 240;
  const orbitMats = [];
  sats.forEach((sat) => {
    const pos = new Float32Array(ORBIT_DOTS * 3), ang = new Float32Array(ORBIT_DOTS);
    const v = new THREE.Vector3();
    for (let k = 0; k < ORBIT_DOTS; k++) {
      const a = k / ORBIT_DOTS * Math.PI * 2;
      satPosition(sat, a, v);
      pos[k * 3] = v.x; pos[k * 3 + 1] = v.y; pos[k * 3 + 2] = v.z; ang[k] = a;
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    g.setAttribute("aA", new THREE.BufferAttribute(ang, 1));
    const mat = new THREE.ShaderMaterial({
      transparent: true, depthWrite: false,
      uniforms: {
        uAngle: { value: 0 }, uDir: { value: Math.sign(sat.cfg.speed) },
        uPR: { value: renderer.getPixelRatio() }, uColor: { value: new THREE.Color(sat.cfg.colors.trail) },
      },
      vertexShader: `
        uniform float uPR; attribute float aA; varying float vA;
        void main(){
          vA = aA;
          vec4 mv = modelViewMatrix * vec4(position,1.0);
          gl_Position = projectionMatrix * mv;
          gl_PointSize = 2.0 * uPR * (4.6 / -mv.z);
        }`,
      fragmentShader: `
        uniform float uAngle, uDir; uniform vec3 uColor; varying float vA;
        void main(){
          float diff  = mod(uDir * (uAngle - vA), 6.2831853);
          float trail = exp(-diff * 1.4);
          float a = smoothstep(0.5, 0.25, length(gl_PointCoord - 0.5));
          gl_FragColor = vec4(uColor, a * (0.13 + 0.30 * trail));
          if (gl_FragColor.a < 0.01) discard;
        }`,
    });
    const pts = new THREE.Points(g, mat);
    pts.frustumCulled = false;
    scene.add(pts);
    sat.orbitMat = mat; orbitMats.push(mat);
  });

  /* ------------------------------------------------------------------ *
   *  INFO PANEL + HINT DOM
   * ------------------------------------------------------------------ */
  const hint = document.createElement("div");
  hint.className = "globe-hint";
  hint.textContent = "Drag · Click a satellite";
  stage.appendChild(hint);

  const satPanel = document.createElement("div");
  satPanel.className = "globe-sat-panel";
  satPanel.innerHTML = `<div class="g-head">
      <span class="g-badge"></span>
      <div class="g-title"><h3></h3><div class="g-role"></div></div>
    </div>
    <div class="g-body"></div>
    <div class="g-foot"></div>`;
  stage.appendChild(satPanel);
  satPanel.addEventListener("pointerdown", (e) => e.stopPropagation());
  const panelBody = satPanel.querySelector(".g-body");
  const panelFoot = satPanel.querySelector(".g-foot");
  const panelBadge = satPanel.querySelector(".g-badge");
  const panelTitle = satPanel.querySelector("h3");
  const panelRole = satPanel.querySelector(".g-role");

  /* ---------- satellite summaries (Gmail / Calendar / System) ---------- */
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const apiToken = () => {
    try { return sessionStorage.getItem("pixi_token") || "local"; } catch (e) { return "local"; }
  };
  const worldCache = {};
  const worldInflight = {};
  const WORLD_CACHE_MS = 25000;
  async function fetchWorld(source, force = false) {
    const hit = worldCache[source], now = Date.now();
    if (!force && hit && now - hit.ts < WORLD_CACHE_MS) return hit.data;
    if (!force && worldInflight[source]) return worldInflight[source];
    const p = (async () => {
      const res = await fetch(`/api/world/${source}`, { headers: { "X-Pixi-Token": apiToken() } });
      let data = {};
      try { data = await res.json(); } catch (e) { data = {}; }
      if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
      data._fetchedAt = Date.now();
      worldCache[source] = { ts: Date.now(), data };
      return data;
    })();
    worldInflight[source] = p;
    try { return await p; } finally { if (worldInflight[source] === p) delete worldInflight[source]; }
  }
  function fmtMailDate(raw) {
    if (!raw) return "";
    const d = new Date(raw);
    if (isNaN(d)) return String(raw).slice(0, 16);
    return d.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  }
  function fmtEventWhen(ev) {
    const start = ev.start || "", end = ev.end || "";
    if (!start) return "";
    if (start.length === 10) {
      const d = new Date(start + "T00:00:00");
      const day = isNaN(d) ? start : d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
      return day + " · all day";
    }
    const d = new Date(start);
    if (isNaN(d)) return start;
    let out = d.toLocaleString([], { weekday: "short", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
    if (end && end.length > 10) {
      const e = new Date(end);
      if (!isNaN(e)) out += " – " + e.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    }
    return out;
  }
  function updateFoot(source, data) {
    const t = data._fetchedAt ? new Date(data._fetchedAt) : null;
    const stamp = t ? t.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
    if (source === "system") {
      const age = data.age != null ? `${data.age}s ago` : "just now";
      const bits = [data.os, data.hostname, `cached ${age}`, stamp ? `ui ${stamp}` : ""].filter(Boolean);
      panelFoot.textContent = bits.join(" · ");
    } else {
      const bits = [data.account || (data.connected ? "" : "not connected"), data.stale ? "cached" : "", stamp ? `updated ${stamp}` : ""].filter(Boolean);
      panelFoot.textContent = bits.join(" · ");
    }
  }
  function renderGmail(data) {
    if (!data.connected) {
      panelBody.innerHTML = `<div class="g-empty">${esc(data.message || "Google account is not connected.")}</div>`;
      return;
    }
    const items = Array.isArray(data.items) ? data.items : [];
    if (!items.length) {
      panelBody.innerHTML = `<div class="g-empty">${esc(data.error || "Inbox zero — no recent messages.")}</div>`;
      return;
    }
    panelBody.innerHTML = `<div class="g-list">` + items.slice(0, 5).map((em) => {
      const who = (em.from || "").replace(/<[^>]*>/g, "").replace(/"/g, "").trim();
      const link = em.link || ("https://mail.google.com/mail/u/0/#inbox/" + (em.id || ""));
      return `<a class="g-item" href="${esc(link)}" target="_blank" rel="noopener">
        <div class="g-row"><span class="g-item-title">${esc(em.subject || "(no subject)")}</span><span class="g-time">${esc(fmtMailDate(em.date))}</span></div>
        <div class="g-meta">${esc(who)}</div>
        ${em.snippet ? `<div class="g-snippet">${esc(em.snippet)}</div>` : ""}
      </a>`;
    }).join("") + `</div>`;
  }
  function renderCalendar(data) {
    if (!data.connected) {
      panelBody.innerHTML = `<div class="g-empty">${esc(data.message || "Google account is not connected.")}</div>`;
      return;
    }
    const items = Array.isArray(data.items) ? data.items : [];
    if (!items.length) {
      panelBody.innerHTML = `<div class="g-empty">${esc(data.error || "No upcoming events.")}</div>`;
      return;
    }
    panelBody.innerHTML = `<div class="g-list">` + items.slice(0, 6).map((ev) => {
      const link = ev.link || "";
      const inner = `<div class="g-item-title">${esc(ev.summary || "(no title)")}</div>
        <div class="g-meta">${esc(fmtEventWhen(ev))}</div>
        ${ev.location ? `<div class="g-snippet">${esc(ev.location)}</div>` : ""}`;
      return link
        ? `<a class="g-item" href="${esc(link)}" target="_blank" rel="noopener">${inner}</a>`
        : `<div class="g-item">${inner}</div>`;
    }).join("") + `</div>`;
  }
  function renderSystem(d) {
    if (!d || (d.cpu == null && !d.os)) {
      panelBody.innerHTML = `<div class="g-empty">${esc((d && d.error) || "System data unavailable.")}</div>`;
      return;
    }
    const rows = [];
    rows.push(["CPU", `${d.cpu != null ? esc(d.cpu) + "%" : "—"}${d.cpu_count ? `<span class="g-dim"> · ${esc(d.cpu_count)} cores</span>` : ""}`]);
    if (d.memory != null) rows.push(["Memory", `${esc(d.memory)}%<span class="g-dim"> · ${esc(d.memory_used_gb)}/${esc(d.memory_total_gb)} GB</span>`]);
    if (d.disk != null) rows.push([`Disk ${d.disk_root || ""}`, `${esc(d.disk)}% used<span class="g-dim"> · ${esc(d.disk_free_gb)} GB free</span>`]);
    if (d.uptime) rows.push(["Uptime", esc(d.uptime)]);
    if (d.battery != null) rows.push(["Battery", `${esc(d.battery)}%<span class="g-dim"> · ${d.plugged ? "plugged in" : "on battery"}${d.battery_time ? " · " + esc(d.battery_time) : ""}</span>`]);
    if (d.net_recv_gb != null) rows.push(["Network", `<span class="g-dim">↓</span> ${esc(d.net_recv_gb)} GB <span class="g-dim">↑</span> ${esc(d.net_sent_gb)} GB`]);
    if (d.processes != null) rows.push(["Processes", esc(d.processes)]);
    if (d.top_process) rows.push(["Top app", `${esc(d.top_process.name)}<span class="g-dim"> · ${esc(d.top_process.mem)}% mem</span>`]);
    panelBody.innerHTML = `<dl class="g-stats">` + rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join("") + `</dl>`;
  }

  /* ------------------------------------------------------------------ *
   *  INTERACTION
   * ------------------------------------------------------------------ */
  const raycaster = new THREE.Raycaster();
  const pointer = new THREE.Vector2();
  let pointerInside = false;
  const down = { active: false, moved: false, x: 0, y: 0, lx: 0, ly: 0 };
  const drag = { x: 0, y: 0 }, dragTarget = { x: 0, y: 0 }, vel = { x: 0, y: 0 };
  let selected = -1, hoveredSat = -1;
  const tilt = { x: 0, y: 0 };

  stage.addEventListener("pointerdown", (e) => {
    down.active = true; down.moved = false;
    down.x = down.lx = e.clientX; down.y = down.ly = e.clientY;
    pointerInside = true; updatePointer(e);
    stage.setPointerCapture?.(e.pointerId);
  });
  stage.addEventListener("pointermove", (e) => {
    updatePointer(e); pointerInside = true;
    if (!down.active) return;
    const dx = e.clientX - down.lx, dy = e.clientY - down.ly;
    down.lx = e.clientX; down.ly = e.clientY;
    if (Math.hypot(e.clientX - down.x, e.clientY - down.y) > 5) down.moved = true;
    if (down.moved) {
      vel.y = dx * 0.005; vel.x = dy * 0.005;
      dragTarget.y += vel.y; dragTarget.x = clamp(dragTarget.x + vel.x, -0.7, 0.7);
    }
  });
  stage.addEventListener("pointerup", () => {
    if (down.active && !down.moved) {
      raycaster.setFromCamera(pointer, camera);
      const i = pickSatellite();
      i >= 0 ? select(i) : select(-1);
    }
    down.active = false;
  });
  stage.addEventListener("pointerleave", () => { pointerInside = false; });
  stage.addEventListener("pointercancel", () => { down.active = false; pointerInside = false; });
  function updatePointer(e) {
    const r = stage.getBoundingClientRect();
    pointer.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
  }
  window.addEventListener("keydown", (e) => { if (e.key === "Escape") select(-1); });
  // Clicking anywhere outside the panel (other panels, page background, etc.)
  // dismisses it. Clicks on the globe stage are handled by the stage pointerup
  // logic above so satellite picking still works; clicks inside the panel stay.
  document.addEventListener("pointerdown", (e) => {
    if (selected < 0) return;
    if (satPanel.contains(e.target)) return;
    if (stage.contains(e.target)) return;
    select(-1);
  });

  function pickSatellite() {
    const hits = raycaster.intersectObjects(hitMeshes, false);
    if (!hits.length) return -1;
    const g = raycaster.intersectObject(hitGlobe, false)[0];
    for (const h of hits) {
      if (!g || h.distance < g.distance) return h.object.userData.index;
    }
    return -1;
  }

  let panelSeq = 0;
  async function select(i) {
    selected = i;
    sats.forEach((s, k) => s.label.classList.toggle("active", k === i));
    if (i < 0) { panelSeq++; satPanel.classList.remove("open"); return; }
    const cfg = sats[i].cfg;
    const seq = ++panelSeq;
    themeVars(satPanel, cfg.colors);
    panelBadge.textContent = cfg.source === "gmail" ? "M" : cfg.source === "calendar" ? "C" : "S";
    panelTitle.textContent = cfg.name;
    panelRole.textContent = cfg.role;
    panelFoot.textContent = "";
    panelBody.innerHTML = `<div class="g-empty">Loading ${esc(cfg.name)}…</div>`;
    satPanel.classList.add("open");
    try {
      const data = await fetchWorld(cfg.source);
      if (seq !== panelSeq || selected !== i) return;
      if (cfg.source === "gmail") renderGmail(data);
      else if (cfg.source === "calendar") renderCalendar(data);
      else renderSystem(data);
      updateFoot(cfg.source, data);
    } catch (err) {
      if (seq !== panelSeq || selected !== i) return;
      panelBody.innerHTML = `<div class="g-empty">Could not load ${esc(cfg.name)}.<br><span class="g-dim">${esc(err.message || "Unavailable")}</span></div>`;
    }
  }

  /* ------------------------------------------------------------------ *
   *  RESIZE
   * ------------------------------------------------------------------ */
  let camBaseZ = CONFIG.cameraZ;
  function resize() {
    const w = stage.clientWidth || 300, h = stage.clientHeight || 200;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    const halfFov = camera.fov * 0.5 * deg;
    const zFit = 1.70 / (Math.tan(halfFov) * Math.min(camera.aspect, 1.6));
    camBaseZ = Math.max(CONFIG.cameraZ, zFit);
    camera.updateProjectionMatrix();
    const dPlane = camBaseZ + 1.0;
    haloMat.uniforms.uEdge.value = (1 / Math.sqrt(camBaseZ * camBaseZ - 1)) * dPlane / 2.2;
    dotMat.uniforms.uPR.value = renderer.getPixelRatio();
    orbitMats.forEach((m) => { m.uniforms.uPR.value = renderer.getPixelRatio(); });
  }
  if (typeof ResizeObserver !== "undefined") {
    new ResizeObserver(resize).observe(stage);
  } else {
    window.addEventListener("resize", resize);
  }

  /* ------------------------------------------------------------------ *
   *  LOOP
   * ------------------------------------------------------------------ */
  const clock = new THREE.Clock();
  const hoverTarget = new THREE.Vector3(0, 0, 1);
  let hoverStrength = 0;
  const _p = new THREE.Vector3(), _n = new THREE.Vector3(), _v = new THREE.Vector3();
  const baseRotY = -CONFIG.startLon * deg;
  const baseRotX = CONFIG.startLat * deg * 0.5;
  let spinAcc = 0;

  function occluded(p) {
    const o = camera.position;
    _v.copy(p).sub(o);
    const L = _v.length(); _v.divideScalar(L);
    const b = o.dot(_v), c = o.lengthSq() - 0.97;
    const disc = b * b - c;
    if (disc < 0) return false;
    const t = -b - Math.sqrt(disc);
    return t > 0 && t < L;
  }

  function frame() {
    const dt = Math.min(clock.getDelta(), 0.05);
    const t = clock.elapsedTime;

    /* globe motion – gentle sway + breathing tilt + drag + pointer parallax */
    if (!down.active) {
      dragTarget.y += vel.y; dragTarget.x = clamp(dragTarget.x + vel.x, -0.7, 0.7);
      vel.x *= 0.94; vel.y *= 0.94;
    }
    drag.x += (dragTarget.x - drag.x) * (1 - Math.exp(-dt * 8));
    drag.y += (dragTarget.y - drag.y) * (1 - Math.exp(-dt * 8));
    tilt.x += ((pointerInside ? -pointer.y * 0.07 : 0) - tilt.x) * (1 - Math.exp(-dt * 2.5));
    tilt.y += ((pointerInside ? pointer.x * 0.10 : 0) - tilt.y) * (1 - Math.exp(-dt * 2.5));
    spinAcc += CONFIG.spin * dt;
    globe.rotation.y = baseRotY + spinAcc + drag.y + tilt.y + Math.sin(t * CONFIG.swingSpeed) * CONFIG.swing;
    globe.rotation.x = baseRotX + drag.x + tilt.x + Math.sin(t * 0.21 + 1.3) * 0.045;
    globe.rotation.z = Math.sin(t * 0.17) * 0.02;
    globe.position.y = Math.sin(t * 0.5) * 0.012;

    /* satellites */
    sats.forEach((s) => {
      s.angle += s.cfg.speed * dt;
      satPosition(s, s.angle, s.group.position);
      satPosition(s, s.angle + Math.sign(s.cfg.speed) * 0.05, _n);
      s.group.up.copy(s.group.position).normalize();
      s.group.lookAt(_n);
    });

    /* camera ease toward the selected satellite */
    let cx = 0, cy = 0;
    if (selected >= 0) { const sp = sats[selected].group.position; cx = sp.x * 0.12; cy = sp.y * 0.12; }
    camera.position.x += (cx - camera.position.x) * (1 - Math.exp(-dt * 2.2));
    camera.position.y += (cy - camera.position.y) * (1 - Math.exp(-dt * 2.2));
    camera.position.z += (camBaseZ - camera.position.z) * (1 - Math.exp(-dt * 2.2));
    camera.lookAt(0, 0, 0);

    /* picking & hover */
    raycaster.setFromCamera(pointer, camera);
    hoveredSat = pointerInside ? pickSatellite() : -1;
    let overGlobe = false;
    if (pointerInside && hoveredSat < 0 && !(down.active && down.moved)) {
      const h = raycaster.intersectObject(hitGlobe, false)[0];
      if (h) { overGlobe = true; hoverTarget.copy(globe.worldToLocal(_p.copy(h.point))).normalize(); }
    }
    hoverStrength += ((overGlobe ? 1 : 0) - hoverStrength) * (1 - Math.exp(-dt * (overGlobe ? 7 : 3.5)));
    if (overGlobe) {
      dotMat.uniforms.uHover.value.lerp(hoverTarget, 1 - Math.exp(-dt * 12)).normalize();
    }
    baseMat.uniforms.uHover.value.copy(dotMat.uniforms.uHover.value);
    dotMat.uniforms.uStrength.value = baseMat.uniforms.uStrength.value = hoverStrength;

    stage.style.cursor = hoveredSat >= 0 ? "pointer" : (down.active && down.moved ? "grabbing" : "grab");

    /* uniforms */
    dotMat.uniforms.uTime.value = haloMat.uniforms.uTime.value = t;
    sats.forEach((sat) => { sat.orbitMat.uniforms.uAngle.value = sat.angle; });

    /* satellite rings + labels */
    const W = stage.clientWidth, H = stage.clientHeight;
    sats.forEach((s, i) => {
      const target = (i === selected) ? 1 : (i === hoveredSat ? 0.6 : 0);
      s.hover += (target - s.hover) * (1 - Math.exp(-dt * 10));
      s.ring.material.opacity = s.hover * (i === selected ? 0.75 + 0.25 * Math.sin(t * 5) : 0.8);
      s.ring.scale.setScalar(0.54 + (i === selected ? 0.04 * Math.sin(t * 5) : 0));

      _p.copy(s.group.position).project(camera);
      const hidden = occluded(s.group.position);
      s.label.style.opacity = hidden ? 0 : 1;
      s.label.style.pointerEvents = hidden ? "none" : "auto";
      const px = (_p.x * 0.5 + 0.5) * W, py = (-_p.y * 0.5 + 0.5) * H;
      const lw = s.label.offsetWidth;
      let lx;
      if (px + 8 + lw <= W - 4) lx = px + 8;
      else if (px - 8 - lw >= 4) lx = px - 8 - lw;
      else lx = clamp(px - lw / 2, 4, Math.max(4, W - lw - 4));
      let ly = py < 34 ? py + 10 : py - 18;
      if (i === 2 && ly > 32) ly -= 14;
      s.label.style.transform = `translate(${lx}px, ${ly}px)`;
    });

    renderer.render(scene, camera);
    requestAnimationFrame(frame);
  }

  /* ------------------------------------------------------------------ *
   *  BOOT
   * ------------------------------------------------------------------ */
  resize();
  getLandMask().then((isLand) => {
    globe.add(buildDots(isLand));
    stage.classList.add("ready");
  });
  // Warm all three summaries so clicking a satellite opens instantly.
  ["gmail", "calendar", "system"].forEach((src) => { fetchWorld(src).catch(() => {}); });
  requestAnimationFrame(frame);
}

(async () => {
  if (!host) return;
  const THREE = await loadThree();
  if (!THREE) {
    showFallback(host);
    return;
  }
  try {
    buildHoloGlobe(THREE, host);
  } catch (err) {
    console.warn("[world-globe] init failed", err);
    host.innerHTML = "";
    showFallback(host);
  }
})();
