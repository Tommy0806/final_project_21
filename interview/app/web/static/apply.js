// 지원서 작성·수정(CAN-005): PDF 올리기 → 자동 채움 → 확인·수정 → 제출. 수정 마감까지는 제출 뒤에도 같은 화면에서 고친다.
let CODE = (location.pathname.match(/\/jobs\/([^/]+)\/apply/) || [])[1];
const EDIT_AID = Number((location.pathname.match(/\/me\/applications\/(\d+)\/edit/) || [])[1] || 0);
const PII = [["name", "성명", "text", true], ["gender", "성별", "select", true], ["birth_date", "생년월일", "date", true], ["phone", "휴대전화", "tel", true], ["email", "이메일", "email", true], ["address", "주소", "text", false], ["github_url", "GitHub", "text", false]];
const SECTIONS = [
  { key: "educations", title: "학력", cols: [["school", "학교"], ["major", "전공"], ["status", "상태(졸업·재학)"], ["start_ym", "시작(YYYY-MM-DD)"], ["end_ym", "종료(YYYY-MM-DD)"], ["gpa", "학점"], ["gpa_scale", "만점"]] },
  { key: "awards", title: "수상", cols: [["name", "수상명"], ["issuer", "수여 기관"], ["acquired_ym", "수상일"], ["description", "수상 내용", "area"]] },
  { key: "careers", title: "경력", cols: [["company", "회사"], ["role", "직무"], ["start_ym", "시작(YYYY-MM-DD)"], ["end_ym", "종료(YYYY-MM-DD)"], ["summary_line", "한 줄 요약"], ["duty_detail", "수행 직무", "area"]] },
  { key: "certs", title: "자격증", cols: [["name", "자격증"], ["issuer", "발급 기관"], ["acquired_ym", "취득일"]] },
  { key: "trainings", title: "교육·활동", cols: [["name", "교육·활동명"], ["org", "기관"], ["start_ym", "시작"], ["end_ym", "종료"], ["description", "내용", "area"]] },
  { key: "skills", title: "보유기술", cols: [["field_raw", "분야"], ["skill_text_raw", "기술 내역"], ["description", "설명", "area"]] },
  { key: "projects", title: "프로젝트", cols: [["title", "제목"], ["start_date", "시작(YYYY-MM-DD)"], ["end_date", "종료(YYYY-MM-DD)"], ["team_size", "인원"], ["env_raw", "개발 환경"], ["role", "담당 역할", "area"], ["motivation", "동기·목표", "area"], ["process_result", "작업 과정과 성과", "area"], ["reflection", "느낀 점", "area"]] },
];
const ESSAYS = [["지원동기", "지원동기"], ["기술수행경험", "기술수행경험 및 문제해결경험"], ["입사후포부", "입사후포부"], ["성격장단점", "성격의 장·단점"]];
let FORM = null, AUTO = new Set(), DRAFT = null, APP = null, ERRORS = [], dirty = false;

