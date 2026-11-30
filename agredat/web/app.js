"use strict";
const $ = (id) => document.getElementById(id);
const state = { projects: [], selected: null, filter: "all", offset: null, createKey: null, projectKey: null, analysisConfig: null, analyzing: false };
let pdfUpload = null;
let pdfPending = null;
const systemTheme = matchMedia("(prefers-color-scheme: dark)");
function theme() {
  const mode = localStorage.getItem("agredat.theme") || "system";
  $("theme").value = mode;
  document.documentElement.dataset.theme = mode === "system" ? (systemTheme.matches ? "dark" : "light") : mode;
}
$("theme").addEventListener("change", () => { localStorage.setItem("agredat.theme", $("theme").value); theme(); });
systemTheme.addEventListener("change", theme); theme();
function notice(message = "", error = false) { $("notice").textContent = message; $("notice").classList.toggle("error", error); }
function csrf() { return document.cookie.split("; ").find(x => x.startsWith("agredat_csrf="))?.split("=")[1] || ""; }
async function api(path, method = "GET", data) {
  const response = await fetch("/api/v1" + path, { method, credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf() }, body: data === undefined ? undefined : JSON.stringify(data) });
  const result = await response.json();
  if (!response.ok) {
    if (response.status === 401) showLogin();
    const error = new Error(result.error?.message || "Не удалось выполнить запрос."); error.status = response.status; throw error;
  }
  return result;
}
function showLogin() { $("workspace").hidden = true; $("login-panel").hidden = false; $("logout").hidden = true; $("settings-button").hidden = true; $("settings-dialog").close(); $("provider-settings-form").elements.token.value = ""; searchState.generation++; searchState.active = false; $("search-panel").hidden = true; $("search-results").replaceChildren(); $("search-evidence").replaceChildren(); $("search-evidence").hidden = true; $("search-query").value = ""; $("materials").hidden = false; $("editor").hidden = true; state.selected = null; state.filter = "all"; }
async function action(fn) { try { await fn(); } catch (error) { notice(error.message, true); } }
function button(text, fn) { const el = document.createElement("button"); el.type = "button"; el.textContent = text; el.addEventListener("click", () => action(fn)); return el; }
function scope() {
  $("scope-nav").replaceChildren();
  const options = [["all", "Все материалы"], ["inbox", "Входящие"], ...state.projects.map(p => [p.id, p.name])];
  for (const [id, name] of options) {
    const el = button(name, async () => { state.filter = id; scope(); await materials(); });
    if (state.filter === id) { el.setAttribute("aria-current", "page"); $("scope-title").textContent = name; }
    $("scope-nav").append(el);
  }
}
function projectChecks(ids = []) {
  $("project-checks").replaceChildren();
  for (const project of state.projects) {
    const label = document.createElement("label"); label.className = "check";
    const input = document.createElement("input"); input.type = "checkbox"; input.name = "project_ids"; input.value = project.id; input.checked = ids.includes(project.id);
    label.append(input, document.createTextNode(project.name)); $("project-checks").append(label);
  }
}
async function loadProjects() {
  state.projects = []; let offset = 0;
  while (offset !== null) { const result = await api("/projects?limit=100&offset=" + offset); state.projects.push(...result.items); offset = result.next_offset; }
  scope();
}
async function workspace() {
  await loadProjects(); await materials();
  $("login-panel").hidden = true; $("workspace").hidden = false; $("logout").hidden = false;
  $("settings-button").hidden = false;
}
let providerPreferences = null;
const preferenceFields = ["model", "local_url", "monthly_usd", "per_run_usd", "input_usd_per_million", "output_usd_per_million", "max_output_tokens", "timeout_seconds"];
function displayProviderProfile() {
  const form = $("provider-settings-form"); const provider = form.elements.provider.value;
  const profile = providerPreferences.profiles[provider];
  for (const key of preferenceFields) form.elements[key].value = profile[key];
  form.elements.enabled.checked = profile.enabled; form.elements.token.value = ""; form.elements.clear_token.checked = false;
  $("openrouter-settings").hidden = provider !== "openrouter"; $("llama-settings").hidden = provider === "openrouter";
  $("local-server-label").textContent = provider === "ollama" ? "Адрес Ollama" : "Адрес llama.cpp";
  $("local-server-help").textContent = provider === "ollama" ? "Сервер на этом ПК из Docker: http://host.docker.internal:11434/v1. Разрешены только установленные локальные модели; облачные модели Ollama не используются." : "Для сервера на этом ПК из Docker используйте host.docker.internal. Нужен llama-server с /v1/chat/completions.";
  $("token-status").textContent = providerPreferences.token_present ? "Токен сохранён; значение скрыто." : "Токен не задан.";
  $("settings-notice").textContent = "";
}
$("settings-button").addEventListener("click", () => action(async () => {
  providerPreferences = await api("/settings/providers");
  const semantic = await api("/settings/semantic"); const semanticForm = $("semantic-settings-form");
  semanticForm.elements.enabled.checked = semantic.enabled; semanticForm.elements.model.value = semantic.model; semanticForm.elements.local_url.value = semantic.local_url; $("semantic-settings-notice").textContent = "";
  $("provider-settings-form").elements.provider.value = providerPreferences.provider;
  displayProviderProfile(); $("settings-dialog").showModal();
}));
$("close-settings").addEventListener("click", () => $("settings-dialog").close());
$("settings-dialog").addEventListener("close", () => { $("provider-settings-form").elements.token.value = ""; $("settings-button").focus(); });
$("provider-settings-form").elements.provider.addEventListener("change", displayProviderProfile);
$("provider-settings-form").addEventListener("submit", async event => {
  event.preventDefault(); const form = event.target; const submit = form.querySelector("button[type=submit]"); submit.disabled = true;
  const body = { provider: form.elements.provider.value, enabled: form.elements.enabled.checked, clear_token: form.elements.clear_token.checked };
  for (const key of preferenceFields) body[key] = form.elements[key].value;
  body.max_output_tokens = Number(body.max_output_tokens); body.timeout_seconds = Number(body.timeout_seconds);
  if (form.elements.token.value.trim()) body.token = form.elements.token.value.trim();
  try {
    providerPreferences = await api("/settings/providers", "PUT", body); displayProviderProfile();
    $("settings-notice").textContent = "Настройки сохранены. Вызов модели не выполнялся.";
    if (state.selected) await loadAnalysis(state.selected.id);
  } catch (error) { $("settings-notice").textContent = error.message; }
  finally { form.elements.token.value = ""; delete body.token; submit.disabled = false; }
});
async function materials(append = false) {
  const filter = state.filter === "inbox" ? "&inbox=true" : state.filter === "all" ? "" : "&project_id=" + encodeURIComponent(state.filter);
  const result = await api("/materials?limit=25&offset=" + (append ? state.offset : 0) + filter);
  state.offset = result.next_offset;
  if (!append) $("materials").replaceChildren();
  if (!result.items.length && !append) { const p = document.createElement("p"); p.className = "muted"; p.textContent = "Здесь пока нет материалов. Сохраните первую мысль."; $("materials").append(p); }
  for (const material of result.items) {
    const card = document.createElement("article"); card.className = "card";
    card.append(button(material.current.title, () => openMaterial(material.id)));
    const status = {saved: "Сохранён, не обработан", processed: `Обработан · ${reviewStates[material.current.review_state] || "Не проверено"}`, processing: "Обрабатывается", error: "Ошибка анализа", unknown: "Исход анализа не определён"}[material.current.processing_state];
    const meta = document.createElement("p"); meta.className = "meta"; meta.textContent = `${{text:"Текст", markdown:"Markdown", pdf:"PDF"}[material.current.kind]} · Версия ${material.current.number} · ${status} · ${new Date(material.current.created_at).toLocaleString("ru-RU")}`;
    card.append(meta); $("materials").append(card);
  }
  $("more").hidden = state.offset === null;
  if (searchState.active) await search();
}
function editor(material = null) {
  $("search-evidence").hidden = true;
  pdfUpload = null; pdfPending = null;
  state.selected = material; state.createKey = material ? null : crypto.randomUUID();
  const form = $("material-form"); form.reset();
  $("editor").hidden = false; $("editor-title").textContent = material ? "Редактировать материал" : "Новый материал";
  const current = material?.current;
  $("material-text-label").textContent = current?.kind === "pdf" ? "Извлечённый текст PDF" : "Оригинал";
  form.elements.text.readOnly = current?.kind === "pdf"; form.elements.text.required = true;
  form.elements.kind.disabled = current?.kind === "pdf"; $("import-file").disabled = current?.kind === "pdf";
  $("pdf-import-note").textContent = "PDF: до 5 МиБ, 100 страниц. Извлечение текста при сохранении; сканы требуют OCR.";
  for (const key of ["title", "text", "kind", "comment"]) if (current) form.elements[key].value = current[key];
  projectChecks(current?.project_ids || (state.filter !== "all" && state.filter !== "inbox" ? [state.filter] : []));
  $("history").replaceChildren();
  $("pdf-source").replaceChildren(); $("pdf-source").hidden = !current?.pdf;
  if (current?.pdf) pdfSource(current, material.id, $("pdf-source"));
  $("analysis-panel").hidden = !material; $("analysis-results").replaceChildren();
  $("external-consent").checked = false;
  if (material) {
    const heading = document.createElement("h2"); heading.textContent = "История версий"; $("history").append(heading);
    for (const version of [...material.versions].reverse()) {
      const details = document.createElement("details"); const summary = document.createElement("summary");
      summary.textContent = `Версия ${version.number} · ${new Date(version.created_at).toLocaleString("ru-RU")}`;
      const context = document.createElement("p"); context.className = "meta";
      const names = version.project_ids.map(id => state.projects.find(p => p.id === id)?.name || id);
      context.textContent = `${version.title} · ${version.kind} · ${names.join(", ") || "Входящие"} · ${version.comment || "Без комментария"}`;
      const original = document.createElement("pre"); original.textContent = version.text;
      details.append(summary, context, original); $("history").append(details);
      if (version.pdf && version.id !== current.id) pdfSource(version, material.id, details);
    }
  }
  form.elements.title.focus();
  if (material) action(() => loadAnalysis(material.id));
}

