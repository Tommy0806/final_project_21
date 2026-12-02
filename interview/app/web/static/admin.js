// 관리자 공통 틀: 로그인 확인, 사이드바, 위 띠(시험 모드·알림·계정·로그아웃). 화면 본문은 <div id="page"> 안에 둔다.
const MENU = [
  ["문서 올리기", "/admin/docs", "docs"], ["인력 요청 검토", "/admin/staffing", "staffing"], ["채용 공고", "/admin/job-postings", "postings"],
  ["지원자 현황", "/admin/applicants", "applicants"], ["1차 서류 결정", "/admin/documents", "documents"],
  ["AI 면접 설정", "/admin/postings/JP-BE-03/interview-setting", "setting"], ["평가 결과", "/admin/results", "results"],
  ["최종 합격 결정", "/admin/final", "final"],
];
async function admApi(path, opts = {}) {
  const r = await fetch(path, { credentials: "same-origin", headers: { "Content-Type": "application/json" }, ...opts, body: opts.body ? JSON.stringify(opts.body) : undefined });
  let data = null;
  try { data = await r.json(); } catch (e) { /* 본문 없음 */ }
  return { ok: r.ok, status: r.status, data };
}
const $ = (id) => document.getElementById(id);
function esc(s) { return String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }
async function adminShell(active) {
  const me = await admApi("/api/admin/me");
  if (me.status === 401) { location.href = "/admin/login"; return null; }
  const page = $("page");
  const shell = document.createElement("div");
  shell.id = "shell";
  shell.innerHTML = `<nav id="side"><div class="brand">정돌테크<small>채용 관리</small></div>${MENU.map(([t, h, k]) =>
    `<a href="${h}" class="${k === active ? "on" : ""} ${k === "soon" ? "soon" : ""}">${t}</a>`).join("")}</nav>
    <div id="main"><div id="top">${me.data.test_mode ? '<span class="pill test">시험 모드</span>' : ""}<span>알림 ${me.data.unread}</span>
    <span class="pill">${esc(me.data.name)}</span><a href="#" id="logout">로그아웃</a></div><div id="content"></div></div>`;
  document.body.appendChild(shell);
  $("content").appendChild(page);
  page.classList.remove("hidden");
  $("logout").onclick = async (e) => { e.preventDefault(); await admApi("/api/admin/logout", { method: "POST" }); location.href = "/admin/login"; };
  return me.data;
}
function pathId() { return Number((location.pathname.match(/\/(\d+)(?:\/|$)/) || [])[1] || 0); }

// 감정 참고 칸(UI-274·IV-71): 방사형 5축과 문구. 평가에 반영되지 않는다. 동의가 없으면 "동의 없음", 계산이 없으면 "분석 없음".
function radarSvg(traits) {
  const cx = 130, cy = 115, R = 80, n = traits.length;
  const pt = (i, f) => { const a = -Math.PI / 2 + (2 * Math.PI * i) / n; return [cx + Math.cos(a) * R * f, cy + Math.sin(a) * R * f]; };
  const ring = (f) => traits.map((_, i) => pt(i, f).join(",")).join(" ");
  const poly = traits.map((t, i) => pt(i, Math.max(0, Math.min(100, t.value ?? 0)) / 100).join(",")).join(" ");
  const labels = traits.map((t, i) => { const [x, y] = pt(i, 1.28); return `<text x="${x}" y="${y}" text-anchor="middle" font-size="12" fill="#4b5563">${esc(t.name)} ${t.value ?? "-"}</text>`; }).join("");
  const axes = traits.map((_, i) => `<line x1="${cx}" y1="${cy}" x2="${pt(i, 1)[0]}" y2="${pt(i, 1)[1]}" stroke="#e5e7eb"/>`).join("");
  return `<svg viewBox="0 0 260 240" width="260" height="240">${[0.33, 0.66, 1].map((f) => `<polygon points="${ring(f)}" fill="none" stroke="#e5e7eb"/>`).join("")}${axes}<polygon points="${poly}" fill="#4338ca33" stroke="#4338ca" stroke-width="2"/>${labels}</svg>`;
}
function affectHtml(a) {
  if (!a || a.status === "none") return '<div class="muted">표정 기반 참고 수치: 분석 없음</div>';
  if (a.label === "동의 없음" || a.label === "기능 꺼짐" || a.label === "분석 없음" || a.label === "계산 전") return `<div class="muted">표정 기반 참고 수치: <b>${esc(a.label)}</b></div>`;
  const un = (a.unusual || []).map((u) => `${u.item}번(${esc(u.why)})`).join(" · ") || "없음";
  return `<div style="display:flex;gap:18px;flex-wrap:wrap;align-items:center">${radarSvg(a.traits)}<div style="flex:1;min-width:240px">
    <div><span class="chip">표정 기반 참고 수치, 평가 미반영</span></div>
    <div style="margin:8px 0">평소와 달랐던 문항: ${un}</div>
    ${a.notes.length ? `<div>${a.notes.map((n) => esc(n)).join("<br>")}</div>` : '<div class="muted">설명 글이 없습니다(수치만 보입니다)</div>'}
    <div class="muted" style="margin-top:6px;font-size:12px">문항 ${a.counts.items}개 중 표본 부족 ${a.counts.low_sample}개 · 좌표표 ${esc(a.pad_map_version)} · 지표 식 ${esc(a.trait_formula_version)}(제안값)</div></div></div>`;
}

