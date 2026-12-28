// Işıklı noktalar: yazma kutusunun altındaki dalga ve küçük matris. Yalnızca Doti çalışırken çizilir.

const calm = window.matchMedia("(prefers-reduced-motion: reduce)");
const dark = window.matchMedia("(prefers-color-scheme: dark)");
const { PI, abs, cos, exp, floor, hypot, max, min, random, sin } = Math;
const clamp = (value) => max(0, min(1, value));

// --- ortak saat -----------------------------------------------------------------------------

const moving = new Set();
let clock = 0;

function run(drawing) {
  moving.add(drawing);
  clock ||= requestAnimationFrame(tick);
}

function tick(now) {
  clock = 0;
  for (const each of moving) if (!each.draw(now / 1000)) moving.delete(each);
  if (moving.size) clock ||= requestAnimationFrame(tick);
}

// --- 7x7 matris -----------------------------------------------------------------------------

const SIZE = 7;
const bump = (distance, width) => clamp(1 - abs(distance) / width);

/** Noktanın ``time`` anındaki parlaklığı; ``x`` ve ``y`` merkezden uzaklık. */
const PATTERNS = {
  // Merkezden dışarı açılan halka.
  think(x, y, time) {
    const ring = (time * 4) % 5.4;
    return bump(hypot(x, y) - ring, 0.95);
  },
  // Ters yönlerde dönen iki kuyruklu nokta.
  work(x, y, time) {
    const trail = (radius, turn) => {
      const behind = ((turn - Math.atan2(y, x)) / (2 * PI)) % 1;
      return bump(hypot(x, y) - radius, 0.8) * (1 - (behind < 0 ? behind + 1 : behind)) ** 2.2;
    };
    return max(trail(3.1, time * 5), trail(1.3, -time * 7));
  },
  // Ses çubukları gibi inip kalkan sütunlar.
  write(x, y, time) {
    const height = 3.2 + 2.6 * sin(time * 6 + x * 1.7) * cos(time * 2.3 + x);
    return 3 - y < height ? 0.55 + 0.45 * bump(3 - y - height + 1, 1.4) : 0;
  },
  // Yanıp sönen iki çubuk: sıra kullanıcıda.
  wait: (x, y, time) => (abs(x) === 1 && abs(y) < 3 ? 0.55 + 0.45 * sin(time * 3.2) : 0),
};
const EMBERS = ["#2a1707", "#6b3208", "#b9560c", "#f2811d", "#ff9d2e", "#ffc23d", "#ffe45c"];

class Matrix {
  constructor(canvas, pattern) {
    this.canvas = canvas;
    this.pattern = pattern;
    this.drawnAt = 0;
  }

  draw(time) {
    if (!this.canvas.isConnected) return false;
    if (time - this.drawnAt < 0.03) return true;
    this.drawnAt = time;
    const { canvas } = this;
    const side = canvas.clientWidth * devicePixelRatio;
    if (!side) return !canvas.closest("[hidden]"); // kapalı bir bölümdeyse açılınca sürer
    if (canvas.width !== floor(side)) canvas.width = canvas.height = floor(side);
    const pen = canvas.getContext("2d");
    const cell = canvas.width / SIZE;
    pen.clearRect(0, 0, canvas.width, canvas.height);
    for (let row = 0; row < SIZE; row++) {
      for (let column = 0; column < SIZE; column++) {
        const light = clamp(PATTERNS[this.pattern](column - 3, row - 3, calm.matches ? 0.55 : time));
        pen.fillStyle = EMBERS[Math.round(light * (EMBERS.length - 1))];
        pen.beginPath();
        pen.roundRect((column + 0.12) * cell, (row + 0.12) * cell, cell * 0.76, cell * 0.76, cell * 0.22);
        pen.fill();
      }
    }
    return !calm.matches;
  }
}

const matrices = new WeakMap();

export function light(canvas, pattern) {
  let matrix = matrices.get(canvas);
  if (!matrix) matrices.set(canvas, (matrix = new Matrix(canvas, pattern)));
  matrix.pattern = pattern;
  matrix.drawnAt = 0;
  run(matrix);
}

// --- dalga ----------------------------------------------------------------------------------

