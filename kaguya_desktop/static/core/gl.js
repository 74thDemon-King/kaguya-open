/* Kaguya core: a small WebGL2 toolkit (math, programs, buffers, geometry), shared by the
 * live command center and the render study. No library, no network, no external file. */
"use strict";

(function () {
  /* --- seeded randomness: the same geometry on every load ------------------------------ */
  function rng(seed) {
    let a = seed >>> 0;
    return function () {
      a = (a + 0x6d2b79f5) >>> 0;
      let t = a;
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  /* --- vectors and column-major 4x4 matrices ------------------------------------------ */
  const V = {
    add: (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]],
    sub: (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]],
    scale: (a, s) => [a[0] * s, a[1] * s, a[2] * s],
    dot: (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2],
    cross: (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]],
    len: (a) => Math.hypot(a[0], a[1], a[2]),
    norm: (a) => { const l = Math.hypot(a[0], a[1], a[2]) || 1; return [a[0] / l, a[1] / l, a[2] / l]; },
    lerp: (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t],
  };

  const M = {
    ident() { const m = new Float32Array(16); m[0] = m[5] = m[10] = m[15] = 1; return m; },
    mul(a, b) {
      const o = new Float32Array(16);
      for (let c = 0; c < 4; c++) {
        for (let r = 0; r < 4; r++) {
          let s = 0;
          for (let k = 0; k < 4; k++) s += a[k * 4 + r] * b[c * 4 + k];
          o[c * 4 + r] = s;
        }
      }
      return o;
    },
    persp(fovy, aspect, n, f) {
      const t = 1 / Math.tan(fovy / 2), m = new Float32Array(16);
      m[0] = t / aspect; m[5] = t; m[10] = (f + n) / (n - f); m[11] = -1; m[14] = (2 * f * n) / (n - f);
      return m;
    },
    lookAt(eye, at, up) {
      const z = V.norm(V.sub(eye, at)), x = V.norm(V.cross(up, z)), y = V.cross(z, x);
      return new Float32Array([x[0], y[0], z[0], 0, x[1], y[1], z[1], 0, x[2], y[2], z[2], 0,
        -V.dot(x, eye), -V.dot(y, eye), -V.dot(z, eye), 1]);
    },
    rotY(a) { const m = M.ident(), c = Math.cos(a), s = Math.sin(a); m[0] = c; m[2] = -s; m[8] = s; m[10] = c; return m; },
    rotX(a) { const m = M.ident(), c = Math.cos(a), s = Math.sin(a); m[5] = c; m[6] = s; m[9] = -s; m[10] = c; return m; },
    rotZ(a) { const m = M.ident(), c = Math.cos(a), s = Math.sin(a); m[0] = c; m[1] = s; m[4] = -s; m[5] = c; return m; },
    translate(x, y, z) { const m = M.ident(); m[12] = x; m[13] = y; m[14] = z; return m; },
    scale(s) { const m = M.ident(); m[0] = m[5] = m[10] = s; return m; },
    // An orthographic projection: the key light's view, for its shadow map.
    ortho(l, r, b, t, n, f) {
      const m = M.ident();
      m[0] = 2 / (r - l); m[5] = 2 / (t - b); m[10] = -2 / (f - n);
      m[12] = -(r + l) / (r - l); m[13] = -(t + b) / (t - b); m[14] = -(f + n) / (f - n);
      return m;
    },
    // The general inverse (cofactors), for turning screen positions back into rays.
    invert(m) {
      const a = m, o = new Float32Array(16);
      const b00 = a[0] * a[5] - a[1] * a[4], b01 = a[0] * a[6] - a[2] * a[4], b02 = a[0] * a[7] - a[3] * a[4];
      const b03 = a[1] * a[6] - a[2] * a[5], b04 = a[1] * a[7] - a[3] * a[5], b05 = a[2] * a[7] - a[3] * a[6];
      const b06 = a[8] * a[13] - a[9] * a[12], b07 = a[8] * a[14] - a[10] * a[12], b08 = a[8] * a[15] - a[11] * a[12];
      const b09 = a[9] * a[14] - a[10] * a[13], b10 = a[9] * a[15] - a[11] * a[13], b11 = a[10] * a[15] - a[11] * a[14];
      const det = b00 * b11 - b01 * b10 + b02 * b09 + b03 * b08 - b04 * b07 + b05 * b06;
      if (!det) return M.ident();
      const k = 1 / det;
      o[0] = (a[5] * b11 - a[6] * b10 + a[7] * b09) * k; o[1] = (a[2] * b10 - a[1] * b11 - a[3] * b09) * k;
      o[2] = (a[13] * b05 - a[14] * b04 + a[15] * b03) * k; o[3] = (a[10] * b04 - a[9] * b05 - a[11] * b03) * k;
      o[4] = (a[6] * b08 - a[4] * b11 - a[7] * b07) * k; o[5] = (a[0] * b11 - a[2] * b08 + a[3] * b07) * k;
      o[6] = (a[14] * b02 - a[12] * b05 - a[15] * b01) * k; o[7] = (a[8] * b05 - a[10] * b02 + a[11] * b01) * k;
      o[8] = (a[4] * b10 - a[5] * b08 + a[7] * b06) * k; o[9] = (a[1] * b08 - a[0] * b10 - a[3] * b06) * k;
      o[10] = (a[12] * b04 - a[13] * b02 + a[15] * b00) * k; o[11] = (a[9] * b02 - a[8] * b04 - a[11] * b00) * k;
      o[12] = (a[5] * b07 - a[4] * b09 - a[6] * b06) * k; o[13] = (a[0] * b09 - a[1] * b07 + a[2] * b06) * k;
      o[14] = (a[13] * b01 - a[12] * b03 - a[14] * b00) * k; o[15] = (a[8] * b03 - a[9] * b01 + a[10] * b00) * k;
      return o;
    },
    apply(m, p) { // point
      const x = p[0], y = p[1], z = p[2];
      const w = m[3] * x + m[7] * y + m[11] * z + m[15];
      return [(m[0] * x + m[4] * y + m[8] * z + m[12]) / w, (m[1] * x + m[5] * y + m[9] * z + m[13]) / w,
        (m[2] * x + m[6] * y + m[10] * z + m[14]) / w, w];
    },
  };

  /* --- programs and buffers ------------------------------------------------------------- */
  // Fixed attribute locations shared by every program.
  const ATTR = { a_pos: 0, a_nrm: 1, a_extra: 2, a_i0: 3, a_i1: 4, a_i2: 5 };

  function program(gl, vs, fs, name) {
    // A shader that will not compile or link is deleted before the error is raised, so an
    // optional program that falls back leaves nothing behind on the GPU.
    const made = [];
    const fail = (msg) => { for (const o of made) (o.prog ? gl.deleteProgram(o.prog) : gl.deleteShader(o)); throw new Error(msg); };
    const compile = (type, src) => {
      const s = gl.createShader(type);
      made.push(s);
      gl.shaderSource(s, "#version 300 es\nprecision highp float;\n" + src);
      gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) fail(`${name} shader: ${gl.getShaderInfoLog(s)}`);
      return s;
    };
    const p = gl.createProgram();
    made.push({ prog: p });
    gl.attachShader(p, compile(gl.VERTEX_SHADER, vs));
    gl.attachShader(p, compile(gl.FRAGMENT_SHADER, fs));
    for (const [n, loc] of Object.entries(ATTR)) gl.bindAttribLocation(p, loc, n);
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) fail(`${name} link: ${gl.getProgramInfoLog(p)}`);
    const u = {};
    const count = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS);
    for (let i = 0; i < count; i++) {
      const info = gl.getActiveUniform(p, i);
      u[info.name.replace(/\[0\]$/, "")] = gl.getUniformLocation(p, info.name);
    }
    return { p, u, name };
  }

  // attrs: { a_pos: [data, size], ... }; inst: { a_i0: [data, size], ... } (divisor 1)
  function mesh(gl, attrs, indices, inst) {
    const vao = gl.createVertexArray();
    gl.bindVertexArray(vao);
    const buffers = [];
    const put = (name, data, size, divisor) => {
      const b = gl.createBuffer();
      buffers.push(b);
      gl.bindBuffer(gl.ARRAY_BUFFER, b);
      gl.bufferData(gl.ARRAY_BUFFER, data instanceof Float32Array ? data : new Float32Array(data), gl.STATIC_DRAW);
      gl.enableVertexAttribArray(ATTR[name]);
      gl.vertexAttribPointer(ATTR[name], size, gl.FLOAT, false, 0, 0);
      if (divisor) gl.vertexAttribDivisor(ATTR[name], divisor);
    };
    let count = 0;
    for (const [name, [data, size]] of Object.entries(attrs)) {
      put(name, data, size, 0);
      if (name === "a_pos") count = data.length / size;
    }
    let instances = 0;
    for (const [name, [data, size]] of Object.entries(inst || {})) {
      put(name, data, size, 1);
      instances = data.length / size;
    }
    let indexed = false;
    if (indices) {
      const b = gl.createBuffer();
      buffers.push(b);
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, b);
      gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, new Uint32Array(indices), gl.STATIC_DRAW);
      count = indices.length;
      indexed = true;
    }
    gl.bindVertexArray(null);
    return {
      vao, count, instances, indexed,
      draw(mode) {
        gl.bindVertexArray(vao);
        const m = mode === undefined ? gl.TRIANGLES : mode;
        if (instances) {
          if (indexed) gl.drawElementsInstanced(m, count, gl.UNSIGNED_INT, 0, instances);
          else gl.drawArraysInstanced(m, 0, count, instances);
        } else if (indexed) gl.drawElements(m, count, gl.UNSIGNED_INT, 0);
        else gl.drawArrays(m, 0, count);
      },
      // Give the vertex array and its buffers back, for geometry that is rebuilt (the
      // live core's orbits, when the day's items change).
      free() {
        gl.deleteVertexArray(vao);
        for (const b of buffers) gl.deleteBuffer(b);
        buffers.length = 0;
      },
    };
  }

  /* --- textures ------------------------------------------------------------------------------ */
  // A texture from bytes made here (RGBA, 8 bits a channel), repeating across u, clamped across
  // v. Nothing is loaded: every map is computed from numbers.
  function dataTexture(gl, w, h, bytes) {
    const tex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, bytes);
    gl.generateMipmap(gl.TEXTURE_2D);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.REPEAT);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    return tex;
  }

  // Normal and roughness maps from a height field: height(u, v) and rough(u, v), u and v in
  // [0, 1), u wrapping. Normals come from central differences of the height (tangent space,
  // +z out of the surface); `relief` scales them. The roughness map carries the roughness in
  // red and the height in green (engraved parts glow faintly; see the core's solid shader).
  function surfaceMaps(w, h, height, rough, relief) {
    const H = new Float32Array(w * h);
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) H[y * w + x] = height(x / w, y / h);
    const at = (x, y) => H[Math.min(h - 1, Math.max(0, y)) * w + ((x + w) % w)];
    const normal = new Uint8Array(w * h * 4), rmap = new Uint8Array(w * h * 4);
    for (let y = 0; y < h; y++) {
      for (let x = 0; x < w; x++) {
        const dx = (at(x + 1, y) - at(x - 1, y)) * relief, dy = (at(x, y + 1) - at(x, y - 1)) * relief;
        const l = Math.hypot(dx, dy, 1), i = (y * w + x) * 4;
        normal[i] = Math.round((0.5 - 0.5 * dx / l) * 255); normal[i + 1] = Math.round((0.5 - 0.5 * dy / l) * 255);
        normal[i + 2] = Math.round((0.5 + 0.5 / l) * 255); normal[i + 3] = 255;
        rmap[i] = Math.round(Math.min(1, Math.max(0.04, rough(x / w, y / h))) * 255);
        rmap[i + 1] = Math.round(Math.min(1, Math.max(0, at(x, y))) * 255); rmap[i + 2] = 0; rmap[i + 3] = 255;
      }
    }
    return { normal, rough: rmap };
  }

  /* --- geometry ------------------------------------------------------------------------------ */
  // A flat annular band, built in its own x-z plane: inner radius r0, outer r1, half-thickness t,
  // `steps` around. Four faces (top, bottom, outer, inner), each with its own normals. a_extra
  // carries (u around, v across the face, a local occlusion term, the face: 0 top or bottom, 1
  // a side). The inner wall faces the core and the faces' inner edges sit in the band's own
  // corner, so they get less ambient light.
  function band(r0, r1, t, steps) {
    const pos = [], nrm = [], extra = [], idx = [];
    const face = (rad0, y0, rad1, y1, n, f, ao0, ao1) => {
      const start = pos.length / 3;
      for (let i = 0; i <= steps; i++) {
        const a = (i / steps) * Math.PI * 2, c = Math.cos(a), s = Math.sin(a), u = i / steps;
        const nn = n === "out" ? [c, 0, s] : n === "in" ? [-c, 0, -s] : n;
        pos.push(rad0 * c, y0, rad0 * s, rad1 * c, y1, rad1 * s);
        nrm.push(...nn, ...nn);
        extra.push(u, 0, ao0, f, u, 1, ao1, f);
      }
      for (let i = 0; i < steps; i++) {
        const k = start + i * 2;
        idx.push(k, k + 1, k + 2, k + 1, k + 3, k + 2);
      }
    };
    face(r0, t, r1, t, [0, 1, 0], 0, 0.78, 1.0);
    face(r1, -t, r0, -t, [0, -1, 0], 0, 1.0, 0.78);
    face(r1, t, r1, -t, "out", 1, 1.0, 1.0);
    face(r0, -t, r0, t, "in", 1, 0.7, 0.7);
    return { pos, nrm, extra, idx };
  }

  // A small box (a stud on a band), centred on the origin; its base gets less ambient light.
  function box(sx, sy, sz) {
    const pos = [], nrm = [], extra = [], idx = [];
    const faces = [[[1, 0, 0], [0, 1, 0], [0, 0, 1]], [[-1, 0, 0], [0, 1, 0], [0, 0, -1]], [[0, 1, 0], [0, 0, 1], [1, 0, 0]],
      [[0, -1, 0], [0, 0, -1], [1, 0, 0]], [[0, 0, 1], [1, 0, 0], [0, 1, 0]], [[0, 0, -1], [-1, 0, 0], [0, 1, 0]]];
    for (const [n, a, b] of faces) {
      const start = pos.length / 3;
      for (const [i, j] of [[-1, -1], [1, -1], [1, 1], [-1, 1]]) {
        const p = [0, 1, 2].map((k) => (n[k] + a[k] * i + b[k] * j) * [sx, sy, sz][k]);
        pos.push(...p); nrm.push(...n);
        extra.push((i + 1) / 2, (j + 1) / 2, p[1] < 0 ? 0.55 : 1.0, 1);
      }
      idx.push(start, start + 1, start + 2, start, start + 2, start + 3);
    }
    return { pos, nrm, extra, idx };
  }

  // A ribbon's base strip: u along the ribbon (0 to 1, closing on itself), v across it (-1 to 1).
  // Its shape (radius, width, plane, displacement) is given in the vertex shader.
  function strip(steps) {
    const pos = [], idx = [];
    for (let i = 0; i <= steps; i++) pos.push(i / steps, -1, 0, i / steps, 1, 0);
    for (let i = 0; i < steps; i++) { const k = i * 2; idx.push(k, k + 1, k + 2, k + 1, k + 3, k + 2); }
    return { pos, idx };
  }

  function icosphere(sub) {
    const t = (1 + Math.sqrt(5)) / 2;
    let pos = [[-1, t, 0], [1, t, 0], [-1, -t, 0], [1, -t, 0], [0, -1, t], [0, 1, t], [0, -1, -t], [0, 1, -t],
      [t, 0, -1], [t, 0, 1], [-t, 0, -1], [-t, 0, 1]].map(V.norm);
    let tri = [[0, 11, 5], [0, 5, 1], [0, 1, 7], [0, 7, 10], [0, 10, 11], [1, 5, 9], [5, 11, 4], [11, 10, 2],
      [10, 7, 6], [7, 1, 8], [3, 9, 4], [3, 4, 2], [3, 2, 6], [3, 6, 8], [3, 8, 9], [4, 9, 5], [2, 4, 11],
      [6, 2, 10], [8, 6, 7], [9, 8, 1]];
    for (let s = 0; s < sub; s++) {
      const cache = new Map(), next = [];
      const mid = (a, b) => {
        const k = a < b ? `${a},${b}` : `${b},${a}`;
        if (!cache.has(k)) { pos.push(V.norm(V.lerp(pos[a], pos[b], 0.5))); cache.set(k, pos.length - 1); }
        return cache.get(k);
      };
      for (const [a, b, c] of tri) {
        const ab = mid(a, b), bc = mid(b, c), ca = mid(c, a);
        next.push([a, ab, ca], [b, bc, ab], [c, ca, bc], [ab, bc, ca]);
      }
      tri = next;
    }
    return { pos, tri };
  }

  window.KGL = { rng, V, M, ATTR, program, mesh, icosphere, dataTexture, surfaceMaps, band, box, strip };
})();
