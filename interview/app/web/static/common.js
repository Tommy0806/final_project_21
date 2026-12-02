// 공통: API 호출, 경로에서 지원 번호 읽기, 글자 크기
const AID = Number((location.pathname.match(/\/(?:interview|admin\/results)\/(\d+)/) || [])[1] || 0);
async function api(path, opts = {}) {
  const r = await fetch(path, { credentials: "same-origin", headers: { "Content-Type": "application/json" }, ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined });
  let data = null;
  try { data = await r.json(); } catch (e) { /* 본문 없음 */ }
  return { ok: r.ok, status: r.status, data };
}
const $ = (id) => document.getElementById(id);
function fmt(sec) { sec = Math.max(0, Math.ceil(sec)); return String(Math.floor(sec / 60)).padStart(2, "0") + ":" + String(sec % 60).padStart(2, "0"); }
function applyFont(scale) {
  document.body.classList.remove("font-normal", "font-large", "font-xlarge");
  document.body.classList.add("font-" + (scale || "normal"));
  document.querySelectorAll("[data-font]").forEach((b) => b.classList.toggle("on", b.dataset.font === (scale || "normal")));
}
function escapeHtml(s) { return String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }

const esc = escapeHtml;