// ADM-030 지원자 상세의 아래 구역(목록 옆 패널과 전체 보기 화면이 함께 쓴다)
function applicantExtras(d) {
  const day = (iso) => (iso ? new Date(iso).toLocaleDateString("ko-KR", { timeZone: "Asia/Seoul", year: "numeric", month: "long", day: "numeric" }) : "");
  const alerts = [];
  if (d.purged) alerts.push(`<div class="warn">자료가 삭제된 지원자입니다(삭제됨). 개인정보와 이력서는 남아 있지 않습니다.</div>`);
  else if (d.retain_until) alerts.push(`<div class="warn">자료 삭제 예정일: ${day(d.retain_until)}</div>`);
  if (d.sparse && d.sparse.sparse) alerts.push(`<div class="warn">기재 부족 알림: ${esc(d.sparse.reason || "적은 내용이 적습니다")} <span class="muted">(평가 입력에는 쓰지 않습니다)</span></div>`);
  (d.repeat_warnings || []).forEach((w) => alerts.push(`<div class="warn">${esc(w.message)} <span class="muted">· ${esc(w.field)}</span></div>`));
  const revs = (d.revision_forms || []).length
    ? d.revision_forms.map((v, n) => `<details${n === 0 ? " open" : ""}><summary>개정 ${v.revision} · ${esc(day(v.saved_at))}${n === 0 ? " · 평가에 쓰인 마지막 개정" : ""}</summary>
        <div class="muted" style="margin:4px 0 8px">프로젝트: ${esc(((v.resume || {}).projects || []).map((p) => p.title).join(", ") || "없음")}</div>
        ${Object.entries((v.resume || {}).essays || {}).map(([k, x]) => `<b>${esc(k)}</b><p style="margin:2px 0 8px">${esc(x || "—")}</p>`).join("")}</details>`).join("")
    : `<ul>${(d.revisions || []).map((v) => `<li>개정 ${v.revision} · ${esc(v.source)} · ${esc(v.file_name || "")}</li>`).join("") || '<li class="muted">없음</li>'}</ul>`;
  return `${alerts.join("")}<h3 style="margin-top:12px">개정 이력</h3>${revs}
    <div style="margin-top:8px">원본 PDF: ${d.original_pdf ? `<a href="${d.original_pdf}" target="_blank">원본 PDF 열기</a>` : '<span class="muted">없음(웹 양식으로 냈거나 보관 기한이 지나 삭제됨)</span>'}</div>
    ${(d.warnings || []).length ? `<h3 style="margin-top:10px">PDF 읽기 경고</h3><ul>${d.warnings.map((w) => `<li class="muted">${esc(w)}</li>`).join("")}</ul>` : ""}`;
}