function pdfSource(version, materialId, container) {
  const heading = document.createElement("h3"); heading.textContent = "Оригинал PDF и страницы";
  const meta = document.createElement("p"); meta.className = "meta";
  meta.textContent = `${version.pdf.filename} · ${version.pdf.pages.length} страниц · SHA-256 ${version.pdf.sha256} · ${version.pdf.extractor}`;
  const original = document.createElement("a"); original.href = `/api/v1/materials/${materialId}/versions/${version.id}/original`; original.textContent = "Скачать оригинальный PDF";
  container.append(heading, meta, original);
  const empty = version.pdf.pages.filter(page => !version.text.slice(page.start,page.end).trim()).map(page => page.number);
  if (empty.length) { const warning = document.createElement("p"); warning.textContent = `Нет извлечённого текста на страницах: ${empty.join(", ")}. Они могут быть пустыми или содержать сканы; изображения не анализируются.`; container.append(warning); }
  for (const page of version.pdf.pages) {
    const details = document.createElement("details"); details.id = `pdf-page-${version.id}-${page.number}`;
    const title = document.createElement("summary"); title.textContent = `Страница PDF ${page.number}`;
    const text = document.createElement("pre"); text.textContent = version.text.slice(page.start,page.end) || "Текст не извлечён.";
    details.append(title, text); container.append(details);
  }
}
function pdfPageLinks(item, versionId, parent) {
  if (!item.pages?.length) return;
  const links = document.createElement("p"); links.className = "meta";
  for (const page of item.pages) {
    const link = document.createElement("a"); link.href = `#pdf-page-${versionId}-${page}`; link.textContent = `Страница ${page} `;
    link.addEventListener("click", event => {
      const target = document.getElementById(`pdf-page-${versionId}-${page}`);
      if (target) { event.preventDefault(); for (let node = target; node; node = node.parentElement) if (node.tagName === "DETAILS") node.open = true; target.scrollIntoView({behavior:"smooth",block:"center"}); }
    }); links.append(link);
  } parent.append(links);
}

