/* The admin page's Inbox and Reviews.
 *
 * The Inbox works as a shared mailbox does: a list, the conversation open
 * beside it (on a phone in its place), the answer written at its foot. Four
 * places over it:
 *   To do             what needs an answer or a look: not answered yet, a
 *                     reply to an answer, a problem nobody has looked at.
 *                     Nothing leaves it by being opened - an answer or Done
 *                     takes it out, a new reply brings it back.
 *   Waiting for them  answered, and they may reply.
 *   Done              answered or done, the archive included.
 *   Problems          the errors and crashes, the same one from many people
 *                     one row.
 * Search reads everything (the whole conversations, the notes too); Filter
 * holds the order and what is narrowed: the topic, the build, the version,
 * how far back and, with more admins than one, who has it in hand.
 *
 * An answer: what stands in the field is what the person reads, nothing
 * else. Answers written often are saved and shared (Saved answers), and put
 * into the field to be read and changed before they go. It is
 * kept as a draft in this browser until it is sent; sent, it goes after HOLD
 * ms, with Undo until then - at once when the page is left. An answer may let the
 * person reply once ("They can reply": on by itself for a question). Notes are for the admins alone.
 *
 * Several admins: who has a message in hand, who has it open right now, and
 * an answer written meanwhile by somebody else stops the second one (409).
 * None of that shows while there is one admin.
 *
 * Copying: every message its own Copy, the whole conversation, one as a
 * block for a bug fix, and all the rows picked - as plain text the service
 * writes (feedback.py plain()).
 *
 * The address says what is open (#inbox?view=done&open=i:ID), so Back leads
 * from a message to the list, where it was, and a reload keeps it.
 *
 * New reports and replies come in by themselves: while the page is in
 * front the service is asked every EVERY ms with the revision the page has
 * (nothing read when nothing changed), and what is new is drawn in place -
 * never while something is typed, chosen or marked with the pointer.
 *
 * Reviews (AdminReviews): what people rate the app, from the app and the
 * website, waiting until shown on the site or hidden - nothing shows on
 * dopeiptv.org before it is approved here; deleted for good when it is
 * spam, asked first. The rating counts every review read, shown or hidden -
 * never one still waiting, as the site's.
 *
 * /admin/feedback, /admin/feedback-item, /admin/feedback-copy and the posts
 * /admin/feedback-mark, -reply, -archive, -delete, -todo, -assign, -note,
 * -canned, -find and -here in donate.py (feedback.py); /admin/reviews,
 * /admin/review-mark, /admin/review-delete for the reviews (a service
 * without them: said quietly). The app scrubs a report before the person
 * sends it; the service scrubs it again. An external file for the CSP.
 */
