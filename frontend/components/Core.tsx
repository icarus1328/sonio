"use client";

import { useEffect, useRef } from "react";

const PARTICLES = 42000;

/**
 * Every particle belongs to a place on a sphere. Layered waves bend that place, and only where the waves meet a narrow
 * band are particles bright, so that they form filaments. `energy` goes from 0 (idle) to 1 (the model is working).
 */
const VERTEX = `
attribute vec4 seed;
uniform float time, energy, scale;
varying vec4 light;
void main() {
  float t = time;
  vec3 q = seed.xyz * 2.1;
  q += 0.75 * sin(q.yzx * 1.6 + vec3(0.0, 1.7, 3.1) + t * 0.23);
  q += 0.45 * sin(q.zxy * 2.7 - t * 0.31);
  q += 0.22 * sin(q.yzx * 5.3 + t * 0.47);
  float wave = sin(q.x * 1.5 + q.y) * cos(q.z * 1.3 - q.x * 0.6);
  float ridge = pow(1.0 - abs(wave), 4.5);
  float inner = step(0.78, seed.w);
  float shell = mix(1.0, 0.25 + 0.65 * fract(seed.w * 57.0), inner);
  float radius = shell * (1.0 + (0.035 + 0.085 * energy) * wave + 0.05 * ridge * (0.4 + energy));
  float spin = t * 0.09;
  mat2 turn = mat2(cos(spin), -sin(spin), sin(spin), cos(spin));
  vec3 p = seed.xyz * radius;
  p.xz = turn * p.xz;
  p.yz = mat2(0.94, -0.34, 0.34, 0.94) * p.yz;
  float depth = 1.0 / (1.0 - p.z * 0.22);
  gl_Position = vec4(p.xy * 0.66 * depth, 0.0, 1.0);
  float near = 0.5 + 0.5 * p.z;
  gl_PointSize = scale * (1.15 + 1.25 * near * (0.4 + ridge));
  float strength = (0.10 + 1.25 * ridge) * (0.22 + 0.78 * near) * (0.72 + 0.6 * energy);
  strength *= mix(1.0, 0.35 + 0.65 * energy, inner);
  vec3 tint = mix(vec3(0.10, 0.42, 0.66), vec3(0.50, 0.88, 1.0), ridge * (0.35 + 0.65 * near));
  light = vec4(mix(tint, vec3(1.0), pow(ridge, 6.0) * near * 0.8), strength);
}`;
const FRAGMENT = `
precision mediump float;
varying vec4 light;
void main() {
  float falloff = 1.0 - smoothstep(0.1, 0.5, length(gl_PointCoord - 0.5));
  gl_FragColor = vec4(light.rgb * light.a * falloff, 0.0);
}`;

function seeds(): Float32Array {
  const data = new Float32Array(PARTICLES * 4);
  for (let i = 0; i < PARTICLES; i++) {
    // Evenly spread through the golden angle, then shifted a little, because a regular pattern looks like a mesh.
    const y = Math.max(-1, Math.min(1, 1 - (2 * (i + 0.5)) / PARTICLES + 0.03 * (Math.random() - 0.5)));
    const ring = Math.sqrt(1 - y * y);
    const turn = i * Math.PI * (3 - Math.sqrt(5)) + 0.05 * (Math.random() - 0.5);
    data.set([Math.cos(turn) * ring, y, Math.sin(turn) * ring, (i * 0.754877666) % 1], i * 4);
  }
  return data;
}

/** Returns a function that draws one frame, or null if the browser has no WebGL. Then only the dial is shown. */
function prepare(canvas: HTMLCanvasElement) {
  const gl = canvas.getContext("webgl", { antialias: false, depth: false, powerPreference: "low-power" });
  if (!gl) return null;
  const program = gl.createProgram();
  for (const [type, source] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, FRAGMENT]] as const) {
    const shader = gl.createShader(type);
    if (!shader) return null;
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    gl.attachShader(program, shader);
  }
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) return null;
  gl.useProgram(program);
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, seeds(), gl.STATIC_DRAW);
  const place = gl.getAttribLocation(program, "seed");
  gl.enableVertexAttribArray(place);
  gl.vertexAttribPointer(place, 4, gl.FLOAT, false, 0, 0);
  gl.enable(gl.BLEND);
  gl.blendFunc(gl.ONE, gl.ONE); // light adds up
  const uniform = (name: string) => gl.getUniformLocation(program, name);
  const [time, energy, scale] = [uniform("time"), uniform("energy"), uniform("scale")];
  return (now: number, force: number) => {
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.uniform1f(time, now);
    gl.uniform1f(energy, force);
    gl.uniform1f(scale, Math.max(1, canvas.width / 420));
    gl.drawArrays(gl.POINTS, 0, PARTICLES);
  };
}

const filled = (share: number) => `${Math.max(0, Math.min(1, share)) * 100} 100`;

/**
 * The local model, seen as a field of energy: slow and dim while it is idle, bright and turbulent while it works.
 * `left` and `right` are measured shares, shown on the two halves of the dial. It is drawn at a low rate, because the
 * graphics card belongs to the model.
 */
export function Core({ active, left, right }: { active: boolean; left?: number; right?: number }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const target = useRef(0);
  useEffect(() => {
    target.current = active ? 1 : 0;
  }, [active]);
  useEffect(() => {
    const element = canvas.current;
    let draw = element && prepare(element);
    if (!element || !draw) return;
    const preference = window.matchMedia("(prefers-reduced-motion: reduce)");
    let frame = 0;
    let last = 0;
    let time = 40;
    let energy = target.current;
    const step = (now: number) => {
      frame = requestAnimationFrame(step);
      const still = preference.matches;
      const passed = now - last;
      if (passed < (still ? 500 : 32)) return;
      last = now;
      energy = still ? target.current : energy + (target.current - energy) * 0.035;
      if (!still) time += (Math.min(passed, 100) / 1000) * (1 + 3 * energy);
      const size = Math.round(element.clientWidth * Math.min(window.devicePixelRatio || 1, 2));
      if (size === 0 || !draw) return;
      if (element.width !== size) element.width = element.height = size;
      draw(time, energy);
    };
    // The graphics driver can drop everything, for example after standby.
    const onLost = (e: Event) => {
      e.preventDefault(); // otherwise the browser does not restore it
      draw = null;
    };
    const onRestored = () => {
      draw = prepare(element);
    };
    element.addEventListener("webglcontextlost", onLost);
    element.addEventListener("webglcontextrestored", onRestored);
    frame = requestAnimationFrame(step);
    return () => {
      cancelAnimationFrame(frame);
      element.removeEventListener("webglcontextlost", onLost);
      element.removeEventListener("webglcontextrestored", onRestored);
    };
  }, []);
  return (
    <div className="core" data-active={active}>
      <div className="glow" />
      <canvas ref={canvas} aria-hidden="true" />
      {left !== undefined && right !== undefined && (
        <svg className="dial" viewBox="0 0 200 200" aria-hidden="true">
          <circle className="ticks" cx="100" cy="100" r="92" />
          <path className="scale" d="M76.7 195.2A98 98 0 0 1 76.7 4.8M123.3 195.2A98 98 0 0 0 123.3 4.8" />
          <path className="value" pathLength={100} strokeDasharray={filled(left)} d="M76.7 195.2A98 98 0 0 1 76.7 4.8" />
          <path className="value" pathLength={100} strokeDasharray={filled(right)} d="M123.3 195.2A98 98 0 0 0 123.3 4.8" />
        </svg>
      )}
    </div>
  );
}
