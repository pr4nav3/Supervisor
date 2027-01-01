// The pictures for the laptop's comparison, fixed in pictures.txt (paths under webcam_worker/train/data):
// 200 evenly from the desk and held tests, and of all open pictures the 50 nearest to 0.36 on each side,
// by the scores the webcam group already has for the installed detector.   node pick.mjs DATA
import fs from "node:fs";
import path from "node:path";
const data = path.resolve(process.argv[2]);
const under = (file) => path.relative(data, file).replaceAll("\\", "/");
const rows = fs.readFileSync(path.join(data, "10wh/installed/pictures/answers.jsonl"), "utf8").split("\n").filter(Boolean).map((l) => JSON.parse(l)).filter((r) => r.camera === "");
const scored = rows.map((r) => ({ file: under(r.image), score: Math.max(0, ...r.installed.phones.map((b) => b[4])) }));
const tests = scored.filter((r) => /^(test\/desk|held)\/images\//.test(r.file)).sort((a, b) => (a.file < b.file ? -1 : 1));
const even = Array.from({ length: 200 }, (_, i) => tests[Math.floor((i * tests.length) / 200)]);
const taken = new Set(even.map((r) => r.file));
const near = (side) => scored.filter((r) => !taken.has(r.file) && side(r.score)).sort((a, b) => Math.abs(a.score - 0.36) - Math.abs(b.score - 0.36)).slice(0, 50);
const below = near((s) => s < 0.36), above = near((s) => s >= 0.36);
console.log(tests.length, "in the two tests; even:", even.filter((r) => r.score >= 0.36).length, "of 200 with a phone; below down to", below.at(-1).score, "nearest", below[0].score, "; above up to", above.at(-1).score, "nearest", above[0].score);
const list = [...even, ...below, ...above].map((r) => r.file);
if (new Set(list).size !== 300 || list.some((f) => f.startsWith("..") || f.includes("sealed") || !fs.existsSync(path.join(data, f)))) throw new Error("not 300 open pictures");
fs.writeFileSync(new URL("pictures.txt", import.meta.url), list.join("\n") + "\n");