(function () {
  "use strict";
  const K = window.AdminKit;
  if (!K) { return; }
  const { $, mk, num } = K;
  const when = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  const KIND = { error: "Error", crash: "Crash", feedback: "Feedback" };
  // What the person picked in the app: what it is about, where, how often.
  const TOPIC = { bug: "Not working", idea: "Idea", like: "Likes", question: "Question" };
  const AREA = { playback: "Playback", guide: "Guide", recording: "Recording", lists: "Channels and lists",
                 settings: "Settings", cast: "Casting", updates: "Updates", other: "Something else",
                 website: "The website" };
  const OFTEN = { always: "every time", sometimes: "sometimes", once: "once" };
  // Which build sent it (X-dopeIPTV-Build; reports from before it are unknown).
  const BUILD = { official: "Official", source: "From source", unknown: "Unknown" };
  const VIEWS = [["todo", "To do"], ["waiting", "Waiting for them"], ["done", "Done"], ["problems", "Problems"]];
  let view = "todo";
  // How far back it reaches: everything kept, unless narrowed.
  const SPANS = [[0, "Any time"], [7, "The last 7 days"], [30, "The last 30 days"], [90, "The last 90 days"],
                 [365, "The last 12 months"]];
  let span = 0;
  const spanText = () => (span ? (span === 365 ? "the last 12 months" : "the last " + span + " days") : "everything kept");
  // What the list is narrowed to (Filter), and its order: messages the
  // latest first (a reply brings its report up), problems by how many they
  // hit.
  let kind = "", topic = "", build = "", version = "", who = "", only = "all";
  const WORD_SORTS = [["recent", "Latest first"], ["oldest", "Oldest first"], ["unread", "Unread first"]];
  const SORTS = [["count", "Most reported"], ["recent", "Most recent"], ["versions", "Most versions"],
                 ["new", "Newest problem"]];
  let wordSort = "recent", sort = "count";
  let filterOpen = false, picking = false;
  // Searched for, and what holds it (the service's word); null: no search.
  let q = "", found = null;
  // The fixed answers of before (feedback.py REPLY_CODES), which the app shows
  // in its own language: told here in the conversations that have them.
  // An answer's fixed part, as the app says it in English (the app's fbr_*
  // words) - each person reads it in their own language.
  const SAID = { thanks: "Thank you - it has been read and noted.", known: "This is a known problem and is being worked on.",
                 fixed: "This is fixed in version {v} - update dopeIPTV to get it.",
                 needinfo: "More details would help: when it happens again, send feedback with the log attached and say what you did just before.", note: "" };
  const NEXT = "This is fixed in the next version.";
  // The same sentence as the app has it in each of its languages
  // (dopeiptv/locale: fbr_fixed, fbr_fixed_next), to look at before it goes.
  const FIXED_IN = {
    "en": ["This is fixed in version {v} - update dopeIPTV to get it.", "This is fixed in the next version."],
    "ar": ["تم إصلاح هذا في الإصدار {v} - حدّث dopeIPTV للحصول عليه.", "تم إصلاح هذا في الإصدار القادم."],
    "de": ["Das ist in Version {v} behoben - aktualisiere dopeIPTV, um es zu bekommen.", "Das ist in der nächsten Version behoben."],
    "el": ["Αυτό διορθώθηκε στην έκδοση {v} - ενημερώστε το dopeIPTV για να το αποκτήσετε.", "Αυτό διορθώνεται στην επόμενη έκδοση."],
    "es": ["Esto está corregido en la versión {v}: actualiza dopeIPTV para tenerlo.", "Esto está corregido en la próxima versión."],
    "fa": ["این در نسخهٔ {v} برطرف شده است - برای دریافتش dopeIPTV را به‌روز کنید.", "این در نسخهٔ بعدی برطرف شده است."],
    "fr": ["C'est corrigé dans la version {v} - mettez dopeIPTV à jour pour en profiter.", "C'est corrigé dans la prochaine version."],
    "he": ["זה תוקן בגרסה {v} - עדכן את dopeIPTV כדי לקבל את התיקון.", "זה תוקן בגרסה הבאה."],
    "hi": ["यह संस्करण {v} में ठीक कर दिया गया है - इसे पाने के लिए dopeIPTV अपडेट करें।", "यह अगले संस्करण में ठीक कर दिया गया है।"],
    "hr": ["Ovo je ispravljeno u verziji {v} - ažuriraj dopeIPTV da ga dobiješ.", "Ovo je ispravljeno u sljedećoj verziji."],
    "id": ["Ini sudah diperbaiki di versi {v} - perbarui dopeIPTV untuk mendapatkannya.", "Ini sudah diperbaiki di versi berikutnya."],
    "it": ["È stato corretto nella versione {v}: aggiorna dopeIPTV per averlo.", "È stato corretto nella prossima versione."],
    "ja": ["これはバージョン {v} で修正されています。dopeIPTV を更新してください。", "これは次のバージョンで修正されます。"],
    "ko": ["버전 {v}에서 수정되었습니다. dopeIPTV를 업데이트하세요.", "다음 버전에서 수정됩니다."],
    "nl": ["Dit is opgelost in versie {v} - werk dopeIPTV bij om het te krijgen.", "Dit is opgelost in de volgende versie."],
    "pl": ["Naprawiono to w wersji {v} - zaktualizuj dopeIPTV, aby to mieć.", "Naprawiono to w następnej wersji."],
    "pt": ["Isso foi corrigido na versão {v} - atualize o dopeIPTV para receber.", "Isso foi corrigido na próxima versão."],
    "ru": ["Это исправлено в версии {v} - обновите dopeIPTV, чтобы получить исправление.", "Это исправлено в следующей версии."],
    "sr": ["Ovo je ispravljeno u verziji {v} - ažuriraj dopeIPTV da ga dobiješ.", "Ovo je ispravljeno u sledećoj verziji."],
    "sv": ["Det här är åtgärdat i version {v} – uppdatera dopeIPTV för att få det.", "Det här är åtgärdat i nästa version."],
    "sw": ["Hili limerekebishwa katika toleo {v} - sasisha dopeIPTV kulipata.", "Hili limerekebishwa katika toleo lijalo."],
    "th": ["แก้ไขแล้วในเวอร์ชัน {v} อัปเดต dopeIPTV เพื่อรับการแก้ไขนี้", "แก้ไขแล้วในเวอร์ชันถัดไป"],
    "tr": ["Bu, {v} sürümünde düzeltildi - almak için dopeIPTV'yi güncelleyin.", "Bu, bir sonraki sürümde düzeltildi."],
    "uk": ["Це виправлено у версії {v} - оновіть dopeIPTV, щоб отримати виправлення.", "Це виправлено в наступній версії."],
    "ur": ["یہ ورژن {v} میں ٹھیک کر دیا گیا ہے - اسے پانے کے لیے dopeIPTV اپ ڈیٹ کریں۔", "یہ اگلے ورژن میں ٹھیک کر دیا گیا ہے۔"],
    "vi": ["Lỗi này đã được sửa trong phiên bản {v} - hãy cập nhật dopeIPTV.", "Lỗi này đã được sửa trong phiên bản tiếp theo."],
    "zh": ["此问题已在 {v} 版本中修复——更新 dopeIPTV 即可获得。", "此问题已在下一个版本中修复。"],
  };
  const WORDS_MOST = 1500, HOLD = 6000;
  let res = null, loading = false, again = false;
  // The one open: {rk, id, key, group, r (as loaded), form, el}; rk is "i:" and a
  // report's id or "g:" and a problem's key.
  let cur = null;
  // The rows shown, in their order, and those lit up (new since the last look).
  let shown = [], fresh = new Set();
  // Rows picked to act on together; dropped once no longer shown - nothing
  // is done to a row out of sight.
  const picked = new Set();
  let lastPick = "";

  const LOGIN = "/admin/login?next=" + encodeURIComponent("/admin/#inbox");
  function get(url) {
    return fetch(url, { credentials: "same-origin", cache: "no-store" }).then((r) => {
      if (r.status === 401) { location.replace(LOGIN); }
      if (!r.ok) { throw new Error("HTTP " + r.status); }
      return r.json();
    });
  }
  function send(url, body, leaving) {
    return fetch(url, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
                        body: JSON.stringify(body), keepalive: !!leaving });
  }
  const post = (url, body) => send(url, body).then((r) => r.ok);
  const plural = (n, one, more) => num.format(n) + " " + (n === 1 ? one : more);
  const names = () => new Map(((res && res.team) || []).map((a) => [a.user, a.name || a.user]));
  const nameOf = (user) => (res && user === res.me ? "You" : names().get(user) || user);
  const several = () => ((res && res.team) || []).length > 1;

  // -- what is what --------------------------------------------------------------
  // Written (feedback, a question from the website) against an error or a
  // crash; a question: picked as such in the app, or asked on the website.
  const written = (i) => i.kind === "feedback";
  const isQuestion = (i) => i.topic === "question" || (i.from === "site" && !i.topic);
  // An error's own report is a row only once its sender and an admin talk;
  // else its problem's row stands for it.
  const talks = (i) => written(i) || !!(i.waiting || i.open || i.todo || i.thread);
  // To do: put back by hand, a reply to an answer, not read, asked for an
  // answer and not given it - or read here, with no way to answer, and not
  // done yet (from the day the page began to count so: res.since).
  function waitsForMe(i, r) {
    if (i.archived || !talks(i)) { return false; }
    if (i.todo || i.waiting) { return true; }
    if (!written(i) || i.state === "fixed") { return false; }
    return (i.state === "new" && (!i.replies || !!i.thread)) || (!i.replies && (i.answerable || i.last >= ((r || res || {}).since || Infinity)));
  }
  const waitsForThem = (i) => talks(i) && !i.archived && !!i.open && !waitsForMe(i);
  const isDone = (i) => talks(i) && !waitsForMe(i) && !waitsForThem(i);
  const newProblem = (g) => !g.archived && (g.state === "new" || !!g.todo);
  // How many wait in a summary: the count beside Inbox.
  function toAnswer(r) {
    return (r.items || []).filter((i) => waitsForMe(i, r)).length + (r.groups || []).filter(newProblem).length;
  }
  // What a row is, in a word or three.
  function label(i) {
    if (i.waiting) { return "Reply to your answer"; }
    if (isQuestion(i)) { return "Question"; }
    if (i.topic && TOPIC[i.topic]) { return "Feedback · " + TOPIC[i.topic]; }
    return KIND[i.kind] || "Feedback";
  }
  function langName(code) {
    try { return code && K.langNames ? K.langNames.of(code) : code || ""; } catch (e) { return code; }
  }
  // Where it came from: the website (and the page's language), or the app
  // and its version - never the browser or the system of a question asked
  // on the website.
  function origin(i) {
    if (i.from === "site") { return "site" + (i.lang ? " · " + langName(i.lang) : ""); }
    return "app" + (i.version && i.version !== "?" ? " " + i.version : "");
  }
  const saidText = (a) => (a.code === "fixed" && !a.version ? NEXT : (SAID[a.code] || "").replace("{v}", a.version || "")) + (a.text ? (SAID[a.code] ? " " : "") + a.text : "");
  // Something to send in a draft: words, or the sentence that it is fixed.
  const holds = (d) => !!d && (!!d.text.trim() || !!d.fixed);
  const isGroup = (x) => x.count !== undefined;
  const rkOf = (x) => (isGroup(x) ? "g:" + x.key : "i:" + x.id);
  function rowOf(rk) {
    if (!res || !rk) { return null; }
    const id = rk.slice(2);
    return rk.charAt(0) === "g" ? (res.groups || []).find((g) => g.key === id) : (res.items || []).find((i) => i.id === id);
  }

  // -- copying, phones included -----------------------------------------------
  // The clipboard takes text only during a tap: the Clipboard API where the
  // page may use it, else a selected textarea and execCommand. Text still to
  // be fetched goes in as a promise (ClipboardItem - Safari keeps the tap for
  // it); where that is not taken, the button asks for a second tap, with the
  // text at hand by then.
  function copyByHand(text) {
    const was = document.activeElement;
    const ta = mk("textarea", "copy-buffer");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.setAttribute("aria-hidden", "true");
    document.body.append(ta);
    ta.focus();
    ta.select();
    ta.setSelectionRange(0, text.length);        // iOS selects nothing without it
    let ok = false;
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    ta.remove();
    if (was && was.focus) { was.focus(); }
    return ok;
  }
  function copyNow(text) {
    if (navigator.clipboard && navigator.clipboard.writeText && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(() => true, () => copyByHand(text));
    }
    return Promise.resolve(copyByHand(text));
  }
  function copyLater(promise) {
    let tried = Promise.resolve(false);
    if (window.ClipboardItem && navigator.clipboard && navigator.clipboard.write && window.isSecureContext) {
      try {
        const item = new ClipboardItem({ "text/plain": promise.then((t) => new Blob([t], { type: "text/plain" })) });
        tried = navigator.clipboard.write([item]).then(() => true, () => false);
      } catch (e) { tried = Promise.resolve(false); }
    }
    return tried.then((ok) => ok || promise.then(copyNow));
  }
  // A button that copies what *text()* gives - a string, or a promise of
  // one - and says so for a moment.
  function copyButton(label, cls, text) {
    const b = mk("button", cls, label);
    b.type = "button";
    let ready = null, timer = 0;
    const say = (words, cls2, stay) => {
      clearTimeout(timer);
      b.textContent = words;
      b.classList.remove("done", "again");
      if (cls2) { b.classList.add(cls2); }
      if (!stay) { timer = setTimeout(() => { b.textContent = label; b.classList.remove("done", "again"); }, 2200); }
    };
    const said = (ok) => say(ok ? "Copied \u2713" : "Could not copy - select the text and copy it", ok ? "done" : "");
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      if (ready === null) {
        const got = text();
        if (typeof got === "string") { ready = got; }
        else {
          const p = Promise.resolve(got);
          p.then((t) => { ready = t; }, () => {});
          copyLater(p).then((ok) => (ok ? said(true) : say("Tap again to copy", "again", true)),
                            (err) => say("Could not load it" + (err && err.message ? ": " + err.message : "")));
          return;
        }
      }
      copyNow(ready).then(said);
    });
    return b;
  }
  // The plain text of reports (feedback.py plain(), with their conversation),
  // fetched once each - again once the report has something new.
  const copies = new Map();
  function fetchCopies(ids) {
    const want = ids.filter((id) => id && !copies.has(id));
    if (!want.length) { return Promise.resolve(copies); }
    return get("/admin/feedback-copy?ids=" + want.map(encodeURIComponent).join(",")).then((r) => {
      (r.items || []).forEach((i) => copies.set(i.id, i.copy));
      return copies;
    });
  }
  const utc = (t) => new Date(t * 1000).toISOString().slice(0, 16).replace("T", " ") + " UTC";
  const buildsText = (b) => Object.keys(b || {}).filter((k) => b[k]).map((k) => k + " " + b[k]).join(", ") || "unknown";
  // A problem's line above its latest report.
  function groupHead(g) {
    return "Problem: " + (g.sig || "(no message)") + "\n" +
      "Reported " + g.count + (g.count === 1 ? " time" : " times") + " in " + spanText() + " - versions " +
      g.versions.join(", ") + " - " + g.systems.join(", ") + " - builds " + buildsText(g.builds) +
      " - first " + utc(g.first) + ", last " + utc(g.last) + " - " + g.state + "\n\nThe latest report:\n";
  }
  function groupCopy(g) {
    return () => fetchCopies([g.latest]).then((c) => groupHead(g) + (c.get(g.latest) || "(not found)\n"));
  }
  function itemCopy(it) {
    return () => copies.get(it.id) || fetchCopies([it.id]).then((c) => c.get(it.id) || "(not found)\n");
  }

  // -- what this browser remembers: the choices of the list, and the drafts ----------
  const store = {
    get: (k) => { try { return JSON.parse(localStorage.getItem(k) || "null"); } catch (e) { return null; } },
    set: (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* this time only */ } },
    drop: (k) => { try { localStorage.removeItem(k); } catch (e) { /* fine */ } },
  };
  // After Done and after an answer: the next one in the list, or the list.
  let after = "next";
  (function remembered() {
    const c = store.get("admin-inbox") || {};
    if (WORD_SORTS.some(([v]) => v === c.wordSort)) { wordSort = c.wordSort; }
    if (SORTS.some(([v]) => v === c.sort)) { sort = c.sort; }
    if (c.after === "list" || c.after === "stay") { after = c.after; }
  }());
  const remember = () => store.set("admin-inbox", { wordSort: wordSort, sort: sort, after: after });
  let seeIn = FIXED_IN[store.get("admin-see-in")] ? store.get("admin-see-in") : "en";
  const DRAFT = "admin-draft:";
  const draftOf = (rk) => store.get(DRAFT + rk);
  function keepDraft(rk, f) {
    if (holds(f) || f.note.trim()) { store.set(DRAFT + rk, f); } else { store.drop(DRAFT + rk); }
  }
  // Drafts whose report is gone from the service go too.
  function pruneDrafts() {
    if (!res || span || (res.items || []).length >= 300 || (res.groups || []).length >= 100) { return; }
    try {
      Object.keys(localStorage).filter((k) => k.indexOf(DRAFT) === 0 && !rowOf(k.slice(DRAFT.length)))
        .forEach((k) => localStorage.removeItem(k));
    } catch (e) { /* fine */ }
  }

  // -- small pieces ------------------------------------------------------------------
  function button(text, cls, run, title) {
    const b = mk("button", cls || "", text);
    b.type = "button";
    if (title) { b.title = title; }
    if (run) { b.addEventListener("click", () => run(b)); }
    return b;
  }
  function select(name, options, value, run) {
    const sel = mk("select", "fb-select");
    sel.setAttribute("aria-label", name);
    options.forEach(([v, t]) => { const o = mk("option", "", t); o.value = String(v); o.selected = String(value) === String(v); sel.append(o); });
    sel.addEventListener("change", () => run(sel.value));
    return sel;
  }
  function chip(cls, text, title) {
    const c = mk("span", "chip " + cls, text);
    if (title) { c.title = title; }
    return c;
  }
  // Something drawn again: the focus stays where it was - the same row, or
  // the same control by its name - instead of falling out of the page.
  const PLACES = ["ib-filters", "ib-tools", "ib-bar"];
  const nameIn = (e) => e.getAttribute("aria-label") || (e.firstChild && e.firstChild.nodeType === 3 ? e.firstChild.data : e.textContent);
  const reach = (box) => [].slice.call(box.querySelectorAll("button, select, input, [tabindex]"));
  const rowEl = (rk) => [].slice.call(document.querySelectorAll("#ib-rows .fb-row")).find((li) => li.dataset.key === rk);
  function keepFocus(run) {
    const e = document.activeElement, li = e && e.closest(".fb-row"), head = e && e.closest(".ib-head");
    const place = PLACES.find((id) => $(id).contains(e));
    const was = e && (li || head || place) ? { row: li && li.dataset.key, cls: e.className, name: nameIn(e) } : null;
    run();
    if (!was || document.activeElement !== document.body) { return; }
    const box = li ? rowEl(was.row) : head ? document.querySelector("#ib-conv .ib-head") : $(place);
    if (!box) { return; }
    const all = reach(box);
    const to = li ? all.find((b) => b.className === was.cls) || all[0] : all.find((b) => nameIn(b) === was.name);
    if (to) { to.focus({ preventScroll: true }); }
  }
  function sourceChip(n, total) {
    return chip("b-source", "Source", n === undefined ? "Sent from an app run from source (a checkout)"
      : num.format(n) + " of " + num.format(total) + " from an app run from source (a checkout)");
  }
  // Their words and the answers: what the browser's own Translate may
  // change - the page's own words stay (index.html: translate="no").
  function said(tag, cls, text) {
    const e = mk(tag, cls, text);
    e.setAttribute("translate", "yes");
    return e;
  }
  // A button that opens a menu under it: *rows* gives [words, what it does,
  // class] or an element, fresh each time. Escape, a click beside it or a
  // choice closes it; the arrows walk it.
  let menuOpen = null;
  function closeMenu(back) {
    if (!menuOpen) { return; }
    const m = menuOpen;
    menuOpen = null;
    m.pop.remove();
    m.b.setAttribute("aria-expanded", "false");
    if (back) { m.b.focus(); }
  }
  function menuButton(text, cls, name, rows) {
    const wrap = mk("div", "menu-wrap");
    const b = button(text, cls, () => {
      if (menuOpen && menuOpen.b === b) { closeMenu(true); return; }
      closeMenu();
      const pop = mk("div", "menu");
      pop.setAttribute("role", "group");
      pop.setAttribute("aria-label", name);
      rows().filter(Boolean).forEach((r) => {
        if (!Array.isArray(r)) { pop.append(r); return; }
        pop.append(button(r[0], "menu-row" + (r[2] ? " " + r[2] : ""), () => { closeMenu(true); r[1](); }));
      });
      wrap.append(pop);
      b.setAttribute("aria-expanded", "true");
      menuOpen = { b: b, pop: pop, wrap: wrap };
      const box = pop.getBoundingClientRect();
      if (box.left < 8) { pop.classList.add("from-start"); }
      if (box.bottom > window.innerHeight - 8 && box.top - box.height > 60) { pop.classList.add("up"); }
      const first = pop.querySelector("button, input");
      if (first) { first.focus({ preventScroll: true }); }
    });
    b.setAttribute("aria-label", name);
    b.setAttribute("aria-expanded", "false");
    b.title = name;
    wrap.append(b);
    wrap.addEventListener("focusout", (e) => {
      if (menuOpen && menuOpen.b === b && e.relatedTarget && !wrap.contains(e.relatedTarget)) { closeMenu(); }
    });
    return wrap;
  }
  document.addEventListener("click", (e) => {
    if (menuOpen && e.target.isConnected && !menuOpen.wrap.contains(e.target)) { closeMenu(); }
  });
  document.addEventListener("keydown", (e) => {
    if (!menuOpen) { return; }
    if (e.key === "Escape") { e.preventDefault(); closeMenu(true); return; }
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") { return; }
    const all = [].slice.call(menuOpen.pop.querySelectorAll("button"));
    const at = all.indexOf(document.activeElement);
    e.preventDefault();
    if (all.length) { all[(at + (e.key === "ArrowDown" ? 1 : all.length - 1) + (at < 0 && e.key === "ArrowUp" ? 1 : 0)) % all.length].focus(); }
  });
  // A line at the foot of the screen saying what was done, with a way back.
  // An answer on its way has a line of its own, so its Undo is there until it
  // has gone whatever else is said meanwhile.
  const toastTimers = {};
  function toast(text, act, run, ms, id) {
    let box = $("toasts");
    if (!box) {
      box = mk("div", "toasts");
      box.id = "toasts";
      ["toast-send", "toast"].forEach((name) => {
        const one = mk("div", "toast");
        one.id = name;
        one.hidden = true;
        one.setAttribute("role", "status");
        box.append(one);
      });
      document.body.append(box);
    }
    const t = $(id || "toast");
    clearTimeout(toastTimers[t.id]);
    t.replaceChildren(mk("span", "", text));
    if (act) { t.append(button(act, "link", () => { t.hidden = true; run(); })); }
    t.hidden = false;
    toastTimers[t.id] = setTimeout(() => { t.hidden = true; }, ms || 6000);
  }
  const failed = () => toast("Could not save it - try again.");
  // A change here: said to the service, and the lists asked again.
  function change(url, body) {
    return post(url, body).catch(() => false).then((ok) => {
      if (!ok) { failed(); return false; }
      reload();
      return true;
    });
  }

  // -- the list ------------------------------------------------------------------------
  const narrow = () => !!(window.matchMedia && window.matchMedia("(max-width: 1100px)").matches);
  function show() {
    if (res) { openWanted(); }
    K.writeHash();
    if (loading) { again = true; return; }
    loading = true;
    later();
    $("fb-status").textContent = res ? "" : "Loading…";
    const asked = span;
    get("/admin/feedback?days=" + asked).then((r) => {
      if (asked !== span) { return; }                // narrowed meanwhile: asked again
      take(r);
      if (cur && cur.stale) { cur.stale = false; load(cur); }
    })
      .catch((e) => { $("fb-status").textContent = "Could not load the messages: " + e.message; })
      .finally(() => { loading = false; if (again) { again = false; show(); } });
  }
  // After a change made here: the lists again, and the one open with them.
  function reload() { if (cur) { cur.stale = true; } show(); }
  function take(r) {
    // What has something new is asked for again when it is copied.
    const said = (x) => [x.last, x.count, x.replies, x.told && x.told.t].join();
    const was = new Map(res ? (res.items || []).concat(res.groups || []).map((x) => [rkOf(x), said(x)]) : []);
    (r.items || []).concat(r.groups || []).forEach((x) => {
      if (was.has(rkOf(x)) && was.get(rkOf(x)) !== said(x)) { copies.delete(isGroup(x) ? x.latest : x.id); }
    });
    res = r;
    waiting = null;
    if (!span) { allRes = r; badgeRev = r.rev; }
    draw();
  }

  function big(label, value, note, cls) {
    const b = mk("div", "big" + (cls ? " " + cls : ""));
    const row = mk("div", "row");
    row.append(mk("span", "value", value));
    b.append(mk("span", "label", label), row, mk("span", "note", note));
    return b;
  }
  function numbers() {
    const k = res.kinds || {};
    const head = mk("div", "sum-head");
    const line = mk("p", "sentence");
    const strong = (t) => mk("strong", "", t);
    line.append(strong(num.format(res.total)), document.createTextNode(res.total === 1 ? " report, " : " reports, "),
                strong(num.format(res.open_groups)), document.createTextNode(res.open_groups === 1 ? " problem not yet fixed." : " problems not yet fixed."));
    head.append(mk("div", "when", spanText().replace(/^./, (c) => c.toUpperCase())), line,
                mk("div", "today", num.format(res.new) + " not read yet"));
    const bigs = mk("div", "bigs");
    bigs.append(big("Errors", num.format(k.error || 0), "caught by the app"),
                big("Crashes", num.format(k.crash || 0), "the app went down", "crash"),
                big("Feedback", num.format(k.feedback || 0), "in people's own words", "fb"));
    $("fb-summary").replaceChildren(head, bigs);
    chart();
    $("fb-versions").replaceChildren(K.listCard("By version", res.by_version || [], (v) => v),
                                     K.listCard("By system", res.by_os || [], (v) => v),
                                     K.listCard("By build", res.by_build || [], (v) => BUILD[v] || v));
  }
  function draw() {
    $("fb-status").textContent = "";
    count(toAnswer(res));
    numbers();
    if (cur && !rowOf(cur.rk) && !span) { gone(cur); }
    pruneDrafts();
    lists();
    if (!cur) { blank(); }
    openWanted();
  }

  // Where it stands, in a word: on every row and over the one open.
  function status(x) {
    if (isGroup(x)) {
      return x.archived ? ["", "Archived"] : x.state === "fixed" ? ["green", "Fixed"] : x.state === "seen" && !x.todo ? ["amber", "Ongoing"] : ["red", "New"];
    }
    if (waitsForMe(x)) {
      return x.waiting ? ["blue", "They replied"] : x.state === "new" ? ["red", "New"]
        : x.who || x.replies || x.notes ? ["amber", "Ongoing"] : ["amber", "Not answered"];
    }
    return waitsForThem(x) ? ["amber", "Waiting for them"] : x.state === "fixed" ? ["green", "Fixed"] : ["green", "Done"];
  }
  const statusChip = (x) => chip("status " + status(x)[0], status(x)[1]);
  const topicOf = (x) => (isQuestion(x) ? "Question" : TOPIC[x.topic] || KIND[x.kind] || "Feedback");
  const answeredBy = (a) => (a.by ? nameOf(a.by) + " answered" : "Answered");
  // Others who wrote of the same thing (feedback.py alike()), still kept.
  const likeOf = (x) => (x.like || []).map((id) => rowOf("i:" + id)).filter(Boolean);
  // Where a problem stands: the three parts of Problems, all of them shown.
  const PARTS = [["open", "Not fixed"], ["fixed", "Fixed"], ["archived", "Archived"]];
  const standing = (g) => (g.archived ? "archived" : g.state === "fixed" ? "fixed" : "open");
  // The rows a place holds, before the search and Filter.
  function inView(v) {
    const items = res.items || [], groups = res.groups || [];
    if (v === "todo") { return [items.filter((i) => waitsForMe(i)), groups.filter(newProblem)]; }
    if (v === "waiting") { return [items.filter(waitsForThem), []]; }
    if (v === "done") { return [items.filter(isDone), []]; }
    return [[], groups.filter((g) => only === "all" || standing(g) === only)];
  }
  // The places over the page: how many wait in the two that hold work.
  function filtersBar() {
    $("ib-filters").replaceChildren(...VIEWS.map(([v, name]) => {
      const b = button(name, "chip-btn", () => go(v));
      b.setAttribute("aria-pressed", v === view && !found ? "true" : "false");
      const [a, g] = v === "problems" ? [[], (res.groups || []).filter((x) => !x.archived && x.state !== "fixed")] : inView(v);
      if (v !== "done" && (a.length + g.length || v === "todo")) { b.append(mk("span", "c", num.format(a.length + g.length))); }
      return b;
    }));
  }
  // Out of the one open, without a step left behind that leads nowhere.
  function leave() {
    const listBehind = K.from() === "Inbox";
    close();
    if (listBehind) { K.back(() => K.writeHash()); } else { K.writeHash(); }
  }
  // The one open was deleted by somebody else: what was written is not lost.
  function gone(c) {
    const d = draftOf(c.rk), text = holds(d) ? saidText({ code: d.fixed ? "fixed" : "note", version: d.version, text: d.text.trim() }) : "";
    leave();
    toast("That message has been deleted.", text ? "Copy what you wrote" : "", () => copyNow(text), text ? 15000 : 0);
  }
  // To another place: a step in the history, nothing open and nothing picked.
  function go(v) {
    if (v === view && !found && !cur) { return; }
    if (v === view && !found) { leave(); lists(); return; }
    if (v !== view) { K.step(); }
    view = v;
    clearSearch();
    close();
    picked.clear();
    lists();
    K.writeHash();
    $("ib-rows").scrollTop = 0;
  }
  function narrowedBy() {
    return [kind && view === "problems", topic && view !== "problems", build, version, who, span, view === "problems" && only !== "all"].filter(Boolean).length;
  }
  // The search, Filter and Select over the list. The field stays the same
  // one while the lists are drawn again.
  const field = mk("input", "ib-search");
  Object.assign(field, { type: "search", placeholder: "Search every message", autocomplete: "off", spellcheck: false, maxLength: 200 });
  field.setAttribute("aria-label", "Search every message");
  let findTimer = 0;
  function clearSearch() { clearTimeout(findTimer); q = ""; found = null; field.value = ""; }
  function findNow() {
    const words = field.value.trim();
    q = words;
    if (!words) { found = null; if (res) { lists(); } return; }
    send("/admin/feedback-find", { q: words }).then((r) => { if (!r.ok) { throw new Error("HTTP " + r.status); } return r.json(); })
      .then((r) => {
        if (q !== words || !res) { return; }
        found = { items: new Set(r.items), groups: new Set(r.groups) };
        lists();
      })
      .catch((e) => { $("fb-status").textContent = "Could not search: " + e.message; });
  }
  field.addEventListener("input", () => { clearTimeout(findTimer); findTimer = setTimeout(findNow, 250); });
  field.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { clearTimeout(findTimer); findNow(); }
    if (e.key === "Escape" && field.value) { e.preventDefault(); clearSearch(); lists(); }
  });
  function toolsBar() {
    const box = $("ib-tools"), n = narrowedBy();
    const f = button("Filter", "pill-btn" + (n ? " on" : ""), () => { filterOpen = !filterOpen; keepFocus(toolsBar); });
    if (n) { f.append(mk("span", "c", num.format(n))); }
    f.setAttribute("aria-expanded", filterOpen ? "true" : "false");
    const s = button(picking ? "Cancel" : "Select", "pill-btn", () => {
      picking = !picking;
      picked.clear();
      lists();
    }, "Pick several to act on together");
    const line = mk("div", "ib-line");
    const had = document.activeElement === field;
    line.append(field, f, s);
    const problems = view === "problems" && !found;
    const order = mk("div", "ib-order");
    order.append(mk("span", "", shown.length ? plural(shown.length, problems ? "problem" : "in the list", problems ? "problems" : "in the list") : ""),
      select("Order", problems ? SORTS : WORD_SORTS, problems ? sort : wordSort, (v) => {
        if (problems) { sort = v; } else { wordSort = v; }
        remember();
        lists();
      }));
    box.replaceChildren(line, order);
    if (had) { field.focus(); }
    if (!filterOpen) { return; }
    const panel = mk("div", "ib-filter");
    const row = (name, options, value, run) => {
      const l = mk("label", "");
      l.append(mk("span", "", name), select(name, options, value, (v) => { run(v); remember(); lists(); }));
      panel.append(l);
    };
    if (problems) {
      row("Which", [["all", "All of them"]].concat(PARTS), only, (v) => { only = v; });
      row("Kind", [["", "Errors and crashes"], ["error", "Errors"], ["crash", "Crashes"]], kind, (v) => { kind = v; });
    } else {
      row("About", [["", "Everything"]].concat(Object.keys(TOPIC).map((k) => [k, TOPIC[k]])), topic, (v) => { topic = v; });
    }
    row("Version", [["", "Every version"]].concat((res.by_version || []).map(([v]) => [v, v])), version, (v) => { version = v; });
    row("Build", [["", "Every build"], ["official", "Official"], ["source", "From source"], ["unknown", "Unknown"]], build, (v) => { build = v; });
    row("How far back", SPANS, span, (v) => { span = Number(v) || 0; show(); });
    if (several()) {
      row("In hand of", [["", "Anyone"], ["-", "Nobody"]].concat((res.team || []).map((a) => [a.user, nameOf(a.user)])), who, (v) => { who = v; });
    }
    row("After Done or an answer", [["next", "Open the next one"], ["stay", "Stay on it"], ["list", "Back to the list"]], after, (v) => { after = v; });
    if (n) {
      panel.append(button("Clear the filter", "link", () => {
        const far = span;
        kind = topic = build = version = who = ""; only = "all"; span = 0;
        lists();
        if (far) { show(); }
      }));
    }
    box.append(panel);
  }

  // The rows shown: the place's or the search's, narrowed and in order.
  function rows() {
    let [items, groups] = found
      ? [(res.items || []).filter((i) => talks(i) && found.items.has(i.id)), (res.groups || []).filter((g) => found.groups.has(g.key))]
      : inView(view);
    const mine = (x) => !who || (who === "-" ? !x.who : x.who === who);
    items = items.filter((i) => mine(i) && (!build || i.build === build) && (!version || i.version === version) &&
                                (!topic || (topic === "question" ? isQuestion(i) : i.topic === topic)));
    groups = groups.filter((g) => mine(g) && (!kind || view !== "problems" || g.kind === kind) && (!build || (g.builds || {})[build]) && (!version || g.versions.indexOf(version) >= 0) &&
                                  (!topic || view === "problems"));
    const unread = (i) => (i.state === "new" ? 1 : 0);
    items.sort({ recent: (a, b) => b.last - a.last, oldest: (a, b) => a.last - b.last,
                 unread: (a, b) => unread(b) - unread(a) || b.last - a.last }[wordSort]);
    const part = (g) => (found || view !== "problems" ? 0 : PARTS.findIndex(([v]) => v === standing(g)));
    groups.sort({ count: (a, b) => b.count - a.count || b.last - a.last, recent: (a, b) => b.last - a.last,
                  versions: (a, b) => b.versions.length - a.versions.length || b.count - a.count,
                  new: (a, b) => b.first - a.first }[sort]);
    groups.sort((a, b) => part(a) - part(b));
    return [items, groups];
  }
  function lists() { if (res) { keepFocus(drawLists); } }
  function drawLists() {
    const [items, groups] = rows();
    shown = items.concat(groups).map(rkOf);
    filtersBar();
    toolsBar();
    picked.forEach((k) => { if (shown.indexOf(k) < 0) { picked.delete(k); } });
    const box = $("ib-rows");
    const parts = [];
    const both = items.length && groups.length;
    if (found) {
      const p = mk("p", "ib-found", found.alike ? "The ones about the same thing" : plural(shown.length, "match", "matches") + " in everything kept");
      if (found.alike) { p.append(button("Show all", "link", () => { clearSearch(); lists(); })); }
      parts.push(p);
    }
    const parted = !found && view === "problems";
    const sections = parted ? PARTS.map(([v, name]) => [groups.filter((g) => standing(g) === v), name])
      : [[items, "Messages"], [groups, found ? "Problems" : "New problems"]];
    sections.forEach(([list, title]) => {
      if (!list.length) { return; }
      if (both || parted) {
        const h = mk("h3", "", title);
        h.append(mk("span", "c", num.format(list.length)));
        parts.push(h);
      }
      const ul = mk("ul", "fb-list");
      ul.append(...list.map(rowOrBare));
      parts.push(ul);
    });
    if (!shown.length) { parts.push(nothing()); }
    box.classList.toggle("picking", picking);
    box.replaceChildren(...parts);
    pickBar();
    fit();
  }
  function nothing() {
    const p = mk("div", "ib-empty");
    const n = narrowedBy();
    const [title, line] = found ? ["No match", "Nothing kept holds all of those words."]
      : n ? ["Nothing here", "Nothing matches the filter."]
      : view === "todo" ? ["All done", "Nothing waits for you."]
      : view === "waiting" ? ["Nobody to wait for", "Answers that let the person reply wait here until they do."]
      : view === "done" ? ["Nothing done yet", "What you answer or mark as done ends up here."]
      : ["No problems", "No errors or crashes have come in the last year."];
    p.append(mk("strong", "", title), mk("span", "", line));
    return p;
  }
  // One that cannot be drawn never takes the rest of the list with it.
  function rowOrBare(x) {
    try { return row(x); } catch (e) {
      const li = mk("li", "fb-row"), rk = rkOf(x);
      li.dataset.key = rk;
      li.append(button(x.preview || x.sig || "(empty)", "fb-head", () => openRow(rk)));
      if (window.console) { window.console.error(e); }
      return li;
    }
  }
  function row(x) {
    const g = isGroup(x), rk = rkOf(x);
    const li = mk("li", "fb-row st-" + x.state + (fresh.has(rk) ? " fresh" : "") + (cur && cur.rk === rk ? " sel" : "") +
                        (picked.has(rk) ? " picked" : ""));
    li.dataset.key = rk;
    const text = g ? x.sig || "(no message)" : (x.waiting && x.said) || x.preview || "(empty)";
    const b = mk("button", "fb-head");
    b.type = "button";
    const top = mk("span", "who");
    top.append(statusChip(x), mk("span", "what", g ? (KIND[x.kind] || "Report") + " · " + plural(x.count, "report", "reports") : topicOf(x)),
               mk("span", "when", K.since(x.last)));
    const facts = mk("span", "facts-line");
    const bits = g ? [x.systems.join(", "), x.versions[x.versions.length - 1]] : [origin(x).replace(/^./, (l) => l.toUpperCase())];
    if (x.told) { bits.push(answeredBy(x.told) + " " + K.since(x.told.t)); }
    if (x.who && several() && !(x.told && x.told.by === x.who)) { bits.push("In hand: " + nameOf(x.who)); }
    if (likeOf(x).length) { bits.push("+ " + likeOf(x).length + " alike"); }
    if (x.notes) { bits.push(plural(x.notes, "note", "notes")); }
    facts.append(mk("span", "", bits.filter(Boolean).join(" · ")));
    if (draftOf(rk)) { facts.append(chip("draft", "Draft")); }
    if (g ? (x.builds || {}).source : x.build === "source") { facts.append(g ? sourceChip(x.builds.source, x.count) : sourceChip()); }
    const t = mk("span", "t");
    t.append(top, (g ? mk : said)("span", "pv" + (g ? " sig" : ""), text), facts);
    b.append(mk("span", "dot" + (x.state === "new" || x.waiting ? (g ? " err" : "") : " read")), t);
    b.title = when.format(new Date((g ? x.last : x.t) * 1000));
    if (cur && cur.rk === rk) { b.setAttribute("aria-current", "true"); }
    const line = mk("div", "fb-line");
    b.addEventListener("click", (e) => { if (picking) { pick(rk, e.shiftKey, !picked.has(rk)); } else { openRow(rk); } });
    if (picking) {
      const lab = mk("label", "fb-pick"), box = mk("input");
      box.type = "checkbox";
      box.checked = picked.has(rk);
      box.setAttribute("aria-label", "Select: " + text);
      box.addEventListener("click", (e) => pick(rk, e.shiftKey, box.checked));
      lab.append(box);
      line.append(lab, b);
    } else {
      line.append(b, copyButton("Copy", "fb-copy", g ? groupCopy(x) : itemCopy(x)));
    }
    li.append(line);
    return li;
  }

  // -- picking several -------------------------------------------------------------------
  // Shift picks every row between this one and the one picked before.
  function pick(rk, run, on) {
    const a = shown.indexOf(lastPick), b = shown.indexOf(rk);
    (run && a >= 0 ? shown.slice(Math.min(a, b), Math.max(a, b) + 1) : [rk]).forEach((k) => (on ? picked.add(k) : picked.delete(k)));
    lastPick = rk;
    document.querySelectorAll("#ib-rows .fb-row").forEach((li) => {
      const is = picked.has(li.dataset.key);
      li.classList.toggle("picked", is);
      const box = li.querySelector(".fb-pick input");
      if (box) { box.checked = is; }
    });
    pickBar();
  }
  // What goes when the rows picked are deleted, said before they go.
  function deleteManyWords(items, groups) {
    const sum = (list, f) => list.reduce((s, x) => s + (f(x) || 0), 0);
    const what = [];
    if (items.length) {
      const more = [];
      const answers = sum(items, (i) => i.replies), replies = sum(items, (i) => i.thread);
      if (answers) { more.push(plural(answers, "answer", "answers")); }
      if (replies) { more.push(plural(replies, "reply from them", "replies from them")); }
      what.push(plural(items.length, "message", "messages") + (more.length ? " with " + more.join(" and ") : ""));
    }
    if (groups.length) {
      const all = sum(groups, (g) => g.all || g.count), outside = all - sum(groups, (g) => g.count);
      what.push(plural(groups.length, "problem", "problems") + " with " + (all === 1 ? "its one report" : "all " + plural(all, "report", "reports")) +
        (outside > 0 ? " (" + num.format(outside) + " of them outside the period shown)" : "") + " and every answer and reply");
    }
    return "Delete " + what.join(", and ") + " for good? Whoever asked for answers in the app finds nothing any more." +
      " This cannot be undone.";
  }
  const RULE = "\n" + "-".repeat(60) + "\n\n";
  function pickBar() {
    const bar = $("ib-bar");
    bar.hidden = !picking;
    if (!picking) { bar.replaceChildren(); return; }
    const chosen = shown.filter((k) => picked.has(k)).map(rowOf).filter(Boolean);
    const n = chosen.length, items = chosen.filter((x) => !isGroup(x)), groups = chosen.filter(isGroup);
    const all = mk("label", "fb-pick-all"), box = mk("input");
    box.type = "checkbox";
    box.checked = n > 0 && n === shown.length;
    box.indeterminate = n > 0 && n < shown.length;
    box.addEventListener("change", () => {
      const on = n < shown.length;                  // some or none picked: all of them; all of them: none
      shown.forEach((k) => (on ? picked.add(k) : picked.delete(k)));
      lists();
      const f = bar.querySelector("input");
      if (f) { f.focus(); }
    });
    all.append(box, mk("span", "", n ? num.format(n) + " of " + num.format(shown.length) + " picked" : "All " + num.format(shown.length)));
    bar.replaceChildren(all);
    if (!n) { return; }
    const ids = items.map((i) => i.id), keys = groups.map((g) => g.key);
    const every = (jobs, said, undo) => {
      bar.querySelectorAll("button").forEach((b) => { b.disabled = true; });
      Promise.all(jobs.map(([url, body]) => post(url, body).catch(() => false))).then((oks) => {
        picked.clear();
        picking = oks.indexOf(false) >= 0;
        reload();
        if (picking) { failed(); } else { toast(said, undo ? "Undo" : "", undo); }
      });
    };
    const act = (text, run, cls) => bar.append(button(text, "pill-btn" + (cls ? " " + cls : ""), run));
    const said = plural(n, "one", "of them");
    if (items.length && (view !== "done" || found)) {
      act("Done", () => every([["/admin/feedback-archive", { keys: ids, archived: true }]].concat(
        keys.length ? [["/admin/feedback-mark", { keys: keys, state: "seen" }]] : []), "Done: " + said,
        () => change("/admin/feedback-todo", { keys: ids })), "primary");
    }
    if (items.length && view === "done") { act("Back to To do", () => every([["/admin/feedback-todo", { keys: ids }]], "Back in To do: " + said)); }
    act("Mark seen", () => every([].concat(ids.length ? [["/admin/feedback-mark", { keys: ids, state: "seen", threads: true }]] : [],
      keys.length ? [["/admin/feedback-mark", { keys: keys, state: "seen" }]] : []), "Marked seen: " + said));
    if (groups.length) {
      act("Mark fixed", () => every([["/admin/feedback-mark", { keys: keys, state: "fixed" }]], "Marked fixed: " + plural(keys.length, "problem", "problems")));
      const back = groups.every((g) => g.archived);
      act(back ? "Unarchive" : "Archive", () => every([["/admin/feedback-archive", { keys: keys, archived: !back }]],
        (back ? "Unarchived: " : "Archived: ") + plural(keys.length, "problem", "problems")));
    }
    if (several()) {
      const sel = select("Give to", [["", "Give to…"]].concat((res.team || []).map((a) => [a.user, nameOf(a.user)]), [["-", "Nobody"]]), "",
        (v) => { if (v) { every([["/admin/feedback-assign", { keys: ids.concat(keys), who: v === "-" ? "" : v }]], "Given to " + (v === "-" ? "nobody" : nameOf(v))); } });
      bar.append(sel);
    }
    bar.append(copyButton("Copy", "pill-btn fb-copy-all", () => fetchCopies(chosen.map((x) => (isGroup(x) ? x.latest : x.id))).then((c) =>
      "dopeIPTV inbox - " + plural(n, "one", "of them") + RULE +
      chosen.map((x) => (isGroup(x) ? groupHead(x) + (c.get(x.latest) || "(not found)\n") : c.get(x.id) || "(not found)\n")).join(RULE))));
    act("Delete…", () => {
      if (!window.confirm(deleteManyWords(items, groups))) { return; }
      if (cur && picked.has(cur.rk)) { leave(); }
      chosen.forEach((x) => { store.drop(DRAFT + rkOf(x)); copies.delete(isGroup(x) ? x.latest : x.id); });
      every([["/admin/feedback-delete", { keys: ids, groups: keys }]], "Deleted: " + said);
    }, "danger");
  }

  // A bar a day, errors and crashes on feedback.
  function chart() {
    const days = res.per_day || [];
    const box = $("fb-chart");
    if (!days.length) { box.replaceChildren(mk("p", "empty", "No reports in this period.")); return; }
    const W = 760, H = 140, pad = 18, n = days.length, bw = Math.max(3, Math.min(26, (W - 2 * pad) / n - 3));
    const top = Math.max(1, ...days.map((d) => d[1] + d[2] + d[3]));
    const svg = K.svg("svg", { viewBox: "0 0 " + W + " " + (H + 22), class: "fb-bars", role: "img",
                               "aria-label": "Reports per day" });
    days.forEach((d, i) => {
      const x = pad + i * ((W - 2 * pad) / n);
      let y = H;
      [[d[3], "fb"], [d[1], "err"], [d[2], "crash"]].forEach(([v, cls]) => {
        if (!v) { return; }
        const h = Math.max(2, v / top * (H - 10));
        y -= h;
        const r = K.svg("rect", { x: x, y: y, width: bw, height: h, rx: 2, class: cls });
        r.addEventListener("mouseenter", (e) => K.showTip(e, d[0] + ": " + d[1] + " errors, " + d[2] + " crashes, " +
                                                            d[3] + " feedback"));
        r.addEventListener("mouseleave", K.hideTip);
        svg.append(r);
      });
    });
    const first = K.svg("text", { x: pad, y: H + 16, class: "axis" }); first.textContent = days[0][0];
    const last = K.svg("text", { x: W - pad, y: H + 16, class: "axis", "text-anchor": "end" }); last.textContent = days[n - 1][0];
    svg.append(first, last);
    const legend = mk("div", "legend");
    [["err", "Errors"], ["crash", "Crashes"], ["fb", "Feedback"]].forEach(([c, t]) => {
      const s = mk("span", "key " + c); s.append(mk("i"), document.createTextNode(t)); legend.append(s);
    });
    box.replaceChildren(legend, svg);
  }


  // -- the one open ------------------------------------------------------------------------
  function blank() {
    const box = mk("div", "ib-empty");
    box.append(mk("strong", "", "Nothing open"), mk("span", "", "Pick a message to read it and answer."));
    $("ib-conv").replaceChildren(box);
    $("inbox").classList.remove("reading");
  }
  function close() {
    cur = null;
    wanted = "";
    here();
    markSel();
    blank();
  }
  function markSel() {
    document.querySelectorAll("#ib-rows .fb-row").forEach((li) => {
      const on = !!cur && li.dataset.key === cur.rk;
      li.classList.toggle("sel", on);
      const b = li.querySelector(".fb-head");
      if (b && on) { b.setAttribute("aria-current", "true"); } else if (b) { b.removeAttribute("aria-current"); }
    });
  }
  // A row picked: a step in the history when nothing was open - from one
  // message to another there is none, so Back is always the way to the list.
  function openRow(rk, keep) {
    if (cur && cur.rk === rk) { return; }
    const x = rowOf(rk);
    if (!x) { return; }
    if (!cur && !keep) { K.step(); }
    const at = shown.indexOf(rk);
    cur = { rk: rk, at: at < 0 ? 0 : at, group: isGroup(x), id: isGroup(x) ? x.latest : x.id, key: isGroup(x) ? x.key : x.id,
            r: null, form: null, el: mk("div", "ib-body") };
    cur.el.append(headOf(), mk("p", "muted ib-load", "Loading…"));
    $("ib-conv").replaceChildren(cur.el);
    $("inbox").classList.add("reading");
    markSel();
    K.writeHash();
    if (narrow()) { window.scrollTo(0, 0); }
    // Read from here on: on a phone the list is away, after Done the button is.
    if (narrow() || !document.activeElement || !document.activeElement.closest("#ib-rows .fb-row")) {
      cur.el.querySelector("h2").focus({ preventScroll: true });
    }
    load(cur);
    here();
  }
  function load(c) {
    return get("/admin/feedback-item?id=" + encodeURIComponent(c.id) + (c.group ? "&group=" + encodeURIComponent(c.key) : ""))
      .then((r) => { if (cur === c) { fill(c, r); } })
      .catch((e) => { if (cur === c && /404/.test(e.message)) { gone(c); return; }
        if (cur === c && !c.r) { c.el.replaceChildren(headOf(), mk("p", "error", "Could not load it: " + e.message)); } });
  }
  // The next one to look at: the row that took this one's place in the list.
  function nextRk() {
    if (!cur) { return ""; }
    const rest = shown.filter((k) => k !== cur.rk);
    const at = shown.indexOf(cur.rk);
    return rest[Math.min(at < 0 ? cur.at : at, rest.length - 1)] || "";
  }
  // Finished with the one open: on to what was chosen in Filter.
  function onward() {
    const rk = nextRk();
    if (after === "stay") { return; }
    if (after === "next" && rk) { openRow(rk); return; }
    toList();
  }
  function toList() {
    const rk = cur && cur.rk;
    leave();
    setTimeout(() => {
      const li = [].slice.call(document.querySelectorAll("#ib-rows .fb-row")).find((x) => x.dataset.key === rk);
      const b = li && li.querySelector(".fb-head");
      if (b) { b.focus({ preventScroll: true }); }
    }, 60);
  }

  // Done, and back: what the two big buttons do.
  function done(c) {
    const x = rowOf(c.rk), name = c.group ? "The problem" : "The message";
    const job = c.group ? post("/admin/feedback-mark", { key: c.key, state: "seen" })
      : post("/admin/feedback-archive", { key: c.key, archived: true });
    job.catch(() => false).then((ok) => {
      if (!ok) { failed(); return; }
      if (x) { if (c.group) { x.state = "seen"; } else { x.archived = true; x.todo = false; } }
      toast(name + (c.group ? " is looked at - it stays under Problems." : " is done."), "Undo", () => undone(c));
      if (cur === c) { onward(); }
      lists();
      reload();
    });
  }
  function undone(c) {
    const job = c.group ? post("/admin/feedback-archive", { key: c.key, archived: false })
      .then((ok) => ok && post("/admin/feedback-mark", { key: c.key, state: "new" })) : post("/admin/feedback-todo", { key: c.key });
    job.catch(() => false).then((ok) => { if (ok) { reload(); } else { failed(); } });
  }
  function deleteWords(c) {
    const r = c.r || {}, g = c.group ? rowOf(c.rk) : null;
    if (g) { return deleteManyWords([], [g]); }
    const talk = r.conversation || [];
    const answers = talk.filter((e) => e.who === "answer" && !e.group).length, replies = talk.filter((e) => e.who === "reply").length;
    const more = [answers ? plural(answers, "answer", "answers") : "", replies ? plural(replies, "reply from them", "replies from them") : ""].filter(Boolean);
    return "Delete this message for good" + (more.length ? ", with " + more.join(" and ") : "") + "?" +
      (r.answerable ? " Their app finds nothing for it any more." : "") + " This cannot be undone.";
  }
  function remove(c) {
    if (!window.confirm(deleteWords(c))) { return; }
    post("/admin/feedback-delete", { key: c.key, group: c.group }).catch(() => false).then((ok) => {
      if (!ok) { failed(); return; }
      store.drop(DRAFT + c.rk);
      copies.delete(c.id);
      toast("Deleted.");
      if (cur === c) { const n = nextRk(); if (after === "next" && n) { openRow(n); } else { toList(); } }
      show();
    });
  }

  // Over the conversation: the way back, what it is and where it stands,
  // Done, and the rest in a menu.
  function headOf() {
    const c = cur, r = c.r, x = c.x = rowOf(c.rk) || c.x || r || {};
    const head = mk("div", "ib-head");
    const back = button("", "ib-back", toList, "Back");
    back.append(mk("span", "", "\u2039"));
    back.setAttribute("aria-label", "Back to the list");
    const words = mk("div", "ib-title");
    const h = mk("h2", "", c.group ? (KIND[x.kind] || "Report") + " · " + plural(x.count, "report", "reports") : topicOf(x));
    h.tabIndex = -1;
    const top = mk("div", "ib-name");
    top.append(h, statusChip(x));
    words.append(top, mk("div", "sub", c.group ? "First " + when.format(new Date(x.first * 1000)) + " · latest " + when.format(new Date(x.last * 1000))
      : when.format(new Date(x.t * 1000)) + " · from the " + (x.from === "site" ? "website" : "app")));
    const acts = mk("div", "ib-acts");
    const isOpen = c.group ? newProblem(x) : waitsForMe(x) || waitsForThem(x);
    if (isOpen) {
      acts.append(button(c.group ? "Looked at" : "Done", "pill-btn primary", () => done(c),
        c.group ? "Out of To do - it stays under Problems until it is fixed" : "Nothing more to do with it"));
    } else { acts.append(button("Back to To do", "pill-btn", () => undone(c))); }
    if (r) { acts.append(menuButton("\u22ef", "pill-btn ib-more", "More", () => moreRows(c, x))); }
    head.append(back, words, acts);
    return head;
  }
  function moreRows(c, x) {
    const mark = (state) => () => change("/admin/feedback-mark", { key: c.key, state: state });
    const copy = (text, get2) => { const b = copyButton(text, "menu-row", get2); return b; };
    return [
      copy("Copy the whole conversation", () => (c.group ? groupHead(x) : "") + (c.r.copy || "")),
      copy("Copy for a bug fix", () => "```\n" + ((c.group ? groupHead(x) : "") + (c.r.copy || c.r.text || "")).replace(/\n+$/, "") + "\n```\n"),
      mk("hr"),
      x.state !== "fixed" ? ["Mark fixed", mark("fixed")] : ["Not fixed after all", mark("seen")],
      c.group ? null : ["Mark unread", () => { mark("new")(); toList(); }],
      c.group ? [x.archived ? "Unarchive" : "Archive", () => change("/admin/feedback-archive", { key: c.key, archived: !x.archived })] : null,
      likeOf(x).length ? ["Pick it and the " + likeOf(x).length + " alike", () => pickAlike(x)] : null,
      mk("hr"),
      ["Delete…", () => remove(c), "danger"],
    ];
  }
  // It and the ones that say the same, picked in the list to act on together.
  function pickAlike(x) {
    const ids = [x].concat(likeOf(x)).map((i) => i.id);
    clearSearch();
    found = { items: new Set(ids), groups: new Set(), alike: true };
    picking = true;
    picked.clear();
    ids.forEach((id) => picked.add("i:" + id));
    if (narrow()) { toList(); }
    lists();
  }
  // What is known of who sent it, on a line: for a question from the
  // website the language alone.
  function factsOf(c, x, r) {
    const bits = [];
    if (c.group) {
      bits.push((x.versions.length > 1 ? "Versions " : "Version ") + x.versions.join(", "), x.systems.join(", "),
                plural(x.answerable || 0, "asked for an answer", "asked for an answer"));
      if ((x.builds || {}).source) { bits.push(num.format(x.builds.source) + " from source"); }
    } else if (r.from === "site") {
      bits.push("From the website", r.lang ? langName(r.lang) : "");
    } else {
      bits.push("App " + (r.version || "?"), r.os || "?", r.build === "source" ? "From source" : "");
    }
    if (!c.group) { bits.push(AREA[r.area] || "", OFTEN[r.often] ? "Happens " + OFTEN[r.often] : ""); }
    const line = mk("div", "ib-facts");
    line.append(mk("span", "", bits.filter(Boolean).join(" · ")));
    if (several()) {
      const l = mk("label", "ib-hand");
      l.append(mk("span", "", "In hand:"), select("In hand of", [["", "Nobody"]].concat((res.team || []).map((a) => [a.user, nameOf(a.user)])), x.who || "",
        (v) => change("/admin/feedback-assign", { key: c.key, who: v })));
      line.append(l);
    }
    return line;
  }

  // The conversation in order: the report, each answer and reply, and the
  // admins' notes where they were written - each with its own Copy.
  function thread(c, x, r) {
    const box = mk("div", "ib-thread");
    const entry = (cls, who2, t, body, text, ...extra) => {
      const el = mk("div", "ib-entry " + cls), top = mk("div", "ib-entry-head");
      top.append(mk("span", "ib-entry-who", who2), mk("span", "", when.format(new Date(t * 1000))), ...extra.filter(Boolean));
      if (text) { top.append(copyButton("Copy", "fb-copy", () => text)); }
      el.append(top, body);
      return el;
    };
    const first = r.kind === "feedback" ? said("p", "ib-words", r.text) : said("pre", "fb-text", r.text);
    const parts = [[r.t, entry("theirs", c.group ? "The latest report · " + r.version + " · " + r.os : r.from === "site" ? "Asked on the website"
      : KIND[r.kind] === "Feedback" ? "They wrote" : KIND[r.kind] + " report", r.t, first, r.text)]];
    (r.conversation || []).forEach((e) => {
      if (e.who === "reply") {
        parts.push([e.t, entry("theirs reply", "They replied", e.t, said("p", "ib-words", e.text), e.text,
          e.version !== r.version || e.os !== r.os ? mk("span", "", e.version + " · " + e.os) : null, e.state === "new" ? chip("red", "New") : null)]);
        return;
      }
      parts.push([e.t, entry("ours", (e.by ? nameOf(e.by) : "You") + " answered" + (e.group ? " everyone with this problem" : ""), e.t,
        said("p", "ib-words", saidText(e) || "(no words)"), saidText(e), e.can ? chip("amber", "They can reply") : null)]);
    });
    (r.notes || []).forEach((n) => {
      const el = entry("note", "Note · " + nameOf(n.by), n.t, said("p", "ib-words", n.text), n.text);
      if (n.by === res.me) {
        el.firstChild.append(button("Delete", "link quiet-link", () => change("/admin/feedback-note", { key: c.key, delete: n.id })));
      }
      parts.push([n.t, el]);
    });
    parts.slice(1).sort((a, b) => a[0] - b[0]).reduce((_a, p) => box.append(p[1]), box.append(parts[0][1]));
    const o = going(c.rk);
    if (o) {
      const e = entry("ours sending", "On its way", Date.now() / 1000, said("p", "ib-words", saidText(o.body)), "");
      if (o === outbox) { e.firstChild.append(button("Undo", "link", () => undoSend(o))); }
      box.append(e);
    }
    return box;
  }
  // Others who wrote of the same thing: one click away.
  function alikeBox(x) {
    const list = likeOf(x);
    if (!list.length) { return null; }
    const box = mk("details", "ib-alike");
    box.append(mk("summary", "", plural(list.length, "more wrote", "more wrote") + " about the same thing"));
    const ul = mk("ul", "");
    list.forEach((i) => {
      const li = mk("li"), b = button("", "ib-alike-row", () => openRow("i:" + i.id));
      b.append(statusChip(i), said("span", "pv", i.preview || "(empty)"), mk("span", "when", origin(i) + " · " + K.since(i.last)));
      li.append(b);
      ul.append(li);
    });
    box.append(ul);
    return box;
  }
  function fill(c, r) {
    const first = !c.r, latest = c.group && c.r && c.r.id !== r.id;
    c.r = r;
    if (r.copy) { copies.set(r.id, r.copy); }
    const x = rowOf(c.rk) || c.x || r;
    // An answer that went as the page was left: its draft is done with.
    const d = draftOf(c.rk), mine = (r.conversation || []).filter((e) => e.who === "answer" && e.by === res.me).pop();
    if (d && d.known !== undefined && mine && (mine.text || "") === d.text.trim() && (mine.code === "fixed") === !!d.fixed &&
        ((r.known || {})[d.one ? "report" : "group"] || 0) > d.known) { sentDraft(c.rk); c.form = null; }
    const old = c.el.querySelector(".ib-scroll"), y = old ? old.scrollTop : -1;
    const was = document.activeElement, inForm = c.form && c.form.contains(was);
    if (!c.form || latest) { c.form = composer(c, r); } else { c.check(); }
    c.form.hidden = !!going(c.rk);                   // nothing to write twice while it goes
    const scroll = mk("div", "ib-scroll");
    scroll.append(...[factsOf(c, x, r), alikeBox(x), thread(c, x, r)].filter(Boolean));
    if (c.group && x.sig) { scroll.insertBefore(mk("pre", "ib-sig", x.sig), scroll.children[1] || null); }
    keepFocus(() => c.el.replaceChildren(headOf(), scroll, c.form));
    if (inForm) { (was.isConnected ? was : c.form.querySelector(".ib-form:not([hidden]) textarea")).focus({ preventScroll: true }); }
    // The newest words in view: the last thing they said, not the first.
    if (y >= 0) { scroll.scrollTop = y; } else if (first && (r.conversation || []).length) {
      scroll.scrollTop = scroll.scrollHeight;
      if (narrow()) { const l = scroll.querySelector(".ib-thread > :last-child"); if (l) { l.scrollIntoView({ block: "center" }); } }
    }
    // Read now, it and its replies: the dot goes, the row stays.
    const keys = (r.unread || []).concat(!c.group && r.state === "new" ? [r.id] : []);
    if (keys.length) {
      post("/admin/feedback-mark", { keys: keys, state: "seen" }).then((ok) => {
        const i = rowOf("i:" + r.id);
        if (!ok || !i) { return; }
        i.state = r.state === "new" ? "seen" : r.state;
        if (!busy()) { lists(); }
        if (cur === c && !menuOpen) { keepFocus(() => c.el.replaceChild(headOf(), c.el.firstChild)); }
      }).catch(() => {});
    }
  }

  // -- writing ---------------------------------------------------------------------------------
  // The form at the foot: an answer to them, or a note for the admins. What
  // is in it is a draft in this browser from the first letter.
  function composer(c, r) {
    const x = rowOf(c.rk) || r, can = c.group || r.answerable;
    const f = Object.assign({ text: "", note: "", open: false, touched: false, one: !c.group, mode: "answer", fixed: false, version: "" },
                            draftOf(c.rk) || {});
    if (!can) { f.mode = "note"; }
    const box = mk("div", "ib-write");
    const keep = () => keepDraft(c.rk, f);
    const tabs = mk("div", "ib-tabs");
    tabs.setAttribute("role", "group");
    tabs.setAttribute("aria-label", "What to write");
    const answer = mk("div", "ib-form"), notes = mk("div", "ib-form note");
    const tabBtns = [["answer", "Answer"], ["note", "Note"]].map(([m, t]) => {
      const b = button(t, "", () => { f.mode = m; mode(); (m === "note" ? note : words).focus(); });
      b.dataset.mode = m;
      return b;
    });
    const aside = mk("span", "ib-here muted");
    const addFixed = button("+ Fixed in version\u2026", "link ib-add", () => {
      f.fixed = true;
      if (f.mode !== "answer") { f.mode = "answer"; mode(); }
      wrote();
      ver.focus();
    }, "Adds a sentence the app shows in the person's own language");
    if (can) { tabs.append(...tabBtns, addFixed); }
    tabs.append(aside);
    c.aside = aside;
    function mode() {
      tabBtns.forEach((b) => b.setAttribute("aria-pressed", b.dataset.mode === f.mode ? "true" : "false"));
      answer.hidden = f.mode !== "answer";
      notes.hidden = f.mode !== "note";
    }

    const words = mk("textarea", "fb-words-in");
    Object.assign(words, { rows: narrow() ? 2 : 3, maxLength: WORDS_MOST, value: f.text,
                           placeholder: "Write an answer - they read exactly what stands here" });
    words.setAttribute("aria-label", "Your answer");
    const grow = (t) => { t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight + 2, 260) + "px"; };
    const tick = mk("input");
    tick.type = "checkbox";
    tick.addEventListener("change", () => { f.touched = true; f.open = tick.checked; keep(); });
    const letReply = mk("label", "fb-open");
    letReply.title = "Once, in the app - then it waits for your next answer";
    letReply.append(tick, mk("span", "", "They can reply"));
    const left = mk("span", "muted ib-left");
    // How many answers there were when this one was begun: with others since,
    // it does not go until they are read.
    const seen = () => (f.one && f.to !== r.id ? undefined : ((c.r || r).known || {})[f.one ? "report" : "group"] || 0);
    const met = () => holds(f) && f.known !== undefined && seen() !== undefined && seen() !== f.known;
    const meanwhile = mk("div", "ib-meanwhile");
    meanwhile.setAttribute("role", "status");
    meanwhile.append(mk("span", "", "Somebody else has answered since you began writing. Read it first - yours is not sent."),
                     button("I have read it", "pill-btn", () => { f.known = seen(); keep(); byItself(); words.focus(); }));
    c.check = () => byItself();
    // On by itself for a question, until flipped by hand.
    function byItself() {
      if (!f.touched) { f.open = /[?\uff1f\u061f]/.test(f.text); }
      tick.checked = f.open;
      const n = WORDS_MOST - words.value.length;
      left.textContent = n < 200 ? num.format(n) + " letters left" : "";
      meanwhile.hidden = !met();
      const odd = !!f.fixed && !!f.version && !VERSION.test(f.version);
      go2.disabled = !holds(f) || met() || odd;
      more.firstChild.disabled = met() || odd;
      fixedBox.hidden = !f.fixed;
      addFixed.hidden = !!f.fixed;
      const [withV, next] = FIXED_IN[seeIn] || FIXED_IN.en;
      sentence.textContent = odd ? "A version has only letters, digits, dots and dashes." : f.version ? withV.replace("{v}", f.version) : next;
      sentence.lang = odd ? "en" : seeIn;
      sentence.dir = "auto";
      words.placeholder = f.fixed ? "Your own words after it, if you like - sent as they stand" : "Write an answer - they read exactly what stands here";
    }
    // Words in: from the first letter it is known what it answers.
    function wrote() {
      c.typed = Date.now();
      if (!holds(f)) { delete f.known; delete f.to; whom(); } else if (f.known === undefined) { f.to = r.id; f.known = seen(); }
      byItself(); grow(words); keep();
    }
    words.addEventListener("input", () => { f.text = words.value; wrote(); });
    // The one ready sentence: the app has it in every language. What it says
    // stands here, over the field, before it goes.
    const VERSION = /^[0-9A-Za-z.+_-]{1,40}$/;
    const fixedBox = mk("div", "ib-fixed"), ver = mk("input"), sentence = mk("p", "ib-sentence");
    Object.assign(ver, { value: f.version, maxLength: 40, placeholder: "the next one", autocomplete: "off", spellcheck: false });
    ver.setAttribute("aria-label", "The version it is fixed in - empty for the next one");
    ver.addEventListener("input", () => { f.version = ver.value.trim(); wrote(); });
    // Their app picks the language, which nobody here is told: any of them to look at.
    const look = mk("div", "ib-look");
    look.append(mk("span", "muted", "Their app shows this in the language it is set to. See it in"),
      select("Language to see it in", Object.keys(FIXED_IN).map((k) => [k, langName(k) || k]).sort((a, b) => a[1].localeCompare(b[1])), seeIn,
        (v) => { seeIn = v; store.set("admin-see-in", v); byItself(); }));
    const verLine = mk("label", "ib-ver");
    verLine.append(mk("span", "", "Fixed in version"), ver);
    fixedBox.append(verLine, button("Remove", "link", () => {
      f.fixed = false; f.version = ver.value = "";
      wrote(); words.focus();
    }), look, sentence);
    words.addEventListener("focus", () => box.classList.add("on"));

    function savedRows() {
      const mine = (res.canned || []).slice().sort((a, b) => a.title.localeCompare(b.title));
      const out = mine.map((s) => {
        const line = mk("div", "ib-saved");
        const b = button("", "menu-row", () => {
          closeMenu();
          words.value = f.text = (f.text.trim() ? f.text.replace(/\s+$/, "") + "\n\n" : "") + s.text;
          wrote(); words.focus();
        });
        b.append(mk("strong", "", s.title), mk("span", "", s.text));
        line.append(b, button("\u00d7", "ib-x", () => {
          if (!window.confirm("Delete the saved answer “" + s.title + "” for everyone?")) { return; }
          closeMenu();
          change("/admin/feedback-canned", { delete: s.id });
        }, "Delete the saved answer"));
        return line;
      });
      if (!mine.length) { out.push(mk("p", "muted ib-saved-none", "Answers you write often: write one and save it here.")); }
      if (f.text.trim()) { out.push(mk("hr"), saveForm()); }
      return out;
    }
    // What is written now, saved under a name; the same name again replaces it.
    function saveForm() {
      const form = mk("form", "ib-save"), name = mk("input");
      Object.assign(name, { placeholder: "Name it, to save what you wrote", maxLength: 60, autocomplete: "off" });
      name.setAttribute("aria-label", "Name of the saved answer");
      const b = mk("button", "pill-btn", "Save");
      form.append(name, b);
      form.addEventListener("submit", (e) => {
        e.preventDefault();
        if (!name.value.trim()) { name.focus(); return; }
        const same = (res.canned || []).find((s) => s.title.toLowerCase() === name.value.trim().toLowerCase());
        closeMenu();
        change("/admin/feedback-canned", { id: same ? same.id : "", title: name.value, text: f.text })
          .then((ok) => { if (ok) { toast(same ? "The saved answer has the new words." : "Saved for next time."); } });
      });
      return form;
    }

    // Send, and what may follow it.
    function queue(then) {
      if (!holds(f) || go2.disabled) { words.focus(); return; }
      if (f.known === undefined) { f.to = r.id; f.known = seen(); }
      const body = { target: f.one ? "report" : "group", key: f.one ? f.to : c.key, code: "note", text: f.text.trim(), known: f.known,
                     then: then || (c.group && !f.one ? (f.fixed ? "fixed" : "read") : ""), on: c.key, group: c.group };
      if (f.fixed) { Object.assign(body, { code: "fixed", version: f.version }); }
      if (f.one) { body.open = f.open; }
      enqueue(c, body, f, then);
    }
    const go2 = button("Send", "btn fb-send", () => queue(""), "Ctrl or \u2318 and Enter");
    const more = menuButton("\u25be", "btn fb-send ib-send-more", "Send and…", () => [
      ["Send and keep it in To do", () => queue("todo")],
      ["Send and mark it done", () => queue("done")],
      ["Send and mark it fixed", () => queue("fixed")],
    ]);
    const split = mk("div", "ib-split");
    split.append(go2, more);
    const line = mk("div", "ib-send");
    line.append(menuButton("Saved answers", "pill-btn ib-canned", "Saved answers", savedRows), letReply, left, split);
    // A problem whose latest report asked for an answer: everyone with it,
    // or that one person - who may then reply.
    const to = mk("p", "ib-to muted");
    function toWords() {
      const n = c.group ? x.answerable || 0 : 0;
      letReply.hidden = !f.one;
      if (!c.group) { to.textContent = ""; to.hidden = true; return; }
      to.textContent = f.one ? (f.to && f.to !== r.id ? "A newer report has come in since. This still goes to the one you wrote it for, and nobody else."
        : "Only they get it, and may reply.") : n
        ? num.format(n) + " of " + num.format(x.count) + " asked for an answer; whoever reports it later gets it too."
        : "Nobody has asked for an answer yet; whoever reports it later gets it.";
    }
    // One written for the sender of a report that is not the latest any more
    // stays that person's, until chosen otherwise.
    const whoTo = mk("div", "ib-who");
    function whom() {
      const other = f.one && holds(f) && f.to && f.to !== r.id;
      if (!c.group) { return; }
      if (f.one && !other && !r.answerable) { f.one = false; }
      const ways = [["all", "To everyone with this problem"]].concat(r.answerable ? [["one", "To the sender of the latest report only"]] : [],
        other ? [["other", "To the sender of the report you wrote it for"]] : []);
      whoTo.replaceChildren(...(ways.length > 1 ? [select("Who the answer goes to", ways, other ? "other" : f.one ? "one" : "all", (v) => {
        if (v === "other") { return; }
        f.one = v === "one";
        if (holds(f)) { f.to = r.id; f.known = seen(); }
        whom(); byItself(); keep();
      })] : []));
      whoTo.hidden = ways.length < 2;
      toWords();
    }
    answer.append(...[c.group ? whoTo : null, to, fixedBox, words, meanwhile, line].filter(Boolean));

    const note = mk("textarea", "fb-words-in");
    Object.assign(note, { rows: 2, maxLength: 2000, value: f.note, placeholder: "A note to yourself and the other admins - never sent to anyone" });
    note.setAttribute("aria-label", "Note");
    note.addEventListener("input", () => { f.note = note.value; noteBtn.disabled = !f.note.trim(); grow(note); keep(); });
    const noteBtn = button("Save the note", "btn", () => {
      if (!f.note.trim()) { return; }
      noteBtn.disabled = true;
      change("/admin/feedback-note", { key: c.key, text: f.note }).then((ok) => {
        if (!ok) { noteBtn.disabled = false; return; }
        f.note = note.value = "";
        if (can) { f.mode = "answer"; mode(); }
        grow(note);
        keep();
      });
    });
    noteBtn.disabled = !f.note.trim();
    const nline = mk("div", "ib-send");
    nline.append(noteBtn);
    if (!can) {
      notes.append(mk("p", "ib-to muted", r.from === "site" ? "Asked on the website, with no way to answer it there. Mark it done when you have read it."
        : "This person did not ask for an answer, so nothing can be sent. Mark it done when you have read it."));
    }
    notes.append(note, nline);
    [[words, () => queue("")], [note, () => noteBtn.click()]].forEach(([t, run]) => t.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); run(); }
    }));
    box.append(...[can || several() ? tabs : null, answer, notes].filter(Boolean));
    mode(); whom(); byItself(); toWords();
    setTimeout(() => { if (f.text) { grow(words); } if (f.note) { grow(note); } }, 0);
    return box;
  }

  // An answer waits HOLD ms before it goes, so it can be taken back; left
  // the page, it goes at once. Its draft stays until the service has it.
  let outbox = null;
  const sending = new Map();                     // on their way to the service: rk -> it
  const going = (rk) => (outbox && outbox.rk === rk ? outbox : sending.get(rk));
  // The words of a draft have been sent; a note begun stays.
  function sentDraft(rk) {
    const d = draftOf(rk);
    if (d) { keepDraft(rk, { text: "", note: d.note || "", open: false, touched: false, one: rk.charAt(0) === "i", mode: "answer" }); }
  }
  function enqueue(c, body, f, then) {
    flush();
    store.set(DRAFT + c.rk, f);
    const o = outbox = { rk: c.rk, id: c.id, body: body, then: then, timer: setTimeout(flush, HOLD) };
    toast("The answer is on its way.", "Undo", () => undoSend(o), HOLD, "toast-send");
    c.form = null;
    if (cur === c) {
      if (after !== "stay") { onward(); }
      if (cur === c && c.r) { fill(c, c.r); }
    }
  }
  function undoSend(o) {
    if (outbox !== o) { toast("Too late - it has already gone."); return; }
    outbox = null;
    clearTimeout(o.timer);
    $("toast-send").hidden = true;
    toast("Not sent - what you wrote is still there.");
    if (cur && cur.rk === o.rk) { cur.form = null; if (cur.r) { fill(cur, cur.r); } } else { openRow(o.rk); }
  }
  function flush(leaving) {
    const o = outbox;
    if (!o) { return; }
    outbox = null;
    clearTimeout(o.timer);
    deliver(o, leaving === true);
  }
  function deliver(o, leaving) {
    if (going(o.rk)) { return; }
    sending.set(o.rk, o);
    const again = () => { if (cur && cur.rk === o.rk) { cur.form = null; load(cur); } lists(); };
    // Not sent: what was written stands in its form again.
    const back = (words, act, run) => { sending.delete(o.rk); toast(words, act, run, 15000); again(); };
    send("/admin/feedback-reply", o.body, leaving).then((r) => {
      if (r.status === 409) {
        back("Somebody else answered it meanwhile. Yours is not sent, and kept as a draft.", "Open it", () => openRow(o.rk));
        show();
        return null;
      }
      if (r.status === 410) {
        back("The message has been deleted, so nothing was sent.", "Copy what you wrote", () => copyNow(saidText(o.body)));
        show();
        return null;
      }
      if (!r.ok) { throw new Error("HTTP " + r.status); }
      return r.json().catch(() => ({})).then((said) => {
        sending.delete(o.rk);
        sentDraft(o.rk);
        copies.delete(o.id);
        if (!outbox) { $("toast-send").hidden = true; }
        toast(said.then === false ? "Sent, but it could not be marked - do that by hand." : "Sent.");
        if (cur && cur.rk === o.rk) { cur.form = null; }
        reload();
      });
    }).catch(() => back("The answer could not be sent. It is kept as a draft.", "Try again", () => { deliver(o); again(); }));
  }
  window.addEventListener("pagehide", () => flush(true));

  // Who else has it open, asked while there are several admins.
  let hereTimer = 0, hereKey = "";
  function here() {
    clearTimeout(hereTimer);
    if (!several()) { return; }
    const c = cur, key = c && onTab() && document.visibilityState === "visible" ? c.key : "";
    if (!key && !hereKey) { return; }
    hereKey = key;
    const d = c && draftOf(c.rk);
    send("/admin/feedback-here", { key: key, writing: !!(holds(d) && Date.now() - (c.typed || 0) < 60000) }).then((r) => (r.ok ? r.json() : { others: [] })).then((r) => {
      if (cur !== c || !c || !c.aside) { return; }
      const w = r.others.filter((o) => o.writing), all = w.length ? w : r.others;
      c.aside.textContent = all.length ? all.map((o) => nameOf(o.user)).join(", ") + (w.length ? (w.length > 1 ? " are" : " is") + " writing an answer"
        : (all.length > 1 ? " have" : " has") + " it open too") : "";
      c.aside.classList.toggle("warn", !!w.length);
    }).catch(() => {});
    if (key) { hereTimer = setTimeout(here, 15000); }
  }

  // -- the address, and opened from elsewhere -------------------------------------------------------
  let wanted = "";
  function openWanted() {
    if (!wanted || !res) { return; }
    const rk = wanted, x = rowOf(rk);
    if (cur && cur.rk === rk) { wanted = ""; return; }
    if (!x) {
      if (span) { span = 0; show(); return; }       // further back than the list reaches
      wanted = "";
      toast("That message is no longer here.");
      K.writeHash();
      return;
    }
    wanted = "";
    const v = [view, "todo", "waiting", "done", "problems"].find((p) => inView(p).some((l) => l.indexOf(x) >= 0));
    if (v) { view = v; } else if (isGroup(x)) { view = "problems"; only = "all"; }
    clearSearch();
    lists();
    openRow(rk, true);
    const li = document.querySelector("#ib-rows .fb-row.sel");
    if (li && !narrow()) { li.scrollIntoView({ block: "nearest" }); }
  }
  function toHash() {
    const p = new URLSearchParams();
    if (view !== "todo") { p.set("view", view); }
    const rk = cur ? cur.rk : wanted;
    if (rk) { p.set("open", rk); }
    const s = p.toString();
    return "inbox" + (s ? "?" + s : "");
  }
  function fromHash(p) {
    const v = VIEWS.some(([k]) => k === p.get("view")) ? p.get("view") : "todo";
    const rk = /^[ig]:[0-9a-f]{6,40}$/.test(p.get("open") || "") ? p.get("open") : "";
    if (!rk || !cur || cur.rk !== rk) { if (cur) { close(); } }
    wanted = rk;
    if (v !== view) { view = v; clearSearch(); }
    lists();
  }

  // The list and the conversation fill the window beside each other, each
  // scrolled by itself; on a narrow screen the page scrolls.
  function fit() {
    const inbox = $("inbox");
    if (!inbox || !onTab()) { return; }
    inbox.style.setProperty("--ib-top", Math.round(inbox.getBoundingClientRect().top + window.scrollY) + "px");
  }
  window.addEventListener("resize", () => fit());

  // -- what comes in by itself ---------------------------------------------------
  // While the page is in front: asked every EVERY ms with the revision the
  // page has - the tab's own period while it shows, else everything for the
  // tab's count - and told "same" when nothing changed. Signed out: no more
  // asking (and on the tab, the sign-in page, as everywhere).
  const EVERY = 45000;
  let timer = 0, asking = false, stopped = false, badgeRev = "", waiting = null, allRes = null;
  function onTab() { const t = $("tab-feedback"); return !!t && !t.hidden; }
  // Something typed, a list or a menu open, or words marked to be copied: a
  // redraw now would take it away - it waits until that is over.
  function busy() {
    if (!onTab()) { return false; }
    if (menuOpen) { return true; }
    const sel = window.getSelection ? window.getSelection() : null;
    if (sel && !sel.isCollapsed && $("tab-feedback").contains(sel.anchorNode)) { return true; }
    const ae = document.activeElement;
    return !!ae && $("tab-feedback").contains(ae) && (/^(SELECT|TEXTAREA)$/.test(ae.tagName) ||
      (ae.tagName === "INPUT" && ae.type !== "checkbox"));
  }
  function later() {
    clearTimeout(timer);
    if (!stopped && document.visibilityState === "visible") { timer = setTimeout(tick, EVERY); }
  }
  function tick() {
    clearTimeout(timer);
    if (stopped || document.visibilityState !== "visible") { return; }
    if (asking || loading) { later(); return; }
    const showing = onTab() && !!res;
    const days = showing ? span : 0;
    asking = true;
    fetch("/admin/feedback?days=" + days + "&rev=" + encodeURIComponent((showing ? res.rev : badgeRev) || ""),
          { credentials: "same-origin", cache: "no-store" })
      .then((r) => {
        if (r.status === 401) {
          stopped = true;
          if (onTab()) { location.replace(LOGIN); }
          return null;
        }
        return r.ok ? r.json() : null;
      })
      .then((r) => {
        if (r) { reviewsSaid(r); }
        if (!r || r.same) { return; }
        if (!showing) { badgeRev = r.rev; allRes = r; count(toAnswer(r)); K.home(); return; }
        if (onTab() && res && !loading && span === days) { update(r); }
      })
      .catch(() => { /* asked again at the next tick */ })
      .then(() => { asking = false; later(); });
  }
  // The row at the top of the list, and where it is: the same row at the
  // same place once the lists are drawn again.
  const scroller = () => (narrow() ? null : $("ib-rows"));
  function topRow() {
    const s = scroller(), edge = s ? s.getBoundingClientRect().top : 0;
    const top = [].slice.call(document.querySelectorAll("#ib-rows .fb-row")).find((li) => li.getBoundingClientRect().bottom > edge);
    return top ? { key: top.dataset.key, y: top.getBoundingClientRect().top } : null;
  }
  function keepPlace(a) {
    if (!a) { return; }
    const li = [].slice.call(document.querySelectorAll("#ib-rows .fb-row")).find((x) => x.dataset.key === a.key);
    if (li) { (scroller() || window).scrollBy(0, li.getBoundingClientRect().top - a.y); }
  }
  // The newer summary drawn in place: what is new lights up, the one open
  // stays open (its conversation again when something came, what is being
  // written kept), the filter and the scroll stay.
  function update(r) {
    count(toAnswer(r));
    if (busy()) { waiting = r; return; }
    const items = new Map((res.items || []).map((i) => [i.id, i]));
    const counts = new Map((res.groups || []).map((g) => [g.key, g.count]));
    fresh = new Set();
    (r.items || []).forEach((i) => {
      const was = items.get(i.id);
      if (!was || was.last < i.last) { fresh.add("i:" + i.id); }
    });
    (r.groups || []).forEach((g) => { if (!counts.has(g.key) || counts.get(g.key) < g.count) { fresh.add("g:" + g.key); } });
    const c = cur, was = c && JSON.stringify(rowOf(c.rk));
    const anchor = topRow();
    take(r);
    fresh = new Set();
    keepPlace(anchor);
    if (c && cur === c && JSON.stringify(rowOf(c.rk)) !== was) {
      if (c.group) { c.id = (rowOf(c.rk) || {}).latest || c.id; }
      load(c);
    }
  }
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") { tick(); here(); } else { clearTimeout(timer); clearTimeout(hereTimer); flush(true); }
  });
  // What it waited for is over: drawn now.
  function overNow() { setTimeout(() => { if (waiting && res && !busy() && onTab()) { update(waiting); } }, 0); }
  document.addEventListener("focusout", overNow);
  document.addEventListener("selectionchange", () => { if (waiting) { overNow(); } });

  // Inbox says how many wait for you, from the start.
  function count(n) {
    const c = $("fb-count");
    if (!c) { return; }
    c.hidden = !n;
    c.textContent = n > 99 ? "99+" : String(n || "");
  }
  setTimeout(tick, 1200);

  // For Home: everything kept (the Inbox's own when it reaches that far),
  // asked once and then kept fresh by the ticks.
  function latest() {
    if (res && !span) { return Promise.resolve(res); }
    if (allRes) { return Promise.resolve(allRes); }
    return get("/admin/feedback?days=0").then((r) => {
      allRes = r;
      badgeRev = r.rev;
      count(toAnswer(r));
      reviewsSaid(r);
      return r;
    });
  }
  window.AdminFeedback = {
    show: show,
    badge: () => (res ? toAnswer(res) : 0),
    latest: latest,
    // What waits for an answer, the latest first.
    waiting: (r) => (r.items || []).filter((i) => waitsForMe(i, r)).sort((a, b) => b.last - a.last),
    label: label,
    origin: origin,
    // One to open once the tab shows (Home), and the list with nothing open.
    open: (rk) => { if (cur) { close(); } wanted = rk; },
    list: (v) => { if (cur) { close(); } wanted = ""; view = VIEWS.some(([k]) => k === v) ? v : "todo"; clearSearch(); lists(); },
    atList: () => !cur && !found && view === "todo",
    home: () => go("todo"),
    toHash: toHash,
    fromHash: fromHash,
  };

  // -- Reviews -------------------------------------------------------------------
  // Waiting until approved, on the site, or hidden; the rating over the
  // ones read, shown or hidden - as the site's. A service without the reviews (404) is said quietly, on the page
  // and on Home, and not asked again until the page is loaded anew.
  const RV_STATES = [["waiting", "Waiting"], ["shown", "On the site"], ["hidden", "Hidden"]];
  const RV_TOPICS = { picture: "Picture quality", stability: "Stability", design: "Design",
                      server: "Home server", features: "Features", usability: "Ease of use" };
  let rvRes = null, rvAsk = null, rvAt = 0, rvOff = false, rvState = "waiting", rvInSummary = false;
  const rvSaid = new Map();                      // a review's word after a click that failed
  function rvBadge(n) {
    const c = $("rv-count");
    if (!c) { return; }
    c.hidden = !n;
    c.textContent = n > 99 ? "99+" : String(n || "");
  }
  // The feedback summary says how many reviews wait, once the service
  // counts them: the reviews themselves need not be asked for then.
  function reviewsSaid(r) {
    // The waiting list's addresses not yet invited, from the same summary.
    if (r.waitlist_waiting !== undefined && r.waitlist_waiting !== null && K.navCount) {
      K.navCount(["wl-count", "wl-count-more"], Number(r.waitlist_waiting) || 0);
      K.homeCount("waitlist", Number(r.waitlist_waiting) || 0);
    }
    // The tips not yet seen on Tips: gone as Tips is opened.
    if (r.tips_waiting !== undefined && r.tips_waiting !== null && K.navCount) {
      K.tipsSaid(Number(r.tips_waiting) || 0);
    }
    if (r.reviews_waiting !== undefined && r.reviews_waiting !== null) {
      rvInSummary = true;
      rvBadge(Number(r.reviews_waiting) || 0);
    } else if (!rvInSummary && !rvOff) {
      rvLatest();
    }
  }
  function rvLatest(force) {
    if (rvOff) { return Promise.resolve({ off: true }); }
    if (rvAsk && !force && Date.now() - rvAt < 20000) { return rvAsk; }
    rvAt = Date.now();
    rvAsk = fetch("/admin/reviews", { credentials: "same-origin", cache: "no-store" }).then((r) => {
      if (!r.ok) { r.text().catch(() => ""); }          // read, so the connection is let go
      if (r.status === 401) { location.replace("/admin/login?next=" + encodeURIComponent("/admin/#reviews")); return { error: "signed out" }; }
      if (r.status === 404) { rvOff = true; return { off: true }; }
      if (!r.ok) { throw new Error("the service answered " + r.status); }
      return r.json();
    }).then((r) => {
      if (!r.off && !r.error) {
        rvRes = r;
        rvBadge((r.counts || {}).waiting || 0);
      }
      return r;
    }, (e) => { rvAsk = null; return { error: e.message }; });
    return rvAsk;
  }
  function rvPost(url, body) {
    return post(url, body).catch(() => false).then((ok) => {
      if (!ok) { throw new Error("not saved"); }
      return true;
    });
  }
  const rvStars = (n) => (K.stars ? K.stars(n) : mk("span", "stars", "\u2605".repeat(Math.round(n))));
  // Who wrote it and from where: the app (its system and version) or the
  // website (the page's language) - nothing more is kept.
  function byLine(r, short) {
    const where = r.from === "site" ? "from the site" + (r.lang ? " · " + langName(r.lang) : "")
      : "from the app" + (r.os ? " · " + r.os : "") + (r.version ? " · " + r.version : "");
    return (r.name || "No name") + " · " + where + " · " + (short ? K.since(r.t) : when.format(new Date(r.t * 1000)));
  }
  // Both Home and Reviews keep the private topics separate from the public comment.
  function rvDetails(r, short) {
    const topics = Array.isArray(r.topics) ? Object.keys(RV_TOPICS).filter((id) => r.topics.includes(id)) : [];
    const by = mk("div", short ? "meta" : "by");
    if (topics.length) {
      by.append(mk("div", "", "Private topics · " + topics.map((id) => RV_TOPICS[id]).join(", ")));
    }
    by.append(byLine(r, short));
    const empty = topics.length ? "No comment." : "No words - stars only.";
    return [said("p", short ? "p" : "txt" + (r.text ? "" : " none"), r.text || empty), by];
  }
  function rvFilters() {
    const c = (rvRes && rvRes.counts) || {};
    $("rv-filters").replaceChildren(...RV_STATES.map(([v, name]) => {
      const b = mk("button", "chip-btn", name);
      b.type = "button";
      b.setAttribute("aria-pressed", v === rvState ? "true" : "false");
      b.append(mk("span", "c", num.format(c[v] || 0)));
      b.addEventListener("click", () => { if (v !== rvState) { K.step(); } rvState = v; rvFilters(); rvList(); K.writeHash(); });
      return b;
    }));
  }
  function rvAct(r, label, cls, run, ask) {
    const b = mk("button", "pill-btn" + (cls ? " " + cls : ""), label);
    b.type = "button";
    b.addEventListener("click", () => {
      if (ask && !ask()) { return; }
      b.closest(".acts").querySelectorAll("button").forEach((x) => { x.disabled = true; });
      run().then(() => { rvSaid.delete(r.id); return rvLatest(true); }, () => {
        rvSaid.set(r.id, "Not saved - try again.");
        return rvRes;
      }).then(() => { rvDraw(rvRes || {}); K.home(); });
    });
    return b;
  }
  function rvList() {
    const box = $("rv-list");
    const all = (rvRes.reviews || []).filter((r) => r.state === rvState).sort((a, b) => b.t - a.t);
    if (!all.length) {
      box.replaceChildren(mk("p", "quiet-note rv-off", {
        waiting: "Nothing waits for approval.", shown: "No review shows on the site yet.", hidden: "Nothing hidden." }[rvState]));
      return;
    }
    box.replaceChildren(...all.map((r) => {
      const el = mk("article", "rv");
      const top = mk("div", "rv-top");
      top.append(rvStars(r.stars));
      const acts = mk("div", "acts");
      const mark = (state) => () => rvPost("/admin/review-mark", { id: r.id, state: state });
      if (r.state !== "shown") { acts.append(rvAct(r, "Show on site", r.state === "waiting" ? "primary" : "", mark("shown"))); }
      if (r.state !== "hidden") { acts.append(rvAct(r, "Hide", "", mark("hidden"))); }
      acts.append(rvAct(r, "Delete…", "danger", () => rvPost("/admin/review-delete", { id: r.id }),
                        () => window.confirm("Delete this review for good? It leaves the list and the rating, and " +
                                             "cannot be brought back - for spam. To keep it off the site, Hide is enough.")));
      el.append(top, ...rvDetails(r), acts);
      const said = rvSaid.get(r.id);
      if (said) { el.append(mk("p", "said", said)); }
      return el;
    }));
  }
  function rvRating() {
    const g = rvRes.rating || {}, box = $("rv-rating");
    const head = mk("div", "card-head");
    head.append(mk("h2", "", "Rating"), mk("span", "sub", "the ones you have read, shown or hidden - as on the site"));
    if (!g.n) {
      const w = (rvRes.counts || {}).waiting || 0;
      box.replaceChildren(head, mk("p", "quiet-note", w ? "None read yet - " + plural(w, "review waits", "reviews wait") +
                                   " for you." : "No reviews yet."));
      return;
    }
    const sum = mk("div", "summary-rating");
    const left = mk("div");
    left.append(mk("div", "big-n", (g.avg || 0).toFixed(1)), rvStars(g.avg || 0),
                mk("div", "sub", plural(g.n, "review", "reviews")));
    const dist = mk("div", "dist");
    const by = g.by_star || {}, top = Math.max(1, ...[1, 2, 3, 4, 5].map((s) => by[s] || 0));
    [5, 4, 3, 2, 1].forEach((s) => {
      const row = mk("div", "hbar"), track = mk("span", "track"), fill = mk("i");
      fill.style.width = ((by[s] || 0) / top * 100) + "%";
      track.append(fill);
      row.title = plural(by[s] || 0, "review", "reviews") + " with " + plural(s, "star", "stars");
      row.append(mk("span", "k", String(s)), track, mk("span", "v", num.format(by[s] || 0)));
      dist.append(row);
    });
    sum.append(left, dist);
    box.replaceChildren(head, sum);
  }
  function rvDraw(r) {
    $("rv-status").textContent = "";
    const reviews = $("reviews");
    if (r.off) {
      $("rv-filters").replaceChildren();
      $("rv-rating").hidden = true;
      const box = mk("div", "rv-off");
      box.append(mk("p", "quiet-note", "Reviews aren't switched on yet."),
                 mk("p", "muted", "Once the site takes them, each waits here until you show it - nothing appears on its own."));
      $("rv-list").replaceChildren(box);
      reviews.classList.add("off");
      return;
    }
    if (r.error || !rvRes) {
      $("rv-status").textContent = "Could not load the reviews" + (r.error ? ": " + r.error : "") + ".";
      return;
    }
    reviews.classList.remove("off");
    $("rv-rating").hidden = false;
    rvFilters();
    rvList();
    rvRating();
  }
  function rvShow() {
    if (!rvRes && !rvOff) { $("rv-status").textContent = "Loading…"; }
    rvLatest(true).then(rvDraw);
  }
  window.AdminReviews = {
    show: rvShow,
    toHash: () => (rvState === "waiting" ? "reviews" : "reviews?state=" + rvState),
    fromHash: (p) => { rvState = RV_STATES.some(([v]) => v === p.get("state")) ? p.get("state") : "waiting"; },
    latest: (force) => rvLatest(force),
    mark: (id, state) => rvPost("/admin/review-mark", { id: id, state: state }),
    del: (id) => rvPost("/admin/review-delete", { id: id }),
    byLine: byLine,
    details: rvDetails,
  };
}());