const getP = (path) => path.split(".").reduce((o, k) => (o == null ? o : o[k]), FORM);
function setP(path, v) { const parts = path.split("."); let o = FORM; for (let i = 0; i < parts.length - 1; i++) o = o[parts[i]]; o[parts[parts.length - 1]] = v; }
const chip = (path) => (AUTO.has(path) ? '<span class="auto">자동 입력</span>' : "");
function input(path, label, type, req, area) {
  const v = getP(path) ?? "";
  const common = `data-path="${path}" id="in_${path.replace(/\./g, "_")}"`;
  const ctl = area ? `<textarea class="f" ${common}>${esc(v)}</textarea>` : type === "select" ? `<select class="f" ${common}><option value=""></option>${["남", "여"].map((o) => `<option ${v === o ? "selected" : ""}>${o}</option>`).join("")}</select>` : `<input class="f" type="${type || "text"}" value="${esc(v)}" ${common}>`;
  return `<div><label>${esc(label)}${req ? ' <span class="req">*</span>' : ""}<span id="ch_${path.replace(/\./g, "_")}">${chip(path)}</span>${ctl}</label><div class="fe" id="e_${path.replace(/\./g, "_")}"></div></div>`;
}
function render() {
  $("pii").innerHTML = PII.map(([k, l, t, r]) => input("pii." + k, l, t, r, false)).join("");
  $("sections").innerHTML = SECTIONS.map((s) => {
    const rows = FORM[s.key] || [];
    return `<div class="sec"><div class="sh"><h3>${s.title}</h3><span class="sp"></span><button class="btn" data-add="${s.key}">+ 추가</button></div>`
      + (rows.length ? "" : `<div class="empty">비어 있습니다(선택 항목)</div>`)
      + rows.map((_, i) => `<div class="rowbox"><div class="grid">${s.cols.map(([k, l, t]) => input(`${s.key}.${i}.${k}`, l, "text", false, t === "area")).join("")}</div>
      <button class="btn danger" data-del="${s.key}.${i}" style="margin-top:6px">삭제</button></div>`).join("") + `</div>`;
  }).join("");
  $("essays").innerHTML = ESSAYS.map(([k, l]) => input("essays." + k, l, "text", false, true)).join("");
  document.querySelectorAll("[data-path]").forEach((el) => { el.oninput = onEdit; el.onchange = onEdit; });
  document.querySelectorAll("[data-add]").forEach((b) => (b.onclick = () => { (FORM[b.dataset.add] = FORM[b.dataset.add] || []).push({}); dirty = true; render(); showErrors(); }));
  document.querySelectorAll("[data-del]").forEach((b) => (b.onclick = () => { const [k, i] = b.dataset.del.split("."); FORM[k].splice(Number(i), 1); dirty = true; render(); showErrors(); }));
  showErrors();
}
function onEdit(e) {
  const p = e.target.dataset.path; setP(p, e.target.value); dirty = true;
  if (AUTO.delete(p)) { const ch = $("ch_" + p.replace(/\./g, "_")); if (ch) ch.innerHTML = ""; }                       // 고치면 '자동 입력' 표시가 사라진다
  if (p === "pii.phone") e.target.value = phoneFmt(e.target.value), setP(p, e.target.value);
}
function showErrors() {
  document.querySelectorAll(".fe").forEach((x) => (x.textContent = "")); document.querySelectorAll(".hl").forEach((x) => x.classList.remove("hl"));
  for (const e of ERRORS) {
    const id = "e_" + e.field.replace(/\./g, "_"); const box = $(id); const el = $("in_" + e.field.replace(/\./g, "_"));
    if (box) { box.className = e.level === "warn" ? "fe fw" : "fe"; box.textContent = e.message; }
    if (el && e.level !== "warn") el.classList.add("hl");
  }
  const rej = ERRORS.filter((e) => e.level === "reject");
  $("errs").innerHTML = rej.length ? `<div class="errbox"><b>제출하려면 아래를 확인해 주세요 (${rej.length}건)</b><ul>${rej.map((e) => `<li><a href="#" data-go="${e.field}">${esc(label(e.field))}</a>: ${esc(e.message)}</li>`).join("")}</ul></div>` : "";
  document.querySelectorAll("[data-go]").forEach((a) => (a.onclick = (ev) => { ev.preventDefault(); goto(a.dataset.go); }));
}
function label(field) {
  if (field === "photo") return "증명사진"; if (field === "consent_external") return "외부 AI 처리 동의"; if (field === "posting") return "공고";
  const p = field.split("."); if (p[0] === "pii") return (PII.find((x) => x[0] === p[1]) || [0, p[1]])[1];
  const s = SECTIONS.find((x) => x.key === p[0]); if (s) return `${s.title} ${Number(p[1]) + 1}번 ${((s.cols.find((c) => c[0] === p[2])) || [0, p[2]])[1]}`;
  return p[1] || field;
}
function goto(field) { const el = $("in_" + field.replace(/\./g, "_")) || $(field === "photo" ? "photo" : "consent"); if (el) { el.scrollIntoView({ behavior: "smooth", block: "center" }); el.focus && el.focus(); } }

