"use strict";
const $ = (id) => document.getElementById(id);
const tg = window.Telegram?.WebApp;
let sessionToken = "";
let state,
  byId = new Map(),
  query = "",
  archive = false,
  page = 0,
  request = 0,
  detailRequest = 0;
const PAGE = 18;
const labels = {
  persistent: "Устойчивое затруднение",
  repeated: "Повторная ошибка",
  due: "Пора повторить",
  limited: "Мало наблюдений",
  observed: "Есть наблюдения",
  single: "Единичная ошибка",
  pass: "Успех",
  retry: "Есть ошибка",
  uncertain: "Нужно уточнить",
  disputed: "Оценка оспорена",
  needs_check: "Есть пробелы",
  quiz: "Тест",
  met: "Выполнено",
  failed: "Ошибка",
  unobserved: "Не проверено",
};
const kinds = {
  quiz: "Тест",
  explanation: "Объяснение",
  open: "Открытый ответ",
  cycle: "Проработка",
};
const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
};
const button = (text, fn, cls = "quiet") => {
  const b = el("button", cls, text);
  b.type = "button";
  b.onclick = fn;
  return b;
};
const date = (value) =>
  value
    ? new Intl.DateTimeFormat("ru-RU", {
        day: "numeric",
        month: "short",
        year: "numeric",
        timeZone: "Europe/Moscow",
      }).format(new Date(value))
    : "Ещё не было";
const selected = () =>
  new URLSearchParams(location.hash.slice(1)).get("node") || "";
