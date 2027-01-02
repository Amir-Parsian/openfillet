/* OpenFillet 3D viewer: WebGL (1.0) without libraries, so the page keeps its strict CSP.
 *
 * Draws the scene from GET /api/projects/<id>/mesh (see openfillet/scene/model.py): shaded faces
 * with edges, orthographic camera, orbit / pan / zoom, FreeCAD's standard views, and picking of faces
 * and edges through an ID buffer (every face and edge is drawn in a unique colour off screen; the
 * pixel under the cursor names it).
 *
 * Camera conventions match openfillet/scene/raster.py: "direction" points from the model towards
 * the eye, "height" is the visible height in mm, front looks along +Y, top down -Z, iso from (+X,-Y,+Z).
 * In perspective the height is the visible height at the camera's centre (the eye is that far back).
 *
 * Surfaces are lit and patterned as openfillet/scene/shading.py describes (the same formulas and the same
 * noise, so the view agrees with a rendered picture): every object has an appearance ("surface" in the
 * payload) and the scene an environment (lights, backdrop, a floor with shadows and reflections).
 *
 * Tools on top of the view: a view cube (click a face, edge or corner to look from there), an axis
 * triad, a grid on the XY plane, perspective or orthographic projection, a section plane (stencil-capped
 * cut of closed solids) and on-screen measuring with snapping. Their geometry is in viewmath.js.
 *
 * Objects can be shown moved without changing the scene (setPoses: a matrix per object): every shader
 * takes it as u_model, and picks, fits and the section plane follow. Points handed out (selection,
 * measurements) stay in model coordinates. Two things use it, one at a time: the playback of a dynamics
 * run (simulation.js), and hands-on mode (handson.js), which draws the parts where its physics has them
 * and also gets a floor with the parts' shadows on it (setFloor) and the pointer (setInteraction).
 */
"use strict";