async function saveDraft() {
  const r = EDIT_AID ? await api(`/api/site/applications/${EDIT_AID}`, { method: "PUT", body: { form: FORM } })
    : await api(`/api/site/applications/drafts/${DRAFT.draft_id}`, { method: "PUT", body: { form: FORM, consent_external: $("consent").checked } });
  if (r.ok) { dirty = false; $("saved").textContent = EDIT_AID ? `수정을 저장했습니다(개정 ${r.data.revision})` : "임시 저장했습니다(초안은 지원이 아닙니다)"; if (!EDIT_AID) AUTO = new Set(r.data.auto_fields); ERRORS = EDIT_AID ? (r.data.warnings || []) : []; showErrors(); return true; }
  const d = r.data && r.data.detail;
  if (d && d.errors) { ERRORS = d.errors; showErrors(); } else $("saved").textContent = d && d.message ? d.message : "저장하지 못했습니다. 다시 눌러 주세요";
  return false;
}
$("save").onclick = saveDraft;
$("submit").onclick = async () => {
  if (EDIT_AID) { await saveDraft(); return; }
  $("saved").textContent = ""; if (!(await saveDraft())) return;
  const r = await api(`/api/site/applications/drafts/${DRAFT.draft_id}/submit`, { method: "POST", body: { consent_external: $("consent").checked } });
  if (r.ok) { location.href = "/me/applications"; return; }
  const d = r.data && r.data.detail;
  if (d && d.errors) { ERRORS = d.errors; showErrors(); const first = d.errors.find((e) => e.level === "reject"); if (first) goto(first.field); }
  else $("saved").textContent = d && d.message ? d.message : "잠시 뒤 다시 시도해 주세요";                       // 시스템 오류를 입력 오류처럼 보이지 않게 한다
};

// PDF 올리기: 진행 표시와 2초마다 상태 확인(APP-19)
$("pdfgo").onclick = async () => {
  const f = $("pdf").files[0]; if (!f) { $("pdfst").textContent = "PDF 파일을 골라 주세요"; return; }
  const fd = new FormData(); fd.append("draft_id", DRAFT.draft_id); fd.append("file", f);
  $("pdfst").textContent = "올리는 중…"; $("pbar").classList.remove("hidden"); $("pbar").firstElementChild.style.width = "15%";
  const r = await api("/api/site/applications/pdf", { method: "POST", body: fd });
  if (!r.ok) { $("pdfst").textContent = detail(r); $("pbar").classList.add("hidden"); return; }
  let w = 25;
  const t = setInterval(async () => {
    const s = await api(`/api/site/applications/pdf/${DRAFT.draft_id}`); w = Math.min(90, w + 8); $("pbar").firstElementChild.style.width = w + "%";
    if (!s.ok) return;
    if (s.data.status === "done") { clearInterval(t); $("pdfgo").textContent = "다시 올리기"; $("pbar").firstElementChild.style.width = "100%"; FORM = s.data.form; AUTO = new Set(s.data.auto_fields); render();
      $("pdfst").textContent = "지원서를 채웠습니다. 자동 입력된 칸을 확인하고 못 찾은 필수 칸을 채워 주세요." + (s.data.notes.length ? " (주의: " + s.data.notes.join(" / ") + ")" : ""); await validateNow(); }
    if (s.data.status === "failed") { clearInterval(t); $("pbar").classList.add("hidden"); $("pdfst").textContent = "파일을 읽지 못했습니다. 다시 올리거나 아래 양식에 직접 써 주세요."; }
  }, 2000);
};
async function validateNow() { const r = await api(`/api/site/applications/drafts/${DRAFT.draft_id}/validate`, { method: "POST" }); if (r.ok) { await api(`/api/site/applications/drafts/${DRAFT.draft_id}`, { method: "PUT", body: { form: FORM } }); ERRORS = r.data.errors.filter((e) => e.code !== "FIELD_REQUIRED" || e.field.startsWith("pii")); showErrors(); } }

$("photo").onchange = async () => {
  const f = $("photo").files[0]; if (!f) return; const fd = new FormData(); fd.append("draft_id", DRAFT.draft_id); fd.append("file", f);
  const r = await api("/api/site/applications/photo", { method: "POST", body: fd });
  if (r.ok) { $("photost").textContent = "올렸습니다"; $("pv").src = URL.createObjectURL(f); $("pv").style.display = "inline-block"; $("e_photo").textContent = ""; } else $("e_photo").textContent = detail(r);
};

