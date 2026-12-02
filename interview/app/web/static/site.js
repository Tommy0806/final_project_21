// 채용 사이트 공통(지원자): 머리글(로그인 상태), 오류 문구, 시험 지원자 고르는 창
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
async function api(path, opts = {}) {
  const isForm = opts.body instanceof FormData;
  const r = await fetch(path, { credentials: "same-origin", headers: isForm ? {} : { "Content-Type": "application/json" }, ...opts, body: isForm ? opts.body : (opts.body ? JSON.stringify(opts.body) : undefined) });
  let data = null;
  try { data = await r.json(); } catch (e) { /* 본문 없음 */ }
  return { ok: r.ok, status: r.status, data };
}
function detail(r, fallback) { const d = r.data && r.data.detail; return (d && (d.message || (typeof d === "string" ? d : ""))) || fallback || "잠시 뒤 다시 시도해 주세요"; }   // 서버 오류를 입력 오류 문구로 안내하지 않는다
// 지원자 화면 공통 머리글(CAN-001~007): 홈과 같은 위 메뉴(같은 페이지 구역으로), 오른쪽에 로그인·회원가입 또는 알림·내 정보·지원 현황·로그아웃
async function header(active) {
  const me = await api("/api/me");
  let logged = me.ok, account = me.ok;
  if (!logged) { const s = await api("/api/me/notifications"); logged = s.ok; }      // 시험 지원자(지원 건 세션)도 로그인한 것으로 본다. 계정이 없으니 "내 정보"는 없다
  const menu = [["about", "회사 소개"], ["careers", "채용 공고"], ["benefits", "복지"], ["process", "채용 절차"], ["faq", "자주 묻는 질문"]]
    .map(([k, t]) => `<a href="/#${k}">${t}</a>`).join("");
  const nav = logged
    ? `<a class="btn" href="/me/applications">알림 <span class="badge red hidden" id="nb">0</span></a>${account ? `<a class="btn" href="/me"${active === "me" ? ' aria-current="page"' : ""}>내 정보</a>` : ""}<a class="btn pri" href="/me/applications">지원 현황</a><a class="btn" href="#" id="logout">로그아웃</a>`
    : `<a class="btn" href="/login">로그인</a><a class="btn pri" href="/signup">회원가입</a>`;
  document.body.insertAdjacentHTML("afterbegin", `<header class="hd"><div class="in"><a class="logo" href="/"><i></i>정돌테크</a><span class="sub">채용</span><nav class="menu">${menu}</nav><span class="sp"></span><div class="nav">${nav}</div></div></header>`);
  const lo = $("logout");
  if (lo) lo.onclick = async (e) => { e.preventDefault(); await api("/api/auth/logout", { method: "POST" }); await api("/api/logout", { method: "POST" }); location.href = "/"; };   // 계정 세션·시험 지원자 세션 둘 다 끝낸다
  if (logged) {
    const n = await api("/api/me/notifications");
    const k = n.ok ? (n.data.items || []).filter((x) => x.new).length : 0;
    if (k) { $("nb").textContent = k; $("nb").classList.remove("hidden"); }
  }
  return me.ok ? me.data : null;
}
function nextUrl() { const n = new URLSearchParams(location.search).get("next"); return n && n.startsWith("/") ? n : null; }
function phoneFmt(v) { const d = String(v || "").replace(/\D/g, "").slice(0, 11); return d.length > 7 ? `${d.slice(0, 3)}-${d.slice(3, d.length - 4)}-${d.slice(-4)}` : d.length > 3 ? `${d.slice(0, 3)}-${d.slice(3)}` : d; }
// 시험 지원자로 시작(N83): 새 지원자(빈 지원서) 또는 가상 지원자 38명
async function openTestPicker() {
  const fx = await api("/api/test/fixtures"); if (!fx.ok) return;
  const box = document.createElement("div");
  box.style.cssText = "position:fixed;inset:0;background:#0007;display:flex;align-items:center;justify-content:center;z-index:50";
  const opt = (k, c, label) => `<button class="btn" style="margin:3px" data-k="${k}" data-c="${c}">${esc(label)}</button>`;
  box.innerHTML = `<div class="card" style="max-width:720px;max-height:80vh;overflow:auto;width:92%"><h2 class="t">시험 지원자로 시작</h2><p class="muted">가입 절차 없이 계정이 새로 만들어지고 바로 로그인됩니다. 같은 사람을 다시 골라도 새 계정이 생깁니다.</p>
    ${opt("new", "", "새 지원자(빈 지원서)")}<h3 style="margin:14px 0 4px">지원서 JSON 묶음(19명)</h3>${fx.data.json.map((x) => opt("json", x.code, `${x.name} · ${x.posting_code}`)).join("")}
    <h3 style="margin:14px 0 4px">이력서 PDF 묶음(19명)</h3>${fx.data.pdf.map((x) => opt("pdf", x.code, `${x.name} · ${x.posting_code}`)).join("")}
    <div style="text-align:right;margin-top:12px"><button class="btn" id="tpx">닫기</button></div><div id="tpmsg" class="muted"></div></div>`;
  document.body.appendChild(box);
  $("tpx").onclick = () => box.remove();
  box.querySelectorAll("button[data-k]").forEach((b) => (b.onclick = async () => {
    $("tpmsg").textContent = "만드는 중…";
    const r = await api("/api/auth/test-start", { method: "POST", body: { kind: b.dataset.k, code: b.dataset.c || null } });
    if (!r.ok) { $("tpmsg").textContent = detail(r); return; }
    const d = r.data.draft; location.href = d ? `/jobs/${d.posting_id}/apply` : "/";
  }));
}

// 회원가입 공통(CAN-002): 휴대폰 3-4-4 칸, 전체 동의 + 필수 항목
const GICON = '<svg width="18" height="18" viewBox="0 0 48 48" aria-hidden="true"><path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.3 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z"/><path fill="#FF3D00" d="M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z"/><path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.3 0-9.7-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z"/><path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.4-.4-3.5z"/></svg>';
function phoneBoxes() {
  const ids = ["p1", "p2", "p3"], max = [3, 4, 4];
  ids.forEach((id, i) => { const el = $(id); el.oninput = () => { el.value = el.value.replace(/\D/g, "").slice(0, max[i]); if (el.value.length === max[i] && ids[i + 1]) $(ids[i + 1]).focus(); }; });
  return () => ids.map((id) => $(id).value).join("-");                     // 서버가 형식을 다시 검사한다(3-4-4)
}
function agreeBoxes() {
  const subs = [$("ag_terms"), $("ag_privacy")];
  $("ag_all").onchange = () => subs.forEach((x) => (x.checked = $("ag_all").checked));
  subs.forEach((x) => (x.onchange = () => ($("ag_all").checked = subs.every((y) => y.checked))));
  return () => subs.every((x) => x.checked);
}