const analysisStatuses = {running: "Обрабатывается", succeeded: "Обработан, не проверен человеком", failed: "Ошибка провайдера", unknown: "Исход вызова не определён; автоматического повтора нет"};
const reviewStates = {unreviewed: "Не проверено", partial: "Проверено частично", confirmed: "Все пункты подтверждены", rejected: "Все пункты отклонены", reviewed: "Все пункты проверены"};
const itemStates = {unreviewed: "Не проверено", confirmed: "Подтверждено", rejected: "Отклонено"};
const reviewActions = {confirm: "Подтверждение", reject: "Отклонение", correct: "Исправление", reset: "Возврат на проверку"};
const itemKinds = ["наблюдение", "утверждение источника", "идея", "задача", "требование", "ограничение", "решение", "открытый вопрос", "гипотеза ИИ"];
function reviewItems(run, container) {
  const help = document.createElement("p"); help.className = "muted";
  help.textContent = run.is_current ? "Проверьте каждый пункт. Исправление сохраняется как подтверждённая формулировка человека. Цитаты остаются привязаны к исходнику." : "Это анализ предыдущей версии. Проверка относится только к указанной версии исходника.";
  container.append(help);
  for (const [index, item] of run.reviewed_items.entries()) {
    const card = document.createElement("section"); card.className = "review-item";
    const heading = document.createElement("h3"); heading.textContent = `Пункт ${index + 1} · ${item.kind} · ${itemStates[item.state]}`;
    const text = document.createElement("p"); text.textContent = item.text;
    const author = document.createElement("small"); author.textContent = item.edited ? "Формулировка исправлена человеком" : "Формулировка ИИ";
    const quote = document.createElement("blockquote"); quote.textContent = item.quote;
    const evidence = document.createElement("small"); evidence.textContent = `${run.source_pdf ? "Цитата извлечённого текста" : "Точная цитата"} · символы ${item.start}–${item.end} · версия ${run.source_version_id}`;
    const comparison = document.createElement("details");
    const compareTitle = document.createElement("summary"); compareTitle.textContent = "Исходный пункт модели";
    const original = document.createElement("pre"); original.textContent = `${run.knowledge[index].kind}\n${run.knowledge[index].text}`;
    comparison.append(compareTitle, original);
    const commentLabel = document.createElement("label"); commentLabel.textContent = "Комментарий к проверке";
    const comment = document.createElement("textarea"); comment.maxLength = 3000; comment.rows = 2; commentLabel.append(comment);
    const buttons = document.createElement("div"); buttons.className = "review-buttons";
    const correction = document.createElement("details");
    const editTitle = document.createElement("summary"); editTitle.textContent = "Исправить формулировку";
    const kindLabel = document.createElement("label"); kindLabel.textContent = "Тип пункта";
    const kind = document.createElement("select");
    for (const name of itemKinds) { const option = document.createElement("option"); option.value = name; option.textContent = name; kind.append(option); }
    kind.value = item.kind; kindLabel.append(kind);
    const textLabel = document.createElement("label"); textLabel.textContent = "Исправленная формулировка";
    const edit = document.createElement("textarea"); edit.value = item.text; edit.maxLength = 3000; edit.rows = 3; textLabel.append(edit);
    let pending = null;
    function button(label, actionName, parent) {
      const button = document.createElement("button"); button.type = "button"; button.textContent = label;
      button.addEventListener("click", () => action(async () => {
        const body = {expected_revision: run.review_revision, item_index: index, action: actionName, comment: comment.value};
        if (actionName === "correct") { if (!edit.value.trim()) throw new Error("Введите исправленную формулировку."); body.kind = kind.value; body.text = edit.value; }
        const fingerprint = JSON.stringify(body);
        if (pending && pending.fingerprint !== fingerprint) throw new Error("Исход предыдущего сохранения неизвестен. Повторите его без изменений или обновите результаты.");
        pending ||= {fingerprint, key: crypto.randomUUID()};
        card.querySelectorAll("button").forEach(x => { x.disabled = true; });
        try {
          await api(`/analyses/${run.id}/reviews`, "POST", {...body, request_key: pending.key});
          pending = null; notice("Проверка сохранена. Исходный ответ модели сохранён.");
          await materials();
          if (state.selected?.id === run.material_id) await loadAnalysis(run.material_id);
        } catch (error) { if (error.status && error.status < 500) pending = null; throw error; }
        finally { card.querySelectorAll("button").forEach(x => { x.disabled = false; }); }
      }));
      parent.append(button);
    }
    button("Подтвердить", "confirm", buttons); button("Отклонить", "reject", buttons); button("Вернуть на проверку", "reset", buttons);
    correction.append(editTitle, kindLabel, textLabel); button("Сохранить исправление", "correct", correction);
    card.append(heading, text, author, quote, evidence, comparison, commentLabel, buttons, correction); container.append(card);
    pdfPageLinks(item, run.source_version_id, evidence);
  }
  if (!run.reviewed_items.length) { const p = document.createElement("p"); p.textContent = "Модель не выделила пунктов для проверки."; container.append(p); }
  const download = document.createElement("a"); download.href = `/api/v1/analyses/${run.id}/reviewed-markdown`; download.textContent = "Скачать Markdown с проверкой"; container.append(download);
  const history = document.createElement("details"); const title = document.createElement("summary"); title.textContent = `История проверки · ${run.review_revision} действий`;
  const entries = document.createElement("div"); const more = document.createElement("button"); more.type = "button"; more.textContent = "Загрузить историю";
  let offset = 0;
  more.addEventListener("click", () => action(async () => {
    more.disabled = true;
    try {
      const page = await api(`/analyses/${run.id}/reviews?offset=${offset}`);
      for (const event of page.items) {
        const p = document.createElement("p"); p.className = "meta";
        p.textContent = `№${event.revision} · ${reviewActions[event.action]} · пункт ${event.item_index + 1} · ${new Date(event.created_at).toLocaleString("ru-RU")} · автор ${event.author_id}${event.comment ? " · " + event.comment : ""}`;
        const snapshot = document.createElement("pre"); const item = event.items[event.item_index];
        snapshot.textContent = `${item.kind} · ${itemStates[item.state]}\n${item.text}\nЦитата: ${item.quote}`;
        entries.append(p, snapshot);
      }
      offset = page.next_offset; more.hidden = offset === null; more.textContent = "Ещё действия";
    } finally { more.disabled = false; }
  }));
  history.append(title, entries, more); container.append(history);
}
async function loadAnalysis(id) {
  const config = await api("/analysis/config");
  let offset = 0; const runs = [];
  while (offset !== null) { const page = await api(`/materials/${id}/analyses?offset=${offset}`); runs.push(...page.items); offset = page.next_offset; }
  if (state.selected?.id !== id) return;
  state.analysisConfig = config;
  $("analysis-scope").textContent = state.selected.current.kind === "pdf" ? "Передаются только извлечённый текст PDF, название и комментарий. Файл и изображения не передаются. Страницы цитат определяются приложением." : "Используется только сохранённая версия: оригинал, название и комментарий. Другие материалы не передаются.";
  $("analysis-config").textContent = `${config.provider} · ${config.model || "модель не выбрана"} · ${config.available ? "Готов к ручному запуску" : config.reason}${config.external ? ` · лимит запуска $${config.per_run_usd}, месяца $${config.monthly_usd}` : " · локальная обработка"}`;
  $("external-consent-label").hidden = !config.external;
  $("analyze").disabled = !config.available || state.analyzing;
  $("analysis-results").replaceChildren();
  if (!runs.length) { const p = document.createElement("p"); p.className = "muted"; p.textContent = "Анализов пока нет."; $("analysis-results").append(p); }
  for (const run of runs) {
    const details = document.createElement("details"); details.open = run.is_current;
    const summary = document.createElement("summary"); summary.textContent = `${run.status === "succeeded" ? reviewStates[run.review_state] : analysisStatuses[run.status]} · ${run.is_current ? "текущая версия" : "предыдущая версия"}`;
    const meta = document.createElement("p"); meta.className = "meta";
    meta.textContent = `${run.provider} · ${run.model} · ${new Date(run.created_at).toLocaleString("ru-RU")} · версия ${run.source_version_id} · резерв $${run.reserved_usd} · стоимость ${run.actual_usd === null ? "не сообщена" : "$" + run.actual_usd}`;
    details.append(summary, meta);
    if (run.source_pdf) { const pdf = document.createElement("p"); pdf.className = "meta"; pdf.textContent = `PDF ${run.source_pdf.filename} · SHA-256 ${run.source_pdf.sha256}`; details.append(pdf); }
    if (run.markdown) {
      const original = document.createElement("pre"); original.textContent = run.markdown;
      reviewItems(run, details);
      const model = document.createElement("details"); const modelTitle = document.createElement("summary"); modelTitle.textContent = "Исходный ответ модели целиком";
      const link = document.createElement("a"); link.href = `/api/v1/analyses/${run.id}/markdown`; link.textContent = "Скачать исходный Markdown"; link.download = `analysis-${run.id}.md`;
      model.append(modelTitle, link, original); details.append(model);
    } else if (run.error_code) { const p = document.createElement("p"); p.textContent = "Результат не сохранён: " + run.error_code + ". Повтор этого запуска не вызывает модель заново."; details.append(p); }
    $("analysis-results").append(details);
  }
}
$("refresh-analysis").addEventListener("click", () => action(() => loadAnalysis(state.selected.id)));
$("analyze").addEventListener("click", () => action(async () => {
  const selected = state.selected; const form = $("material-form");
  const changed = ["title", "text", "kind", "comment"].some(key => form.elements[key].value !== selected.current[key]) || [...document.querySelectorAll("#project-checks input:checked")].map(x => x.value).sort().join() !== [...selected.current.project_ids].sort().join();
  if (changed) throw new Error("Сначала сохраните изменения материала.");
  if (state.analysisConfig.external && !$("external-consent").checked) throw new Error("Разрешите передачу этой версии в OpenRouter.");
  state.analyzing = true; $("analyze").disabled = true;
  notice("Анализ запущен. Ожидаем ответ модели; повторное нажатие не требуется.");
  try {
    const run = await api(`/materials/${selected.id}/analyses`, "POST", { expected_version_id: selected.current.id, allow_external: $("external-consent").checked });
    notice(run.status === "succeeded" ? reviewStates[run.review_state] : analysisStatuses[run.status], run.status === "unknown" || run.status === "failed");
    await materials();
  } finally { state.analyzing = false; if (state.selected?.id === selected.id) await loadAnalysis(selected.id); }
}));
async function openMaterial(id) { editor(await api("/materials/" + id)); $("search-evidence").hidden = true; }