(async () => {
  const me = await header(); if (!me) { location.href = "/login?next=" + encodeURIComponent(location.pathname + location.search); return; }
  const posts = EDIT_AID ? null : await api("/api/site/postings"); let p = posts ? ((posts.data && posts.data.items) || []).find((x) => x.id === CODE) : null;
  if (EDIT_AID) {
    const r = await api(`/api/site/applications/${EDIT_AID}`); if (!r.ok) { $("errs").innerHTML = `<div class="errbox">${esc(detail(r))}</div>`; return; }
    APP = r.data; FORM = APP.form; CODE = APP.posting_id;
    const ps = await api("/api/site/postings"); p = ((ps.data && ps.data.items) || []).find((x) => x.id === CODE) || null; $("title").textContent = (p ? p.title : "채용") + " · 지원서"; ["c_pdf", "photobox"].forEach((id) => $(id).classList.add("hidden")); $("consent").checked = true; $("consent").disabled = true;
    const ed = APP.edit_until ? new Date(APP.edit_until) : null; const md = ed ? `${ed.getMonth() + 1}월 ${ed.getDate()}일` : "";
    $("deadline").textContent = APP.editable ? `지원서는 1차 평가 시작 하루 전(${md})까지 수정할 수 있습니다.` : "수정 기간이 끝났습니다. 읽기 전용입니다.";
    $("save").textContent = "수정 저장"; $("submit").classList.add("hidden");
    if (!APP.editable) { $("save").classList.add("hidden"); document.querySelectorAll("input,textarea,select").forEach((x) => (x.disabled = true)); }
    render(); if (!APP.editable) document.querySelectorAll("input,textarea,select,button[data-add],button[data-del]").forEach((x) => (x.disabled = true)); return;
  }
  $("title").textContent = (p ? p.title : "채용") + " · 지원서";                                                      // 공고 코드는 보이지 않는다(N64)
  const d = await api("/api/site/applications/drafts", { method: "POST", body: { posting_code: CODE } });
  if (!d.ok) { const m = d.data && d.data.detail; $("errs").innerHTML = `<div class="errbox">${esc(m && m.message ? m.message : "지원서를 열 수 없습니다")}${m && m.code === "ACTIVE_APPLICATION_EXISTS" ? ' <a href="/me/applications">지원 현황 보기</a>' : ""}</div>`; $("c_pdf").classList.add("hidden"); document.querySelectorAll(".card").forEach((c) => c.classList.add("hidden")); return; }
  DRAFT = d.data; FORM = DRAFT.form; AUTO = new Set(DRAFT.auto_fields); $("consent").checked = DRAFT.consent_external === true; setTimeout(consentGate, 0);
  if (me.is_test) { $("photoreq").classList.add("hidden"); $("photost").textContent = "시험 지원자는 증명사진 없이 진행합니다"; }
  if (DRAFT.has_photo) $("photost").textContent = "올렸습니다";
  const ko = (iso) => new Date(iso).toLocaleDateString("ko-KR", { timeZone: "Asia/Seoul", month: "long", day: "numeric" });
  const dl = p && p.edit_until ? `지원서는 1차 평가 시작 하루 전(${ko(p.edit_until)})까지 수정할 수 있습니다.${p.apply_until ? " 접수 마감은 " + ko(p.apply_until) + "입니다." : ""}` : "";
  $("deadline").textContent = dl; render();
  if (DRAFT.source === "fixture") $("pdfst").textContent = "가상 지원자의 지원서로 채워져 있습니다. 동의를 직접 골라 제출해 주세요.";
  if (DRAFT.extract_status === "done") { $("pdfst").textContent = "PDF에서 읽은 내용으로 채워져 있습니다. 자동 입력된 칸을 확인해 주세요." + (DRAFT.extract_notes.length ? " (주의: " + DRAFT.extract_notes.join(" / ") + ")" : ""); await validateNow(); }
})();

function consentGate() {
  const ok = $("consent").checked;
  $("submit").disabled = !ok;
  $("cnote").textContent = ok || EDIT_AID ? "" : "외부 AI 처리에 동의해야 지원할 수 있습니다";
}
$("consent").addEventListener("change", consentGate);
setTimeout(consentGate, 0);