function navigate(id) {
  query = "";
  $("search").value = "";
  archive = false;
  page = 0;
  location.hash = id ? "node=" + encodeURIComponent(id) : "";
  render();
  window.scrollTo({ top: 0, behavior: "instant" });
}
function link(text, url, cls = "primary") {
  const a = el("a", cls, text);
  a.href = url;
  a.onclick = (e) => {
    if (tg?.openTelegramLink && url.startsWith("https://t.me/")) {
      e.preventDefault();
      tg.openTelegramLink(url);
    }
  };
  return a;
}
function tag(text, cls = "") {
  return el("span", "tag " + cls, text);
}
function stat(value, text) {
  const e = el("div", "stat");
  e.append(el("strong", "", value), el("span", "", text));
  return e;
}
async function api(path, options) {
  const r = await fetch("/learning-map/api/" + path, {
    credentials: "same-origin",
    ...options,
    headers: {
      ...(sessionToken ? { Authorization: "Bearer " + sessionToken } : {}),
      ...options?.headers,
    },
  });
  const body = await r.json();
  if (!r.ok) {
    const e = new Error(body.error || "Не удалось загрузить карту");
    e.status = r.status;
    throw e;
  }
  return body;
}
function apply(data) {
  state = data;
  byId = new Map(data.nodes.map((n) => [n.id, n]));
  $("app").hidden = false;
  $("login").hidden = true;
  $("loading").hidden = true;
  render();
}
async function refresh() {
  const seq = ++request;
  $("refresh").disabled = true;
  try {
    const data = await api("state");
    if (seq === request) apply(data);
  } catch (e) {
    if (e.status === 401 || !state) {
      $("app").hidden = true;
      $("login").hidden = false;
      $("login-message").textContent = e.message;
    } else {
      $("notice").hidden = false;
      $("notice").textContent = e.message;
    }
  } finally {
    $("refresh").disabled = false;
    $("loading").hidden = true;
  }
}
function breadcrumbs(node) {
  const container = $("breadcrumbs");
  container.replaceChildren(button("Вся программа", () => navigate("")));
  const trail = [],
    seen = new Set();
  while (node && !seen.has(node.id)) {
    seen.add(node.id);
    trail.unshift(node);
    node = byId.get(node.parent_id);
  }
  for (const n of trail) {
    container.append(
      el("span", "", "/"),
      button(n.title, () => navigate(n.id)),
    );
  }
}
function donut(seen, total) {
  const ns = "http://www.w3.org/2000/svg",
    svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 44 44");
  svg.classList.add("donut");
  svg.setAttribute("aria-hidden", "true");
  for (const cls of ["track", "fill"]) {
    const c = document.createElementNS(ns, "circle");
    c.setAttribute("cx", "22");
    c.setAttribute("cy", "22");
    c.setAttribute("r", "18");
    c.classList.add(cls);
    if (cls === "fill")
      c.setAttribute(
        "stroke-dasharray",
        `${total ? (113.1 * seen) / total : 0} 113.1`,
      );
    svg.append(c);
  }
  return svg;
}
function isContainer(n) {
  return n.kind === "block" || n.kind === "book" || n.kind === "index";
}
function amount(n, forms) {
  const mod = Math.abs(n) % 100;
  return (
    n +
    " " +
    forms[
      mod > 10 && mod < 20
        ? 2
        : mod % 10 === 1
          ? 0
          : mod % 10 >= 2 && mod % 10 <= 4
            ? 1
            : 2
    ]
  );
}
function card(n) {
  const p = n.metrics,
    c = n.coverage,
    container = isContainer(n);
  const b = button("", () => navigate(n.id), "node");
  b.dataset.id = n.id;
  const top = el("div", "node-top");
  const status = n.archived
    ? "В архиве"
    : n.learning_mode === "reference"
      ? "Справочник"
      : container
        ? amount(c.total, ["тема", "темы", "тем"])
        : labels[p.state];
  top.append(
    el("span", "node-code", n.source_id || "Раздел"),
    tag(status, container ? "" : p.state),
  );
  b.append(top, el("h3", "", n.title));
  const metrics = el("div", "node-metrics"),
    label = el("div", "metric-label");
  if (n.learning_mode === "reference") {
    label.append(
      el("b", "", "Материалы для справки"),
      el("br"),
      document.createTextNode("Вне оценки учебного прогресса"),
    );
  } else if (container && !c.total) {
    label.append(el("b", "", "Нет учебных тем"));
  } else if (container) {
    metrics.append(donut(c.seen, c.total));
    label.append(
      el("b", "", `${c.seen} / ${c.total} тем с попытками`),
      el("br"),
      document.createTextNode(`Материал готов: ${c.ready} / ${c.total}`),
    );
  } else {
    label.append(
      el("b", "", amount(p.attempts, ["попытка", "попытки", "попыток"])),
      el("br"),
      document.createTextNode(`Последняя: ${date(p.last_at)}`),
    );
  }
  metrics.append(label);
  b.append(metrics);
  const note = container
    ? c.repeated
      ? `Повторные ошибки · тем: ${c.repeated}`
      : c.due
        ? `Пора повторить · тем: ${c.due}`
        : c.active
          ? `В проработке · тем: ${c.active}`
          : "Открыть темы и историю"
    : p.reasons[0] ||
      (p.verified
        ? `Самостоятельных проверок: ${p.verified}`
        : "Открыть результаты и критерии");
  b.append(
    el("div", "node-note" + (c.repeated || p.repeated ? " signal" : ""), note),
  );
  return b;
}
function render() {
  if (!state) return;
  detailRequest++;
  let id = selected();
  if (id.startsWith("entry:") && state.aliases[id.slice(6)]) {
    let key = id.slice(6),
      seen = new Set();
    while (state.aliases[key] && !seen.has(key)) {
      seen.add(key);
      key = state.aliases[key];
    }
    id = "entry:" + key;
  }
  const node = byId.get(id);
  const back = $("back");
  back.hidden = !node;
  const parent = byId.get(node?.parent_id);
  back.title =
    parent && !parent.archived
      ? "Вернуться: " + parent.title
      : "Ко всей программе";
  back.onclick = () => navigate(parent && !parent.archived ? parent.id : "");
  breadcrumbs(node);
  $("archive").setAttribute("aria-pressed", String(archive));
  $("notice").hidden = !state.sync_error;
  $("notice").textContent = state.sync_error
    ? "Каталог пока не обновился. Показана последняя корректная версия от " +
      date(state.published_at) +
      "."
    : "";
  const hero = $("hero");
  hero.replaceChildren();
  const head = el("div", "hero"),
    copy = el("div", "hero-copy");
  copy.append(
    el(
      "span",
      "eyebrow",
      node?.archived
        ? "История программы"
        : node
          ? "Внутри узла"
          : "Карта обучения",
    ),
    el("h1", "", node?.title || "Куда движется твоё обучение"),
  );
  copy.append(
    el(
      "p",
      "subtle",
      node
        ? isContainer(node)
          ? "Темы, повторения и затруднения этого раздела."
          : `Материал: ${node.status === "ready" ? "готов" : node.status === "planned" ? "в плане" : "в работе"}. Наблюдения относятся к конкретным попыткам и критериям.`
        : "Программа целиком, текущий фокус и места, к которым стоит вернуться.",
    ),
  );
  head.append(copy);
  hero.append(head);
  const reportUrl = node ? node.report_url : state.report_url;
  const actions = el("div", "actions hero-actions");
  const c = node?.coverage || state.summary,
    metrics = el("div", "stats");
  if (node && !isContainer(node)) {
    const p = node.metrics;
    metrics.append(
      stat(p.attempts, "сохранённых попыток"),
      stat(p.repeated, "критериев с повторной ошибкой"),
      stat(p.verified, "самостоятельных проверок"),
      stat(p.due, "повторов и проверок наступило"),
    );
    if (p.url) actions.append(link("Заняться темой в боте ↗", p.url));
    if (node.focus_url && node.learning_unit)
      actions.append(link("Выбрать фокусом", node.focus_url, "quiet"));
  } else {
    metrics.append(
      stat(`${c.seen} / ${c.total}`, "тем с попытками · охват программы"),
      stat(c.repeated, "тем с повторными ошибками"),
      stat(c.due, "тем пора повторить"),
      stat(`${c.ready} / ${c.total}`, "тем с готовым материалом"),
    );
    if (node?.focus_url && c.total)
      actions.append(link("Выбрать фокусом", node.focus_url, "quiet"));
  }
  if (reportUrl) actions.append(link("Отчёт в боте ↗", reportUrl, "quiet"));
  if (actions.childElementCount) head.append(actions);
  if (
    node?.learning_mode !== "reference" &&
    (c.total || (node && !isContainer(node)))
  )
    hero.append(metrics);
  if (!node && state.recent?.length) {
    const recent = byId.get(state.recent[0]);
    copy.append(
      button(
        "Последняя работа · " +
          date(recent.metrics.last_at) +
          " · " +
          recent.title,
        () => navigate(recent.id),
        "recent-link",
      ),
    );
  }
  $("focus").hidden = !!node || !state.focus;
  if (state.focus && !node) {
    const f = state.focus,
      box = $("focus");
    box.replaceChildren();
    const t = el("div");
    t.append(
      el("span", "eyebrow", "Текущий фокус"),
      el("h3", "", f.title),
      el(
        "p",
        "",
        `${f.coverage.seen} из ${f.scope_total} тем выбранного состава имеют попытки.${f.archived ? " Исключено из программы: " + f.archived + "." : ""} Новые темы не расширяют этот фокус автоматически.`,
      ),
    );
    box.append(
      t,
      button("Открыть фокус →", () => navigate(f.node_id)),
      link("Снять фокус", f.clear_url, "quiet"),
    );
  }
  if (id && !node) {
    $("notice").hidden = false;
    $("notice").textContent =
      "Этот адрес не найден. Можно выбрать тему в актуальной карте или архиве.";
  }
  const leaf = node && !isContainer(node) && !archive && !query;
  $("detail").hidden = !leaf;
  $("graph-area").hidden = !!leaf;
  $("recommendations").replaceChildren();
  if (!leaf && !query && !archive) {
    const items = state.nodes
      .filter(
        (n) =>
          !n.archived &&
          n.learning_unit &&
          n.metrics.priority > 0 &&
          (!node || descendant(n, node.id)),
      )
      .sort(
        (a, b) =>
          (state.focus?.scope?.includes(b.id) ? 10 : 0) +
          b.metrics.priority -
          (state.focus?.scope?.includes(a.id) ? 10 : 0) -
          a.metrics.priority,
      )
      .slice(0, 3);
    if (items.length) {
      $("recommendations").append(el("h2", "", "Куда вернуться"));
      const grid = el("div", "recommendations");
      for (const n of items) {
        const b = button("", () => navigate(n.id), "recommendation");
        b.append(
          el("strong", "", n.title),
          el("p", "", n.metrics.reasons.slice(0, 2).join(" · ")),
        );
        grid.append(b);
      }
      $("recommendations").append(grid);
    }
  }
  if (leaf) {
    $("detail").replaceChildren(el("div", "empty", "Загружаю историю…"));
    loadDetail(node.id);
  } else {
    let nodes = state.nodes.filter((n) =>
      archive || node?.archived ? n.archived : !n.archived,
    );
    if (query) {
      const q = query.toLocaleLowerCase("ru");
      nodes = nodes.filter((n) =>
        (n.title + " " + n.source_id).toLocaleLowerCase("ru").includes(q),
      );
    } else if (!archive)
      nodes = nodes.filter((n) => n.parent_id === (node?.id || ""));
    nodes.sort(
      (a, b) => a.order_index - b.order_index || a.id.localeCompare(b.id),
    );
    page = Math.min(page, Math.max(0, Math.ceil(nodes.length / PAGE) - 1));
    const current = nodes.slice(page * PAGE, (page + 1) * PAGE);
    $("parent-node").replaceChildren(
      el(
        "div",
        "parent-pill",
        archive
          ? "Архив программы"
          : query
            ? `Поиск · найдено ${nodes.length}`
            : node?.title || "Учебная программа",
      ),
    );
    drawCards(current);
    $("pagination").replaceChildren();
    if (nodes.length > PAGE) {
      $("pagination").append(
        button("←", () => {
          page = Math.max(0, page - 1);
          render();
        }),
        el("span", "", `${page + 1} / ${Math.ceil(nodes.length / PAGE)}`),
        button("→", () => {
          page = Math.min(page + 1, Math.ceil(nodes.length / PAGE) - 1);
          render();
        }),
      );
    }
    if (!nodes.length)
      $("branches").append(
        el(
          "p",
          "detail-empty",
          archive
            ? "В архиве пока нет узлов."
            : "Тем пока нет. Попробуй поиск по всей программе.",
        ),
      );
  }
  const d = state.diff,
    change = d.previous_units
      ? `Последнее изменение: +${d.added?.length || 0} / −${d.removed?.length || 0} узлов, перенесено ${d.moved?.length || 0}, переименовано ${d.renamed?.length || 0}. `
      : "";
  $("freshness").textContent =
    change +
    `Данные на ${new Intl.DateTimeFormat("ru-RU", { dateStyle: "short", timeStyle: "short", timeZone: "Europe/Moscow" }).format(new Date(state.as_of))} · Москва. Состав программы обновлён ${date(state.published_at)}.`;
}
function descendant(n, id) {
  const seen = new Set();
  while (n?.parent_id && !seen.has(n.id)) {
    seen.add(n.id);
    if (n.parent_id === id) return true;
    n = byId.get(n.parent_id);
  }
  return false;
}
let cards = [];
function drawCards(items) {
  cards = items;
  const columns =
    window.innerWidth <= 580 ? 1 : window.innerWidth <= 900 ? 2 : 3;
  $("branches").replaceChildren();
  const branches = Array.from(
    { length: Math.min(columns, Math.max(items.length, 1)) },
    () => el("div", "branch"),
  );
  items.forEach((n, i) => branches[i % columns].append(card(n)));
  $("branches").append(...branches);
  requestAnimationFrame(drawLines);
}
function drawLines() {
  const svg = $("connections");
  svg.replaceChildren();
  if ($("graph-area").hidden) return;
  const rect = svg.getBoundingClientRect();
  for (const branch of $("branches").children) {
    const nodes = [...branch.querySelectorAll(".node")];
    if (!nodes.length) continue;
    const first = nodes[0].getBoundingClientRect(),
      last = nodes.at(-1).getBoundingClientRect();
    const x = first.left - rect.left - 10;
    let d = `M ${rect.width / 2} 0 V 14 H ${x} V ${last.top - rect.top + 28}`;
    for (const n of nodes) {
      const r = n.getBoundingClientRect();
      d += ` M ${x} ${r.top - rect.top + 28} H ${r.left - rect.left}`;
    }
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", d);
    svg.append(path);
  }
}
async function loadDetail(id, offset = 0) {
  const seq = ++detailRequest;
  try {
    const data = await api(
      "node?id=" + encodeURIComponent(id) + "&offset=" + offset,
    );
    if (seq !== detailRequest) return;
    renderDetail(data.detail, offset > 0);
  } catch (e) {
    if (seq === detailRequest)
      $("detail").replaceChildren(el("p", "notice", e.message));
  }
}
function renderDetail(d, append) {
  const area = $("detail");
  if (!append) {
    area.replaceChildren();
    if (d.cycles.length) {
      const panel = el("section", "panel");
      panel.append(el("h2", "", "Проработка и следующий шаг"));
      for (const c of d.cycles) {
        const row = el("div", "cycle"),
          copy = el("div");
        const status = {
          active: "В работе",
          paused: "Приостановлена",
          closed: "Запись закрыта",
          verified: "Проверяемое умение подтверждено",
        };
        copy.append(el("h3", "", status[c.status] || c.status));
        const reasons = {
          needs_help: "Нужен разбор затруднения",
          source_changed: "Материал изменился — нужно обновить план",
          disputed: "Оценка оспорена",
          user: "Пауза по твоему решению",
        };
        copy.append(
          el(
            "p",
            "",
            reasons[c.reason] ||
              (c.due_at
                ? "Проверка: " + date(c.due_at)
                : "Последнее изменение: " + date(c.updated_at)),
          ),
        );
        row.append(
          copy,
          link(
            ["active", "paused"].includes(c.status)
              ? "Продолжить ↗"
              : "История ↗",
            c.url,
            "quiet",
          ),
        );
        panel.append(row);
      }
      area.append(panel);
    }
    const panel = el("section", "panel");
    panel.append(el("h2", "", "Что именно получается"));
    if (!d.criteria.length)
      panel.append(
        el(
          "p",
          "detail-empty",
          "В сохранённых попытках пока нет сопоставимых критериев. Ниже доступна история тестов и объяснений. Повтор одного и того же пробела можно будет увидеть в проработке с фиксированными критериями.",
        ),
      );
    else {
      panel.append(
        el(
          "p",
          "subtle",
          "Каждый столбец — отдельная попытка. Последние 10 попыток по критериям; полная история ниже.",
        ),
      );
      const ids = [
        ...new Map(
          d.criteria.flatMap((c) => c.attempts).map((a) => [a.event_id, a]),
        ).values(),
      ]
        .sort((a, b) => new Date(a.date) - new Date(b.date))
        .slice(-10);
      const scroll = el("div", "matrix-scroll"),
        table = el("table", "matrix"),
        head = el("tr");
      head.append(el("th", "", "Критерий"));
      ids.forEach((a, i) =>
        head.append(el("th", "", `${i + 1} · ${date(a.date)}`)),
      );
      const thead = el("thead");
      thead.append(head);
      table.append(thead);
      const body = el("tbody");
      for (const c of d.criteria) {
        const row = el("tr"),
          title = el("th", "", c.title);
        title.scope = "row";
        title.append(
          el(
            "div",
            "criterion-info",
            (c.scope === "cycle"
              ? "В рамках одной проработки"
              : "Постоянный критерий") +
              (c.failures
                ? ` · ошибок ${c.failures}, разных случаев ${c.cases}, дней ${c.days}`
                : ""),
          ),
        );
        row.append(title);
        for (const a of ids) {
          const cell = el("td"),
            value = c.attempts.find((v) => v.event_id === a.event_id);
          const symbol = !value
            ? "·"
            : value.status === "failed"
              ? "×"
              : value.status === "met"
                ? value.help
                  ? "◐"
                  : value.independent
                    ? "◆"
                    : "✓"
                : "?";
          const mark = el(
            "span",
            "cell " +
              (value?.help && value?.status === "met"
                ? "help"
                : value?.status || ""),
            symbol,
          );
          mark.title = value
            ? `${labels[value.status] || value.status}. ${value.help ? "Использована помощь. " : ""}${value.reason || ""}`
            : "Этот критерий не проверялся";
          mark.setAttribute("aria-label", mark.title);
          cell.append(mark);
          row.append(cell);
        }
        body.append(row);
      }
      table.append(body);
      scroll.append(table);
      panel.append(
        scroll,
        el(
          "div",
          "legend",
          "✓ успех без подсказки · ◆ отложенная проверка · ◐ с помощью · × ошибка · ? неясно · · не проверялось",
        ),
      );
    }
    area.append(panel);
    const history = el("section", "panel");
    history.id = "history";
    history.append(
      el(
        "h2",
        "",
        "История · " + amount(d.total, ["попытка", "попытки", "попыток"]),
      ),
    );
    if (!d.total)
      history.append(
        el(
          "p",
          "detail-empty",
          "Попыток пока нет. Можно открыть материал или начать занятие в боте.",
        ),
      );
    area.append(history);
  }
  $("more-history")?.remove();
  const history = $("history");
  for (const e of d.history) {
    const item = el("article", "history-item"),
      head = el("div", "history-head");
    head.append(
      el("strong", "", `${kinds[e.kind]} · ${date(e.date)}`),
      tag(
        e.kind === "quiz" && e.score !== null
          ? `${Math.round(e.score)}% в тесте`
          : labels[e.result] || "Наблюдение",
        e.result === "retry" ? "repeated" : "",
      ),
    );
    item.append(head, el("p", "", e.summary));
    item.append(
      el(
        "p",
        "",
        e.help === null
          ? "Использование помощи не зафиксировано"
          : e.help
            ? "Использована помощь"
            : e.independent
              ? "Отложенная самостоятельная проверка"
              : "Без использованной подсказки; обычная попытка",
      ),
    );
    if (e.criteria.length) {
      const details = el("details");
      details.append(el("summary", "", "Основание оценки"));
      for (const c of e.criteria)
        details.append(
          el(
            "p",
            "",
            `${c.title}\n${labels[c.status] || c.status}: ${c.reason}${c.evidence ? "\nИз ответа: «" + c.evidence + "»" : ""}`,
          ),
        );
      item.append(details);
    }
    history.append(item);
  }
  if (d.next_offset !== null) {
    const b = button("Ещё попытки", () => loadDetail(d.node_id, d.next_offset));
    b.id = "more-history";
    history.append(b);
  }
}
$("search").addEventListener("input", (e) => {
  query = e.target.value.trim();
  page = 0;
  render();
});
$("archive").onclick = () => {
  archive = !archive;
  page = 0;
  render();
};
$("refresh").onclick = refresh;
window.addEventListener("hashchange", () => {
  page = 0;
  render();
});
let width = window.innerWidth;
window.addEventListener("resize", () => {
  if (width !== window.innerWidth) {
    width = window.innerWidth;
    drawCards(cards);
  } else drawLines();
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && state) refresh();
});
setInterval(() => {
  if (
    !document.hidden &&
    state &&
    (!selected() || isContainer(byId.get(selected()) || {}))
  )
    refresh();
}, 60000);
(async () => {
  try {
    tg?.ready();
    tg?.expand();
    if (tg?.initData) {
      const auth = await api("auth", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ initData: tg.initData }),
      });
      sessionToken = auth.session;
    }
    await refresh();
  } catch (e) {
    $("loading").hidden = true;
    $("login").hidden = false;
    $("login-message").textContent = e.message;
  }
})();