const searchState = {active: false, offset: null, generation: 0, signature: null};
let pendingSearches = 0;
$("semantic-settings-form").addEventListener("submit", event => { event.preventDefault(); action(async () => {
  const form = event.target; const submit = form.querySelector("button[type=submit]"); submit.disabled = true;
  try { await api("/settings/semantic", "PUT", {enabled:form.elements.enabled.checked, model:form.elements.model.value, local_url:form.elements.local_url.value}); $("semantic-settings-notice").textContent = "Настройки поиска сохранены. Модель не вызывалась."; }
  catch (error) { $("semantic-settings-notice").textContent = error.message; }
  finally { submit.disabled = false; }
}); });
$("search-mode").addEventListener("change", () => {
  $("semantic-options").hidden = $("search-mode").value !== "semantic";
  $("search-help").textContent = $("search-mode").value === "semantic" ? "Локальная модель ищет близкие по смыслу фрагменты. Первый поиск строит индекс; до 2 минут. Близость не подтверждает истинность. Только текущие версии." : "Буквальная фраза без учёта регистра. Только текущие версии; без вызова ИИ.";
});
function markedText(container, text, start, end) {
  const chars = Array.from(text); const mark = document.createElement("mark");
  mark.textContent = chars.slice(start, end).join("");
  container.append(document.createTextNode(chars.slice(0, start).join("")), mark, document.createTextNode(chars.slice(end).join("")));
}
function editorChanged() {
  if ($("editor").hidden) return false;
  const form = $("material-form"); const current = state.selected?.current;
  if (!current) return !!(pdfUpload || form.elements.title.value || form.elements.text.value || form.elements.comment.value);
  return ["title", "text", "kind", "comment"].some(key => form.elements[key].value !== current[key]) || [...document.querySelectorAll("#project-checks input:checked")].map(x => x.value).sort().join() !== [...current.project_ids].sort().join();
}
async function openSearchSource(hit) {
  if (editorChanged()) throw new Error("Сначала сохраните изменения или закройте редактор, затем откройте источник поиска.");
  const material = await api("/materials/" + hit.material_id);
  const version = material.versions.find(v => v.id === hit.version_id);
  if (!version || version.content_hash !== hit.source_hash) throw new Error("Версия источника недоступна. Обновите поиск.");
  notice();
  editor(material);
  const evidence = $("search-evidence"); evidence.replaceChildren(); evidence.hidden = false;
  const heading = document.createElement("h3"); heading.textContent = `Источник поиска · версия ${version.number}`;
  const meta = document.createElement("p"); meta.className = "meta";
  meta.textContent = `${version.title} · ${version.id}${version.id !== material.current.id ? " · предыдущая версия, текущая уже изменилась" : " · текущая версия"}`;
  evidence.append(heading, meta);
  if (hit.category === "confirmed") {
    const note = document.createElement("p"); note.className = "meta";
    note.textContent = `Подтверждённый пункт ${hit.item_index + 1} · проверка №${hit.review_revision} на момент поиска. Актуальные статусы — в разделе анализа.`;
    evidence.append(note);
  }
  const source = version[hit.field === "knowledge" ? "text" : hit.field];
  const chars = Array.from(source); const start = Math.max(0, hit.start - 100); const end = Math.min(chars.length, hit.end + 150);
  const quote = document.createElement("pre"); markedText(quote, chars.slice(start, end).join(""), hit.start - start, hit.end - start);
  evidence.append(quote); pdfPageLinks(hit, version.id, evidence);
  evidence.scrollIntoView({behavior:"smooth",block:"start"});
}
async function search(append = false) {
  const phrase = $("search-query").value.trim();
  if (Array.from(phrase).length < 2) throw new Error("Введите минимум 2 символа для поиска.");
  const generation = ++searchState.generation;
  const semantic = $("search-mode").value === "semantic";
  const signature = JSON.stringify([phrase, $("search-category").value, state.filter, semantic, $("search-min-score").value]);
  if (signature !== searchState.signature) append = false;
  searchState.signature = signature;
  const params = new URLSearchParams({q:phrase, category:$("search-category").value, offset:String(append ? searchState.offset : 0), limit:semantic ? "10" : "25"});
  if (state.filter === "inbox") params.set("inbox", "true"); else if (state.filter !== "all") params.set("project_id", state.filter);
  searchState.active = true; $("search-panel").hidden = false; $("materials").hidden = true; $("more").hidden = true;
  if (!append) $("search-results").replaceChildren();
  $("search-more").hidden = true; $("search-status").textContent = semantic ? "Ищем по смыслу локально; недостающие фрагменты добавляются в индекс…" : "Ищем в сохранённых данных…";
  const submit = $("search-form").querySelector("button[type=submit]"); pendingSearches++; submit.disabled = true;
  try {
    const body = {q:phrase, category:$("search-category").value, offset:append ? searchState.offset : 0, limit:10, min_score:Number($("search-min-score").value)};
    if (state.filter === "inbox") body.inbox = true; else if (state.filter !== "all") body.project_id = state.filter;
    const result = semantic ? await api("/search/semantic", "POST", body) : await api("/search?" + params);
    if (generation !== searchState.generation) return;
    searchState.offset = result.next_offset;
    for (const hit of result.items) {
      const card = document.createElement("article"); card.className = "card search-hit";
      const meta = document.createElement("p"); meta.className = "meta";
      const fields = {text:"текст",title:"название",comment:"комментарий"};
      meta.textContent = hit.category === "source" ? `Исходник · ${fields[hit.field]} · ${hit.format} · версия ${hit.version_number}` : `Подтверждено · ${hit.kind} · ${hit.edited ? "исправлено человеком" : "формулировка ИИ"} · версия ${hit.version_number}`;
      if (hit.semantic) meta.textContent += ` · близость ${hit.score.toFixed(3)}`;
      const snippet = document.createElement("p"); if (hit.snippet.leading) snippet.append("…");
      if (hit.semantic) snippet.append(document.createTextNode(hit.snippet.text)); else markedText(snippet, hit.snippet.text, hit.snippet.start, hit.snippet.end); if (hit.snippet.trailing) snippet.append("…");
      card.append(button(hit.title, () => openSearchSource(hit)), meta, snippet);
      if (hit.category === "confirmed") { const quote = document.createElement("blockquote"); quote.textContent = hit.quote; card.append(quote); }
      if (hit.pages.length) { const pages = document.createElement("small"); pages.textContent = "Страницы PDF: " + hit.pages.join(", "); card.append(pages); }
      card.append(button("Открыть источник", () => openSearchSource(hit))); $("search-results").append(card);
    }
    const count = $("search-results").children.length;
    $("search-status").textContent = count ? `Показано результатов: ${count}${result.next_offset !== null ? " · есть ещё" : ""}. Область: ${$("scope-title").textContent}.` : "Совпадений нет. Попробуйте другую фразу или область.";
    if (semantic) $("search-status").textContent += ` ${result.model} · фрагментов: ${result.indexed_fragments}.`;
    $("search-more").hidden = result.next_offset === null;
  } catch (error) { if (generation === searchState.generation) $("search-status").textContent = error.message; throw error; }
  finally { pendingSearches--; submit.disabled = pendingSearches > 0; }
}
$("search-form").addEventListener("submit", event => { event.preventDefault(); action(() => search()); });
$("search-more").addEventListener("click", () => action(() => search(true)));
$("clear-search").addEventListener("click", () => action(async () => {
  searchState.generation++; searchState.active = false; searchState.offset = null;
  $("search-query").value = ""; $("search-panel").hidden = true; $("search-results").replaceChildren(); $("materials").hidden = false;
  await materials(); $("search-query").focus();
}));
$("new-material").addEventListener("click", () => { notice(); editor(); });
$("close-editor").addEventListener("click", () => { $("editor").hidden = true; $("new-material").focus(); });
$("refresh").addEventListener("click", () => action(() => materials()));
$("more").addEventListener("click", () => action(() => materials(true)));
$("logout").addEventListener("click", () => action(async () => { await api("/auth/logout", "POST", {}); showLogin(); notice(); $("login-form").elements.password.value = ""; }));
$("login-form").addEventListener("submit", event => { event.preventDefault(); action(async () => {
  const form = event.target; await api("/auth/login", "POST", { name: form.elements.name.value, password: form.elements.password.value }); form.elements.password.value = ""; notice(); await workspace();
}); });
$("project-form").addEventListener("submit", event => { event.preventDefault(); action(async () => {
  const form = event.target; const submit = form.querySelector("button"); submit.disabled = true;
  state.projectKey ||= crypto.randomUUID();
  try { const project = await api("/projects", "POST", { request_key: state.projectKey, name: form.elements.name.value, description: form.elements.description.value }); state.projectKey = null; form.reset(); await loadProjects(); if (!$("editor").hidden) { const ids = [...document.querySelectorAll("#project-checks input:checked")]; projectChecks(ids.map(x => x.value)); } notice(`Проект «${project.name}» создан.`); } finally { submit.disabled = false; }
}); });
$("material-form").addEventListener("submit", event => { event.preventDefault(); action(async () => {
  const form = event.target; const submit = form.querySelector("button[type=submit]"); submit.disabled = true;
  const body = { title: form.elements.title.value, text: form.elements.text.value, kind: form.elements.kind.value, comment: form.elements.comment.value, project_ids: [...document.querySelectorAll("#project-checks input:checked")].map(x => x.value) };
  if (pdfUpload && !state.selected) {
    const pdfBody = {title: body.title, comment: body.comment, project_ids: body.project_ids, filename:pdfUpload.filename, content_base64:pdfUpload.content, request_key:state.createKey};
    const fingerprint = JSON.stringify(pdfBody);
    try {
      if (pdfPending && pdfPending !== fingerprint) throw new Error("Исход импорта неизвестен. Повторите без изменений или откройте список материалов.");
      pdfPending = fingerprint; notice("Сохраняем PDF и извлекаем текст по страницам…");
      const saved = await api("/materials/import-pdf", "POST", pdfBody);
      editor(saved); await materials(); notice("PDF и текст страниц сохранены. Анализ не запускался.");
    } catch (error) { if (error.status && error.status < 500) pdfPending = null; throw error; }
    finally { submit.disabled = false; }
    return;
  }
  if (state.selected) body.expected_version_id = state.selected.current.id; else body.request_key = state.createKey;
  try { const saved = await api(state.selected ? "/materials/" + state.selected.id : "/materials", state.selected ? "PUT" : "POST", body); editor(saved); await materials(); notice("Материал сохранён. Анализ не запускался."); } finally { submit.disabled = false; }
}); });
$("import-file").addEventListener("change", () => action(async () => {
  const file = $("import-file").files[0]; if (!file) return;
  if (/\.pdf$/i.test(file.name)) {
    if (state.selected) throw new Error("Для PDF создайте новый материал. Существующий исходник сохранён.");
    if (file.size > 5 * 1024 * 1024) throw new Error("PDF превышает 5 МиБ.");
    if (pdfPending) throw new Error("Сначала выясните исход предыдущего импорта: проверьте список материалов.");
    const bytes = new Uint8Array(await file.arrayBuffer()); let binary = "";
    for (let offset = 0; offset < bytes.length; offset += 32768) binary += String.fromCharCode(...bytes.subarray(offset,offset+32768));
    pdfUpload = {filename:file.name,content:btoa(binary)}; state.createKey = crypto.randomUUID();
    const form = $("material-form"); form.elements.kind.value = "pdf"; form.elements.kind.disabled = true;
    $("material-text-label").textContent = "Извлечённый текст PDF (после сохранения)";
    form.elements.text.value = ""; form.elements.text.readOnly = true; form.elements.text.required = false;
    if (!form.elements.title.value) form.elements.title.value = file.name.replace(/\.pdf$/i,"");
    $("pdf-import-note").textContent = `Выбран ${file.name}. Нажмите «Сохранить»: оригинал и текст страниц будут сохранены вместе.`;
    return;
  }
  if (pdfPending) throw new Error("Сначала проверьте исход предыдущего импорта.");
  pdfUpload = null; const targetForm = $("material-form"); targetForm.elements.kind.disabled = false; targetForm.elements.text.readOnly = false; targetForm.elements.text.required = true;
  $("material-text-label").textContent = "Оригинал";
  if (!/\.(txt|md)$/i.test(file.name)) throw new Error("Выберите файл .txt или .md.");
  if (file.size > 800000) throw new Error("Файл превышает 800 000 байт.");
  const text = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
  if (text.length > 200000) throw new Error("Текст превышает 200 000 символов.");
  const form = $("material-form"); form.elements.text.value = text; if (!form.elements.title.value) form.elements.title.value = file.name; form.elements.kind.value = /\.md$/i.test(file.name) ? "markdown" : "text";
}));
action(async () => { try { await api("/auth/me"); await workspace(); } catch (error) { showLogin(); if (error.status !== 401) throw error; } });