const GAP = 5; // noktaların aralığı, piksel
const SPECTRUM = [
  [255, 92, 168], [255, 122, 74], [255, 190, 61], [191, 232, 21],
  [58, 224, 150], [48, 208, 240], [92, 136, 255], [176, 108, 255],
]; // prettier-ignore
const AMBER = [255, 166, 46];
const HUES = 96;
const HEATS = 5;

/** Her renk için, ortası beyaza (açık temada koyuya) kaçan tonlar; çizerken yazı üretilmez. */
function palette(toWhite) {
  const tones = (from) =>
    Array.from({ length: HEATS }, (_, heat) => {
      const mix = (heat / (HEATS - 1)) * (toWhite ? 0.75 : 0.25);
      return `rgb(${from.map((part) => Math.round(part + ((toWhite ? 255 : 0) - part) * mix)).join(" ")})`;
    });
  const at = (hue) => {
    const place = (hue / HUES) * SPECTRUM.length;
    const [one, two] = [SPECTRUM[floor(place)], SPECTRUM[(floor(place) + 1) % SPECTRUM.length]];
    return one.map((part, index) => part + (two[index] - part) * (place % 1));
  };
  return { rainbow: Array.from({ length: HUES }, (_, hue) => tones(at(hue))), amber: tones(AMBER) };
}
const PALETTES = { true: palette(true), false: palette(false) };

const hill = (distance, width) => exp(-((distance / width) ** 2));

/** Dalganın ``x`` (0-1) noktasında ulaşmak istediği yükseklik. */
const SHAPES = {
  off: () => 0,
  think: (x, time) => 0.62 * hill(x - 0.5 - 0.44 * sin(time * 1.35), 0.2) + 0.08,
  work: (x, time) =>
    0.5 * hill(x - 0.5 - 0.42 * sin(time * 2.1), 0.12) + 0.5 * hill(x - 0.5 + 0.42 * sin(time * 2.1), 0.12) + 0.06,
  write: (x, time, energy) => (0.24 + 0.7 * energy) * hill(x - 0.5, 0.26) * (0.86 + 0.14 * sin(time * 5 + x * 9)),
  wait: (_, time) => 0.13 + 0.05 * sin(time * 2),
  listen: (x, time, energy) => 0.07 + 0.85 * energy * hill(x - 0.5, 0.36) * (0.72 + 0.28 * sin(time * 9 + x * 34)),
};

export class Wave {
  #canvas;
  #shape = "off";
  #heights = [];
  #speeds = [];
  #noise = [];
  #sparks = [];
  #energy = 0;
  #pointer = null;
  #last = 0;

