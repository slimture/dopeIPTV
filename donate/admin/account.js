/* The admin page's Account tab: how you sign in (passkeys, a password, an
 * authenticator app), the other admins (an invite link for a new one,
 * removing one), and signing out here or everywhere. /admin/account and
 * /admin/account/* in donate.py, admin_auth.py behind them. Before the new
 * sign-in has its first admin (still on nginx's password) it offers only
 * that: an invite for yourself. Inviting, adding a passkey, removing the
 * password or an admin asks for the passkey or password again first (the
 * service says so: {"confirm": true}), then goes on. An external file for
 * the CSP.
 */
(function () {
  "use strict";
  const K = window.AdminKit, P = window.Passkey;
  if (!K || !P) { return; }
  const { $, mk } = K;
  const date = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", year: "numeric" });
  const when = (t) => (t ? date.format(new Date(t * 1000)) : "never");
  let acct = null;

  function api(action, body, again) {
    return P.post("/admin/account/" + action, body || {})
      .then((res) => { if (res && res.me) { acct = res; } return res; })
      .catch((err) => {
        if (again || !(err && err.body && err.body.confirm)) { throw err; }
        return confirmIt().then(() => api(action, body, true));
      });
  }
  // Confirming it is you: your passkey asked again, else your password (and
  // your authenticator's code) - a copied cookie alone changes nothing here.
  function confirmIt() {
    return P.post("/admin/account/confirm-options").then((o) => {
      const byPassword = () => {
        if (!o.password) { throw new Error("Confirm with your passkey: this browser could not use it."); }
        return askPassword(o.totp).then((v) => P.post("/admin/account/confirm", v));
      };
      if (o.passkey && P.supported()) {
        return P.get(o.passkey).then((cred) => P.post("/admin/account/confirm", { credential: cred }),
          (err) => (o.password ? byPassword() : Promise.reject(err)));
      }
      return byPassword();
    });
  }
  function askPassword(withCode) {
    return new Promise((resolve, reject) => {
      const dlg = mk("dialog", "confirm-dialog");
      const form = mk("form", "acct-form");
      form.method = "dialog";
      form.append(mk("h2", "", "Confirm it is you"),
        mk("p", "muted", "Changing who can sign in asks for your password again."));
      const pw = input("password", "current-password", { required: true });
      form.append(field("Password", pw));
      const code = input("text", "one-time-code", { inputMode: "numeric", pattern: "[0-9 ]{6,7}", required: true });
      if (withCode) { form.append(field("Code from your authenticator app", code)); }
      const acts = mk("div", "a-acts");
      const ok = mk("button", "btn-primary", "Confirm");
      ok.type = "submit";
      const cancel = mk("button", "btn", "Cancel");
      cancel.type = "button";
      acts.append(cancel, ok);
      form.append(acts);
      dlg.append(form);
      document.body.append(dlg);
      let done = false;
      const end = (value) => {
        if (done) { return; }
        done = true;
        dlg.remove();
        if (value) { resolve(value); } else { reject(new Error("Not confirmed - nothing was changed.")); }
      };
      form.addEventListener("submit", (e) => {
        e.preventDefault();
        const v = { password: pw.value, code: withCode ? code.value : "" };
        pw.value = "";
        code.value = "";
        dlg.close();
        end(v);
      });
      cancel.addEventListener("click", () => { dlg.close(); end(null); });
      dlg.addEventListener("close", () => end(null));
      dlg.showModal();
      pw.focus();
    });
  }
  function button(text, cls, onClick) {
    const b = mk("button", cls || "btn", text);
    b.type = "button";
    b.addEventListener("click", (e) => {
      b.disabled = true;
      Promise.resolve(onClick(e)).catch((err) => note(err)).then(() => { b.disabled = false; });
    });
    return b;
  }
  function field(label, input) {
    const l = mk("label", "field");
    l.append(mk("span", "", label), input);
    return l;
  }
  function input(type, auto, extra) {
    const i = mk("input");
    i.type = type;
    if (auto) { i.autocomplete = auto; }
    Object.assign(i, extra || {});
    return i;
  }
  let msgBox = null;
  function note(err, ok) {
    if (!msgBox) { return; }
    msgBox.textContent = err ? (err.message ? P.nice(err) : String(err)) : (ok || "");
    msgBox.className = "msg" + (ok && !err ? " ok" : "");
    msgBox.hidden = !msgBox.textContent;
  }
  function card(title, lede, aside) {
    const c = mk("section", "card acct");
    const head = mk("div", "card-head");
    head.append(mk("h2", "", title));
    if (aside) { head.append(aside); }
    c.append(head);
    if (lede) { c.append(mk("p", "muted lede", lede)); }
    return c;
  }
  // One way in, or one person: its name and a line about it, the actions on
  // the right of the same line, what it opens under it.
  function section(title, line, state) {
    const sec = mk("div", "acct-sec");
    const head = mk("div", "acct-sec-head");
    const text = mk("div", "a-main");
    const name = mk("strong", "", title);
    if (state) { name.append(" ", mk("span", "pill" + (state.on ? "" : " off"), state.text)); }
    text.append(name);
    if (line) { text.append(mk("span", "muted", line)); }
    const acts = mk("div", "a-acts");
    head.append(text, acts);
    const body = mk("div", "acct-sec-body");
    sec.append(head, body);
    return { sec: sec, acts: acts, body: body };
  }
  function initials(name, user) {
    const words = String(name || user || "?").trim().split(/\s+/).filter(Boolean);
    const two = words.length > 1 ? words[0][0] + words[words.length - 1][0] : (words[0] || "?")[0];
    return two.toUpperCase();
  }

  // -- before the first admin: still on nginx's password ---------------------------
  function drawLegacy(res) {
    const c = card("Set up the new sign-in",
      "You are signed in with the old password. Make an invite for yourself, open it on this device and create a passkey " +
      "(or set a password). From then on the new sign-in is used, and the old password can go.");
    const user = input("text", "off", { value: (res.user || "").toLowerCase().replace(/[^a-z0-9._-]/g, ""), required: true });
    const name = input("text", "name", { placeholder: "Your name, as shown" });
    const form = mk("form", "acct-form");
    form.append(field("Sign-in name", user), field("Name", name));
    const go = mk("button", "btn-primary", "Make my invite");
    go.type = "submit";
    form.append(go);
    const out = mk("div");
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      go.disabled = true;
      api("invite", { user: user.value, name: name.value })
        .then((r) => {
          const a = mk("a", "btn-primary", "Open my invite");
          a.href = r.link;
          out.replaceChildren(mk("p", "", "Ready. Open it here and create your passkey:"), a);
        })
        .catch((err) => note(err))
        .then(() => { go.disabled = false; });
    });
    c.append(form, out);
    return [c];
  }

  // -- your own sign-in ----------------------------------------------------------------
  function drawMe(me) {
    const c = card("How you sign in", null, mk("span", "muted", "Signed in as " + me.name + " (" + me.user + ")"));
    const n = me.passkeys.length;

    // Passkeys
    const pk = section("Passkeys", n ? (n === 1 ? "One device" : n + " devices") + " can sign you in with a fingerprint, face or PIN."
      : "None yet. A passkey is the safest way in: nothing to type, nothing to steal.");
    if (P.supported()) {
      pk.acts.append(button("Add a passkey", n ? "btn btn-small" : "btn-primary btn-small", () => api("passkey-options")
        .then((opts) => P.create(opts))
        .then((cred) => api("passkey-add", { credential: cred, label: P.label() }))
        .then(() => { draw(); note(null, "Passkey added."); })));
    } else {
      pk.acts.append(mk("span", "muted", "Not in this browser"));
    }
    if (n) {
      const list = mk("ul", "acct-list keys");
      me.passkeys.forEach((key) => {
        const li = mk("li");
        const text = mk("div", "a-main");
        text.append(mk("span", "", key.name), mk("span", "muted", "Added " + when(key.added) + " · last used " + when(key.used)));
        const acts = mk("div", "a-acts");
        acts.append(
          button("Rename", "link", () => {
            const label = window.prompt("A name for this passkey", key.name);
            return label === null ? null : api("passkey-rename", { id: key.id, label: label }).then(draw);
          }),
          button("Remove", "link danger", () => {
            if (!window.confirm("Remove the passkey “" + key.name + "”? It also stays on the device until you delete it there.")) { return null; }
            return api("passkey-remove", { id: key.id }).then(draw);
          }));
        li.append(text, acts);
        list.append(li);
      });
      pk.body.append(list);
    }
    c.append(pk.sec);

    // Password
    const pw = section("Password", me.password ? "Your password manager can keep it." : "You sign in with a passkey.",
      me.password ? { on: true, text: "Set" } : { on: false, text: "None" });
    const pwForm = mk("form", "acct-form");
    const user = input("text", "username", { value: me.user, readOnly: true });
    user.hidden = true;                       // for the password manager, which pairs it with the new password
    const cur = input("password", "current-password");
    const nw = input("password", "new-password", { minLength: 10, required: true });
    const nw2 = input("password", "new-password", { minLength: 10, required: true });
    pwForm.append(user);
    if (me.password) { pwForm.append(field("Current password", cur)); }
    pwForm.append(field(me.password ? "New password" : "Password", nw), field("The same again", nw2));
    const pwRow = mk("div", "acct-inline");
    const pwGo = mk("button", "btn-primary", "Save the password");
    pwGo.type = "submit";
    const pwOpen = button(me.password ? "Change" : "Set a password", "btn btn-small", () => {
      pwForm.hidden = false;
      pwOpen.hidden = true;
      (me.password ? cur : nw).focus();
    });
    pwRow.append(pwGo, button("Cancel", "btn quiet", () => { pwForm.reset(); pwForm.hidden = true; pwOpen.hidden = false; }));
    pwForm.append(pwRow);
    pwForm.hidden = true;
    pwForm.addEventListener("submit", (e) => {
      e.preventDefault();
      if (nw.value !== nw2.value) { note("The two passwords are not the same."); return; }
      pwGo.disabled = true;
      api("password", { current: cur.value, password: nw.value })
        .then(() => { draw(); note(null, "Password saved."); })
        .catch((err) => note(err)).then(() => { pwGo.disabled = false; });
    });
    pw.acts.append(pwOpen);
    pw.body.append(pwForm);
    if (me.password && me.passkeys.length) {
      pw.body.append(button("Use passkeys only (remove the password)", "link danger quiet-link", () => {
        if (!window.confirm("Sign in with passkeys only? The password and its authenticator codes go.")) { return null; }
        return api("password-remove").then(draw);
      }));
    }
    c.append(pw.sec);

    // Authenticator
    const ta = section("Authenticator app",
      !me.password ? "Codes go with a password; a passkey needs none."
        : me.totp ? "After the password, a sign-in asks for a six-digit code."
          : "Turn it on, and a sign-in with the password also asks for a code from your phone.",
      me.password ? (me.totp ? { on: true, text: "On" } : { on: false, text: "Off" }) : null);
    if (me.password && me.totp) {
      const row = mk("div", "acct-inline");
      const code = input("text", "one-time-code", { inputMode: "numeric", maxLength: 7, placeholder: "Code from the app" });
      row.append(code, button("Turn off", "btn danger", () => api("totp-remove", { code: code.value })
        .then(() => { draw(); note(null, "Codes turned off."); })));
      row.hidden = true;
      const off = button("Turn off…", "btn btn-small", () => { row.hidden = false; off.hidden = true; code.focus(); });
      ta.acts.append(off);
      ta.body.append(row);
    } else if (me.password) {
      const box = mk("div", "totp-setup");
      const on = button("Turn on", "btn btn-small", () => api("totp-begin").then((t) => { on.hidden = true; totpSetup(box, t); }));
      ta.acts.append(on);
      ta.body.append(box);
    }
    c.append(ta.sec);
    return c;
  }
  function totpSetup(box, t) {
    const qr = mk("div", "qr");
    const doc = new DOMParser().parseFromString(t.svg, "image/svg+xml");
    qr.append(document.importNode(doc.documentElement, true));
    const open = mk("a", "btn", "Open in the authenticator on this device");
    open.href = t.uri;
    const key = mk("code", "secret", t.secret.replace(/(.{4})/g, "$1 ").trim());
    const code = input("text", "one-time-code", { inputMode: "numeric", maxLength: 7, placeholder: "123456" });
    const row = mk("div", "acct-inline");
    row.append(code, button("Confirm", "btn-primary", () => api("totp-confirm", { code: code.value })
      .then(() => { draw(); note(null, "Codes are on. Keep the authenticator: without it, sign in with a passkey."); })));
    const steps = mk("ol", "totp-steps");
    [["Scan the code with your authenticator app, or open it on this device. On an iPhone, the Passwords app can keep it."],
     ["No camera? Type the key instead:"], ["Then type the six digits it shows:"]].forEach(([t2], i) => {
      const li = mk("li", "", t2);
      if (i === 0) { li.append(qr, open); }
      if (i === 1) { li.append(key); }
      if (i === 2) { li.append(row); }
      steps.append(li);
    });
    box.replaceChildren(steps);
    code.focus();
  }

  // -- the other admins ---------------------------------------------------------------------
  function drawAdmins(res) {
    const form = mk("form", "acct-form two invite-form");
    const open = button("Invite an admin", "btn btn-small", () => { form.hidden = false; open.hidden = true; user.focus(); });
    const c = card("Admins", "Everyone here sees the same statistics and support payments, and can invite or remove an admin.", open);
    const list = mk("ul", "acct-list people");
    res.admins.forEach((a) => {
      const li = mk("li");
      const who = mk("div", "a-who");
      const text = mk("div", "a-main");
      const ways = [a.passkeys ? a.passkeys + (a.passkeys === 1 ? " passkey" : " passkeys") : "", a.password ? "password" : "",
                    a.totp ? "authenticator" : ""].filter(Boolean).join(", ");
      const name = mk("strong", "", a.name);
      if (a.me) { name.append(" ", mk("span", "pill off", "You")); }
      text.append(name, mk("span", "muted", a.user + " · " + (ways || "no way in yet") + " · since " + when(a.created)));
      who.append(mk("span", "avatar", initials(a.name, a.user)), text);
      li.append(who);
      if (!a.me) {
        const acts = mk("div", "a-acts");
        acts.append(button("Remove", "link danger", () => {
          if (!window.confirm("Remove " + a.name + " as an admin? They are signed out at once.")) { return null; }
          return api("remove", { user: a.user }).then(draw);
        }));
        li.append(acts);
      }
      list.append(li);
    });
    res.invites.forEach((inv) => {
      const li = mk("li", "pending");
      const who = mk("div", "a-who");
      const text = mk("div", "a-main");
      const name = mk("strong", "", inv.name || inv.user);
      name.append(" ", mk("span", "pill wait", "Invited"));
      text.append(name, mk("span", "muted", inv.user + " · the link works until " + when(inv.until)));
      who.append(mk("span", "avatar", initials(inv.name, inv.user)), text);
      const acts = mk("div", "a-acts");
      acts.append(button("Cancel", "link danger", () => api("invite-cancel", { user: inv.user }).then(draw)));
      li.append(who, acts);
      list.append(li);
    });
    c.append(list);

    const user = input("text", "off", { required: true, placeholder: "e.g. anna", autocapitalize: "none", spellcheck: false });
    const name = input("text", "off", { placeholder: "Anna Andersson" });
    form.append(field("Sign-in name", user), field("Name, as shown", name));
    const row = mk("div", "acct-inline");
    const go = mk("button", "btn-primary", "Make an invite link");
    go.type = "submit";
    row.append(go, button("Cancel", "btn quiet", () => { form.reset(); form.hidden = true; open.hidden = false; }));
    form.append(row);
    form.hidden = true;
    const out = mk("div", "invite-out");
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      go.disabled = true;
      api("invite", { user: user.value, name: name.value })
        .then((r) => {
          const link = input("text", "off", { value: r.link, readOnly: true });
          link.className = "link-box";
          const copy = button("Copy", "btn", () => navigator.clipboard.writeText(r.link).then(() => note(null, "Copied.")));
          const box = mk("div", "acct-inline");
          box.append(link, copy);
          if (navigator.share) {
            box.append(button("Share", "btn", () => navigator.share({ title: "dopeIPTV admin", url: r.link }).catch(() => null)));
          }
          out.replaceChildren(mk("p", "", "Send this link to " + (name.value || user.value) +
            " in a private message. It works once, until " + when(r.until) + "; it is shown only now."), box);
          user.value = ""; name.value = "";
          drawList();
        })
        .catch((err) => note(err))
        .then(() => { go.disabled = false; });
    });
    c.append(form, out);
    return c;
  }

  // -- signing out --------------------------------------------------------------------------
  function drawSessions() {
    const c = mk("section", "card acct-out");
    const text = mk("div", "a-main");
    text.append(mk("h2", "", "Signing out"), mk("span", "muted", "This browser stays signed in for 400 days from your last visit."));
    const acts = mk("div", "a-acts");
    acts.append(
      button("Sign out here", "btn btn-small", () => P.post("/admin/auth/signout").then(() => location.replace("/admin/login"))),
      button("Sign out everywhere", "btn btn-small quiet danger", () => {
        if (!window.confirm("Sign out on all your devices, this one too?")) { return null; }
        return api("signout-all").then(() => location.replace("/admin/login"));
      }));
    c.append(text, acts);
    return c;
  }

  // -- drawing it all ------------------------------------------------------------------------
  let listOnly = null;
  function drawList() { if (listOnly) { listOnly(); } }
  function render(res) {
    const box = $("account");
    msgBox = mk("p", "msg", "");
    msgBox.setAttribute("role", "status");
    msgBox.hidden = true;
    const parts = res.legacy ? drawLegacy(res) : [drawMe(res.me), drawAdmins(res), drawSessions()];
    box.replaceChildren(msgBox, ...parts);
    listOnly = () => fetch("/admin/account", { credentials: "same-origin", cache: "no-store" })
      .then((r) => r.json()).then((r2) => {
        acct = r2;
        if (!r2.legacy) {
          const fresh = drawAdmins(r2);
          const old = box.querySelectorAll(".card.acct")[1];
          if (old) { fresh.querySelector(".invite-out").replaceWith(old.querySelector(".invite-out")); old.replaceWith(fresh); }
        }
      });
  }
  function draw() {
    if (acct && !acct.legacy) { render(acct); return Promise.resolve(); }
    return load();
  }
  function load() {
    $("account").replaceChildren(mk("p", "muted", "Loading…"));
    return fetch("/admin/account", { credentials: "same-origin", cache: "no-store" })
      .then((r) => { if (!r.ok) { throw new Error("The service answered " + r.status + "."); } return r.json(); })
      .then((res) => { acct = res; render(res); })
      .catch((e) => $("account").replaceChildren(mk("p", "error", "Could not load the account: " + e.message)));
  }
  window.AdminAccount = { show: load };
})();