(() => {
  const VM = window.CopilotViewMath;
  const VIEWS = {
    iso: [[1, -1, 1], [0, 0, 1]],
    front: [[0, -1, 0], [0, 0, 1]],
    back: [[0, 1, 0], [0, 0, 1]],
    top: [[0, 0, 1], [0, 1, 0]],
    bottom: [[0, 0, -1], [0, 1, 0]],
    left: [[-1, 0, 0], [0, 0, 1]],
    right: [[1, 0, 0], [0, 0, 1]],
  };
  // FreeCAD's keyboard shortcuts for the standard views
  const VIEW_KEYS = { 0: "iso", 1: "front", 2: "top", 3: "right", 4: "back", 5: "bottom", 6: "left" };

  const COLORS = {
    edge: [0.11, 0.12, 0.15],
    hover: [0.96, 0.85, 0.18], // FreeCAD's pre-selection yellow
    selected: [0.16, 0.72, 0.24], // and its selection green
    changed: [0.18, 0.44, 0.87],
    marked: [0.95, 0.33, 0.15], // faces and edges a manufacturability check points at (setMarks)
    measure: [0.93, 0.4, 0.06], // measured edges and faces
    inside: [0.82, 0.3, 0.26], // the inside of a cut part that cannot be capped (not a closed solid)
    plane: [0.18, 0.44, 0.87], // the section plane's outline
    light: { top: [0.87, 0.9, 0.94], bottom: [0.97, 0.98, 0.99], minor: [0.42, 0.46, 0.53, 0.16], major: [0.36, 0.4, 0.48, 0.34] },
    dark: { top: [0.1, 0.11, 0.14], bottom: [0.2, 0.22, 0.27], minor: [0.62, 0.66, 0.74, 0.13], major: [0.7, 0.74, 0.82, 0.28] },
    axisX: [0.86, 0.22, 0.22, 0.75],
    axisY: [0.2, 0.62, 0.28, 0.75],
  };
  const NO_WEBGL = "The 3D view needs WebGL, which is not available or is turned off here. Everything else works.";
  const FLASH_MS = 2600;
  const PICK_RADIUS = 6; // CSS pixels around the cursor in which edges win over faces
  const SNAP_RADIUS = 12; // CSS pixels around the cursor in which measuring snaps to vertices, midpoints, centres
  const FOV = (30 * Math.PI) / 180; // vertical field of view in perspective
  const NARROW_PANE = 800; // CSS pixels: a 3D view up to this wide gets the shorter toolbar (app.css)
  const GRID_PIXELS = 16; // the grid's smallest cells are at least this wide on screen
  const SVG_NS = "http://www.w3.org/2000/svg";
  // The environment of a scene that has none, and the surface of an object that has none: PLAIN in
  // openfillet/scene/environment.py and Surface() in openfillet/scene/appearance_library.py.
  const PLAIN = { id: "plain", name: "Plain", plain: true, sky: [[0.9, 0.92, 0.96], [0.8, 0.8, 0.8]], ambient: 0.3,
    lights: [], camera_light: 0.95, camera_light_from: [-0.28, 0.42, 1.0], shadow: 0, shadow_softness: 0.5, exposure: 1 };
  const SURFACE = { name: "Default", color2: [0.8, 0.8, 0.8], metallic: 0, roughness: 0.5, pattern: 0, scale: 1,
    strength: 0, clearcoat: 0, emission: 0, axis: 0, origin: [0, 0, 0] };
  const SHADOW_MAP = 640; // the first light's depth map (render.py: SHADOW_MAP); the floor's shadow has half of it
  const FLOOR_FADE = [1.8, 5.0]; // the floor fades into the backdrop between these distances (model radii)
  const SEE_THROUGH = 0.999; // opacity below this: drawn over what is behind it
  const IDENTITY = new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]);
  // Hands-on mode's light stands a little off the vertical: a part's shadow moves this far sideways (x, y)
  // for every millimetre the part is above the floor, which shows how high it is held.
  const SHADOW = [0.16, 0.22];

  // ------------------------------------------------------------------ vector maths
  const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
  const add = (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
  const scale = (a, s) => [a[0] * s, a[1] * s, a[2] * s];
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
  const len = (a) => Math.hypot(a[0], a[1], a[2]);
  const norm = (a) => { const l = len(a) || 1; return [a[0] / l, a[1] / l, a[2] / l]; };
  const lerp = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];

  function rotate(v, axis, angle) { // Rodrigues
    const k = norm(axis);
    const c = Math.cos(angle);
    const s = Math.sin(angle);
    const kv = cross(k, v);
    const kd = dot(k, v) * (1 - c);
    return [v[0] * c + kv[0] * s + k[0] * kd, v[1] * c + kv[1] * s + k[1] * kd, v[2] * c + kv[2] * s + k[2] * kd];
  }

  function basis(cam) { // right, up, forward (into the scene)
    const f = norm(scale(cam.direction, -1));
    let r = cross(f, cam.up);
    if (len(r) < 1e-6) {
      for (const alt of [[0, 0, 1], [0, 1, 0], [1, 0, 0]]) { r = cross(f, alt); if (len(r) > 1e-6) break; }
    }
    r = norm(r);
    return [r, cross(r, f), f];
  }

  function multiply(a, b) { // column-major 4x4
    const o = new Float32Array(16);
    for (let c = 0; c < 4; c++) {
      for (let r = 0; r < 4; r++) {
        let s = 0;
        for (let k = 0; k < 4; k++) s += a[k * 4 + r] * b[c * 4 + k];
        o[c * 4 + r] = s;
      }
    }
    return o;
  }

  function decode(text, Type) {
    if (!text) return new Type(0);
    const bin = atob(text);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new Type(bytes.buffer);
  }

  // ------------------------------------------------------------------ shaders
  // Every program that draws the model cuts it with the section plane: u_clip = (normal, offset), and
  // fragments with dot(normal, position) > offset are dropped while u_clip_on is set. u_model is where the
  // object is shown (setModel): the identity, except for a part that a played run or hands-on mode has moved.
  const CLIP = `
    uniform vec4 u_clip; uniform float u_clip_on;
    bool clipped(vec3 p) { return u_clip_on > 0.5 && dot(u_clip.xyz, p) > u_clip.w; }`;
  // How a surface is lit and what pattern it has: openfillet/scene/shading.py in GLSL. Light is added up
  // as it is (linear) and turned into a colour at the end (tone). Keep the two in step.
  const LIGHT = `
    uniform vec3 u_light_dir[4]; uniform vec3 u_light_col[4]; uniform float u_key;
    uniform vec3 u_zenith; uniform vec3 u_horizon; uniform vec3 u_floor; uniform vec2 u_across;
    uniform float u_ambient; uniform float u_exposure;
    uniform vec4 u_mat; // metallic, roughness, clearcoat, emission
    uniform vec4 u_pat; // pattern (0: none), its size in mm, its strength, the axis it runs along
    uniform vec3 u_color; uniform vec3 u_color2; uniform vec3 u_origin;
    uniform vec3 u_eye; uniform vec3 u_fwd; uniform float u_persp; uniform vec2 u_px;
    uniform sampler2D u_noise;
    uniform sampler2D u_shadow; uniform mat4 u_shadow_m; uniform vec4 u_shadow_p; // strength, map size, offset, bias
    const float SHOULDER = 0.8; const float WHITE = 1.2;

    vec3 toLinear(vec3 c) { return pow(max(c, 0.0), vec3(2.2)); }
    vec3 tone(vec3 x) {
      x = max(x, 0.0);
      vec3 t = clamp((x - SHOULDER) / (WHITE - SHOULDER), 0.0, 1.0);
      x = mix(x, SHOULDER + (1.0 - SHOULDER) * t * (2.0 - t), step(SHOULDER, x));
      return pow(x, vec3(1.0 / 2.2));
    }
    vec3 untone(vec3 y) {
      vec3 x = pow(clamp(y, 0.0, 1.0), vec3(2.2));
      vec3 t = 1.0 - sqrt(max(1.0 - (x - SHOULDER) / (1.0 - SHOULDER), 0.0));
      return mix(x, SHOULDER + t * (WHITE - SHOULDER), step(SHOULDER, x));
    }

    // the noise table holds a z layer and the next one (the same table shifted by 37, 17) in its two channels
    float vnoise(vec3 p) {
      vec3 i = floor(p); vec3 f = p - i;
      f = f * f * (3.0 - 2.0 * f);
      vec2 uv = mod(i.xy + vec2(37.0, 17.0) * i.z, 256.0) + f.xy;
      vec4 t = texture2D(u_noise, (uv + 0.5) / 256.0);
      return mix(t.r, t.a, f.z);
    }
    float cellnoise(vec3 i) {
      return texture2D(u_noise, (mod(i.xy + vec2(37.0, 17.0) * i.z, 256.0) + 0.5) / 256.0).r;
    }
    float pattern(float kind, vec3 p, vec3 n, float size, float axis, float pixel) {
      float detail = 0.3; float mean = 0.12; // leather
      if (kind < 1.5) { detail = 0.5; mean = 0.42; } // wood
      else if (kind < 2.5) { detail = 0.3; mean = 0.5; } // brushed
      else if (kind < 3.5) { detail = 0.12; mean = 0.13; } // marble
      else if (kind < 4.5) { detail = 0.6; mean = 0.48; } // speckle
      else if (kind < 5.5) { detail = 1.0; mean = 0.07; } // flakes
      else if (kind < 6.5) { detail = 0.5; mean = 0.45; } // weave
      else if (kind < 7.5) { detail = 0.5; mean = 0.33; } // layers
      else if (kind < 8.5) { detail = 1.0; mean = 0.05; } // grid
      float fade = (detail * size / pixel - 1.0) * 0.5;
      if (fade <= 0.0) return mean;
      vec3 q = p / size;
      vec3 g = axis < 0.5 ? q.yzx : (axis < 1.5 ? q.zxy : q); // x, y across the grain and z along it
      float t = 0.0;
      if (kind < 1.5) {
        float u = g.x + 17.3; float v = g.y + 9.1; float w = g.z;
        float r = length(vec2(u, v)) + 1.8 * (vnoise(vec3(u * 0.35, v * 0.35, w * 0.06)) - 0.5)
          + 0.25 * vnoise(vec3(u * 1.7, v * 1.7, w * 0.15));
        float ring = fract(r);
        t = smoothstep(0.0, 0.75, ring) * (1.0 - smoothstep(0.82, 1.0, ring));
        t = t * 0.8 + 0.3 * (vnoise(vec3(u * 9.0, v * 9.0, w * 0.35)) - 0.5);
      } else if (kind < 2.5) {
        t = vnoise(vec3(g.xy * 2.2, g.z * 0.03)) * 0.65 + vnoise(vec3(g.xy * 6.0, g.z * 0.08)) * 0.35;
      } else if (kind < 3.5) {
        float m = vnoise(g) * 0.5 + vnoise(g * 2.03) * 0.3 + vnoise(g * 4.1) * 0.2;
        float vein = abs(sin((g.x + g.y * 0.6 + g.z * 0.4) * 1.2 + m * 5.5));
        t = pow(1.0 - vein, 5.0) * 0.9 + 0.35 * (m - 0.45);
      } else if (kind < 4.5) {
        t = smoothstep(0.35, 0.65, vnoise(g) * 0.6 + vnoise(g * 2.7 + 11.3) * 0.4);
      } else if (kind < 5.5) {
        float h = cellnoise(floor(g));
        t = h > 0.86 ? (h - 0.86) / 0.14 : 0.0;
      } else if (kind > 6.5 && kind < 7.5) {
        t = abs(fract(g.z) - 0.5) * 2.0;
        t = t * t;
      } else if (kind > 8.5) {
        t = 1.0 - smoothstep(0.0, 0.22, abs(vnoise(g) - 0.5) * 1.2 + abs(vnoise(g * 2.3 + 5.1) - 0.5) * 0.8);
      } else {
        // flat patterns: on the side of the part that the surface faces
        vec3 a = abs(n);
        vec2 ab = (a.z >= a.x && a.z >= a.y) ? q.xy : (a.x >= a.y ? q.yz : q.xz);
        vec2 fr = fract(ab);
        if (kind < 6.5) { // 2/2 twill
          t = mod(floor(ab.x) + floor(ab.y), 4.0) < 2.0 ? 0.5 * (1.0 - sin(3.14159265 * fr.x)) : 1.0 - 0.5 * sin(3.14159265 * fr.y);
        } else { // grid: joints of a constant width, never thinner than a pixel
          float d = min(0.5 - abs(fr.x - 0.5), 0.5 - abs(fr.y - 0.5)) * size;
          float width = max(0.012 * size, 0.75 * pixel);
          return (1.0 - smoothstep(width - 0.5 * pixel, width + 0.5 * pixel, d)) * min(1.0, fade);
        }
      }
      t = clamp(t, 0.0, 1.0);
      return fade >= 1.0 ? t : mean + (t - mean) * fade;
    }

    // what a mirror shows in direction d: zenith above, horizon level, the floor below, the lights as patches
    vec3 sky(vec3 d) {
      vec3 c = d.z >= 0.0 ? mix(u_horizon, u_zenith, sqrt(d.z)) : mix(u_horizon, u_floor, min(1.0, -4.0 * d.z));
      float across = dot(d.xy, u_across);
      c *= 1.0 - 0.5 * across * across;
      for (int i = 0; i < 4; i++) {
        float t = dot(d, u_light_dir[i]);
        if (t > 0.0) c += u_light_col[i] * (0.6 * pow(t, 12.0));
      }
      return c;
    }
    // the light from a surface with normal n and albedo c (linear) seen from v; lit is 0 in the first light's
    // shadow. shine: its mirror-like part (highlights and reflections) on its own.
    vec3 shade(vec3 n, vec3 v, vec3 c, float lit, out vec3 shine) {
      float metallic = u_mat.x; float roughness = u_mat.y; float clearcoat = u_mat.z;
      float nv = max(dot(n, v), 1e-3);
      float alpha = max(roughness * roughness, 0.02);
      float a2 = alpha * alpha;
      float k = alpha * 0.5;
      float dielectric = 1.0 - metallic;
      float gv = nv * (1.0 - k) + k;
      vec3 A = vec3(0.0); vec3 B = vec3(0.0);
      for (int i = 0; i < 4; i++) {
        vec3 l = u_light_dir[i];
        float nl = dot(n, l);
        if (nl <= 0.0) continue;
        vec3 h = normalize(l + v);
        float nh = dot(n, h);
        float fw = pow(max(1.0 - dot(v, h), 0.0), 5.0);
        float d = nh * nh * (a2 - 1.0) + 1.0;
        float spec = min(a2 / (d * d) * 0.25 / ((nl * (1.0 - k) + k) * gv), 8.0) * nl;
        float a = spec * (0.04 * dielectric * (1.0 - fw) + fw);
        float b = dielectric * nl + spec * metallic * (1.0 - fw);
        if (clearcoat > 0.0) {
          d = nh * nh * (0.0004 - 1.0) + 1.0;
          a += clearcoat * min(0.0004 / (d * d) * 0.25 / ((nl * 0.99 + 0.01) * (nv * 0.99 + 0.01)), 8.0) * nl * (0.04 + 0.96 * fw);
        }
        vec3 e = u_light_col[i] * (i == 0 ? mix(1.0, lit, u_key) : 1.0);
        A += e * a;
        B += e * b;
      }
      vec3 hemi = mix(u_floor, u_zenith, 0.5 + 0.5 * n.z);
      vec3 sharp = sky(2.0 * nv * n - v);
      float fw = pow(1.0 - min(nv, 1.0), 5.0);
      float gloss = (1.0 - roughness) * (1.0 - roughness);
      vec3 blurred = mix(sharp, hemi, roughness);
      A += blurred * (0.04 * dielectric * (1.0 - fw * gloss) + fw * gloss) + sharp * (clearcoat * (0.04 + 0.96 * fw));
      B += dielectric * hemi * u_ambient + blurred * (metallic * (1.0 - fw * gloss));
      shine = A;
      return A + c * (B + u_mat.w);
    }

    float unpack(vec4 c) { return dot(c, vec4(1.0, 1.0 / 255.0, 1.0 / 65025.0, 1.0 / 16581375.0)); }
    // how much of the first light is blocked at a point of the model (0 to 1)
    float occlusion(vec3 p, vec3 n) {
      vec3 q = (u_shadow_m * vec4(p + n * u_shadow_p.z, 1.0)).xyz;
      vec2 xy = q.xy - 0.5;
      vec2 i = floor(xy);
      vec2 f = xy - i;
      float size = u_shadow_p.y;
      if (i.x < 0.0 || i.y < 0.0 || i.x >= size - 1.0 || i.y >= size - 1.0) return 0.0;
      float d = q.z - u_shadow_p.w;
      float a = unpack(texture2D(u_shadow, (i + vec2(0.5, 0.5)) / size)) < d ? 1.0 : 0.0;
      float b = unpack(texture2D(u_shadow, (i + vec2(1.5, 0.5)) / size)) < d ? 1.0 : 0.0;
      float c = unpack(texture2D(u_shadow, (i + vec2(0.5, 1.5)) / size)) < d ? 1.0 : 0.0;
      float e = unpack(texture2D(u_shadow, (i + vec2(1.5, 1.5)) / size)) < d ? 1.0 : 0.0;
      return mix(mix(a, b, f.x), mix(c, e, f.x), f.y);
    }`;
  // u_model puts an object where it is shown: the identity, except while a simulation run is played
  // (setPoses), when it is the part's rigid motion since the start of the run. u_place comes first: where
  // the document has a part whose triangles are in its own coordinates, because several objects share them.
  const VS_SURFACE = `
    attribute vec3 a_pos; attribute vec3 a_nrm;
    uniform mat4 u_mvp; uniform mat4 u_model; uniform mat4 u_place;
    varying vec3 v_nrm; varying vec3 v_world; varying vec3 v_local; varying vec3 v_lnrm;
    void main() {
      // where the document has the part: its pattern stays in it when hands-on mode moves it
      vec4 local = u_place * vec4(a_pos, 1.0);
      v_local = local.xyz;
      v_lnrm = mat3(u_place) * a_nrm;
      vec4 world = u_model * local;
      gl_Position = u_mvp * world;
      v_nrm = mat3(u_model) * v_lnrm;
      v_world = world.xyz;
    }`;
  // u_pass: 0 a solid part; 1 the mirror image for the floor (alpha: how much of it the floor shows, less
  // with the height above it); 2 a see-through part over the picture so far (u_behind).
  const FS_SURFACE = (derivatives) => `
    ${derivatives ? "#extension GL_OES_standard_derivatives : enable" : ""}
    precision highp float;
    uniform float u_opacity; uniform float u_flat;
    uniform vec3 u_tint; uniform float u_tint_amount; uniform vec3 u_inside;
    uniform float u_pass; uniform vec2 u_floor_z; uniform sampler2D u_behind; uniform vec2 u_viewport;
    varying vec3 v_nrm; varying vec3 v_world; varying vec3 v_local; varying vec3 v_lnrm;
    ${CLIP}
    ${LIGHT}
    void main() {
      if (clipped(v_world)) discard;
      vec3 v = u_persp > 0.5 ? normalize(u_eye - v_world) : -u_fwd;
      vec3 n = normalize(v_nrm);
      vec3 ln = normalize(v_lnrm); // the normal where the document has the part (for its pattern)
      ${derivatives ? "if (u_flat > 0.5) { n = normalize(cross(dFdx(v_world), dFdy(v_world))); ln = normalize(cross(dFdx(v_local), dFdy(v_local))); }" : ""}
      if (dot(n, v) < 0.0) n = -n; // two-sided: light the side we see
      // through a cut, the inside of a part that is not a closed solid shows in its own colour
      bool inside = u_clip_on > 0.5 && !gl_FrontFacing;
      vec3 c = toLinear(inside ? u_inside : u_color);
      if (u_pat.x > 0.5 && !inside) {
        float pixel = u_px.x + u_px.y * dot(v_world - u_eye, u_fwd);
        c = mix(c, toLinear(u_color2), u_pat.z * pattern(u_pat.x, v_local - u_origin, ln, u_pat.y, u_pat.w, pixel));
      }
      float lit = u_shadow_p.x > 0.0 ? 1.0 - u_shadow_p.x * occlusion(v_world, n) : 1.0;
      vec3 shine;
      vec3 light = shade(n, v, c, lit, shine);
      vec3 col;
      if (u_pass > 1.5) {
        // its own colour covers what is behind it by its opacity; what it mirrors is added
        vec3 behind = untone(texture2D(u_behind, gl_FragCoord.xy / u_viewport).rgb);
        col = tone(behind * (1.0 - u_opacity) + u_exposure * (u_opacity * (light - shine) + min(shine, vec3(2.0))));
      } else {
        col = tone(u_exposure * light);
      }
      col = mix(col, u_tint, u_tint_amount);
      gl_FragColor = vec4(col, u_pass > 0.5 && u_pass < 1.5 ? exp(-1.5 * max(v_world.z - u_floor_z.x, 0.0) / u_floor_z.y) : 1.0);
    }`;
  // The floor of an environment: its surface with the shadow of everything that blocks the first light
  // (u_mask), what it mirrors (u_reflect: the picture of pass 1), fading into the backdrop.
  const VS_FLOOR = `
    attribute vec3 a_pos;
    uniform mat4 u_mvp;
    varying vec3 v_world;
    void main() { gl_Position = u_mvp * vec4(a_pos, 1.0); v_world = a_pos; }`;
  const FS_FLOOR = `
    precision highp float;
    uniform sampler2D u_mask; uniform sampler2D u_reflect; uniform vec2 u_viewport;
    uniform vec2 u_fade; uniform vec2 u_floor_fx; // shadow strength, reflection
    uniform vec3 u_top; uniform vec3 u_bottom;
    varying vec3 v_world;
    ${LIGHT}
    void main() {
      float dist = length(v_world.xy - u_origin.xy);
      if (dist >= u_fade.y) discard;
      vec3 v = u_persp > 0.5 ? normalize(u_eye - v_world) : -u_fwd;
      vec3 n = vec3(0.0, 0.0, 1.0);
      vec3 c = toLinear(u_color);
      if (u_pat.x > 0.5) {
        float pixel = u_px.x + u_px.y * dot(v_world - u_eye, u_fwd);
        c = mix(c, toLinear(u_color2), u_pat.z * pattern(u_pat.x, vec3(v_world.xy - u_origin.xy, 0.0), n, u_pat.y, u_pat.w, pixel));
      }
      float lit = 1.0;
      if (u_floor_fx.x > 0.0) lit -= u_floor_fx.x * texture2D(u_mask, (u_shadow_m * vec4(v_world, 1.0)).xy / u_shadow_p.y).r;
      vec3 shine;
      vec3 light = shade(n, v, c, lit, shine) * u_exposure;
      vec2 uv = gl_FragCoord.xy / u_viewport;
      if (u_floor_fx.y > 0.0) {
        vec4 m = texture2D(u_reflect, uv);
        light = mix(light, untone(m.rgb), u_floor_fx.y * m.a);
      }
      vec3 backdrop = untone(mix(u_bottom, u_top, uv.y));
      gl_FragColor = vec4(tone(mix(light, backdrop, smoothstep(u_fade.x, u_fade.y, dist))), 1.0);
    }`;
  // the first light's view of the model: the depth of what it reaches, in the four bytes of a pixel
  const VS_DEPTH = `
    attribute vec3 a_pos;
    uniform mat4 u_shadow_m; uniform vec4 u_shadow_p; uniform mat4 u_model; uniform mat4 u_place;
    varying vec3 v_world; varying float v_depth;
    void main() {
      vec4 world = u_model * (u_place * vec4(a_pos, 1.0));
      vec4 q = u_shadow_m * world;
      gl_Position = vec4(q.xy / u_shadow_p.y * 2.0 - 1.0, q.z * 2.0 - 1.0, 1.0);
      v_depth = q.z;
      v_world = world.xyz;
    }`;
  const FS_DEPTH = `
    precision highp float;
    varying vec3 v_world; varying float v_depth;
    ${CLIP}
    void main() {
      if (clipped(v_world)) discard;
      vec4 e = fract(clamp(v_depth, 0.0, 0.999) * vec4(1.0, 255.0, 65025.0, 16581375.0));
      gl_FragColor = e - e.yzww * vec4(1.0 / 255.0, 1.0 / 255.0, 1.0 / 255.0, 0.0);
    }`;
  // the floor's shadow: where the light is blocked at all (at half the size), then blurred
  const VS_QUAD = `
    attribute vec2 a_xy; varying vec2 v_uv;
    void main() { gl_Position = vec4(a_xy, 0.0, 1.0); v_uv = a_xy * 0.5 + 0.5; }`;
  const FS_COVER = `
    precision highp float;
    uniform sampler2D u_tex; uniform float u_texel; varying vec2 v_uv;
    float hit(vec2 o) { return dot(texture2D(u_tex, v_uv + o * u_texel), vec4(1.0, 1.0 / 255.0, 1.0 / 65025.0, 1.0 / 16581375.0)) < 0.9995 ? 1.0 : 0.0; }
    void main() {
      gl_FragColor = vec4(max(max(hit(vec2(-0.5, -0.5)), hit(vec2(0.5, -0.5))), max(hit(vec2(-0.5, 0.5)), hit(vec2(0.5, 0.5)))));
    }`;
  const FS_BLUR = `
    precision highp float;
    uniform sampler2D u_tex; uniform vec2 u_step; uniform float u_radius; varying vec2 v_uv;
    void main() {
      float sum = 0.0;
      for (int i = -20; i <= 20; i++) {
        float k = float(i);
        if (abs(k) <= u_radius) sum += texture2D(u_tex, v_uv + u_step * k).r;
      }
      gl_FragColor = vec4(sum / (2.0 * u_radius + 1.0));
    }`;
  // A result of analyze_stress (von Mises stress, displacement or a mode shape) on the part: a value per
  // vertex, coloured in the same bands as the tool's plot (u_bands, low to high between u_lo and u_hi).
  const VS_RESULT = `
    attribute vec3 a_pos; attribute vec3 a_nrm; attribute float a_val;
    uniform mat4 u_mvp; uniform mat4 u_view; uniform mat4 u_model;
    varying vec3 v_nrm; varying vec3 v_vpos; varying vec3 v_world; varying float v_val;
    void main() {
      vec4 world = u_model * vec4(a_pos, 1.0);
      gl_Position = u_mvp * world;
      v_nrm = mat3(u_view) * (mat3(u_model) * a_nrm);
      v_vpos = (u_view * world).xyz;
      v_world = world.xyz;
      v_val = a_val;
    }`;
  const FS_RESULT = `
    precision highp float;
    uniform vec3 u_bands[12]; uniform float u_lo; uniform float u_hi; uniform float u_persp;
    varying vec3 v_nrm; varying vec3 v_vpos; varying vec3 v_world; varying float v_val;
    ${CLIP}
    void main() {
      if (clipped(v_world)) discard;
      float t = u_hi > u_lo ? (v_val - u_lo) / (u_hi - u_lo) : 0.0;
      float k = clamp(floor(t * 12.0), 0.0, 11.0);
      vec3 c = u_bands[0];
      for (int i = 1; i < 12; i++) { if (float(i) <= k) c = u_bands[i]; }
      vec3 n = normalize(v_nrm);
      vec3 eye = u_persp > 0.5 ? normalize(-v_vpos) : vec3(0.0, 0.0, 1.0);
      if (dot(n, eye) < 0.0) n = -n;
      float diffuse = max(dot(n, normalize(vec3(-0.28, 0.42, 1.0))), 0.0);
      gl_FragColor = vec4(c * (0.6 + 0.4 * diffuse), 1.0);
    }`;
  const VS_LINE = `
    attribute vec3 a_pos;
    uniform mat4 u_mvp; uniform mat4 u_model; uniform mat4 u_place; uniform vec2 u_offset;
    varying vec3 v_world;
    void main() {
      vec4 world = u_model * (u_place * vec4(a_pos, 1.0));
      gl_Position = u_mvp * world;
      gl_Position.xy += u_offset * gl_Position.w;
      v_world = world.xyz;
    }`;
  const FS_COLOR = `
    precision highp float;
    uniform vec3 u_color; uniform float u_opacity;
    varying vec3 v_world;
    ${CLIP}
    void main() {
      if (clipped(v_world)) discard;
      gl_FragColor = vec4(u_color, u_opacity);
    }`;
  // a_id counts a part's faces or edges from 0 (the part's buffers serve every copy of it); u_base is the
  // first one's id in the pick table
  const VS_ID = `
    attribute vec3 a_pos; attribute vec4 a_id;
    uniform mat4 u_mvp; uniform mat4 u_model; uniform mat4 u_place; uniform float u_base;
    varying vec4 v_id; varying vec3 v_world;
    void main() {
      vec4 world = u_model * (u_place * vec4(a_pos, 1.0));
      gl_Position = u_mvp * world;
      float id = floor(dot(a_id.xyz, vec3(255.0, 65280.0, 16711680.0)) + 0.5) + u_base;
      v_id = vec4(mod(id, 256.0), mod(floor(id / 256.0), 256.0), floor(id / 65536.0), 255.0) / 255.0;
      v_world = world.xyz;
    }`;
  const FS_ID = `
    precision highp float;
    varying vec4 v_id; varying vec3 v_world;
    ${CLIP}
    void main() {
      if (clipped(v_world)) discard;
      gl_FragColor = v_id;
    }`;
  // the cut face of a capped solid: the part's colour, darker, with section hatching
  const VS_CAP = `
    attribute vec3 a_pos;
    uniform mat4 u_mvp;
    void main() { gl_Position = u_mvp * vec4(a_pos, 1.0); }`;
  const FS_CAP = `
    precision mediump float;
    uniform vec3 u_color; uniform float u_hatch;
    void main() {
      float s = mod(gl_FragCoord.x + gl_FragCoord.y, u_hatch);
      vec3 c = u_color * 0.78;
      gl_FragColor = vec4(s < u_hatch * 0.18 ? c * 0.6 : c, 1.0);
    }`;
  // the grid: lines with their own colour, fading out towards the edge of the grid
  const VS_GRID = `
    attribute vec3 a_pos; attribute vec4 a_rgba;
    uniform mat4 u_mvp;
    varying vec4 v_rgba; varying vec3 v_world;
    void main() { gl_Position = u_mvp * vec4(a_pos, 1.0); v_rgba = a_rgba; v_world = a_pos; }`;
  const FS_GRID = `
    precision highp float;
    uniform vec3 u_center; uniform float u_radius; uniform float u_fade;
    varying vec4 v_rgba; varying vec3 v_world;
    void main() {
      float d = length(v_world.xy - u_center.xy);
      float a = v_rgba.a * u_fade * (1.0 - smoothstep(u_radius * 0.55, u_radius, d));
      gl_FragColor = vec4(v_rgba.rgb, a);
    }`;
  const VS_BACKGROUND = `
    attribute vec2 a_xy; varying float v_t;
    void main() { gl_Position = vec4(a_xy, 0.0, 1.0); v_t = a_xy.y * 0.5 + 0.5; }`;
  const FS_BACKGROUND = `
    precision mediump float;
    uniform vec3 u_top; uniform vec3 u_bottom; varying float v_t;
    void main() { gl_FragColor = vec4(mix(u_bottom, u_top, v_t), 1.0); }`;

  const ATTR = { a_pos: 0, a_nrm: 1, a_id: 2, a_xy: 0, a_rgba: 1, a_val: 2 };

  // ------------------------------------------------------------------ the parts shown
  /** The triangles and edges of a part, decoded from a /mesh payload. Objects that show the same part (the
   *  screws of an assembly) share one, and its buffers (``gl``, see Viewer.upload). Coordinates are the
   *  part's own. */
  class Geometry {
    constructor(src) {
      this.positions = decode(src.positions, Float32Array);
      this.indices = decode(src.indices, Uint32Array);
      this.faceTris = decode(src.face_tris, Uint32Array);
      this.faceVerts = decode(src.face_verts, Uint32Array);
      this.edgePositions = decode(src.edge_positions, Float32Array);
      this.edgeVerts = decode(src.edge_verts, Uint32Array);
      this.gl = null;
    }
  }

  /** An object in the view: a geometry where the document has it. Everything it hands out is in the
   *  model's coordinates. */
  class Shown {
    constructor(src, geometry) {
      Object.assign(this, {
        name: src.name, label: src.label, type: src.type, kind: src.kind, key: src.key,
        color: src.color, opacity: src.opacity, faces: src.faces, edges: src.edges,
        closed: !!src.closed, edgeInfo: [], surface: Object.assign({}, SURFACE, src.surface || {}),
      });
      const m = src.matrix; // the rows of a rotation, each with its shift -> column-major 4x4
      this.place = m ? new Float32Array([m[0], m[4], m[8], 0, m[1], m[5], m[9], 0, m[2], m[6], m[10], 0, m[3], m[7], m[11], 1]) : null;
      this.geometry = geometry;
      this.indices = geometry.indices;
      this.faceTris = geometry.faceTris;
      this.faceVerts = geometry.faceVerts;
      this.edgeVerts = geometry.edgeVerts;
      this.triCount = geometry.indices.length / 3;
    }

    // worked out when something asks: most objects are only drawn
    get positions() {
      if (!this.placed) this.placed = this.place ? moved(this.geometry.positions, this.place) : this.geometry.positions;
      return this.placed;
    }

    get edgePositions() {
      if (!this.placedEdges) this.placedEdges = this.place ? moved(this.geometry.edgePositions, this.place) : this.geometry.edgePositions;
      return this.placedEdges;
    }
  }

  function moved(pts, m) {
    const out = new Float32Array(pts.length);
    eachMoved(pts, 0, pts.length / 3, m, (p, i, v) => { out[v * 3] = p[0]; out[v * 3 + 1] = p[1]; out[v * 3 + 2] = p[2]; });
    return out;
  }

  /** Call fn(array, i, v) for the points v = from..to of ``pts``, moved by ``m`` (null: as they are). */
  function eachMoved(pts, from, to, m, fn) {
    if (!m) { for (let v = from; v < to; v++) fn(pts, v * 3, v); return; }
    const p = [0, 0, 0];
    for (let v = from; v < to; v++) {
      const x = pts[v * 3]; const y = pts[v * 3 + 1]; const z = pts[v * 3 + 2];
      p[0] = m[0] * x + m[4] * y + m[8] * z + m[12];
      p[1] = m[1] * x + m[5] * y + m[9] * z + m[13];
      p[2] = m[2] * x + m[6] * y + m[10] * z + m[14];
      fn(p, 0, v);
    }
  }

  // ------------------------------------------------------------------ the viewer
  class Viewer {
    constructor(container, options = {}) {
      this.container = container;
      this.options = options;
      container.copilotViewer = this; // for tests and the browser console
      this.objects = [];
      this.geometries = new Map(); // key -> Geometry: those of the model as it is shown
      this.hidden = new Set();
      this.showEdges = true;
      // object name -> {label, elements: Set, points: Map(face -> [x, y, z] clicked)}; no elements: the whole object
      this.selected = new Map();
      this.picks = []; // [object name, element or null] in the order they were picked (see current())
      this.hover = 0;
      this.hoverName = null; // an object highlighted from outside the view (the design tree)
      this.marks = new Map(); // object name -> Set of faces / edges shown in COLORS.marked (none: the whole object)
      this.result = null; // an analysis result coloured on its part (setResults)
      this.poses = null; // object name -> 4 x 4 matrix it is shown moved by (setPoses); none: where the document has it
      this.modelBounds = null; // the model's box as loaded; ``bounds`` also takes in where the parts are moved to
      this.poseBox = null;
      this.resultOn = true; // false: the user turned the colours off
      this.flash = new Map(); // object name -> start time
      this.camera = null;
      this.anim = null;
      this.pickDirty = true;
      this.frame = 0;
      this.data = null;
      this.env = PLAIN; // the scene's environment (lights, backdrop, floor): load()
      this.shadow = { on: false, key: "" }; // the first light's depth map and the floor's shadow: updateShadow()
      // the view's tools (see setProjection, setGrid, setSection, setMeasure)
      this.projection = "orthographic";
      this.gridOn = true;
      this.grid = null; // what the grid shows: {minor, major, center, radius}
      this.section = { on: false, mode: "x", normal: [1, 0, 0], offset: 0, flip: false, base: 0, face: null };
      this.measure = { on: false, picks: [], result: null, hover: null, seq: 0, pending: false, error: "" };
      // hands-on mode (handson.js; see setFloor, setInteraction)
      this.floor = null; // the height (mm) of the floor that is drawn, with the parts' shadows on it
      this.interaction = null; // what takes the pointer over the parts
      // building by hand (preview.js, build.js)
      this.preview = null; // what a command would do, drawn over the model (setPreview)
      this.onPick = null; // (object, element, point) -> true when it has used the click itself
      this.onOverlay = null; // (matrices or null): drawing over the view
      this.hoverSet = null; // objects highlighted together (the parts of one body)

      this.canvas = document.createElement("canvas");
      this.canvas.className = "viewer-canvas";
      this.canvas.tabIndex = 0;
      this.canvas.setAttribute("aria-label",
        "3D view of the model. Drag to orbit, right-drag to pan, scroll to zoom, click to select faces and edges "
        + "and see their properties. Keys: 0 to 6 standard views, F fit, M measure, G grid, P perspective, "
        + "H hands-on (pick the parts up and move them).");
      this.message = document.createElement("div");
      this.message.className = "viewer-message";
      this.message.hidden = true;
      this.label = document.createElement("div");
      this.label.className = "viewer-label";
      this.label.hidden = true;
      this.note = document.createElement("div");
      this.note.className = "viewer-note";
      this.note.hidden = true;
      this.overlay = svg("svg", { class: "viewer-overlay", "aria-hidden": "true" });
      this.hud = el("div", { class: "viewer-hud" });
      this.hud.append(this.note);
      container.append(this.canvas, this.overlay, this.message, this.label, this.hud);
      this.buildCube();
      this.buildTriad();
      this.buildSectionPanel();
      this.buildMeasurePanel();
      this.buildResultPanel();

      this.dark = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
      if (this.dark && this.dark.addEventListener) this.dark.addEventListener("change", () => this.render());

      this.initGL();
      this.wireInput();
      this.resizeObserver = new ResizeObserver(() => this.resize());
      this.resizeObserver.observe(container);
      this.resize();
    }

    // -------------------------------------------------------------- WebGL setup
    initGL() {
      const gl = this.canvas.getContext("webgl", { antialias: true, alpha: false, premultipliedAlpha: false, stencil: true })
        || this.canvas.getContext("experimental-webgl", { antialias: true, alpha: false, stencil: true });
      this.gl = gl;
      if (!gl) {
        this.showMessage(NO_WEBGL);
        return;
      }
      this.uint32 = !!gl.getExtension("OES_element_index_uint");
      this.derivatives = !!gl.getExtension("OES_standard_derivatives");
      this.stencil = (gl.getContextAttributes() || {}).stencil && gl.getParameter(gl.STENCIL_BITS) > 0;
      this.programs = {
        surface: this.program(VS_SURFACE, FS_SURFACE(this.derivatives)),
        line: this.program(VS_LINE, FS_COLOR),
        id: this.program(VS_ID, FS_ID),
        background: this.program(VS_BACKGROUND, FS_BACKGROUND),
        cap: this.program(VS_CAP, FS_CAP),
        grid: this.program(VS_GRID, FS_GRID),
        result: this.program(VS_RESULT, FS_RESULT),
        floor: this.program(VS_FLOOR, FS_FLOOR),
        depth: this.program(VS_DEPTH, FS_DEPTH),
        cover: this.program(VS_QUAD, FS_COVER),
        blur: this.program(VS_QUAD, FS_BLUR),
      };
      this.quad = this.buffer(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]));
      this.dynamic = { grid: gl.createBuffer(), cap: gl.createBuffer(), plane: gl.createBuffer(), floor: gl.createBuffer() };
      this.pick = null;
      // textures: the noise of the patterns, an empty one where a pass has nothing to read, and (made when
      // an environment needs them) the shadow map, the floor's shadow, the mirror image and the picture so far
      this.textures = null; // (those of a lost context)
      this.textures = { noise: this.texture(256, 256, gl.LUMINANCE_ALPHA, gl.LINEAR, gl.REPEAT, noisePixels()),
        blank: this.texture(1, 1, gl.RGBA, gl.NEAREST, gl.CLAMP_TO_EDGE, new Uint8Array(4)) };
      this.targets = {};
      this.shadow = { on: false, key: "" };
      if (!this.listeningForLoss) {
        this.listeningForLoss = true;
        this.canvas.addEventListener("webglcontextlost", (e) => {
          e.preventDefault();
          this.lost = true;
          for (const g of this.geometries.values()) g.gl = null; // its buffers went with the context
        });
        this.canvas.addEventListener("webglcontextrestored", () => {
          this.lost = false;
          this.initGL();
          if (this.data) this.load(this.data, { keepCamera: true });
          if (this.result) this.setResults(this.result.src);
        });
      }
    }

    program(vs, fs) {
      const gl = this.gl;
      const compile = (type, src) => {
        const s = gl.createShader(type);
        gl.shaderSource(s, src);
        gl.compileShader(s);
        if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
        return s;
      };
      const p = gl.createProgram();
      gl.attachShader(p, compile(gl.VERTEX_SHADER, vs));
      gl.attachShader(p, compile(gl.FRAGMENT_SHADER, fs));
      for (const [name, loc] of Object.entries(ATTR)) gl.bindAttribLocation(p, loc, name);
      gl.linkProgram(p);
      if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
      const uniforms = {};
      const n = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS);
      for (let i = 0; i < n; i++) {
        const info = gl.getActiveUniform(p, i);
        uniforms[info.name.replace("[0]", "")] = gl.getUniformLocation(p, info.name); // an array by its own name
      }
      if (uniforms.u_model) { // the identity unless an object is drawn moved (see setModel)
        gl.useProgram(p);
        gl.uniformMatrix4fv(uniforms.u_model, false, IDENTITY);
        if (uniforms.u_place) gl.uniformMatrix4fv(uniforms.u_place, false, IDENTITY);
      }
      return { p, u: uniforms };
    }

    buffer(target, data) {
      const gl = this.gl;
      const b = gl.createBuffer();
      gl.bindBuffer(target, b);
      gl.bufferData(target, data, gl.STATIC_DRAW);
      return b;
    }

    texture(w, h, format, filter, wrap, pixels = null) {
      const gl = this.gl;
      const t = gl.createTexture();
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, t);
      gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
      gl.texImage2D(gl.TEXTURE_2D, 0, format, w, h, 0, format, gl.UNSIGNED_BYTE, pixels);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, filter);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, filter);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, wrap);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, wrap);
      if (this.textures && this.textures.noise) gl.bindTexture(gl.TEXTURE_2D, this.textures.noise); // unit 0 is the noise's
      return t;
    }

    /** A texture to draw into (with a depth buffer when ``depth``), made again when its size changes. */
    target(name, w, h, filter, depth) {
      const gl = this.gl;
      const old = this.targets[name];
      if (old && old.w === w && old.h === h) return old;
      if (old) {
        gl.deleteFramebuffer(old.fb);
        gl.deleteTexture(old.tex);
        if (old.depth) gl.deleteRenderbuffer(old.depth);
      }
      const t = { w, h, tex: this.texture(w, h, gl.RGBA, filter, gl.CLAMP_TO_EDGE), fb: gl.createFramebuffer(), depth: null };
      gl.bindFramebuffer(gl.FRAMEBUFFER, t.fb);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, t.tex, 0);
      if (depth) {
        t.depth = gl.createRenderbuffer();
        gl.bindRenderbuffer(gl.RENDERBUFFER, t.depth);
        gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_COMPONENT16, w, h);
        gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, t.depth);
      }
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      this.targets[name] = t;
      return t;
    }

    // -------------------------------------------------------------- scene
    /** Show a /mesh payload. Keeps the camera unless this is the first model (or keepCamera is false). */
    load(data, opts = {}) {
      const gl = this.gl;
      const previous = new Map(this.objects.map((o) => [o.name, o.key]));
      const firstModel = !this.objects.length;
      if (this.preview) this.setPreview(null); // the model is the news now
      // The payload leaves out the geometries this page has (see refreshMesh in app.js).
      const geometries = new Map();
      for (const { geometry: key } of data.objects || []) {
        if (geometries.has(key)) continue;
        const src = (data.geometries || {})[key];
        const g = this.geometries.get(key) || (src && new Geometry(src));
        if (!g) throw new Error("a part's triangles are missing");
        geometries.set(key, g);
      }
      this.disposeObjects(geometries);
      this.data = Object.assign({}, data, { geometries: {} }); // (decoded: they are in this.geometries)
      if (!gl) { this.showMessage(NO_WEBGL); return; }  // not "Loading…" for ever
      if (this.lost) return;
      if (!this.uint32 && (data.objects || []).some((o) => o.triangles * 3 > 65535)) {
        this.showMessage("This browser's WebGL cannot draw models this large.");
        return;
      }
      for (const src of data.objects || []) {
        const g = this.geometries.get(src.geometry);
        const o = this.drawable(src, g);
        // picking ids: one per face (or one for a whole mesh) and one per edge
        o.faceBase = this.pickTable.length;
        if (o.kind === "mesh" || !o.faceTris.length) this.pickTable.push({ obj: o, kind: "object", index: -1 });
        else for (let f = 0; f < o.faces; f++) this.pickTable.push({ obj: o, kind: "face", index: f });
        o.edgeBase = this.pickTable.length;
        for (let e = 0; e < o.edges; e++) this.pickTable.push({ obj: o, kind: "edge", index: e });
        this.objects.push(o);
      }
      const b = data.bounds;
      this.modelBounds = b ? { min: [b[0], b[1], b[2]], max: [b[3], b[4], b[5]] } : null;
      // Poses stay: a played run goes on over the new model (simulation.js looks at it again), and
      // hands-on mode starts over below (modelChanged), which clears its own.
      this.updateBounds();
      this.hoverSet = null;
      const before = this.env;
      this.env = data.environment || PLAIN;
      this.shadow.key = "";
      if (this.env.id !== before.id || this.env.name !== before.name) this.toolsChanged();

      // Picked faces and edges of objects that changed (or vanished) are dropped, and so are whole
      // objects that were shown and are gone. Whole objects that are not shown (a sketch or a feature
      // picked in the design tree) stay; the page drops them when they leave the document.
      const byName = new Map(this.objects.map((o) => [o.name, o]));
      let selectionChanged = false;
      for (const [name, s] of [...this.selected]) {
        const o = byName.get(name);
        const keep = s.elements.size ? o && previous.get(name) === o.key : o || !previous.has(name);
        if (!keep) { this.selected.delete(name); selectionChanged = true; }
      }
      for (const name of [...this.hidden]) if (!byName.has(name)) this.hidden.delete(name);
      if (opts.highlightChanges && previous.size) {
        const now = performance.now();
        for (const o of this.objects) if (previous.get(o.name) !== o.key) this.flash.set(o.name, now);
      }
      this.hover = 0;
      this.label.hidden = true;
      if (!this.objects.length) {
        this.showMessage(data.skipped && data.skipped.length
          ? `Nothing could be shown: ${data.skipped.map((s) => `${s.label} (${s.reason})`).join("; ")}`
          : "No model yet. Upload a CAD file or ask the copilot to build something.");
      } else {
        this.hideMessage();
      }
      const notes = [];
      if (data.coarsened) notes.push("Simplified: the model is shown with a coarser tessellation.");
      if (this.objects.length && data.skipped && data.skipped.length) {
        notes.push(`Not shown: ${data.skipped.map((s) => s.label).join(", ")}`);
      }
      this.note.textContent = notes.join(" ");
      this.note.title = (data.skipped || []).map((s) => `${s.label}: ${s.reason}`).join("\n");
      this.note.hidden = !notes.length;

      if (!this.camera || firstModel || opts.keepCamera === false) {
        this.camera = this.fitted(VIEWS.iso[0], VIEWS.iso[1]);
        this.fitPending = this.canvas.clientWidth < 16 || this.canvas.clientHeight < 16; // hidden: fit when shown
      }
      // a measurement of something that changed is stale
      if (this.measure.picks.some((p) => !byName.has(p.object) || previous.get(p.object) !== byName.get(p.object).key)) {
        this.clearMeasure();
      }
      if (this.section.on) this.updateSectionPanel();
      this.pickDirty = true;
      if (selectionChanged) this.emitSelection();
      if (this.interaction) this.interaction.modelChanged();
      this.render();
    }

    /** The triangles of a /mesh payload (``geometries``), and an object of it that shows them, ready to draw. */
    geometry(src) { return new Geometry(src); }

    drawable(src, g) {
      const gl = this.gl;
      const o = new Shown(src, g);
      if (!g.gl) this.upload(g, o);
      o.gl = g.gl;
      o.edgeSegs = g.edgeSegs;
      o.indexType = this.uint32 ? gl.UNSIGNED_INT : gl.UNSIGNED_SHORT;
      o.indexSize = this.uint32 ? 4 : 2;
      return o;
    }

    /** Put a geometry into buffers; ``o`` is an object that shows it. */
    upload(g, o) {
      const gl = this.gl;
      const { positions: pos, indices: idx, edgePositions: edgePos, edgeVerts } = g;
      const ids = new Uint8Array((pos.length / 3) * 4);
      if (o.kind !== "mesh" && g.faceTris.length) {
        for (let f = 0; f < o.faces; f++) fillId(ids, g.faceVerts[f], g.faceVerts[f + 1], f);
      }
      // edges: polylines -> line segments
      let segments = 0;
      for (let e = 0; e < o.edges; e++) segments += Math.max(0, edgeVerts[e + 1] - edgeVerts[e] - 1);
      const lineIdx = new Uint32Array(segments * 2);
      g.edgeSegs = new Uint32Array(o.edges + 1);
      const edgeIds = new Uint8Array((edgePos.length / 3) * 4);
      let s = 0;
      for (let e = 0; e < o.edges; e++) {
        g.edgeSegs[e] = s;
        for (let i = edgeVerts[e]; i + 1 < edgeVerts[e + 1]; i++) { lineIdx[s * 2] = i; lineIdx[s * 2 + 1] = i + 1; s++; }
        fillId(edgeIds, edgeVerts[e], edgeVerts[e + 1], e);
      }
      g.edgeSegs[o.edges] = s;
      g.gl = {
        pos: this.buffer(gl.ARRAY_BUFFER, pos),
        nrm: this.buffer(gl.ARRAY_BUFFER, vertexNormals(pos, idx)),
        id: this.buffer(gl.ARRAY_BUFFER, ids),
        idx: this.buffer(gl.ELEMENT_ARRAY_BUFFER, this.uint32 ? idx : Uint16Array.from(idx)),
        epos: edgePos.length ? this.buffer(gl.ARRAY_BUFFER, edgePos) : null,
        eid: edgePos.length ? this.buffer(gl.ARRAY_BUFFER, edgeIds) : null,
        eidx: lineIdx.length ? this.buffer(gl.ELEMENT_ARRAY_BUFFER, this.uint32 ? lineIdx : Uint16Array.from(lineIdx)) : null,
      };
    }

    clear() {
      if (this.interaction) this.interaction.modelGone();
      if (this.preview) this.setPreview(null);
      this.disposeObjects();
      this.data = null;
      this.env = PLAIN;
      this.camera = null;
      this.selected.clear();
      this.picks = [];
      this.hidden.clear();
      this.flash.clear();
      this.marks.clear();
      this.setResults(null);
      this.hoverName = null;
      this.note.hidden = true;
      this.label.hidden = true;
      this.poses = null;
      this.poseBox = null;
      this.modelBounds = null;
      this.bounds = null;
      this.clearMeasure();
      this.render();
    }

    // -------------------------------------------------------------- poses: parts shown moved
    /** Show objects moved without changing the model: ``poses`` is a Map from object names to 4 x 4
     *  matrices (column-major rigid motions from where the model has the object); null or an empty one
     *  shows everything where the document has it. ``box`` ({min, max}, or null) holds the moved objects
     *  (all of a played run, or where hands-on mode has them now): the view's depth range and the section
     *  plane take it in next to the model's own box; leave it out to keep the last one. What is selected
     *  or hidden stays; faces and edges are picked where they are shown. While measuring, the model is
     *  shown where the document has it (measurements are of the model). The caller draws (render). */
    setPoses(poses, box) {
      this.poses = poses && poses.size ? poses : null;
      if (box !== undefined || !this.poses) this.poseBox = (this.poses && box) || null;
      this.updateBounds();
      this.pickDirty = true;
    }

    /** The matrix ``o`` is shown moved by, or null where the model has it. */
    pose(o) {
      return this.poses && !this.measure.on ? this.poses.get(o.name) || null : null;
    }

    /** Where a point of ``o`` (model coordinates) is shown. */
    shown(o, p) {
      const m = this.pose(o);
      if (!m) return p;
      return [m[0] * p[0] + m[4] * p[1] + m[8] * p[2] + m[12], m[1] * p[0] + m[5] * p[1] + m[9] * p[2] + m[13],
        m[2] * p[0] + m[6] * p[1] + m[10] * p[2] + m[14]];
    }

    /** How far the shown geometry of an object reaches from a point (mm): 0 for an object not shown. */
    reachOf(name, point) {
      const o = this.objects.find((x) => x.name === name);
      let far = 0;
      if (!o) return 0;
      for (const pts of [o.positions, o.edgePositions]) {
        for (let i = 0; i + 2 < pts.length; i += 3) {
          const d = (pts[i] - point[0]) ** 2 + (pts[i + 1] - point[1]) ** 2 + (pts[i + 2] - point[2]) ** 2;
          if (d > far) far = d;
        }
      }
      return Math.sqrt(far);
    }

    updateBounds() {
      const boxes = [this.modelBounds, this.poseBox, this.preview && this.preview.box].filter(Boolean);
      this.bounds = boxes.length ? boxes.reduce((b, e) => ({
        min: b.min.map((x, k) => Math.min(x, e.min[k])), max: b.max.map((x, k) => Math.max(x, e.max[k])) })) : null;
    }

    /** Take every object out of the view, and the geometries that are not in ``keep``. */
    disposeObjects(keep = new Map()) {
      const gl = this.gl;
      for (const [key, g] of this.geometries) {
        if (gl && !this.lost && !keep.has(key)) for (const b of Object.values(g.gl || {})) if (b) gl.deleteBuffer(b);
      }
      this.geometries = keep;
      this.objects = [];
      this.pickTable = [null];
    }

    showMessage(text, loading = false) {
      this.message.textContent = text;
      this.message.classList.toggle("loading", loading);
      this.message.hidden = false;
    }

    hideMessage() { this.message.hidden = true; }

    /** Shown objects, for the object list: [{name, label, color, visible}]. */
    list() {
      return this.objects.map((o) => ({ name: o.name, label: o.label, color: o.color, visible: !this.hidden.has(o.name),
        type: o.type, kind: o.kind }));
    }

    setVisible(name, visible) {
      if (visible) this.hidden.delete(name); else this.hidden.add(name);
      this.pickDirty = true;
      this.render();
    }

    setEdges(on) {
      this.showEdges = !!on;
      this.pickDirty = true;
      this.render();
    }

    // -------------------------------------------------------------- camera
    /** A camera looking along a direction with the visible objects fitted into the view.
     *  ``points(fn)`` calls fn(array, i) for each point to fit instead (see fitSelection). */
    fitted(direction, up, aspect, points) {
      const cam = { direction: norm(direction), up: norm(up), center: [0, 0, 0], height: 100 };
      const [r, u] = basis(cam);
      let x0 = Infinity; let x1 = -Infinity; let y0 = Infinity; let y1 = -Infinity;
      const each = points || ((fn) => {
        for (const o of this.objects) {
          if (this.hidden.has(o.name)) continue;
          const pose = this.pose(o);
          const m = pose && o.place ? multiply(pose, o.place) : pose || o.place;
          for (const pts of [o.geometry.positions, o.geometry.edgePositions]) eachMoved(pts, 0, pts.length / 3, m, fn);
        }
      });
      each((pts, i) => {
        const x = pts[i] * r[0] + pts[i + 1] * r[1] + pts[i + 2] * r[2];
        const y = pts[i] * u[0] + pts[i + 1] * u[1] + pts[i + 2] * u[2];
        if (x < x0) x0 = x; if (x > x1) x1 = x;
        if (y < y0) y0 = y; if (y > y1) y1 = y;
      });
      if (x0 > x1) return points ? null : cam;
      const a = aspect || this.aspect();
      cam.center = add(scale(r, (x0 + x1) / 2), scale(u, (y0 + y1) / 2));
      if (this.bounds) { // keep the centre's depth inside the model
        const mid = scale(add(this.bounds.min, this.bounds.max), 0.5);
        const f = norm(scale(cam.direction, -1));
        cam.center = add(cam.center, scale(f, dot(mid, f) - dot(cam.center, f)));
      }
      // a single edge or a small face still shows some of what is around it
      const floor = points && this.bounds ? len(sub(this.bounds.max, this.bounds.min)) * 0.08 : 1e-3;
      cam.height = Math.max(y1 - y0, (x1 - x0) / a, floor) * 1.12;
      if (this.projection === "perspective") {
        // nearer points look bigger: widen the view until they fit too (a few rounds settle it)
        const toward = cam.direction;
        for (let round = 0; round < 4; round++) {
          const d = cam.height / 2 / Math.tan(FOV / 2);
          let need = 0;
          each((pts, i) => {
            const rel = [pts[i] - cam.center[0], pts[i + 1] - cam.center[1], pts[i + 2] - cam.center[2]];
            const s = d / Math.max(d - dot(rel, toward), d * 0.05);
            need = Math.max(need, Math.abs(dot(rel, u)) * s * 2, (Math.abs(dot(rel, r)) * s * 2) / a);
          });
          cam.height = Math.max(need * 1.12, floor);
        }
      }
      return cam;
    }

    /** Call fn(array, i) for the points from..to of ``pts`` (3 numbers each) of ``o``, where they are shown. */
    eachShown(o, pts, from, to, fn) {
      eachMoved(pts, from, to, this.pose(o), fn);
    }

    /** Zoom to the selected objects, faces and edges that are shown (or to ``items``, a Map like
     *  ``selected``, seen from ``direction``). False when none of them is. */
    fitSelection(items, direction) {
      if (!this.camera) return false;
      const byName = new Map(this.objects.map((o) => [o.name, o]));
      const parts = [];
      for (const [name, s] of items || this.selected) {
        const o = byName.get(name);
        if (!o || this.hidden.has(name)) continue;
        if (!s.elements.size) { parts.push([o, o.positions, 0, o.positions.length / 3], [o, o.edgePositions, 0, o.edgePositions.length / 3]); continue; }
        for (const el of s.elements) {
          const n = Number(el.replace(/^\D+/, "")) - 1;
          if (el.startsWith("Face") && n < o.faces) {
            for (let t = o.faceTris[n] * 3; t < o.faceTris[n + 1] * 3; t++) parts.push([o, o.positions, o.indices[t], o.indices[t] + 1]);
          } else if (el.startsWith("Edge") && n < o.edges) {
            parts.push([o, o.edgePositions, o.edgeVerts[n], o.edgeVerts[n + 1]]);
          }
        }
      }
      const cam = this.fitted(direction || this.camera.direction, basis(this.camera)[1], null, (fn) => {
        for (const [o, pts, from, to] of parts) this.eachShown(o, pts, from, to, fn);
      });
      if (!cam) return false;
      this.animateTo(cam);
      return true;
    }

    aspect() { return this.canvas.width && this.canvas.height ? this.canvas.width / this.canvas.height : 1; }

    /** The camera as sent with chat messages (tools/view_tools.py uses it for the "current" view). */
    cameraState() {
      if (!this.camera) return null;
      const c = this.camera;
      return { direction: [...c.direction], up: basis(c)[1], center: [...c.center], height: c.height };
    }

    setView(name, fit = true) {
      if (!this.camera) return;
      if (name === "fit" || !VIEWS[name]) {
        this.animateTo(this.fitted(this.camera.direction, basis(this.camera)[1]));
        return;
      }
      const [direction, up] = VIEWS[name];
      const target = fit ? this.fitted(direction, up)
        : { direction: norm(direction), up, center: this.camera.center, height: this.camera.height };
      this.animateTo(target);
    }

    fit() { this.setView("fit"); }

    animateTo(target) {
      const from = { ...this.camera, up: basis(this.camera)[1] };
      if (dot(from.direction, target.direction) < -0.98) { // opposite: no sensible path, jump
        this.camera = target;
        this.pickDirty = true;
        this.render();
        return;
      }
      this.anim = { from, to: target, start: performance.now(), duration: 280 };
      this.render();
    }

    stepAnimation(now) {
      const a = this.anim;
      let t = Math.min(1, (now - a.start) / a.duration);
      t = t * t * (3 - 2 * t);
      const direction = norm(lerp(a.from.direction, a.to.direction, t));
      let up = lerp(a.from.up, a.to.up, t);
      up = sub(up, scale(direction, dot(up, direction)));
      this.camera = {
        direction,
        up: len(up) > 1e-6 ? norm(up) : a.to.up,
        center: lerp(a.from.center, a.to.center, t),
        height: a.from.height + (a.to.height - a.from.height) * t,
      };
      this.pickDirty = true;
      if (t >= 1) { this.camera = a.to; this.anim = null; }
    }

    matrices() {
      const c = this.camera;
      const [r, u, f] = basis(c);
      let radius = 1;
      let mid = c.center;
      if (this.bounds) {
        mid = scale(add(this.bounds.min, this.bounds.max), 0.5);
        radius = Math.max(len(sub(this.bounds.max, this.bounds.min)) / 2, 1e-3);
      }
      const model = radius;
      if (this.grid) { // the depth range takes in the grid too
        const g = this.grid;
        const reach = len(sub(g.center, mid)) + g.radius;
        if (reach > radius) radius = reach;
      }
      const persp = this.projection === "perspective";
      const dist = persp ? c.height / 2 / Math.tan(FOV / 2) : radius * 4 + Math.abs(dot(sub(mid, c.center), f));
      const eye = add(c.center, scale(f, -dist));
      const view = new Float32Array([
        r[0], u[0], -f[0], 0, r[1], u[1], -f[1], 0, r[2], u[2], -f[2], 0,
        -dot(r, eye), -dot(u, eye), dot(f, eye), 1]);
      const halfH = c.height / 2;
      const aspect = this.aspect();
      const halfW = halfH * aspect;
      const projection = (reach, around = mid) => {
        const depth = dot(sub(around, eye), f);
        let near = depth - reach * 1.05;
        let far = depth + reach * 1.05;
        if (persp) {
          far = Math.max(far, 1e-3);
          near = Math.max(near, far * 2e-4, 1e-4);
          const k = 1 / Math.tan(FOV / 2);
          return new Float32Array([
            k / aspect, 0, 0, 0, 0, k, 0, 0, 0, 0, (far + near) / (near - far), -1, 0, 0, (2 * far * near) / (near - far), 0]);
        }
        return new Float32Array([
          1 / halfW, 0, 0, 0, 0, 1 / halfH, 0, 0, 0, 0, -2 / (far - near), 0, 0, 0, -(far + near) / (far - near), 1]);
      };
      const out = { view, mvp: multiply(projection(radius), view), r, u, f, eye, persp, dist };
      if (this.floorShown()) {
        // the floor reaches further than the model; what it mirrors is as far under it as the model is above
        const fb = this.floorBox();
        const far = len(sub(scale(add(fb.min, fb.max), 0.5), mid)) + (len(sub(fb.max, fb.min)) / 2) * (FLOOR_FADE[1] + 0.2);
        out.wide = multiply(projection(Math.max(radius, far)), view);
        const z = this.floorZ();
        const under = scale(add(this.bounds.min, this.bounds.max), 0.5);
        under[2] = 2 * z - under[2];
        const mirror = new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, -1, 0, 0, 0, 2 * z, 1]);
        out.mirror = multiply(multiply(projection(model, under), view), mirror);
      }
      return out;
    }

    /** The line of sight through a canvas point (CSS pixels): {origin (the eye), dir (unit)}. */
    ray(cssX, cssY, m = this.matrices()) {
      const c = this.camera;
      const mm = c.height / (this.canvas.clientHeight || 1);
      const onPlane = add(c.center, add(scale(m.r, (cssX - this.canvas.clientWidth / 2) * mm),
        scale(m.u, -(cssY - this.canvas.clientHeight / 2) * mm)));
      if (m.persp) return { origin: m.eye, dir: norm(sub(onPlane, m.eye)) };
      return { origin: sub(onPlane, scale(m.f, m.dist)), dir: m.f };
    }

    /** Where a model point is on the canvas (CSS pixels), or null behind the eye. */
    project(p, m = this.matrices()) {
      const q = m.mvp;
      const w = q[3] * p[0] + q[7] * p[1] + q[11] * p[2] + q[15];
      if (w <= 1e-9) return null;
      const x = (q[0] * p[0] + q[4] * p[1] + q[8] * p[2] + q[12]) / w;
      const y = (q[1] * p[0] + q[5] * p[1] + q[9] * p[2] + q[13]) / w;
      return [(x + 1) / 2 * this.canvas.clientWidth, (1 - y) / 2 * this.canvas.clientHeight];
    }

    /** Orthographic or perspective ("orthographic" | "perspective"); the picture at the camera's centre keeps its size. */
    setProjection(mode) {
      const next = mode === "perspective" ? "perspective" : "orthographic";
      if (next === this.projection) return;
      this.projection = next;
      this.anim = null;
      this.pickDirty = true;
      this.toolsChanged();
      this.render();
    }

    /** Move the camera's centre (its orbit point and, in perspective, its focus) to the model point under a
     *  canvas point, keeping the picture as it is: zooming and orbiting then happen around that point. */
    focusAt(cssX, cssY) {
      const hit = this.surfacePoint(cssX, cssY);
      if (!hit || !this.camera) return false;
      const m = this.matrices();
      const c = this.camera;
      const t = dot(sub(hit, c.center), m.f);
      if (m.persp) {
        const d = m.dist + t;
        if (d <= m.dist * 0.02) return false;
        this.camera = { ...c, center: add(c.center, scale(m.f, t)), height: c.height * (d / m.dist) };
      } else {
        this.camera = { ...c, center: add(c.center, scale(m.f, t)) };
      }
      return true;
    }

    orbit(dx, dy) {
      const c = this.camera;
      const [r] = basis(c);
      const yaw = -dx * 0.008;
      const pitch = -dy * 0.008;
      let direction = rotate(c.direction, [0, 0, 1], yaw);
      let up = rotate(basis(c)[1], [0, 0, 1], yaw);
      const right = rotate(r, [0, 0, 1], yaw);
      direction = rotate(direction, right, pitch);
      up = rotate(up, right, pitch);
      this.camera = { ...c, direction: norm(direction), up: norm(up) };
    }

    pan(dx, dy) {
      const c = this.camera;
      const [r, u] = basis(c);
      const mm = c.height / (this.canvas.clientHeight || 1);
      this.camera = { ...c, center: add(c.center, add(scale(r, -dx * mm), scale(u, dy * mm))) };
    }

    zoom(factor, cssX, cssY) {
      const c = this.camera;
      const [r, u] = basis(c);
      const w = this.canvas.clientWidth || 1;
      const h = this.canvas.clientHeight || 1;
      const mm = c.height / h;
      const ox = (cssX - w / 2) * mm;
      const oy = -(cssY - h / 2) * mm;
      const k = 1 - factor;
      this.camera = { ...c, height: c.height * factor, center: add(c.center, add(scale(r, ox * k), scale(u, oy * k))) };
    }

    // -------------------------------------------------------------- drawing
    render() {
      if (!this.frame) this.frame = requestAnimationFrame((now) => { this.frame = 0; this.draw(now); });
    }

    resize() {
      const pane = this.container.closest(".viewer-pane");
      if (pane) pane.classList.toggle("narrow", pane.clientWidth <= NARROW_PANE);  // app.css: a shorter toolbar
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const w = Math.max(1, Math.round(this.container.clientWidth * dpr));
      const h = Math.max(1, Math.round(this.container.clientHeight * dpr));
      if (this.canvas.width !== w || this.canvas.height !== h) {
        this.canvas.width = w;
        this.canvas.height = h;
        this.pickDirty = true;
        if (this.fitPending && this.camera && this.container.clientWidth >= 16 && this.container.clientHeight >= 16) {
          this.fitPending = false;
          this.camera = this.fitted(this.camera.direction, basis(this.camera)[1]);
        }
        this.render();
      }
    }

    draw(now) {
      const gl = this.gl;
      if (!gl || this.lost) return;
      if (this.anim) this.stepAnimation(now);
      const dark = this.dark && this.dark.matches;
      const env = this.env;
      const theme = dark ? COLORS.dark : COLORS.light;
      const bg = env.background ? { top: env.background[0], bottom: env.background[1] } : theme;
      const P = this.programs;
      const extra = this.preview ? this.preview.objects : [];
      const ready = (this.objects.length || extra.length) && this.camera;
      const visible = ready ? this.objects.filter((o) => !this.hidden.has(o.name)
        && !(this.preview && this.preview.hidden.has(o.name))).concat(extra) : [];
      const opaque = visible.filter((o) => o.opacity >= SEE_THROUGH);
      const transparent = visible.filter((o) => o.opacity < SEE_THROUGH);
      const clip = ready ? this.clipPlane() : null;
      let m = null;
      let light = null;
      let floor = null;
      if (ready) {
        this.updateGrid();
        m = this.matrices();
        light = this.lighting(m);
        // what is drawn off screen comes first: the first light's view, and the floor's mirror image
        this.updateShadow(visible, clip);
        floor = this.floorShown() && m.f[2] < -0.02 && (!m.persp || m.eye[2] > this.floorZ()) ? env.ground : null;
        this.bindTextures();
        if (floor && floor.reflection > 0.02) this.drawMirror(visible.filter((o) => o.opacity >= 0.5), m, light, clip);
      }

      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.viewport(0, 0, this.canvas.width, this.canvas.height);
      gl.disable(gl.DEPTH_TEST);
      gl.disable(gl.BLEND);
      gl.depthMask(false);
      gl.useProgram(P.background.p);
      gl.uniform3fv(P.background.u.u_top, bg.top);
      gl.uniform3fv(P.background.u.u_bottom, bg.bottom);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.quad);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      if (!ready) { this.drawOverlays(null); return; }
      if (floor) this.drawFloor(floor, m, light, bg);

      gl.enable(gl.DEPTH_TEST);
      gl.depthFunc(gl.LEQUAL);
      gl.depthMask(true);
      gl.clear(gl.DEPTH_BUFFER_BIT | gl.STENCIL_BUFFER_BIT);
      gl.disable(gl.BLEND);
      gl.enable(gl.POLYGON_OFFSET_FILL);
      gl.polygonOffset(1, 1);

      let flashing = false;
      const hit = this.pickTable[this.hover];
      const measured = this.measuredElements();

      gl.useProgram(P.surface.p);
      gl.uniformMatrix4fv(P.surface.u.u_mvp, false, m.mvp);
      gl.uniform3fv(P.surface.u.u_inside, COLORS.inside);
      gl.uniform1f(P.surface.u.u_pass, 0);
      this.setLight(P.surface, light, m, false);
      this.setClip(P.surface, clip);
      const surfaces = (list) => {
        for (const o of list) {
          let tint = 0;
          const started = this.flash.get(o.name);
          if (started !== undefined) {
            const t = (now - started) / FLASH_MS;
            if (t >= 1) this.flash.delete(o.name); else { tint = 0.55 * (1 - t); flashing = true; }
          }
          const sel = this.selected.get(o.name);
          const whole = sel && !sel.elements.size;
          if (this.resultShown(o)) this.drawResult(m, clip, o);
          else this.drawSurface(o, 0, o.triCount, whole ? COLORS.selected : COLORS.changed, whole ? 0.55 : tint);
          // highlighted faces on top (same depth, LEQUAL)
          if (sel) {
            for (const el of sel.elements) {
              if (!el.startsWith("Face")) continue;
              const f = Number(el.slice(4)) - 1;
              if (f >= 0 && f < o.faces) this.drawSurface(o, o.faceTris[f], o.faceTris[f + 1], COLORS.selected, 0.6);
            }
          }
          const mark = this.marks.get(o.name);
          if (mark) {
            if (!mark.size) this.drawSurface(o, 0, o.triCount, COLORS.marked, 0.5);
            for (const el of mark) {
              const f = el.startsWith("Face") ? Number(el.slice(4)) - 1 : -1;
              if (f >= 0 && f < o.faces) this.drawSurface(o, o.faceTris[f], o.faceTris[f + 1], COLORS.marked, 0.7);
            }
          }
          for (const f of measured.faces.get(o.name) || []) {
            if (f >= 0 && f < o.faces) this.drawSurface(o, o.faceTris[f], o.faceTris[f + 1], COLORS.measure, 0.55);
          }
          if (hit && hit.obj === o && hit.kind !== "edge") {
            if (hit.kind === "face") this.drawSurface(o, o.faceTris[hit.index], o.faceTris[hit.index + 1], COLORS.hover, 0.45);
            else this.drawSurface(o, 0, o.triCount, COLORS.hover, 0.35);
          } else if (this.hoverName === o.name) {
            this.drawSurface(o, 0, o.triCount, COLORS.hover, 0.35);
          } else if (this.hoverSet && this.hoverSet.has(o.name)) {
            this.drawSurface(o, 0, o.triCount, COLORS.hover, 0.22);
          }
        }
      };
      surfaces(opaque);
      gl.disable(gl.POLYGON_OFFSET_FILL);
      if (clip) this.drawCaps(opaque, m, clip, false);

      // edges (an environment shows the model as a picture would: without them)
      const edges = this.showEdges && env.plain;
      if (edges || this.selected.size || this.marks.size || measured.edges.size || (hit && hit.kind === "edge")) {
        gl.useProgram(P.line.p);
        gl.uniformMatrix4fv(P.line.u.u_mvp, false, m.mvp);
        gl.uniform1f(P.line.u.u_opacity, 1);
        gl.uniform2f(P.line.u.u_offset, 0, 0);
        this.setClip(P.line, clip);
        if (edges) {
          gl.uniform3fv(P.line.u.u_color, dark ? [0.05, 0.05, 0.07] : COLORS.edge);
          for (const o of visible) this.drawEdges(o, 0, o.edges);
        }
        const thick = (o, e, color) => {
          gl.uniform3fv(P.line.u.u_color, color);
          const px = 2 / this.canvas.width;
          const py = 2 / this.canvas.height;
          for (const [ox, oy] of [[0, 0], [px, 0], [-px, 0], [0, py], [0, -py]]) {
            gl.uniform2f(P.line.u.u_offset, ox, oy);
            this.drawEdges(o, e, e + 1);
          }
          gl.uniform2f(P.line.u.u_offset, 0, 0);
        };
        for (const o of visible) {
          const sel = this.selected.get(o.name);
          if (!sel) continue;
          for (const el of sel.elements) {
            if (!el.startsWith("Edge")) continue;
            const e = Number(el.slice(4)) - 1;
            if (e >= 0 && e < o.edges) thick(o, e, COLORS.selected);
          }
        }
        for (const o of visible) {
          for (const el of this.marks.get(o.name) || []) {
            const e = el.startsWith("Edge") ? Number(el.slice(4)) - 1 : -1;
            if (e >= 0 && e < o.edges) thick(o, e, COLORS.marked);
          }
        }
        for (const o of visible) for (const e of measured.edges.get(o.name) || []) if (e >= 0 && e < o.edges) thick(o, e, COLORS.measure);
        if (hit && hit.kind === "edge" && !this.hidden.has(hit.obj.name)) thick(hit.obj, hit.index, COLORS.hover);
      }

      // the grid and the section plane's outline: see-through, behind the model where it is in front
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
      gl.depthMask(false);
      if (this.floor !== null && this.camera.direction[2] > 0.03 && !(floor && this.floorShadow())) this.drawShadows(visible, m, dark);
      if (this.grid) this.drawGrid(m, dark);
      if (clip) this.drawPlaneOutline(m);
      gl.depthMask(true);
      gl.disable(gl.BLEND);

      // see-through objects last: each over a copy of the picture so far (the nearest one shows)
      if (transparent.length) {
        const w = this.canvas.width;
        const h = this.canvas.height;
        if (!this.textures.behind || this.textures.behindSize !== `${w}x${h}`) {
          if (this.textures.behind) gl.deleteTexture(this.textures.behind);
          this.textures.behind = this.texture(w, h, gl.RGB, gl.NEAREST, gl.CLAMP_TO_EDGE);
          this.textures.behindSize = `${w}x${h}`;
        }
        gl.activeTexture(gl.TEXTURE4);
        gl.bindTexture(gl.TEXTURE_2D, this.textures.behind);
        gl.copyTexImage2D(gl.TEXTURE_2D, 0, gl.RGB, 0, 0, w, h, 0);
        gl.activeTexture(gl.TEXTURE0);
        gl.useProgram(P.surface.p);
        gl.uniform1f(P.surface.u.u_pass, 2);
        surfaces(transparent);
        gl.uniform1f(P.surface.u.u_pass, 0);
      }
      this.lastMatrices = m;
      this.drawOverlays(m);
      if (this.anim || flashing) this.render();
    }

    // -------------------------------------------------------------- environment: light, shadows, floor
    /** Whether the scene's environment has a floor (drawn when the camera looks at it from above). */
    floorShown() { return !!(this.env.ground && this.bounds && this.objects.length); }

    /** The floor's height: under the lowest point of the model, or where hands-on mode has its floor. */
    floorZ() { return this.floor !== null ? this.floor : this.bounds.min[2]; }

    /** The box the floor lies under and fades around: the model's. In hands-on mode the model as the
     *  document has it, so that the floor stays where it is while the parts are moved over it. */
    floorBox() { return (this.floor !== null && this.modelBounds) || this.bounds; }

    /** Whether the environment's first light casts the model's shadow on its floor. */
    floorShadow() { return this.shadow.on && norm(this.env.lights[0].from)[2] > 0.05; }

    /** The environment for the shaders (shading.py's Lighting): up to four lights (the scene's and the one
     *  that follows the camera; the first casts the shadows), the sky's colours and what comes up from below. */
    lighting(m) {
      const env = this.env;
      const linear = (c, k = 1) => [0, 1, 2].map((i) => Math.pow(Math.max(0, c[i]), 2.2) * k);
      const dirs = new Float32Array(12);
      const cols = new Float32Array(12);
      const lights = (env.lights || []).slice(0, 3);
      let n = 0;
      for (const l of lights) {
        dirs.set(norm(l.from), n * 3);
        cols.set(linear(l.color || [1, 1, 1], l.intensity === undefined ? 1 : l.intensity), n * 3);
        n += 1;
      }
      if (env.camera_light > 0) {
        const [cx, cy, cz] = env.camera_light_from || PLAIN.camera_light_from;
        dirs.set(norm(add(add(scale(m.r, cx), scale(m.u, cy)), scale(m.f, -cz))), n * 3);
        cols.set([env.camera_light, env.camera_light, env.camera_light], n * 3);
        n += 1;
      }
      for (let i = n; i < 4; i++) dirs[i * 3 + 2] = 1; // unused: no colour
      const h = n ? Math.hypot(dirs[0], dirs[1]) : 0;
      let floor;
      if (env.ground) {
        let lit = env.ambient;
        for (const l of lights) lit += 0.6 * (l.intensity === undefined ? 1 : l.intensity) * Math.max(norm(l.from)[2], 0);
        floor = linear(env.ground.color || [0.85, 0.85, 0.86], Math.min(1, lit));
      } else {
        floor = linear(env.sky[1], 0.35);
      }
      return { dirs, cols, key: lights.length ? 1 : 0, across: h > 1e-6 ? [-dirs[1] / h, dirs[0] / h] : [1, 0],
        zenith: linear(env.sky[0]), horizon: linear(env.sky[1]), floor, ambient: env.ambient,
        exposure: env.exposure === undefined ? 1 : env.exposure };
    }

    /** Set a program's light, eye and shadow (``mirrored``: for the eye under the floor that sees the mirror image). */
    setLight(P, light, m, mirrored) {
      const gl = this.gl;
      const u = P.u;
      gl.uniform3fv(u.u_light_dir, light.dirs);
      gl.uniform3fv(u.u_light_col, light.cols);
      gl.uniform1f(u.u_key, light.key);
      gl.uniform3fv(u.u_zenith, light.zenith);
      gl.uniform3fv(u.u_horizon, light.horizon);
      gl.uniform3fv(u.u_floor, light.floor);
      gl.uniform2fv(u.u_across, light.across);
      gl.uniform1f(u.u_ambient, light.ambient);
      gl.uniform1f(u.u_exposure, light.exposure);
      const z = mirrored ? this.floorZ() : 0;
      gl.uniform3fv(u.u_eye, mirrored ? [m.eye[0], m.eye[1], 2 * z - m.eye[2]] : m.eye);
      gl.uniform3fv(u.u_fwd, mirrored ? [m.f[0], m.f[1], -m.f[2]] : m.f);
      gl.uniform1f(u.u_persp, m.persp ? 1 : 0);
      // the size of a pixel in mm: everywhere (orthographic), or per mm of distance (perspective)
      const h = this.canvas.height || 1;
      gl.uniform2f(u.u_px, m.persp ? 0 : this.camera.height / h, m.persp ? (2 * Math.tan(FOV / 2)) / h : 0);
      gl.uniform2f(u.u_viewport, this.canvas.width, this.canvas.height);
      const sh = this.shadow;
      gl.uniform4f(u.u_shadow_p, sh.on ? this.env.shadow : 0, SHADOW_MAP, sh.on ? sh.offset : 0, sh.on ? sh.bias : 0);
      if (sh.on) gl.uniformMatrix4fv(u.u_shadow_m, false, sh.matrix);
      gl.uniform1i(u.u_noise, 0);
      gl.uniform1i(u.u_shadow, 1);
      gl.uniform1i(u.u_mask, 2);
      gl.uniform1i(u.u_reflect, 3);
      gl.uniform1i(u.u_behind, 4);
    }

    /** Texture units: 0 noise, 1 the shadow map, 2 the floor's shadow, 3 the mirror image, 4 the picture so far. */
    bindTextures() {
      const gl = this.gl;
      const T = this.targets;
      const units = [this.textures.noise, this.shadow.on ? T.shadow.tex : null, this.shadow.on ? T.maskA.tex : null,
        null, this.textures.behind];
      units.forEach((t, i) => {
        gl.activeTexture(gl.TEXTURE0 + i);
        gl.bindTexture(gl.TEXTURE_2D, t || this.textures.blank);
      });
      gl.activeTexture(gl.TEXTURE0);
    }

    /** The first light's view of the model, made again when the light, the shown objects or the cut change:
     *  a depth map for the shadows on the model, and for the floor a blurred picture of everything that
     *  blocks the light (render.py's _Shadow). */
    updateShadow(visible, clip) {
      const gl = this.gl;
      const env = this.env;
      const sh = this.shadow;
      sh.on = false;
      const casters = visible.filter((o) => o.opacity >= 0.5 && o.triCount);
      if (!(env.shadow > 0) || !(env.lights || []).length || !casters.length) return;
      sh.on = true;
      const softness = env.shadow_softness === undefined ? 0.5 : env.shadow_softness;
      // parts that hands-on mode moves cast their shadows where they are: a new map with every picture
      const key = this.poses ? "" : JSON.stringify([env.lights[0].from, softness, clip, casters.map((o) => [o.name, o.key])]);
      if (key && key === sh.key) return;
      sh.key = key;
      const [r, u, f] = basis({ direction: env.lights[0].from, up: [0, 0, 1] });
      const lo = [Infinity, Infinity, Infinity];
      const hi = [-Infinity, -Infinity, -Infinity];
      const take = (x, y, z) => {
        const q = [x * r[0] + y * r[1] + z * r[2], x * u[0] + y * u[1] + z * u[2], x * f[0] + y * f[1] + z * f[2]];
        for (let k = 0; k < 3; k++) { if (q[k] < lo[k]) lo[k] = q[k]; if (q[k] > hi[k]) hi[k] = q[k]; }
      };
      if (this.poses) { // the box that holds every part now (setPoses), not every point of every part
        const b = this.bounds;
        for (const x of [b.min[0], b.max[0]]) for (const y of [b.min[1], b.max[1]]) for (const z of [b.min[2], b.max[2]]) take(x, y, z);
      } else {
        for (const o of casters) {
          const p = o.geometry.positions;
          eachMoved(p, 0, p.length / 3, o.place, (q, i) => take(q[i], q[i + 1], q[i + 2]));
        }
      }
      const n = SHADOW_MAP;
      const span = Math.max(hi[0] - lo[0], hi[1] - lo[1], 1e-6);
      const k = n / (span * (1 + 2 * (0.06 + 0.12 * softness)));
      const texel = 1 / k;
      const z0 = lo[2] - 4 * texel;
      const depth = hi[2] - lo[2] + 8 * texel;
      const ox = n / 2 - ((lo[0] + hi[0]) / 2) * k;
      const oy = n / 2 - ((lo[1] + hi[1]) / 2) * k;
      // a point of the model -> (x, y in the map's pixels, depth from 0 to 1)
      sh.matrix = new Float32Array([
        r[0] * k, u[0] * k, f[0] / depth, 0, r[1] * k, u[1] * k, f[1] / depth, 0, r[2] * k, u[2] * k, f[2] / depth, 0,
        ox, oy, -z0 / depth, 1]);
      sh.offset = 1.5 * texel; // along the normal, against stripes on surfaces the light grazes
      sh.bias = texel / depth;

      const map = this.target("shadow", n, n, gl.NEAREST, true);
      gl.bindFramebuffer(gl.FRAMEBUFFER, map.fb);
      gl.viewport(0, 0, n, n);
      gl.clearColor(1, 1, 1, 1);
      gl.depthMask(true);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      gl.enable(gl.DEPTH_TEST);
      gl.depthFunc(gl.LEQUAL);
      gl.disable(gl.BLEND);
      const D = this.programs.depth;
      gl.useProgram(D.p);
      gl.uniformMatrix4fv(D.u.u_shadow_m, false, sh.matrix);
      gl.uniform4f(D.u.u_shadow_p, 0, n, 0, 0);
      this.setClip(D, clip);
      gl.enableVertexAttribArray(0);
      for (const o of casters) {
        this.setModel(D, o);
        gl.bindBuffer(gl.ARRAY_BUFFER, o.gl.pos);
        gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, o.gl.idx);
        gl.drawElements(gl.TRIANGLES, o.triCount * 3, o.indexType, 0);
      }
      // the floor's shadow: where the light is blocked at all, at half the size, blurred twice each way
      const a = this.target("maskA", n / 2, n / 2, gl.LINEAR, false);
      const b = this.target("maskB", n / 2, n / 2, gl.LINEAR, false);
      gl.disable(gl.DEPTH_TEST);
      gl.viewport(0, 0, n / 2, n / 2);
      gl.activeTexture(gl.TEXTURE5);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.quad);
      gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
      const pass = (P, from, to) => {
        gl.bindFramebuffer(gl.FRAMEBUFFER, to.fb);
        gl.bindTexture(gl.TEXTURE_2D, from.tex);
        gl.uniform1i(P.u.u_tex, 5);
        gl.drawArrays(gl.TRIANGLES, 0, 3);
      };
      gl.useProgram(this.programs.cover.p);
      gl.uniform1f(this.programs.cover.u.u_texel, 1 / n);
      pass(this.programs.cover, map, a);
      const B = this.programs.blur;
      gl.useProgram(B.p);
      gl.uniform1f(B.u.u_radius, Math.max(1, Math.round((0.004 + 0.05 * softness) * (n / 2))));
      for (let round = 0; round < 2; round++) {
        gl.uniform2f(B.u.u_step, 2 / n, 0);
        pass(B, a, b);
        gl.uniform2f(B.u.u_step, 0, 2 / n);
        pass(B, b, a);
      }
      gl.bindTexture(gl.TEXTURE_2D, this.textures.blank);
      gl.activeTexture(gl.TEXTURE0);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.clearColor(0, 0, 0, 0);
    }

    /** The model as the floor mirrors it: seen from under the floor, kept as a picture for drawFloor(). */
    drawMirror(list, m, light, clip) {
      const gl = this.gl;
      const z = this.floorZ();
      const radius = Math.max(len(sub(this.bounds.max, this.bounds.min)) / 2, 1e-6);
      const t = this.target("mirror", this.canvas.width, this.canvas.height, gl.NEAREST, true);
      gl.bindFramebuffer(gl.FRAMEBUFFER, t.fb);
      gl.viewport(0, 0, t.w, t.h);
      gl.clearColor(0, 0, 0, 0);
      gl.depthMask(true);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      gl.enable(gl.DEPTH_TEST);
      gl.depthFunc(gl.LEQUAL);
      gl.disable(gl.BLEND);
      gl.frontFace(gl.CW); // a mirror image turns the triangles round
      const P = this.programs.surface;
      gl.useProgram(P.p);
      gl.uniformMatrix4fv(P.u.u_mvp, false, m.mirror);
      gl.uniform3fv(P.u.u_inside, COLORS.inside);
      gl.uniform1f(P.u.u_pass, 1);
      gl.uniform2f(P.u.u_floor_z, z, radius);
      this.setLight(P, light, m, true);
      this.setClip(P, clip);
      for (const o of list) this.drawSurface(o, 0, o.triCount, COLORS.changed, 0);
      gl.frontFace(gl.CCW);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.activeTexture(gl.TEXTURE3);
      gl.bindTexture(gl.TEXTURE_2D, t.tex);
      gl.activeTexture(gl.TEXTURE0);
    }

    /** The environment's floor under the model: its surface, the shadow on it and what it mirrors. */
    drawFloor(ground, m, light, bg) {
      const gl = this.gl;
      const P = this.programs.floor;
      const b = this.floorBox();
      const z = this.floorZ();
      const c = [(b.min[0] + b.max[0]) / 2, (b.min[1] + b.max[1]) / 2, z];
      const radius = Math.max(len(sub(b.max, b.min)) / 2, 1e-6);
      const reach = FLOOR_FADE[1] * radius;
      const s = Object.assign({}, SURFACE, ground.surface || {});
      gl.useProgram(P.p);
      gl.uniformMatrix4fv(P.u.u_mvp, false, m.wide);
      this.setLight(P, light, m, false);
      gl.uniform3fv(P.u.u_color, ground.color || [0.85, 0.85, 0.86]);
      gl.uniform3fv(P.u.u_color2, s.color2);
      gl.uniform4f(P.u.u_mat, s.metallic, s.roughness, s.clearcoat, s.emission);
      gl.uniform4f(P.u.u_pat, s.pattern, Math.max(s.scale, 1e-6), s.strength, s.axis);
      gl.uniform3fv(P.u.u_origin, c);
      gl.uniform2f(P.u.u_fade, FLOOR_FADE[0] * radius, reach);
      gl.uniform3fv(P.u.u_top, bg.top);
      gl.uniform3fv(P.u.u_bottom, bg.bottom);
      // the shadow is on the floor when the first light is above it
      gl.uniform2f(P.u.u_floor_fx, this.floorShadow() ? this.env.shadow : 0, ground.reflection > 0.02 ? ground.reflection : 0);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.dynamic.floor);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([
        c[0] - reach, c[1] - reach, z, c[0] + reach, c[1] - reach, z, c[0] + reach, c[1] + reach, z,
        c[0] - reach, c[1] - reach, z, c[0] + reach, c[1] + reach, z, c[0] - reach, c[1] + reach, z]), gl.DYNAMIC_DRAW);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
      gl.drawArrays(gl.TRIANGLES, 0, 6);
    }

    /** The section plane as [nx, ny, nz, d] (points with n·p > d are cut away), or null when off. */
    clipPlane() {
      const s = this.section;
      if (!s.on || !this.bounds) return null;
      return VM.clipPlane(s.normal, s.offset, s.flip);
    }

    setClip(program, clip) {
      const gl = this.gl;
      gl.uniform1f(program.u.u_clip_on, clip ? 1 : 0);
      if (clip) gl.uniform4fv(program.u.u_clip, clip);
    }

    /** A square on the section plane, large enough to cover the model (for caps and the outline). */
    planeCorners(clip, grow) {
      const n = clip.slice(0, 3);
      const mid = scale(add(this.bounds.min, this.bounds.max), 0.5);
      const origin = sub(mid, scale(n, dot(n, mid) - clip[3]));
      const [a, b] = VM.planeAxes(n);
      let a0 = Infinity; let a1 = -Infinity; let b0 = Infinity; let b1 = -Infinity;
      for (const x of [this.bounds.min[0], this.bounds.max[0]]) {
        for (const y of [this.bounds.min[1], this.bounds.max[1]]) {
          for (const z of [this.bounds.min[2], this.bounds.max[2]]) {
            const rel = sub([x, y, z], origin);
            a0 = Math.min(a0, dot(rel, a)); a1 = Math.max(a1, dot(rel, a));
            b0 = Math.min(b0, dot(rel, b)); b1 = Math.max(b1, dot(rel, b));
          }
        }
      }
      const pad = Math.max(a1 - a0, b1 - b0, 1e-3) * grow;
      a0 -= pad; a1 += pad; b0 -= pad; b1 += pad;
      const at = (s, t) => add(origin, add(scale(a, s), scale(b, t)));
      return [at(a0, b0), at(a1, b0), at(a1, b1), at(a0, b1)];
    }

    /** Cap the cut of every closed solid: count the cut part's surfaces in front of and behind each pixel of
     *  the plane in the stencil buffer (odd: the plane is inside the solid there), then fill those pixels
     *  of the plane. ``pick``: in the ID buffer, only block what lies behind the caps. */
    drawCaps(list, m, clip, pick) {
      const gl = this.gl;
      if (!this.stencil && !pick) return;
      if (pick && !this.pick.stencil) return;
      const closed = list.filter((o) => o.closed && o.kind !== "mesh");
      if (!closed.length) return;
      const corners = this.planeCorners(clip, 0.1);
      const quad = new Float32Array([...corners[0], ...corners[1], ...corners[2], ...corners[0], ...corners[2], ...corners[3]]);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.dynamic.cap);
      gl.bufferData(gl.ARRAY_BUFFER, quad, gl.DYNAMIC_DRAW);
      gl.enable(gl.STENCIL_TEST);
      for (const o of closed) {
        gl.clear(gl.STENCIL_BUFFER_BIT);
        // 1. parity of the cut part's surfaces along each line of sight
        gl.colorMask(false, false, false, false);
        gl.depthMask(false);
        gl.disable(gl.DEPTH_TEST);
        gl.stencilFunc(gl.ALWAYS, 0, 0xff);
        gl.stencilOp(gl.KEEP, gl.KEEP, gl.INVERT);
        const prog = pick ? this.programs.id : this.programs.surface;
        gl.useProgram(prog.p);
        gl.uniformMatrix4fv(prog.u.u_mvp, false, m.mvp);
        this.setModel(prog, o);
        this.setClip(prog, clip);
        gl.bindBuffer(gl.ARRAY_BUFFER, o.gl.pos);
        gl.enableVertexAttribArray(0);
        gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
        if (pick) {
          gl.bindBuffer(gl.ARRAY_BUFFER, o.gl.id);
          gl.enableVertexAttribArray(2);
          gl.vertexAttribPointer(2, 4, gl.UNSIGNED_BYTE, true, 0, 0);
        } else {
          gl.bindBuffer(gl.ARRAY_BUFFER, o.gl.nrm);
          gl.enableVertexAttribArray(1);
          gl.vertexAttribPointer(1, 3, gl.FLOAT, false, 0, 0);
        }
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, o.gl.idx);
        gl.drawElements(gl.TRIANGLES, o.triCount * 3, o.indexType, 0);
        gl.disableVertexAttribArray(pick ? 2 : 1);
        // 2. the cap where the count is odd, in front of what is behind it (id 0 when picking: the cut picks nothing)
        gl.colorMask(true, true, true, true);
        gl.depthMask(true);
        gl.enable(gl.DEPTH_TEST);
        gl.stencilFunc(gl.NOTEQUAL, 0, 0xff);
        gl.stencilOp(gl.KEEP, gl.KEEP, gl.KEEP);
        const cap = this.programs.cap;
        gl.useProgram(cap.p);
        gl.uniformMatrix4fv(cap.u.u_mvp, false, m.mvp);
        gl.uniform3fv(cap.u.u_color, pick ? [0, 0, 0] : o.color);
        gl.uniform1f(cap.u.u_hatch, 9 * Math.min(window.devicePixelRatio || 1, 2));
        gl.bindBuffer(gl.ARRAY_BUFFER, this.dynamic.cap);
        gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
        gl.drawArrays(gl.TRIANGLES, 0, 6);
      }
      gl.colorMask(true, true, true, true);
      gl.disable(gl.STENCIL_TEST);
      if (pick) gl.enableVertexAttribArray(2);
    }

    drawPlaneOutline(m) {
      const gl = this.gl;
      const P = this.programs.line;
      const c = this.planeCorners(this.clipPlane(), 0.04);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.dynamic.plane);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([...c[0], ...c[1], ...c[2], ...c[3]]), gl.DYNAMIC_DRAW);
      gl.useProgram(P.p);
      gl.uniformMatrix4fv(P.u.u_mvp, false, m.mvp);
      this.setModel(P, null);
      gl.uniform2f(P.u.u_offset, 0, 0);
      gl.uniform1f(P.u.u_clip_on, 0);
      gl.uniform3fv(P.u.u_color, COLORS.plane);
      gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
      gl.uniform1f(P.u.u_opacity, 0.9);
      gl.drawArrays(gl.LINE_LOOP, 0, 4);
      gl.disable(gl.DEPTH_TEST); // and faintly where the model hides it
      gl.uniform1f(P.u.u_opacity, 0.25);
      gl.drawArrays(gl.LINE_LOOP, 0, 4);
      gl.enable(gl.DEPTH_TEST);
    }

    // -------------------------------------------------------------- grid
    /** The grid is the plain environment's, drawn when it is turned on (the others have a floor of their
     *  own, or none). Hands-on mode always draws it as its floor, unless the environment has one. */
    gridShown() { return this.floor !== null ? !this.env.ground : this.gridOn && !!this.env.plain; }

    /** The grid's cells and extent for the current camera: lines every ``minor`` mm (at least GRID_PIXELS
     *  apart on screen), darker every ``major`` mm, around the point of the XY plane (or of the floor) in
     *  the middle of the view. */
    updateGrid() {
      if (!this.gridShown() || !this.camera) { this.grid = null; return; }
      const z = this.floor === null ? 0 : this.floor;
      const c = this.camera;
      const h = this.canvas.clientHeight || 1;
      const w = this.canvas.clientWidth || 1;
      const mmPerPixel = c.height / h;
      let { minor, major } = VM.gridSpacing(mmPerPixel, GRID_PIXELS);
      const dir = norm(c.direction);
      const steep = Math.max(Math.abs(dir[2]), 0.2);
      let radius = (Math.max(w, h) * mmPerPixel * 0.75) / steep;
      if (this.projection === "perspective") radius *= 1.6;
      // keep the number of lines sane when the plane is seen at a low angle
      while (radius / minor > 200) ({ minor, major } = VM.gridSpacing(minor * 1.001, 1));
      // the middle of the view on the grid's plane (or the camera's centre when the view is edge on)
      let center = [c.center[0], c.center[1], z];
      if (Math.abs(dir[2]) > 0.05) center = sub(c.center, scale(dir, (c.center[2] - z) / dir[2]));
      center = [Math.round(center[0] / major) * major, Math.round(center[1] / major) * major, z];
      radius = Math.ceil(radius / major) * major;
      // fade out as the plane turns edge on
      const fade = Math.min(1, Math.max(0, (Math.abs(dir[2]) - 0.04) / 0.22));
      this.grid = { minor, major, center, radius, fade };
    }

    drawGrid(m, dark) {
      const gl = this.gl;
      const g = this.grid;
      if (!g.fade) return;
      const pal = dark ? COLORS.dark : COLORS.light;
      const data = [];
      const z = g.center[2];
      const line = (x0, y0, x1, y1, rgba) => data.push(x0, y0, z, ...rgba, x1, y1, z, ...rgba);
      const n = Math.round(g.radius / g.minor);
      for (let i = -n; i <= n; i++) {
        const t = i * g.minor;
        const isMajor = Math.abs(t / g.major - Math.round(t / g.major)) < 1e-6;
        const x = g.center[0] + t;
        const y = g.center[1] + t;
        const colX = Math.abs(x) < g.minor * 1e-6 ? COLORS.axisY : isMajor ? pal.major : pal.minor; // x = 0 is the Y axis
        const colY = Math.abs(y) < g.minor * 1e-6 ? COLORS.axisX : isMajor ? pal.major : pal.minor;
        line(x, g.center[1] - g.radius, x, g.center[1] + g.radius, colX);
        line(g.center[0] - g.radius, y, g.center[0] + g.radius, y, colY);
      }
      const P = this.programs.grid;
      gl.useProgram(P.p);
      gl.uniformMatrix4fv(P.u.u_mvp, false, m.mvp);
      gl.uniform3fv(P.u.u_center, g.center);
      gl.uniform1f(P.u.u_radius, g.radius);
      gl.uniform1f(P.u.u_fade, g.fade);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.dynamic.grid);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(data), gl.DYNAMIC_DRAW);
      gl.enableVertexAttribArray(0);
      gl.enableVertexAttribArray(1);
      gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 28, 0);
      gl.vertexAttribPointer(1, 4, gl.FLOAT, false, 28, 12);
      gl.drawArrays(gl.LINES, 0, data.length / 7);
      gl.disableVertexAttribArray(1);
    }

    drawSurface(o, t0, t1, tint, amount) {
      if (t1 <= t0) return;
      const gl = this.gl;
      const P = this.programs.surface;
      const s = o.surface;
      gl.uniform3fv(P.u.u_color, o.color);
      gl.uniform3fv(P.u.u_color2, s.color2);
      gl.uniform4f(P.u.u_mat, s.metallic, s.roughness, s.clearcoat, s.emission);
      gl.uniform4f(P.u.u_pat, s.pattern, Math.max(s.scale, 1e-6), s.strength, s.axis);
      gl.uniform3fv(P.u.u_origin, s.origin);
      gl.uniform1f(P.u.u_opacity, o.opacity);
      gl.uniform1f(P.u.u_flat, o.kind === "mesh" ? 1 : 0);
      gl.uniform3fv(P.u.u_tint, tint);
      gl.uniform1f(P.u.u_tint_amount, amount);
      this.setModel(P, o);
      gl.bindBuffer(gl.ARRAY_BUFFER, o.gl.pos);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
      gl.bindBuffer(gl.ARRAY_BUFFER, o.gl.nrm);
      gl.enableVertexAttribArray(1);
      gl.vertexAttribPointer(1, 3, gl.FLOAT, false, 0, 0);
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, o.gl.idx);
      gl.drawElements(gl.TRIANGLES, (t1 - t0) * 3, o.indexType, t0 * 3 * o.indexSize);
      gl.disableVertexAttribArray(1);
    }

    /** Where an object is drawn: where a played run or hands-on mode has moved it to (setPoses), else
     *  where it is in the document (``motion``: another matrix for that). ``o`` null: nothing is moved
     *  (what is drawn is not an object). Every draw with a program that has u_model sets it first. */
    setModel(program, o, motion) {
      this.gl.uniformMatrix4fv(program.u.u_model, false, motion || (o && this.pose(o)) || IDENTITY);
      // (an analysis result has no u_place: its coordinates are the model's)
      if (program.u.u_place) this.gl.uniformMatrix4fv(program.u.u_place, false, (o && o.place) || IDENTITY);
    }

    /** Hands-on mode: every part's shadow on the floor, from a light a little off the vertical (SHADOW).
     *  The stencil buffer lets each pixel be darkened once, however many parts are above it. */
    drawShadows(list, m, dark) {
      const gl = this.gl;
      if (!this.stencil) return;
      const P = this.programs.line;
      const z = this.floor;
      // x' = x + (z - floor) sx, y' = y + (z - floor) sy, z' = floor
      const flat = new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, SHADOW[0], SHADOW[1], 0, 0, -SHADOW[0] * z, -SHADOW[1] * z, z, 1]);
      gl.useProgram(P.p);
      gl.uniformMatrix4fv(P.u.u_mvp, false, m.mvp);
      gl.uniform2f(P.u.u_offset, 0, 0);
      gl.uniform1f(P.u.u_clip_on, 0);
      gl.uniform3fv(P.u.u_color, [0, 0, 0]);
      gl.uniform1f(P.u.u_opacity, dark ? 0.38 : 0.17);
      gl.clear(gl.STENCIL_BUFFER_BIT);
      gl.enable(gl.STENCIL_TEST);
      gl.stencilFunc(gl.EQUAL, 0, 0xff);
      gl.stencilOp(gl.KEEP, gl.KEEP, gl.INCR);
      gl.enableVertexAttribArray(0);
      for (const o of list) {
        const pose = this.pose(o);
        this.setModel(P, o, pose ? multiply(flat, pose) : flat);
        gl.bindBuffer(gl.ARRAY_BUFFER, o.gl.pos);
        gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, o.gl.idx);
        gl.drawElements(gl.TRIANGLES, o.triCount * 3, o.indexType, 0);
      }
      gl.disable(gl.STENCIL_TEST);
    }

    drawEdges(o, e0, e1) {
      if (!o.gl.eidx || e1 <= e0) return;
      const s0 = o.edgeSegs[e0];
      const s1 = o.edgeSegs[e1];
      if (s1 <= s0) return;
      const gl = this.gl;
      this.setModel(this.programs.line, o);
      gl.bindBuffer(gl.ARRAY_BUFFER, o.gl.epos);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, o.gl.eidx);
      gl.drawElements(gl.LINES, (s1 - s0) * 2, o.indexType, s0 * 2 * o.indexSize);
    }

    // -------------------------------------------------------------- picking
    ensurePickBuffer() {
      const gl = this.gl;
      const w = this.canvas.width;
      const h = this.canvas.height;
      if (this.pick && this.pick.w === w && this.pick.h === h) return;
      if (this.pick) {
        gl.deleteFramebuffer(this.pick.fb);
        gl.deleteTexture(this.pick.tex);
        gl.deleteRenderbuffer(this.pick.depth);
      }
      const tex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, tex);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      const fb = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, fb);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
      // depth and stencil (the stencil caps the section's cut, so what lies behind a cap cannot be picked)
      let depth = gl.createRenderbuffer();
      gl.bindRenderbuffer(gl.RENDERBUFFER, depth);
      gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_STENCIL, w, h);
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_STENCIL_ATTACHMENT, gl.RENDERBUFFER, depth);
      let stencil = gl.checkFramebufferStatus(gl.FRAMEBUFFER) === gl.FRAMEBUFFER_COMPLETE;
      if (!stencil) {
        gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_STENCIL_ATTACHMENT, gl.RENDERBUFFER, null);
        gl.deleteRenderbuffer(depth);
        depth = gl.createRenderbuffer();
        gl.bindRenderbuffer(gl.RENDERBUFFER, depth);
        gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_COMPONENT16, w, h);
        gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, depth);
        stencil = false;
      }
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      this.pick = { fb, tex, depth, w, h, stencil };
      this.pickDirty = true;
    }

    renderPick() {
      const gl = this.gl;
      this.ensurePickBuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, this.pick.fb);
      gl.viewport(0, 0, this.pick.w, this.pick.h);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT | (this.pick.stencil ? gl.STENCIL_BUFFER_BIT : 0));
      gl.enable(gl.DEPTH_TEST);
      gl.depthFunc(gl.LEQUAL);
      gl.depthMask(true);
      gl.disable(gl.BLEND);
      this.updateGrid();
      const m = this.matrices();
      const clip = this.clipPlane();
      const P = this.programs.id;
      gl.useProgram(P.p);
      gl.uniformMatrix4fv(P.u.u_mvp, false, m.mvp);
      this.setClip(P, clip);
      gl.enableVertexAttribArray(0);
      gl.enableVertexAttribArray(2);
      const visible = this.objects.filter((o) => !this.hidden.has(o.name));
      gl.enable(gl.POLYGON_OFFSET_FILL);
      gl.polygonOffset(1, 1);
      for (const o of visible) {
        this.setModel(P, o);
        gl.uniform1f(P.u.u_base, o.faceBase);
        gl.bindBuffer(gl.ARRAY_BUFFER, o.gl.pos);
        gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
        gl.bindBuffer(gl.ARRAY_BUFFER, o.gl.id);
        gl.vertexAttribPointer(2, 4, gl.UNSIGNED_BYTE, true, 0, 0);
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, o.gl.idx);
        gl.drawElements(gl.TRIANGLES, o.triCount * 3, o.indexType, 0);
      }
      gl.disable(gl.POLYGON_OFFSET_FILL);
      if (clip) {
        this.drawCaps(visible.filter((o) => o.opacity >= 0.999), m, clip, true);
        gl.useProgram(P.p);
      }
      for (const o of visible) {
        if (!o.gl.eidx) continue;
        this.setModel(P, o);
        gl.uniform1f(P.u.u_base, o.edgeBase);
        gl.bindBuffer(gl.ARRAY_BUFFER, o.gl.epos);
        gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
        gl.bindBuffer(gl.ARRAY_BUFFER, o.gl.eid);
        gl.vertexAttribPointer(2, 4, gl.UNSIGNED_BYTE, true, 0, 0);
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, o.gl.eidx);
        gl.drawElements(gl.LINES, o.edgeSegs[o.edges] * 2, o.indexType, 0);
      }
      gl.disableVertexAttribArray(2);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      this.pickDirty = false;
    }

    /** The ids within ``radius`` CSS pixels of a canvas point: {center (id under the point), edge (the
     *  nearest edge's id within PICK_RADIUS), ids: Map(id -> squared distance in device pixels), dpr}. */
    pickWindow(cssX, cssY, radius) {
      const gl = this.gl;
      const none = { center: 0, edge: 0, ids: new Map(), dpr: 1 };
      if (!gl || this.lost || !this.objects.length || !this.camera) return none;
      if (this.pickDirty || this.anim) this.renderPick();
      const dpr = this.canvas.width / (this.canvas.clientWidth || 1);
      const px = Math.round(cssX * dpr);
      const py = Math.round(this.canvas.height - 1 - cssY * dpr);
      const r = Math.max(1, Math.round(radius * dpr));
      const rEdge = Math.max(1, Math.round(PICK_RADIUS * dpr));
      const x0 = Math.max(0, px - r);
      const y0 = Math.max(0, py - r);
      const x1 = Math.min(this.pick.w - 1, px + r);
      const y1 = Math.min(this.pick.h - 1, py + r);
      if (x1 < x0 || y1 < y0) return none;
      const w = x1 - x0 + 1;
      const h = y1 - y0 + 1;
      const buf = new Uint8Array(w * h * 4);
      gl.bindFramebuffer(gl.FRAMEBUFFER, this.pick.fb);
      gl.readPixels(x0, y0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, buf);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      let best = 0;
      let bestD = Infinity;
      let center = 0;
      const ids = new Map();
      for (let y = 0; y < h; y++) {
        for (let x = 0; x < w; x++) {
          const i = (y * w + x) * 4;
          const id = buf[i] | (buf[i + 1] << 8) | (buf[i + 2] << 16);
          if (!id) continue;
          const d = (x0 + x - px) ** 2 + (y0 + y - py) ** 2;
          if (d > r * r) continue;
          if (x0 + x === px && y0 + y === py) center = id;
          if (!ids.has(id) || ids.get(id) > d) ids.set(id, d);
          const entry = this.pickTable[id];
          if (entry && entry.kind === "edge" && d <= rEdge * rEdge && d < bestD) { best = id; bestD = d; }
        }
      }
      return { center, edge: best, ids, dpr };
    }

    /** What is under a point (CSS pixels in the canvas): a pickTable entry or null. Edges near the point win. */
    pickAt(cssX, cssY) {
      const win = this.pickWindow(cssX, cssY, PICK_RADIUS);
      return win.edge || win.center;
    }

    /** Is any of an edge's polyline to be seen (not hidden behind faces or cut away)? */
    edgeShown(o, e) {
      const gl = this.gl;
      if (this.pickDirty || this.anim) this.renderPick();
      const pts = this.edgePoints(o, e);
      const id = o.edgeBase + e;
      const m = this.lastMatrices || this.matrices();
      const dpr = this.canvas.width / (this.canvas.clientWidth || 1);
      const step = Math.max(1, Math.floor(pts.length / 10));
      const buf = new Uint8Array(9 * 4);
      gl.bindFramebuffer(gl.FRAMEBUFFER, this.pick.fb);
      let seen = false;
      for (let i = 0; i < pts.length && !seen; i += step) {
        const s = this.project(this.shown(o, pts[i]), m);
        if (!s) continue;
        const x = Math.round(s[0] * dpr) - 1;
        const y = Math.round(this.canvas.height - 1 - s[1] * dpr) - 1;
        if (x < 0 || y < 0 || x + 2 >= this.pick.w || y + 2 >= this.pick.h) continue;
        gl.readPixels(x, y, 3, 3, gl.RGBA, gl.UNSIGNED_BYTE, buf);
        for (let k = 0; k < 9; k++) if ((buf[k * 4] | (buf[k * 4 + 1] << 8) | (buf[k * 4 + 2] << 16)) === id) { seen = true; break; }
      }
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      return seen;
    }

    /** The model point under a canvas point (on a face or an edge), or null. */
    surfacePoint(cssX, cssY) {
      const hit = this.pickTable[this.pickAt(cssX, cssY)];
      if (!hit) return null;
      const m = this.matrices();
      const ray = this.ray(cssX, cssY, m);
      if (hit.kind === "edge") {
        const pts = this.edgePoints(hit.obj, hit.index).map((p) => this.shown(hit.obj, p));
        return VM.closestOnPolylineToRay(pts, ray.origin, ray.dir, m.dist * 4 + this.sceneSize());
      }
      if (hit.kind === "face") return this.pointOnFace(hit.obj, hit.index, cssX, cssY);
      return this.pointOnTriangles(hit.obj, 0, hit.obj.triCount, ray);
    }

    sceneSize() { return this.bounds ? len(sub(this.bounds.max, this.bounds.min)) : 1; }

    /** The object under a canvas point and the point of it that is seen there, where it is drawn (hands-on
     *  mode takes hold of a part there): {object, point} or null. */
    pointAt(cssX, cssY) {
      const win = this.pickWindow(cssX, cssY, PICK_RADIUS);
      const hit = this.pickTable[win.center] || this.pickTable[win.edge];
      if (!hit) return null;
      const o = hit.obj;
      const m = this.matrices();
      const ray = this.ray(cssX, cssY, m);
      let at = this.pointOnTriangles(o, 0, o.triCount, ray); // where the object is shown
      if (!at && hit.kind === "edge") {
        const pts = this.edgePoints(o, hit.index).map((q) => this.shown(o, q));
        at = VM.closestOnPolylineToRay(pts, ray.origin, ray.dir, m.dist * 4 + this.sceneSize());
      }
      return at ? { object: o.name, point: at } : null;
    }

    // -------------------------------------------------------------- hands-on mode (handson.js)
    /** A floor at height ``z`` (mm) with the grid and the parts' shadows on it; null takes it away. */
    setFloor(z) {
      this.floor = z === null || z === undefined ? null : z;
      this.pickDirty = true;
      this.render();
    }

    /** Highlight objects together as one thing under the pointer (the parts of one body); null: none. */
    setHoverObjects(names) {
      const next = names && names.length ? new Set(names) : null;
      const same = (!next && !this.hoverSet) || (next && this.hoverSet && next.size === this.hoverSet.size
        && [...next].every((n) => this.hoverSet.has(n)));
      if (same) return;
      this.hoverSet = next;
      this.render();
    }

    /** Hand the pointer over the model to ``handler`` (hands-on mode), or take it back with null:
     *  {pointerDown(x, y, event) -> true when it takes this drag, pointerMove(x, y), pointerUp(),
     *  wheel(delta) -> true when it used it, hover(x, y) (no arguments: the pointer left), escape(),
     *  overlay(matrices, svg) (its drawing over the view), modelChanged(), modelGone(), and if it has them
     *  click(x, y) (a click that was no drag) and replaced() (another handler takes over)}. While it is set,
     *  clicks do not select, and the section plane and measuring are off (they show the model as designed). */
    setInteraction(handler) {
      const before = this.interaction;
      if (handler && before && before !== handler && before.replaced) before.replaced();
      if (handler) {
        if (this.measure.on) this.setMeasure(false);
        if (this.section.on) this.setSection(false);
      }
      this.interaction = handler || null;
      this.setHover(0);
      this.canvas.style.cursor = "";
      this.toolsChanged();
      this.render();
    }

    /** Draw now, not in the next frame (hands-on mode calls this from its own frame). */
    renderNow(now) {
      if (this.frame) { cancelAnimationFrame(this.frame); this.frame = 0; }
      this.draw(now === undefined ? performance.now() : now);
    }

    // -------------------------------------------------------------- selection
    /** [{object, label, elements, points}] in the order the user picked them; ``points`` holds, per picked
     *  face, the point on it that was clicked (model coordinates). */
    selection() {
      return [...this.selected.entries()].map(([object, s]) => ({
        object, label: s.label, elements: [...s.elements], points: Object.fromEntries(s.points) }));
    }

    /** A shown face as {center, normal, planar, area}: area-weighted from its triangles. Null if not shown. */
    faceInfo(name, element) {
      const o = this.objects.find((x) => x.name === name);
      const f = /^Face\d+$/.test(element) ? Number(element.slice(4)) - 1 : -1;
      if (!o || f < 0 || f >= o.faces) return null;
      const p = o.positions;
      const at = (v) => [p[v * 3], p[v * 3 + 1], p[v * 3 + 2]];
      let area = 0;
      let center = [0, 0, 0];
      let sum = [0, 0, 0];
      const normals = [];
      for (let t = o.faceTris[f]; t < o.faceTris[f + 1]; t++) {
        const a = at(o.indices[t * 3]);
        const b = at(o.indices[t * 3 + 1]);
        const c = at(o.indices[t * 3 + 2]);
        const n = cross(sub(b, a), sub(c, a));
        const w = len(n) / 2;
        if (w <= 0) continue;
        area += w;
        center = add(center, scale(add(add(a, b), c), w / 3));
        sum = add(sum, n);
        normals.push(scale(n, 1 / (2 * w)));
      }
      if (area <= 0) return null;
      const normal = norm(sum);
      // flat when every triangle faces the same way (a cylinder's or a fillet's triangles do not)
      const planar = len(sum) > 1e-12 && normals.every((n) => Math.abs(dot(n, normal)) > 0.9999);
      return { center: scale(center, 1 / area), normal, planar, area };
    }

    /** Where the line of sight through a canvas point (CSS pixels) meets face ``f`` of ``o``, nearest the eye.
     *  ``modelled``: the point in the model's coordinates even while ``o`` is shown moved (see setPoses). */
    pointOnFace(o, f, cssX, cssY, modelled) {
      return this.pointOnTriangles(o, o.faceTris[f], o.faceTris[f + 1], this.ray(cssX, cssY), modelled);
    }

    /** Where a line of sight first meets triangles t0..t1 of ``o`` on the side the section keeps, or null:
     *  the point where it is shown, or with ``modelled`` where the model has it (the same unless ``o`` is
     *  shown moved). */
    pointOnTriangles(o, t0, t1, ray, modelled) {
      const pose = this.pose(o);
      let { origin, dir } = ray;
      if (pose) { // into the object's own frame: the inverse of a rigid motion
        const rel = sub(origin, [pose[12], pose[13], pose[14]]);
        const back = (v) => [pose[0] * v[0] + pose[1] * v[1] + pose[2] * v[2], pose[4] * v[0] + pose[5] * v[1] + pose[6] * v[2],
          pose[8] * v[0] + pose[9] * v[1] + pose[10] * v[2]];
        origin = back(rel);
        dir = back(dir);
      }
      const clip = this.clipPlane();
      const p = o.positions;
      const at = (v) => [p[v * 3], p[v * 3 + 1], p[v * 3 + 2]];
      let best = null;
      let bestT = Infinity;
      for (let t = t0; t < t1; t++) { // Moller-Trumbore, both sides
        const a = at(o.indices[t * 3]);
        const e1 = sub(at(o.indices[t * 3 + 1]), a);
        const e2 = sub(at(o.indices[t * 3 + 2]), a);
        const pv = cross(dir, e2);
        const det = dot(e1, pv);
        if (Math.abs(det) < 1e-12) continue;
        const tv = sub(origin, a);
        const bu = dot(tv, pv) / det;
        if (bu < -1e-6 || bu > 1 + 1e-6) continue;
        const qv = cross(tv, e1);
        const bv = dot(dir, qv) / det;
        if (bv < -1e-6 || bu + bv > 1 + 1e-6) continue;
        const d = dot(e2, qv) / det;
        if (d >= bestT) continue;
        const hit = add(a, add(scale(e1, bu), scale(e2, bv)));
        if (clip && dot(clip, this.shown(o, hit)) > clip[3] + 1e-6 * this.sceneSize()) continue; // cut away
        bestT = d;
        best = hit;
      }
      return best && pose && !modelled ? this.shown(o, best) : best;
    }

    /** What was picked last and is still selected, {object, label, element (null: the whole object)},
     *  or null: the Properties panel shows this one. */
    current() {
      for (let i = this.picks.length - 1; i >= 0; i--) {
        const [object, element] = this.picks[i];
        if (this.isSelected(object, element)) return { object, label: this.selected.get(object).label, element };
      }
      const last = [...this.selected.entries()].pop(); // a selection without a recorded pick: its last item
      if (!last) return null;
      const elements = [...last[1].elements];
      return { object: last[0], label: last[1].label, element: elements.length ? elements[elements.length - 1] : null };
    }

    isSelected(object, element) {
      const s = this.selected.get(object);
      return !!s && (element ? s.elements.has(element) : !s.elements.size);
    }

    picked(object, element) {
      this.picks = this.picks.filter(([o, e]) => !(o === object && e === element));
      this.picks.push([object, element]);
    }

    clearSelection() {
      if (!this.selected.size) return;
      this.selected.clear();
      this.emitSelection();
      this.render();
    }

    deselectObject(name) {
      if (this.selected.delete(name)) { this.emitSelection(); this.render(); }
    }

    /** Select a whole object, shown or not (from the design tree). A plain click on the only
     *  selected object deselects it; with ``additive`` the object is added or removed. */
    selectObject(name, label, additive) {
      const current = this.selected.get(name);
      if (!additive) {
        const only = current && !current.elements.size && this.selected.size === 1;
        this.selected.clear();
        if (!only) this.selected.set(name, { label, elements: new Set(), points: new Map() });
      } else if (current) {
        this.selected.delete(name);
      } else {
        this.selected.set(name, { label, elements: new Set(), points: new Map() });
      }
      if (this.isSelected(name, null)) this.picked(name, null);
      this.emitSelection();
      this.render();
    }

    /** Show faces and edges in a warning colour without selecting them, e.g. the faces of a
     *  manufacturability issue: {object name: ["Face3", "Edge7"]} ([]: the whole object); null clears. */
    // -------------------------------------------------------------- analysis results
    /** Colour a part by an analysis result (GET /results: {object, title, unit, lo, hi, bands, peak,
     *  peak_label, positions, indices, values}), drawn in place of its surface; null takes it away. A new
     *  result (another id) is shown even when the user turned the last one off. */
    setResults(data) {
      const gl = this.gl;
      const old = this.result;
      if (old && old.gl && gl && !this.lost) for (const b of Object.values(old.gl)) gl.deleteBuffer(b);
      this.result = null;
      if (data && gl && !this.lost) {
        const pos = decode(data.positions, Float32Array);
        const idx = decode(data.indices, Uint32Array);
        const vals = decode(data.values, Float32Array);
        if (this.uint32 || pos.length / 3 <= 65535) {
          this.result = {
            src: data, id: data.id, object: data.object, count: idx.length,
            indexType: this.uint32 ? gl.UNSIGNED_INT : gl.UNSIGNED_SHORT,
            bands: new Float32Array([].concat(...data.bands)),
            gl: {
              pos: this.buffer(gl.ARRAY_BUFFER, pos),
              nrm: this.buffer(gl.ARRAY_BUFFER, vertexNormals(pos, idx)),
              val: this.buffer(gl.ARRAY_BUFFER, vals),
              idx: this.buffer(gl.ELEMENT_ARRAY_BUFFER, this.uint32 ? idx : Uint16Array.from(idx)),
            },
          };
        }
      }
      if (this.result && (!old || old.id !== this.result.id)) this.resultOn = true;
      this.renderResultPanel();
      this.render();
    }

    /** Show (true) or hide (false) the result colours; the part keeps its own colours while hidden. */
    setResultsShown(on) {
      this.resultOn = !!on;
      this.renderResultPanel();
      this.render();
    }

    resultShown(o) {
      return !!(this.result && this.resultOn && this.result.object === o.name);
    }

    drawResult(m, clip, o) {
      const gl = this.gl;
      const r = this.result;
      const P = this.programs.result;
      gl.useProgram(P.p);
      gl.uniformMatrix4fv(P.u.u_mvp, false, m.mvp);
      this.setModel(P, o);
      gl.uniformMatrix4fv(P.u.u_view, false, m.view);
      gl.uniform1f(P.u.u_persp, m.persp ? 1 : 0);
      gl.uniform3fv(P.u.u_bands, r.bands);
      gl.uniform1f(P.u.u_lo, r.src.lo);
      gl.uniform1f(P.u.u_hi, r.src.hi);
      this.setClip(P, clip);
      gl.bindBuffer(gl.ARRAY_BUFFER, r.gl.pos);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
      gl.bindBuffer(gl.ARRAY_BUFFER, r.gl.nrm);
      gl.enableVertexAttribArray(1);
      gl.vertexAttribPointer(1, 3, gl.FLOAT, false, 0, 0);
      gl.bindBuffer(gl.ARRAY_BUFFER, r.gl.val);
      gl.enableVertexAttribArray(2);
      gl.vertexAttribPointer(2, 1, gl.FLOAT, false, 0, 0);
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, r.gl.idx);
      gl.drawElements(gl.TRIANGLES, r.count, r.indexType, 0);
      gl.disableVertexAttribArray(1);
      gl.disableVertexAttribArray(2);
      gl.useProgram(this.programs.surface.p); // the other surfaces go on with theirs
    }

    buildResultPanel() {
      const ui = {};
      ui.panel = el("div", { class: "viewer-panel result-panel", role: "region", "aria-label": "Analysis result" });
      ui.panel.hidden = true;
      ui.title = el("span", { class: "vp-title" });
      const close = el("button", { type: "button", class: "vp-icon", "aria-label": "Hide the result colours",
        title: "Back to the part's own colours", text: "✕" });
      close.addEventListener("click", () => this.setResultsShown(false));
      ui.panel.append(el("div", { class: "vp-head" }, ui.title, close));
      ui.what = el("div", { class: "vp-what" });
      ui.scale = el("div", { class: "rp-scale" });
      ui.panel.append(el("div", { class: "vp-body" }, ui.what, ui.scale));
      ui.show = el("button", { type: "button", class: "vp-btn result-show" });
      ui.show.hidden = true;
      ui.show.addEventListener("click", () => this.setResultsShown(true));
      this.hud.append(ui.panel, ui.show);
      this.resultUI = ui;
      this.peakLabel = el("div", { class: "viewer-peak" });
      this.peakLabel.hidden = true;
      this.container.append(this.peakLabel);
    }

    renderResultPanel() {
      const ui = this.resultUI;
      const r = this.result;
      ui.panel.hidden = !r || !this.resultOn;
      ui.show.hidden = !r || this.resultOn;
      if (!r) return;
      const d = r.src;
      ui.show.textContent = `Show ${d.title.split(" (")[0]}`;
      ui.show.title = `Colour ${d.label || d.object} by the last analysis again`;
      ui.title.textContent = d.title;
      ui.what.textContent = `${d.label || d.object}: ${d.peak_label}`;
      ui.scale.textContent = "";
      const n = d.bands.length;
      for (let k = n - 1; k >= 0; k--) {
        const a = d.lo + (d.hi - d.lo) * k / n;
        const b = d.lo + (d.hi - d.lo) * (k + 1) / n;
        const sw = el("span", { class: "rp-swatch" });
        sw.style.background = `rgb(${d.bands[k].map((c) => Math.round(c * 255)).join(",")})`;
        ui.scale.append(el("div", { class: "rp-row" }, sw, el("span", { text: `${formatResult(a)} – ${formatResult(b)}` })));
      }
      ui.scale.append(el("div", { class: "rp-unit", text: d.unit }));
    }

    /** The marker at the result's maximum (a ring and its value), where the part is shown. */
    updateResultMarker(m) {
      const r = this.result;
      const o = r && this.objects.find((x) => x.name === r.object);
      this.peakLabel.hidden = true;
      if (!r || !this.resultOn || !r.src.peak || !o || this.hidden.has(o.name)) return;
      const s = this.project(this.shown(o, r.src.peak), m);
      if (!s) return;
      this.overlay.append(svg("circle", { cx: s[0].toFixed(1), cy: s[1].toFixed(1), r: 7, class: "rm-ring-halo" }));
      this.overlay.append(svg("circle", { cx: s[0].toFixed(1), cy: s[1].toFixed(1), r: 7, class: "rm-ring" }));
      this.overlay.append(svg("circle", { cx: s[0].toFixed(1), cy: s[1].toFixed(1), r: 2, class: "rm-dot" }));
      this.peakLabel.textContent = r.src.peak_label;
      this.peakLabel.classList.toggle("left", s[0] > this.canvas.clientWidth - 140);
      this.peakLabel.style.left = `${s[0]}px`;
      this.peakLabel.style.top = `${s[1]}px`;
      this.peakLabel.hidden = false;
    }

    setMarks(marks) {
      this.marks = new Map(Object.entries(marks || {}).map(([name, els]) => [name, new Set(els)]));
      this.render();
    }

    /** Zoom to the marked faces and edges (see setMarks), turning the view towards faces that look away. */
    fitMarks() {
      let direction = null;
      if (this.camera) {
        let n = [0, 0, 0];
        for (const [name, els] of this.marks) {
          for (const el of els) {
            const f = el.startsWith("Face") ? this.faceInfo(name, el) : null;
            if (f) n = add(n, scale(f.normal, f.area));
          }
        }
        const d = this.camera.direction;
        if (len(n) > 1e-9 && dot(norm(n), d) < 0.3) {
          n = norm(n);
          const side = sub(d, scale(n, dot(d, n)));
          direction = norm(add(scale(n, 1.5), len(side) > 1e-6 ? norm(side) : [0.7, -0.7, 0]));
        }
      }
      return this.fitSelection(new Map([...this.marks].map(([name, els]) => [name, { elements: els }])), direction);
    }

    /** Highlight an object as if the pointer were over it (null: none). */
    hoverObject(name) {
      if (name === this.hoverName) return;
      this.hoverName = name;
      this.render();
    }

    /** Select what a pick id names; ``at`` is the canvas point clicked (CSS pixels), kept for faces. */
    selectId(id, additive, at) {
      const hit = this.pickTable[id];
      if (!hit) {
        if (!additive && !this.onPick) this.clearSelection();
        return;
      }
      const o = hit.obj;
      const element = hit.kind === "face" ? `Face${hit.index + 1}` : hit.kind === "edge" ? `Edge${hit.index + 1}` : null;
      const point = hit.kind === "face" && at ? this.pointOnFace(o, hit.index, at[0], at[1], true) : null;
      if (this.onPick && this.onPick(o, element, point)) return;
      const entry = () => {
        const points = new Map();
        if (point) points.set(element, point);
        return { label: o.label, elements: new Set(element ? [element] : []), points };
      };
      const current = this.selected.get(o.name);
      const has = current && (element ? current.elements.has(element) : true);
      if (!additive) {
        const only = has && this.selected.size === 1 && (element ? current.elements.size === 1 : true);
        this.selected.clear();
        if (!only) this.selected.set(o.name, entry());
      } else if (has) {
        if (element) { current.elements.delete(element); current.points.delete(element); }
        if (!element || !current.elements.size) this.selected.delete(o.name);
      } else if (current) {
        current.elements.add(element);
        if (point) current.points.set(element, point);
      } else {
        this.selected.set(o.name, entry());
      }
      if (this.isSelected(o.name, element)) this.picked(o.name, element);
      this.emitSelection();
      this.render();
    }

    emitSelection() {
      this.picks = this.picks.filter(([o, e]) => this.isSelected(o, e));
      if (this.section.on) this.updateSectionPanel();
      if (this.options.onSelectionChange) this.options.onSelectionChange(this.selection());
    }

    setHover(id) {
      if (id === this.hover) return;
      this.hover = id;
      const hit = this.pickTable[id];
      if (hit) {
        const what = hit.kind === "face" ? `Face${hit.index + 1}` : hit.kind === "edge" ? `Edge${hit.index + 1}` : "";
        this.label.textContent = what ? `${hit.obj.label} · ${what}` : hit.obj.label;
        this.label.hidden = false;
        this.canvas.style.cursor = this.measure.on ? "crosshair" : "pointer";
      } else {
        this.label.hidden = true;
        this.canvas.style.cursor = "";
      }
      this.render();
    }

    // -------------------------------------------------------------- input
    wireInput() {
      const c = this.canvas;
      const pointers = new Map();
      let drag = null;
      let hoverQueued = false;
      let lastHover = null;
      let lastWheel = 0;
      const local = (e) => { const rect = c.getBoundingClientRect(); return [e.clientX - rect.left, e.clientY - rect.top]; };

      c.addEventListener("contextmenu", (e) => e.preventDefault());
      c.addEventListener("pointerdown", (e) => {
        if (!this.camera) return;
        if (drag && drag.held) return; // a hand is on a part: other fingers and buttons wait
        c.setPointerCapture(e.pointerId);
        c.focus({ preventScroll: true });
        pointers.set(e.pointerId, local(e));
        this.anim = null;
        const panning = e.button === 2 || e.button === 1 || (e.button === 0 && (e.ctrlKey || e.altKey));
        // hands-on mode: a press on a part that can move takes hold of it; anywhere else it turns the view
        const held = !!this.interaction && !panning && e.button === 0 && pointers.size === 1
          && !!this.interaction.pointerDown(...local(e), e);
        drag = { start: local(e), last: local(e), moved: 0, panning, button: e.button, time: performance.now(),
          held, id: e.pointerId };
        this.setHover(0);
        this.setMeasureHover(null);
      });
      c.addEventListener("pointermove", (e) => {
        const p = local(e);
        if (drag && drag.held) {
          if (e.pointerId === drag.id && this.interaction) this.interaction.pointerMove(p[0], p[1], e);
          return;
        }
        if (!drag || !pointers.has(e.pointerId)) {
          lastHover = p;
          if (!hoverQueued && e.pointerType !== "touch") {
            hoverQueued = true;
            requestAnimationFrame(() => { hoverQueued = false; if (lastHover && !drag) this.hoverAt(...lastHover); });
          }
          return;
        }
        const prev = pointers.get(e.pointerId);
        pointers.set(e.pointerId, p);
        if (pointers.size === 2) { // pinch: zoom and pan around the midpoint
          const [a, b] = [...pointers.values()];
          const other = [...pointers.entries()].find(([id]) => id !== e.pointerId)[1];
          const before = Math.hypot(prev[0] - other[0], prev[1] - other[1]);
          const after = Math.hypot(a[0] - b[0], a[1] - b[1]);
          const mid = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
          if (before > 0 && after > 0) this.zoom(before / after, mid[0], mid[1]);
          this.pan((p[0] - prev[0]) / 2, (p[1] - prev[1]) / 2);
          drag.moved += 10;
        } else {
          const dx = p[0] - drag.last[0];
          const dy = p[1] - drag.last[1];
          drag.moved += Math.abs(dx) + Math.abs(dy);
          if (drag.moved > 3) {
            if (drag.panning) this.pan(dx, dy); else this.orbit(dx, dy);
          }
        }
        drag.last = p;
        this.pickDirty = true;
        this.render();
      });
      const end = (e) => {
        if (!pointers.has(e.pointerId)) return;
        if (drag && drag.held) {
          if (e.pointerId !== drag.id) return;
          pointers.clear();
          drag = null;
          if (this.interaction) this.interaction.pointerUp();
          return;
        }
        pointers.delete(e.pointerId);
        if (drag && !pointers.size) {
          const click = drag.moved <= 3 && drag.button === 0 && e.type === "pointerup";
          const additive = e.shiftKey || e.metaKey;
          drag = null;
          if (this.interaction) { // hands-on mode: the parts are for handling, not for selecting
            if (click && this.interaction.click) this.interaction.click(...local(e));
            return;
          }
          if (click && this.measure.on) this.measureClick(...local(e));
          else if (click) this.selectId(this.pickAt(...local(e)), additive, local(e));
        }
      };
      c.addEventListener("pointerup", end);
      c.addEventListener("pointercancel", end);
      c.addEventListener("pointerleave", () => {
        if (drag) return;
        lastHover = null;
        this.setHover(0);
        this.setMeasureHover(null);
        if (this.interaction) this.interaction.hover();
      });
      c.addEventListener("wheel", (e) => {
        if (!this.camera) return;
        e.preventDefault();
        const unit = e.deltaMode === 1 ? 30 : e.deltaMode === 2 ? 300 : 1;
        // hands-on mode: with a part in the hand, scrolling brings it nearer or pushes it away
        if (drag && drag.held) { if (this.interaction) this.interaction.wheel(e.deltaY * unit); return; }
        const factor = Math.exp(Math.max(-300, Math.min(300, e.deltaY * unit)) * 0.0015);
        this.anim = null;
        // at the start of a scroll, zoom towards the model point under the cursor (not just the screen point)
        const now = performance.now();
        if (now - lastWheel > 300) this.focusAt(...local(e));
        lastWheel = now;
        this.zoom(factor, ...local(e));
        this.pickDirty = true;
        this.render();
      }, { passive: false });
      c.addEventListener("keydown", (e) => {
        if (e.ctrlKey || e.metaKey || e.altKey) return;
        if (e.key === "Escape" && this.interaction) {
          this.interaction.escape();
          e.preventDefault();
        } else if (e.key === "Escape" && this.measure.on) {
          this.escapeMeasure();
          e.preventDefault();
        } else if ((e.key === "h" || e.key === "H") && this.options.onHandsOn) {
          this.options.onHandsOn();
          e.preventDefault();
        } else if (e.key === "f" || e.key === "F") { this.fit(); e.preventDefault(); } else if (VIEW_KEYS[e.key]) {
          this.setView(VIEW_KEYS[e.key]);
          e.preventDefault();
        } else if (e.key === "m" || e.key === "M") {
          this.setMeasure(!this.measure.on);
          e.preventDefault();
        } else if (e.key === "g" || e.key === "G") {
          this.setGrid(!this.gridOn);
          e.preventDefault();
        } else if (e.key === "p" || e.key === "P") {
          this.setProjection(this.projection === "perspective" ? "orthographic" : "perspective");
          e.preventDefault();
        }
      });
      // Esc elsewhere on the page (not in a field, menu or dialog) ends a measurement, or hands-on mode,
      // before anything else
      window.addEventListener("keydown", (e) => {
        if (e.key !== "Escape" || !(this.measure.on || this.interaction) || e.defaultPrevented || e.target === c) return;
        const t = e.target;
        const own = this.interaction && t && t.closest && t.closest(".handson-panel"); // its own boxes and lists
        if (!own && t && t.closest && t.closest("input, textarea, select, [contenteditable=true], dialog")) return;
        if (document.querySelector("dialog[open], .menu:not([hidden]), .ribbon-pop")) return;
        if (!this.container.offsetParent) return; // the 3D view is hidden
        if (this.interaction) this.interaction.escape(); else this.escapeMeasure();
        e.preventDefault();
      }, true);
    }

    hoverAt(x, y) {
      if (this.interaction) { this.interaction.hover(x, y); return; }
      if (!this.measure.on) { this.setHover(this.pickAt(x, y)); return; }
      const snap = this.measureCandidate(x, y);
      this.setHover(snap.id);
      this.setMeasureHover(snap.kind ? snap : null);
    }

    // -------------------------------------------------------------- tools
    /** The view's tools, for the page's buttons: {grid, projection, section, measure, handsOn}. */
    tools() {
      return { grid: this.gridOn, projection: this.projection, section: this.section.on, measure: this.measure.on,
        environment: this.env.id || "plain", environmentName: this.env.name || "Plain",
        handsOn: !!this.interaction && !this.interaction.moveTool };
    }

    toolsChanged() {
      if (this.options.onToolChange) this.options.onToolChange(this.tools());
    }

    setGrid(on) {
      this.gridOn = !!on;
      this.pickDirty = true;
      this.toolsChanged();
      this.render();
    }

    // -------------------------------------------------------------- overlays: cube, triad, grid label
    drawOverlays(m) {
      const shown = !!m;
      if (this.onOverlay) this.onOverlay(m);
      this.cube.hidden = !shown;
      this.triad.hidden = !shown;
      this.gridLabel.hidden = !shown || !this.gridShown() || !this.grid || !this.grid.fade;
      if (!shown) {
        this.cubeSig = "";
        this.overlay.textContent = "";
        this.dimLabel.hidden = true;
        this.snapLabel.hidden = true;
        this.peakLabel.hidden = true;
        return;
      }
      this.updateCube(m);
      this.updateTriad(m);
      if (!this.gridLabel.hidden) {
        const g = this.grid;
        const floor = this.floor !== null;
        this.gridLabel.textContent = `${floor ? "Floor" : "Grid"} ${VM.num(g.minor)} mm`;
        this.gridLabel.title = `${floor ? `The floor the parts rest on (z = ${VM.num(this.floor)} mm)` : "Grid on the XY plane (z = 0)"}`
          + `: lines every ${VM.num(g.minor)} mm, darker every ${VM.num(g.major)} mm`;
      }
      this.updateMeasureOverlay(m);
      this.updateResultMarker(m);
      if (this.interaction) this.interaction.overlay(m, this.overlay);
    }

    buildCube() {
      const size = 128;
      this.cube = svg("svg", { class: "viewer-cube", width: size, height: size, viewBox: `0 0 ${size} ${size}`, role: "group",
        "aria-label": "View cube: click a face, edge or corner to look from there, or drag it to turn the view" });
      this.cube.hidden = true;
      this.container.append(this.cube);
      this.cubeSig = "";
      let drag = null;
      const hot = (key) => {
        for (const n of this.cube.querySelectorAll("[data-key]")) n.classList.toggle("hot", n.dataset.key === key);
      };
      this.cube.addEventListener("pointerover", (e) => {
        const cell = e.target.closest && e.target.closest("[data-key]");
        hot(cell ? cell.dataset.key : null);
      });
      this.cube.addEventListener("pointerleave", () => hot(null));
      this.cube.addEventListener("pointerdown", (e) => {
        if (!this.camera || e.button !== 0) return;
        e.preventDefault();
        this.cube.setPointerCapture(e.pointerId);
        drag = { x: e.clientX, y: e.clientY, moved: 0, key: (e.target.closest("[data-key]") || {}).dataset };
        drag.key = drag.key ? drag.key.key : null;
      });
      this.cube.addEventListener("pointermove", (e) => {
        if (!drag) return;
        const dx = e.clientX - drag.x;
        const dy = e.clientY - drag.y;
        drag.moved += Math.abs(dx) + Math.abs(dy);
        drag.x = e.clientX;
        drag.y = e.clientY;
        if (drag.moved > 3) {
          this.anim = null;
          this.orbit(dx * 1.5, dy * 1.5);
          this.pickDirty = true;
          this.render();
        }
      });
      const end = (e) => {
        if (!drag) return;
        const { moved, key } = drag;
        drag = null;
        if (e.type === "pointerup" && moved <= 3 && key) this.viewFromCube(key);
      };
      this.cube.addEventListener("pointerup", end);
      this.cube.addEventListener("pointercancel", end);
    }

    /** Look from a cube region ("0,-1,1": the top front edge); the six faces and the iso corner are the
     *  standard views (as the buttons and the keys 0 to 6), with the model fitted as they do. */
    viewFromCube(key) {
      if (!this.camera) return;
      const v = VM.regionView(key);
      if (v.view) this.setView(v.view);
      else this.animateTo(this.fitted(v.direction, v.up));
    }

    updateCube(m) {
      const sig = [...m.r, ...m.u].map((x) => x.toFixed(4)).join(",");
      if (sig === this.cubeSig) return;
      this.cubeSig = sig;
      const dark = this.dark && this.dark.matches;
      const geo = VM.cubeGeometry(m.r, m.u, scale(m.f, -1), 37, 64, 64);
      const frag = document.createDocumentFragment();
      for (const cell of geo.cells) {
        const light = dark ? [52 + 40 * cell.shade, 58 + 42 * cell.shade, 70 + 46 * cell.shade]
          : [196 + 56 * cell.shade, 204 + 50 * cell.shade, 216 + 38 * cell.shade];
        const shade = cell.kind === "face" ? 1 : 0.93;
        const poly = svg("polygon", { points: cell.points.map((p) => p.map((x) => x.toFixed(2)).join(",")).join(" "),
          class: `cube-cell cube-${cell.kind}`, "data-key": cell.key,
          fill: `rgb(${light.map((x) => Math.round(Math.min(255, x * shade))).join(",")})` });
        const title = svg("title");
        title.textContent = VM.regionName(cell.key);
        poly.append(title);
        frag.append(poly);
      }
      for (const label of geo.labels) {
        if (label.facing < 0.2) continue;
        const text = svg("text", { class: "cube-label", transform: `matrix(${label.matrix.map((x) => x.toFixed(4)).join(" ")})`,
          "text-anchor": "middle", "dominant-baseline": "central" });
        text.textContent = label.text;
        frag.append(text);
      }
      this.cube.textContent = "";
      this.cube.append(frag);
    }

    buildTriad() {
      this.triad = svg("svg", { class: "viewer-triad", width: 64, height: 64, viewBox: "0 0 64 64", "aria-hidden": "true" });
      this.triad.hidden = true;
      this.gridLabel = el("div", { class: "viewer-grid-label" });
      this.gridLabel.hidden = true;
      this.container.append(this.triad, this.gridLabel);
    }

    updateTriad(m) {
      const axes = [[[1, 0, 0], "X", "x"], [[0, 1, 0], "Y", "y"], [[0, 0, 1], "Z", "z"]]
        .sort((a, b) => dot(b[0], m.f) - dot(a[0], m.f)); // the farthest first
      this.triad.textContent = "";
      for (const [axis, name, cls] of axes) {
        const x = dot(axis, m.r);
        const y = -dot(axis, m.u);
        this.triad.append(svg("line", { x1: 32, y1: 32, x2: (32 + x * 20).toFixed(2), y2: (32 + y * 20).toFixed(2), class: `triad-${cls}` }));
        const t = svg("text", { x: (32 + x * 27).toFixed(2), y: (32 + y * 27).toFixed(2), class: `triad-label triad-${cls}`,
          "text-anchor": "middle", "dominant-baseline": "central" });
        t.textContent = name;
        this.triad.append(t);
      }
    }

    // -------------------------------------------------------------- section plane
    buildSectionPanel() {
      const ui = {};
      ui.panel = el("div", { class: "viewer-panel section-panel", role: "group", "aria-label": "Section plane" });
      ui.panel.hidden = true;
      const head = el("div", { class: "vp-head" }, el("span", { class: "vp-title", text: "Section" }));
      const close = el("button", { type: "button", class: "vp-icon", "aria-label": "Turn the section off", title: "Turn the section off", text: "✕" });
      close.addEventListener("click", () => this.setSection(false));
      head.append(close);
      ui.modes = {};
      const seg = el("div", { class: "vp-seg", role: "group", "aria-label": "Cut across" });
      for (const [mode, text, title] of [["x", "X", "Cut across X (a plane parallel to YZ)"], ["y", "Y", "Cut across Y (a plane parallel to XZ)"],
        ["z", "Z", "Cut across Z (a plane parallel to XY)"], ["face", "Face", "Cut along the plane of the selected flat face"]]) {
        const b = el("button", { type: "button", class: "vp-btn", "aria-pressed": "false", title, text });
        b.addEventListener("click", () => this.setSection({ mode }));
        ui.modes[mode] = b;
        seg.append(b);
      }
      ui.flip = el("button", { type: "button", class: "vp-btn", "aria-pressed": "false", title: "Keep the other side of the plane", text: "Flip" });
      ui.flip.addEventListener("click", () => this.setSection({ flip: !this.section.flip }));
      seg.append(ui.flip);
      ui.axis = el("span", { class: "vp-axis" });
      ui.range = el("input", { type: "range", class: "vp-range", "aria-label": "Section offset in mm" });
      ui.number = el("input", { type: "number", class: "vp-number", "aria-label": "Section offset in mm" });
      ui.range.addEventListener("input", () => this.setSection({ offset: this.section.base + Number(ui.range.value) }));
      ui.number.addEventListener("change", () => {
        const v = Number(ui.number.value);
        if (Number.isFinite(v)) this.setSection({ offset: this.section.base + v });
      });
      const row = el("label", { class: "vp-row" }, ui.axis, ui.range, ui.number, el("span", { class: "vp-unit", text: "mm" }));
      ui.panel.append(head, seg, row);
      this.hud.append(ui.panel);
      this.sectionUI = ui;
    }

    /** A flat face to cut along: the selected one (or the last measured one): {normal, center} or null. */
    selectedPlanarFace() {
      const cur = this.current();
      if (cur && cur.element && /^Face\d+$/.test(cur.element)) {
        const f = this.faceInfo(cur.object, cur.element);
        if (f && f.planar) return f;
      }
      for (let i = this.measure.picks.length - 1; i >= 0; i--) {
        const p = this.measure.picks[i];
        if (p.kind === "face" && p.face && p.face.planar) return p.face;
      }
      return null;
    }

    /** Turn the section plane on (true or options) or off (false). Options: {mode: "x"|"y"|"z"|"face",
     *  offset (mm along the plane's normal), flip}. A new plane cuts away the half nearer the camera. */
    setSection(opts) {
      const s = this.section;
      if (opts && this.interaction) this.interaction.escape(true); // the section shows the model as designed
      if (!opts) {
        s.on = false;
      } else {
        const o = opts === true ? {} : opts;
        const fresh = !s.on;
        s.on = true;
        if (o.mode || fresh) this.sectionMode(o.mode || s.mode, fresh && !o.mode);
        if (o.flip !== undefined) s.flip = !!o.flip;
        if (o.offset !== undefined && Number.isFinite(Number(o.offset))) s.offset = Number(o.offset);
      }
      this.pickDirty = true;
      this.updateSectionPanel();
      this.toolsChanged();
      this.render();
    }

    sectionMode(mode, keep) {
      const s = this.section;
      const face = mode === "face" ? this.selectedPlanarFace() : null;
      if (mode === "face" && !face) mode = s.mode === "face" ? "x" : s.mode;
      if (face) {
        s.mode = "face";
        s.normal = face.normal;
        s.base = dot(face.normal, face.center);
        s.offset = s.base; // at the face: move it into the part to see the cut
        s.flip = false;
        return;
      }
      const normal = { x: [1, 0, 0], y: [0, 1, 0], z: [0, 0, 1] }[mode] || [1, 0, 0];
      const [lo, hi] = this.bounds ? VM.planeRange(normal, this.bounds) : [0, 0];
      // turned on again: the plane stays where it was if it still cuts the model
      const same = keep && s.placed && s.mode === mode && s.offset > lo && s.offset < hi;
      s.mode = mode;
      s.normal = normal;
      s.base = 0;
      s.placed = true;
      if (!same) {
        s.offset = (lo + hi) / 2;
        // cut away the half facing the camera, so the cut is in view
        s.flip = this.camera ? dot(normal, this.camera.direction) < 0 : false;
      }
    }

    updateSectionPanel() {
      const ui = this.sectionUI;
      const s = this.section;
      ui.panel.hidden = !s.on;
      if (!s.on) return;
      for (const [mode, b] of Object.entries(ui.modes)) b.setAttribute("aria-pressed", String(s.mode === mode));
      const canFace = !!this.selectedPlanarFace();
      ui.modes.face.disabled = !canFace && s.mode !== "face";
      ui.modes.face.title = canFace || s.mode === "face" ? "Cut along the plane of the selected flat face" : "Select a flat face first";
      ui.flip.setAttribute("aria-pressed", String(s.flip));
      ui.axis.textContent = s.mode === "face" ? "Offset" : `${s.mode.toUpperCase()} =`;
      const [lo, hi] = this.bounds ? VM.planeRange(s.normal, this.bounds) : [s.offset - 1, s.offset + 1];
      const pad = Math.max(hi - lo, 1e-3) * 0.02;
      const step = 10 ** Math.floor(Math.log10(Math.max(hi - lo, 1e-3) / 400));
      const min = Math.min(lo - pad, s.offset) - s.base;
      const max = Math.max(hi + pad, s.offset) - s.base;
      for (const input of [ui.range, ui.number]) {
        input.min = String(Number(min.toFixed(6)));
        input.max = String(Number(max.toFixed(6)));
        input.step = String(step);
      }
      ui.range.value = String(s.offset - s.base);
      if (document.activeElement !== ui.number) ui.number.value = VM.num(s.offset - s.base, Math.max(0, -Math.floor(Math.log10(step))));
    }

    // -------------------------------------------------------------- measuring
    buildMeasurePanel() {
      const ui = {};
      ui.panel = el("div", { class: "viewer-panel measure-panel", role: "region", "aria-label": "Measurement" });
      ui.panel.hidden = true;
      const head = el("div", { class: "vp-head" }, el("span", { class: "vp-title", text: "Measure" }));
      ui.clear = el("button", { type: "button", class: "vp-btn", title: "Start a new measurement (Esc)", text: "Clear" });
      ui.clear.addEventListener("click", () => this.clearMeasure());
      const close = el("button", { type: "button", class: "vp-icon", "aria-label": "Stop measuring", title: "Stop measuring (M)", text: "✕" });
      close.addEventListener("click", () => this.setMeasure(false));
      head.append(ui.clear, close);
      ui.body = el("div", { class: "vp-body", "aria-live": "polite" });
      ui.panel.append(head, ui.body);
      this.hud.append(ui.panel);
      this.measureUI = ui;
      // labels in the view: the measured value, and what the pointer would snap to
      this.dimLabel = el("div", { class: "viewer-dim" });
      this.dimLabel.hidden = true;
      this.snapLabel = el("div", { class: "viewer-snap" });
      this.snapLabel.hidden = true;
      this.container.append(this.dimLabel, this.snapLabel);
    }

    /** On-screen measuring: clicks pick vertices, edge midpoints, circle centres, edges and faces instead of
     *  selecting. One pick: its length, radius or area; two: distance (with ΔX, ΔY, ΔZ) or angle. */
    setMeasure(on) {
      const ms = this.measure;
      if (!!on === ms.on) return;
      if (on && this.interaction) this.interaction.escape(true); // measuring is of the model as designed
      ms.on = !!on;
      if (!ms.on) { this.clearMeasure(); this.setMeasureHover(null); }
      this.canvas.classList.toggle("measuring", ms.on);
      if (this.poses) this.pickDirty = true; // the model is where the document has it while measuring
      this.renderMeasurePanel();
      this.toolsChanged();
      this.render();
    }

    measuring() { return this.measure.on; }

    /** Esc while measuring: clear the measurement, or stop measuring when there is none. */
    escapeMeasure() {
      if (this.measure.picks.length) this.clearMeasure(); else this.setMeasure(false);
    }

    clearMeasure() {
      const ms = this.measure;
      ms.picks = [];
      ms.result = null;
      ms.seq += 1;
      ms.pending = false;
      ms.error = "";
      if (this.measureUI) this.renderMeasurePanel();
      this.render();
    }

    /** The current measurement: {picks, result} (see CopilotViewMath.measure), or null. */
    measurement() {
      const ms = this.measure;
      return ms.picks.length ? { picks: ms.picks.map((p) => ({ ...p })), result: ms.result, pending: ms.pending, error: ms.error } : null;
    }

    setMeasureHover(snap) {
      const ms = this.measure;
      const same = (a, b) => (!a && !b) || (a && b && a.kind === b.kind && a.id === b.id && a.point === b.point
        && (a.point || (a.screen[0] === b.screen[0] && a.screen[1] === b.screen[1])));
      if (same(ms.hover, snap)) return;
      ms.hover = snap;
      this.render();
    }

    edgePoints(o, e) {
      const pts = [];
      const p = o.edgePositions;
      for (let i = o.edgeVerts[e]; i < o.edgeVerts[e + 1]; i++) pts.push([p[i * 3], p[i * 3 + 1], p[i * 3 + 2]]);
      return pts;
    }

    edgeInfo(o, e) {
      if (o.edgeInfo[e] === undefined) o.edgeInfo[e] = VM.analyseEdge(this.edgePoints(o, e));
      return o.edgeInfo[e];
    }

    circleEdges(o) {
      if (!o.circles) {
        o.circles = [];
        for (let e = 0; e < o.edges; e++) { const info = this.edgeInfo(o, e); if (info && info.circle) o.circles.push(e); }
      }
      return o.circles;
    }

    /** Points of a face for rough distances (at most a few thousand). */
    faceSamples(o, f) {
      const pts = [];
      const p = o.positions;
      const from = o.faceVerts[f];
      const to = o.faceVerts[f + 1];
      const step = Math.max(1, Math.ceil((to - from) / 3000));
      for (let v = from; v < to; v += step) pts.push([p[v * 3], p[v * 3 + 1], p[v * 3 + 2]]);
      return pts;
    }

    /** What a click at a canvas point would measure: a snap point (vertex, midpoint or centre of an edge
     *  within SNAP_RADIUS pixels) or else the edge or face under the point. {kind, id, object, ...}. */
    measureCandidate(x, y) {
      const win = this.pickWindow(x, y, SNAP_RADIUS);
      const m = this.lastMatrices || this.matrices();
      let best = null;
      const consider = (kind, point, o, e, bias) => {
        if (!point) return;
        const s = this.project(point, m);
        if (!s) return;
        const d = Math.hypot(s[0] - x, s[1] - y);
        if (d > SNAP_RADIUS || (best && d + bias >= best.score)) return;
        best = { score: d + bias, kind, point, o, e, screen: s };
      };
      for (const id of win.ids.keys()) {
        const hit = this.pickTable[id];
        if (!hit || hit.kind !== "edge") continue;
        const info = this.edgeInfo(hit.obj, hit.index);
        if (!info) continue;
        consider("vertex", info.start, hit.obj, hit.index, 0);
        if (!info.closed) consider("vertex", info.end, hit.obj, hit.index, 0);
        consider("mid", info.mid, hit.obj, hit.index, 3);
      }
      // circle centres are not on their edge: look at every shown circle whose centre is near
      for (const o of this.objects) {
        if (this.hidden.has(o.name)) continue;
        for (const e of this.circleEdges(o)) {
          const c = this.edgeInfo(o, e).circle.center;
          const s = this.project(c, m);
          if (!s) continue;
          const d = Math.hypot(s[0] - x, s[1] - y);
          if (d > SNAP_RADIUS || (best && d + 1 >= best.score) || !this.edgeShown(o, e)) continue;
          consider("centre", c, o, e, 1);
        }
      }
      if (best) {
        return { kind: best.kind, id: best.o.edgeBase + best.e, object: best.o, index: best.e, point: best.point, screen: best.screen };
      }
      const id = win.edge || win.center;
      const hit = this.pickTable[id];
      if (!hit) return { kind: null, id: 0 };
      return { kind: hit.kind === "object" ? "point" : hit.kind, id, object: hit.obj, index: hit.index, point: null, screen: [x, y] };
    }

    measureClick(x, y) {
      const cand = this.measureCandidate(x, y);
      if (!cand.kind) return;
      const o = cand.object;
      const pick = { kind: cand.kind, object: o.name, label: o.label, element: null, point: cand.point, approx: false };
      const ray = this.ray(x, y);
      if (cand.kind === "vertex" || cand.kind === "mid" || cand.kind === "centre") {
        const info = this.edgeInfo(o, cand.index);
        pick.element = `Edge${cand.index + 1}`;
        pick.approx = cand.kind === "mid" && info.midApprox;
      } else if (cand.kind === "edge") {
        pick.element = `Edge${cand.index + 1}`;
        pick.edge = this.edgeInfo(o, cand.index);
        pick.samples = this.edgePoints(o, cand.index);
        pick.point = VM.closestOnPolylineToRay(pick.samples, ray.origin, ray.dir, this.matrices().dist * 4 + this.sceneSize());
        pick.approx = true;
      } else if (cand.kind === "face") {
        pick.element = `Face${cand.index + 1}`;
        pick.face = this.faceInfo(o.name, pick.element);
        pick.point = this.pointOnFace(o, cand.index, x, y) || (pick.face && pick.face.center);
        pick.samples = this.faceSamples(o, cand.index);
        pick.approx = true;
      } else {
        pick.point = this.pointOnTriangles(o, 0, o.triCount, ray);
        pick.approx = true;
      }
      if (!pick.point) return;
      const ms = this.measure;
      if (ms.picks.length >= 2) ms.picks = [];
      ms.picks.push(pick);
      this.updateMeasure();
    }

    updateMeasure() {
      const ms = this.measure;
      ms.seq += 1;
      ms.error = "";
      ms.pending = false;
      ms.result = ms.picks.length ? VM.measure(ms.picks) : null;
      const query = ms.result && ms.result.query;
      if (query && this.options.measure) {
        const seq = ms.seq;
        ms.pending = true;
        Promise.resolve().then(() => this.options.measure(query)).then((exact) => {
          if (seq !== ms.seq) return;
          ms.pending = false;
          ms.result = VM.withExact(ms.result, exact);
          this.renderMeasurePanel();
          this.render();
        }, (err) => {
          if (seq !== ms.seq) return;
          ms.pending = false;
          ms.error = (err && err.message) || String(err);
          this.renderMeasurePanel();
        });
      }
      this.renderMeasurePanel();
      this.render();
    }

    /** Faces and edges being measured, to highlight: {faces: Map(name -> [index]), edges: Map(name -> [index])}. */
    measuredElements() {
      const faces = new Map();
      const edges = new Map();
      if (!this.measure.on) return { faces, edges };
      for (const p of this.measure.picks) {
        const target = p.kind === "face" ? faces : p.kind === "edge" ? edges : null;
        if (!target || !p.element) continue;
        if (!target.has(p.object)) target.set(p.object, []);
        target.get(p.object).push(Number(p.element.replace(/^\D+/, "")) - 1);
      }
      return { faces, edges };
    }

    renderMeasurePanel() {
      const ui = this.measureUI;
      const ms = this.measure;
      ui.panel.hidden = !ms.on;
      if (!ms.on) return;
      ui.clear.disabled = !ms.picks.length;
      ui.body.textContent = "";
      const r = ms.result;
      if (!r) {
        ui.body.append(el("p", { class: "vp-hint", text: "Click a vertex, an edge or a face. A second pick gives the distance "
          + "or the angle between them. Points snap to vertices, midpoints and circle centres. Esc clears." }));
        return;
      }
      ui.body.append(el("div", { class: "vp-what", text: r.title, title: r.title }));
      const table = el("table", { class: "vp-table" });
      for (const row of r.rows) {
        table.append(el("tr", {}, el("th", { scope: "row", text: row.label }),
          el("td", { text: formatValue(row), class: row.approx ? "approx" : row.exact ? "exact" : "" })));
      }
      ui.body.append(table);
      const notes = [];
      if (r.source === "exact") notes.push("Exact values from FreeCAD.");
      else if (r.rows.some((x) => x.approx)) notes.push("≈ approximate: measured on the 3D view's triangles.");
      else notes.push("From the model's vertex positions.");
      if (ms.pending) notes.push("Asking FreeCAD for exact values…");
      if (ms.error) notes.push(`FreeCAD did not measure this: ${ms.error}`);
      if (ms.picks.length === 1 && !r.query) notes.push("Click a second point to measure the distance.");
      ui.body.append(el("p", { class: `vp-source ${r.source}`, text: notes.join(" ") }));
    }

    updateMeasureOverlay(m) {
      const ms = this.measure;
      const g = this.overlay;
      g.textContent = "";
      this.dimLabel.hidden = true;
      this.snapLabel.hidden = true;
      if (!ms.on) return;
      const place = (node, s) => { node.style.left = `${s[0]}px`; node.style.top = `${s[1]}px`; };
      for (const p of ms.picks) {
        if (p.kind === "edge" || p.kind === "face") continue;
        const s = this.project(p.point, m);
        if (s) g.append(svg("circle", { cx: s[0].toFixed(1), cy: s[1].toFixed(1), r: 4, class: "mo-pick" }));
      }
      const r = ms.result;
      if (r) {
        let at = null;
        if (r.dim) {
          const a = this.project(r.dim.from, m);
          const b = this.project(r.dim.to, m);
          if (a && b) {
            g.append(svg("line", { x1: a[0].toFixed(1), y1: a[1].toFixed(1), x2: b[0].toFixed(1), y2: b[1].toFixed(1), class: "mo-dim-halo" }));
            g.append(svg("line", { x1: a[0].toFixed(1), y1: a[1].toFixed(1), x2: b[0].toFixed(1), y2: b[1].toFixed(1), class: "mo-dim" }));
            for (const s of [a, b]) g.append(svg("circle", { cx: s[0].toFixed(1), cy: s[1].toFixed(1), r: 3, class: "mo-end" }));
            at = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
          }
        } else if (r.anchor) {
          at = this.project(r.anchor, m);
        }
        if (at && r.text) {
          this.dimLabel.textContent = r.text;
          this.dimLabel.classList.toggle("exact", r.source === "exact");
          place(this.dimLabel, at);
          this.dimLabel.hidden = false;
        }
      }
      const h = ms.hover;
      if (h && h.kind) {
        const s = h.point ? this.project(h.point, m) : h.screen;
        if (s) {
          const x = s[0];
          const y = s[1];
          if (h.kind === "vertex") g.append(svg("rect", { x: x - 5, y: y - 5, width: 10, height: 10, class: "mo-snap" }));
          else if (h.kind === "mid") g.append(svg("polygon", { points: `${x},${y - 6} ${x + 6},${y + 5} ${x - 6},${y + 5}`, class: "mo-snap" }));
          else if (h.kind === "centre") {
            g.append(svg("circle", { cx: x, cy: y, r: 6, class: "mo-snap" }));
            g.append(svg("path", { d: `M${x - 9} ${y}H${x + 9}M${x} ${y - 9}V${y + 9}`, class: "mo-snap-cross" }));
          } else g.append(svg("circle", { cx: x, cy: y, r: 3, class: "mo-snap" }));
          const names = { vertex: "Vertex", mid: "Midpoint", centre: "Centre" };
          if (names[h.kind]) {
            this.snapLabel.textContent = names[h.kind];
            this.snapLabel.classList.toggle("left", x > this.canvas.clientWidth - 90);
            place(this.snapLabel, [x, y]);
            this.snapLabel.hidden = false;
          }
        }
      }
    }
  }

  /** The noise of the patterns as a 256 x 256 texture with two channels: the table of shading.py's
   *  noise_table() and the same table shifted by (37, 17), the next layer along z. */
  function noisePixels() {
    const t = VM.noiseTable();
    const out = new Uint8Array(256 * 256 * 2);
    for (let y = 0; y < 256; y++) {
      for (let x = 0; x < 256; x++) {
        out[(y * 256 + x) * 2] = t[y * 256 + x];
        out[(y * 256 + x) * 2 + 1] = t[((y + 17) & 255) * 256 + ((x + 37) & 255)];
      }
    }
    return out;
  }

  function fillId(out, from, to, id) {
    const r = id & 255;
    const g = (id >> 8) & 255;
    const b = (id >> 16) & 255;
    for (let v = from; v < to; v++) {
      out[v * 4] = r;
      out[v * 4 + 1] = g;
      out[v * 4 + 2] = b;
      out[v * 4 + 3] = 255;
    }
  }

  function vertexNormals(pos, idx) {
    // Faces are tessellated separately, so averaging stays inside each face: smooth on a
    // cylinder, sharp at the edges between faces.
    const n = new Float32Array(pos.length);
    for (let t = 0; t < idx.length; t += 3) {
      const a = idx[t] * 3;
      const b = idx[t + 1] * 3;
      const c = idx[t + 2] * 3;
      const ux = pos[b] - pos[a]; const uy = pos[b + 1] - pos[a + 1]; const uz = pos[b + 2] - pos[a + 2];
      const vx = pos[c] - pos[a]; const vy = pos[c + 1] - pos[a + 1]; const vz = pos[c + 2] - pos[a + 2];
      const nx = uy * vz - uz * vy; const ny = uz * vx - ux * vz; const nz = ux * vy - uy * vx;
      for (const k of [a, b, c]) { n[k] += nx; n[k + 1] += ny; n[k + 2] += nz; }
    }
    for (let i = 0; i < n.length; i += 3) {
      const l = Math.hypot(n[i], n[i + 1], n[i + 2]) || 1;
      n[i] /= l; n[i + 1] /= l; n[i + 2] /= l;
    }
    return n;
  }

  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "text") node.textContent = v;
      else if (v !== null && v !== undefined && v !== false) node.setAttribute(k, v === true ? "" : String(v));
    }
    node.append(...children);
    return node;
  }

  function svg(tag, attrs = {}) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
    return node;
  }

  /** A measured value for the panel: "≈ 42.426 mm", "90°", "(0, 0, 1)". */
  /** A legend number: three significant figures. */
  function formatResult(x) {
    const a = Math.abs(x);
    if (a === 0) return "0";
    if (a >= 1e5 || a < 1e-3) return x.toExponential(2);
    return String(Number(x.toPrecision(3)));
  }

  function formatValue(row) {
    const prefix = row.approx ? "≈ " : "";
    if (Array.isArray(row.value)) return `(${row.value.map((x) => VM.num(x, 4)).join(", ")})`;
    if (row.unit === "°") return `${prefix}${VM.num(row.value, 2)}°`;
    if (row.unit === "mm²") return `${prefix}${VM.num(row.value, 2)} mm²`;
    return `${prefix}${VM.num(row.value)}${row.unit ? ` ${row.unit}` : ""}`;
  }

  Viewer.VIEWS = Object.keys(VIEWS);
  window.CopilotViewer = Viewer;
})();