  constructor(canvas, area) {
    this.#canvas = canvas;
    area.addEventListener("pointermove", ({ clientX }) => (this.#pointer = clientX));
    area.addEventListener("pointerleave", () => (this.#pointer = null));
  }

  /** ``shape``: off, think, work, write, wait ya da listen. */
  set shape(shape) {
    if (shape === this.#shape) return;
    this.#shape = shape;
    run(this);
  }

  /** Gelen yazı dalgayı kabartır. */
  feed(length) {
    this.#energy = min(1, this.#energy + length / 90);
  }

  /** Konuşanın sesi, 0-1. */
  hear(level) {
    this.#energy = max(this.#energy, level);
  }

  /** Gönder düğmesinden dökülen kıvılcımlar. */
  burst(from) {
    if (calm.matches) return;
    const box = this.#canvas.getBoundingClientRect();
    const start = from.getBoundingClientRect();
    const [x, y] = [start.x + start.width / 2 - box.x, start.y + start.height / 2 - box.y];
    this.#sparks = Array.from({ length: 42 }, () => ({
      x, y, sideways: -90 - random() * 760, up: -60 + random() * 170, hue: floor(random() * HUES), life: 1,
    })); // prettier-ignore
    run(this);
  }

  draw(time) {
    const canvas = this.#canvas;
    const step = min(0.05, time - this.#last || 0.016);
    this.#last = time;
    const [wide, high] = [canvas.clientWidth, canvas.clientHeight];
    if (!wide) return this.#shape !== "off";
    const [width, height] = [floor(wide * devicePixelRatio), floor(high * devicePixelRatio)];
    if (canvas.width !== width || canvas.height !== height) Object.assign(canvas, { width, height });
    const pen = canvas.getContext("2d");
    pen.setTransform(devicePixelRatio, 0, 0, devicePixelRatio, 0, 0);
    pen.clearRect(0, 0, wide, high);
    this.#energy *= exp(-step * 2.6);
    const isAlive = this.#drawHills(pen, wide, high, calm.matches ? 0.4 : time, step);
    const isFlying = this.#drawSparks(pen, high, step);
    if (calm.matches) return false;
    return this.#shape !== "off" || isAlive || isFlying;
  }

  #drawHills(pen, wide, high, time, step) {
    const columns = floor(wide / GAP);
    const rows = floor(high / GAP);
    while (this.#heights.length < columns) {
      this.#heights.push(0);
      this.#speeds.push(0);
      this.#noise.push(Array.from({ length: rows }, random));
    }
    const { rainbow, amber } = PALETTES[dark.matches];
    const pointer = this.#pointer === null ? null : this.#pointer - this.#canvas.getBoundingClientRect().x;
    const shape = SHAPES[this.#shape];
    let tallest = 0;
    for (let column = 0; column < columns; column++) {
      const x = (column + 0.5) / columns;
      let wanted = shape(x, time, this.#energy);
      if (pointer !== null && wanted) wanted += 0.62 * hill(column * GAP - pointer, 20) * clamp(wanted * 5);
      if (calm.matches) this.#heights[column] = wanted;
      else {
        this.#speeds[column] = (this.#speeds[column] + (wanted - this.#heights[column]) * 130 * step) * exp(-step * 15);
        this.#heights[column] = max(0, this.#heights[column] + this.#speeds[column] * step * 7);
      }
      const top = this.#heights[column];
      tallest = max(tallest, top);
      if (top < 0.02) continue;
      const tones = this.#shape === "wait" ? amber : rainbow[floor((x * 0.8 + time * 0.045) * HUES) % HUES];
      for (let row = 0; row < rows; row++) {
        const flicker = 0.5 + 0.5 * sin(time * 4 + this.#noise[column][row] * 40);
        const depth = top + (this.#noise[column][row] - 0.6) * 0.16 * flicker - (row + 0.35) / rows;
        if (depth <= 0) continue;
        const bright = clamp(depth / max(top, 0.25));
        pen.globalAlpha = clamp(0.28 + bright * 0.9);
        pen.fillStyle = tones[floor(clamp(bright * top * 1.7) * (HEATS - 1))];
        const side = 1.7 + bright * 1.5;
        pen.fillRect(column * GAP + (GAP - side) / 2, high - (row + 0.5) * GAP - side / 2, side, side);
      }
    }
    pen.globalAlpha = 1;
    return tallest > 0.02;
  }

  #drawSparks(pen, high, step) {
    this.#sparks = this.#sparks.filter(({ life, y }) => life > 0 && y < high);
    for (const spark of this.#sparks) {
      spark.up += 620 * step;
      spark.sideways *= exp(-step * 1.8);
      const [x, y] = [spark.x + spark.sideways * step, spark.y + spark.up * step];
      pen.globalAlpha = clamp(spark.life * 1.4);
      pen.strokeStyle = PALETTES[dark.matches].rainbow[spark.hue][1];
      pen.lineWidth = 1.6;
      pen.beginPath();
      pen.moveTo(spark.x - spark.sideways * 0.02, spark.y - spark.up * 0.02);
      pen.lineTo(x, y);
      pen.stroke();
      Object.assign(spark, { x, y, life: spark.life - step * 1.5 });
    }
    pen.globalAlpha = 1;
    return this.#sparks.length > 0;
  }
}

// --- ışık geçişi ----------------------------------------------------------------------------

/** Sohbet değişince ekrandan aşağıdan yukarı renkli bir ışık geçer, yazılar arkasında netleşir. */
export function sweep(beam, content) {
  if (calm.matches) return;
  beam.animate(
    [
      { transform: "translateY(90%)", opacity: 0 },
      { opacity: 1, offset: 0.35 },
      { transform: "translateY(-90%)", opacity: 0 },
    ],
    { duration: 1100, easing: "cubic-bezier(.35,.1,.25,1)" },
  );
  content.animate(
    [{ opacity: 0, filter: "blur(10px)" }, { opacity: 1, filter: "blur(0)" }],
    { duration: 420, fill: "backwards", easing: "ease-out" },
  );
}
