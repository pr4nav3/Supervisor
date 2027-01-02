// Lets a test load the app's own screens in Node: extension-less and JSON imports resolve as
// Vite resolves them, and the page is a stand-in whose elements accept anything. For logic
// only; what a screen looks like is checked in a browser (scripts/mac-ui-check).
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";

registerHooks({
  resolve(specifier, context, next) {
    try {
      return next(specifier, context);
    } catch (error) {
      if (specifier.startsWith(".")) {
        return next(`${specifier}.ts`, context);
      }
      throw error;
    }
  },
  load(url, context, next) {
    if (url.endsWith(".css")) {
      return { format: "module", source: "", shortCircuit: true };
    }
    return url.endsWith(".json")
      ? { format: "module", source: `export default ${readFileSync(new URL(url), "utf8")}`, shortCircuit: true }
      : next(url, context);
  },
});

/** An element, or anything on one: any property reads as another, and any call returns one. */
export function element() {
  const target = function () {};
  return new Proxy(target, {
    get: (own, key) => {
      if (key === Symbol.toPrimitive) return () => "";
      if (key === Symbol.iterator) return () => [][Symbol.iterator]();
      return Object.hasOwn(own, key) && !["name", "length", "prototype"].includes(key) ? own[key] : (own[key] = element());
    },
    set: (own, key, value) => Reflect.defineProperty(own, key, { value, writable: true, configurable: true }),
    apply: () => element(),
  });
}

/** The toast's words and whether it is red, as the page would show them now. */
export function toast() {
  const shown = created.find((made) => made.className === "feedback-toast");
  return { text: shown.textContent, problem: shown.classList.has("is-problem") };
}

const created = [];
const page = element();
page.createElement = () => {
  const made = element();
  const classes = new Set();
  classes.toggle = (name, on) => (on ? classes.add(name) : classes.delete(name));
  made.classList = classes;
  created.push(made);
  return made;
};

/** Answers `invoke`: a test puts its commands here by name. */
export const backend = {};

// A toast's timer or the page's polling must not keep a finished test run waiting.
const { setTimeout: later, setInterval: every } = globalThis;

Object.assign(globalThis, {
  setTimeout: (...args) => later(...args).unref(),
  setInterval: (...args) => every(...args).unref(),
  window: globalThis,
  document: page,
  location: { search: "" },
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  addEventListener() {},
  removeEventListener() {},
  scrollTo() {},
  innerWidth: 1100,
  innerHeight: 760,
  requestAnimationFrame: (draw) => later(draw, 0).unref(),
  HTMLElement: class {},
  HTMLInputElement: class {},
  HTMLSelectElement: class {},
  HTMLTextAreaElement: class {},
  getComputedStyle: () => ({ lineHeight: "20px" }),
  matchMedia: () => ({ matches: false, addEventListener() {} }),
  __TAURI_INTERNALS__: {
    invoke: async (command, args) => {
      if (!(command in backend)) throw new Error(`no answer for ${command}`);
      return backend[command](args);
    },
    transformCallback: () => 0,
    convertFileSrc: (path) => path,
  },
});
