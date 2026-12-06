(() => {
  const tg = window.Telegram?.WebApp;
  tg?.ready();
  tg?.expand();
  const initData = tg?.initData || "";
  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v ?? "—").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const money = (v) => v == null ? "—" : esc(v) + " TON";
  const loaders = {};
  const busyActions = new Set();

  async function api(path, options = {}) {
    const response = await fetch(path, {
      ...options,
      headers: {
        "Content-Type": "application/json",
        "X-Telegram-Init-Data": initData,
        ...(options.headers || {})
      }
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.detail || "Ошибка запроса");
    return body;
  }

  function toast(message) {
    $("toast").textContent = message;
    $("toast").classList.add("show");
    window.setTimeout(() => $("toast").classList.remove("show"), 3200);
  }

  function rows(target, items, render, empty = "Нет записей") {
    const node = $(target);
    if (!node) return;
    node.innerHTML = items?.length ? items.map(render).join("") :
      '<div class="empty">' + esc(empty) + '</div>';
  }

  function action(label, name, id, tone = "") {
    return '<button type="button" class="action-btn ' + tone +
      '" data-action="' + esc(name) + '" data-id="' + esc(id) + '">' +
      esc(label) + '</button>';
  }

  async function loadOverview() {
    const { overview: o = {} } = await api("/api/admin/overview");
    const fields = [
      ["Пользователи", o.total_users], ["Всего сделок", o.total_deals],
      ["Активные сделки", o.active_deals], ["Завершено", o.completed_deals],
      ["Объём сделок", money(o.gross_volume_ton)], ["Комиссии", money(o.fees_ton)],
      ["Баланс пользователей", money(o.wallet_liability_ton)], ["Открытые споры", o.open_disputes]
    ];
    $("metrics").innerHTML = fields.map(([k, v]) =>
      '<article class="metric"><span>' + esc(k) + '</span><strong>' + esc(v) + '</strong></article>'
    ).join("");
    const queues = [
      ["Депозиты на проверке", o.pending_deposits],
      ["Выводы на проверке", o.pending_withdrawals],
      ["Выплаты на сверке", o.pending_payouts], ["Споры", o.open_disputes]
    ];
    rows("queues", queues, x =>
      '<div class="item"><span>' + esc(x[0]) + '</span><b>' + esc(x[1]) + '</b></div>'
    );
  }

  async function loadUsers() {
    const q = encodeURIComponent($("users-query").value.trim());
    const { users = [] } = await api("/api/admin/users?q=" + q + "&limit=50&offset=0");
    rows("users-results", users, u =>
      '<article class="item"><div><b>' + esc(u.first_name || u.username || u.id) +
      '</b><small>ID ' + esc(u.id) + ' · @' + esc(u.username || "—") +
      '</small><small>' + esc(u.wallet_address || "Кошелёк не привязан") +
      '</small><small>Сделок: ' + esc(u.deals_completed || 0) +
      ' · Регистрация: ' + esc(u.created_at || "—") + '</small></div>' +
      '<span class="status-pill">' + esc(u.vip_tier || "standard") + '</span></article>'
    );
  }

  async function loadDeals() {
    const q = encodeURIComponent($("deals-query").value.trim());
    const { deals = [] } = await api("/api/admin/deals?q=" + q + "&limit=50&offset=0");
    rows("deals-results", deals, d =>
      '<article class="item"><div><b>' + esc(d.deal_code) + ' · ' + esc(d.status) +
      '</b><small>' + esc(d.seller_id || "—") + ' → ' + esc(d.buyer_id || "—") +
      '</small><small>NFT ' + esc(d.nft_address) + '</small><small>Комиссия: ' +
      money(d.fee_ton) + ' · Выплата: ' + esc(d.payout_state || "—") +
      '</small></div><strong>' + money(d.price_ton) + '</strong></article>'
    );
  }

  async function loadFinance() {
    const [dr, w, cp, wp, rf, reconciliation] = await Promise.all([
      api("/api/admin/deposit-reviews"), api("/api/admin/withdrawals"),
      api("/api/admin/chain-payouts"), api("/api/admin/payouts"),
      api("/api/admin/refunds"), api("/api/admin/finance/reconciliation")
    ]);
    const review = reconciliation.reconciliation || {};
    const rec = $("finance-reconciliation");
    if (rec) {
      const pairs = Object.entries(review);
      rec.innerHTML = pairs.length ? pairs.map(([key, value]) =>
        '<div class="item"><span>' + esc(key.replaceAll("_", " ")) +
        '</span><b>' + esc(typeof value === "object" ? JSON.stringify(value) : value) +
        '</b></div>'
      ).join("") : '<div class="empty">Сверка не содержит дополнительных предупреждений</div>';
    }
    rows("deposit-reviews", dr.reviews, x =>
      '<article class="item"><div><b>Депозит #' + esc(x.id) + ' · ' +
      money(x.received_ton) + '</b><small>' + esc(x.reason) + ' · ' +
      esc(x.memo) + '</small><small>Ожидалось: ' + money(x.expected_ton) +
      ' · Получено от: ' + esc(x.sender_wallet || "неизвестно") +
      '</small></div><span class="status-pill">' + esc(x.status) + '</span></article>'
    );
    rows("withdrawals", w.withdrawals, x => {
      let controls = "";
      if (x.status === "pending_review") {
        controls += action("Одобрить", "approve-withdrawal", x.id, "primary");
        controls += action("Отклонить", "reject-withdrawal", x.id, "danger");
      }
      if (["approved", "manual_review"].includes(x.status)) {
        controls += action("Сверить TX", "mark-withdrawal-paid", x.id);
      }
      return '<article class="item"><div><b>Вывод #' + esc(x.id) + ' · ' +
        money(x.amount_ton) + '</b><small>' + esc(x.destination_wallet) +
        '</small><small>Статус: ' + esc(x.status) + ' · Создан: ' +
        esc(x.created_at || "—") + '</small><small>' + esc(x.review_note || "") +
        '</small></div><div class="item-side"><span class="status-pill">' +
        esc(x.status) + '</span><div class="item-actions">' + controls +
        '</div></div></article>';
    });
    rows("chain-payouts", cp.payouts, x => {
      const canReconcile = ["sending", "nft_sent", "seller_paid", "fee_paid", "manual_review"].includes(x.payout_state);
      const controls = canReconcile ? action("Сверить все receipts", "reconcile-chain-payout", x.deal_code) : "";
      return '<article class="item"><div><b>' + esc(x.deal_code) + ' · ' +
        esc(x.payout_state) + '</b><small>' + esc(x.payout_error || "") +
        '</small><small>NFT send ' + esc(x.nft_payout_tx || "—") +
        ' · seller send ' + esc(x.ton_payout_tx || "—") +
        ' · fee send ' + esc(x.fee_payout_tx || "—") +
        '</small><small>NFT receipt ' + esc(x.nft_payout_receipt_tx || "—") +
        ' · seller receipt ' + esc(x.ton_payout_receipt_tx || "—") +
        ' · fee receipt ' + esc(x.fee_payout_receipt_tx || "—") +
        '</small></div><div class="item-side"><strong>' + money(x.price_ton) +
        '</strong><div class="item-actions">' + controls + '</div></div></article>';
    });
    rows("wallet-payouts", wp.payouts, x => {
      const canReconcile = ["nft_sending", "manual_review"].includes(x.payout_state);
      const controls = canReconcile ? action("Проверить NFT receipt", "confirm-wallet-payout", x.deal_code) : "";
      return '<article class="item"><div><b>' + esc(x.deal_code) + ' · ' +
        esc(x.payout_state) + '</b><small>' + esc(x.nft_address) +
        '</small><small>Продавец: ' + esc(x.seller_id || "—") +
        ' · Покупатель: ' + esc(x.buyer_id || "—") +
        '</small></div><div class="item-side"><strong>' + money(x.price_ton) +
        '</strong><div class="item-actions">' + controls + '</div></div></article>';
    });
    rows("refunds", rf.refunds, x => {
      const controls = x.status === "refund_review"
        ? action("Проверить возврат NFT", "reconcile-refund", x.deal_code) : "";
      return '<article class="item"><div><b>' + esc(x.deal_code) + ' · ' +
        esc(x.status) + '</b><small>' + esc(x.payout_error || "") +
        '</small><small>TX отправки: ' + esc(x.refund_tx || "—") +
        ' · receipt: ' + esc(x.refund_receipt_tx || "—") +
        '</small></div><div class="item-side"><div class="item-actions">' + controls +
        '</div></div></article>';
    });
  }

  async function loadDisputes() {
    const { disputes = [] } = await api("/api/admin/disputes");
    rows("disputes", disputes, x => {
      const controls = x.status === "open"
        ? action("История сообщений", "dispute-messages", x.id) +
          action("Продолжить сделку", "resolve-dispute", x.id, "primary") +
          action("Вернуть NFT продавцу", "return-dispute", x.id, "danger")
        : action("История сообщений", "dispute-messages", x.id);
      return '<article class="item"><div><b>' + esc(x.deal_code) + ' · ' +
        esc(x.status) + '</b><small>' + esc(x.reason) +
        '</small><small>Открыл: ' + esc(x.opened_by) +
        ' · ' + esc(x.created_at || "—") + '</small><small>Решение: ' +
        esc(x.resolution || "не принято") +
        '</small></div><div class="item-side"><span class="status-pill">' +
        esc(x.status) + '</span><div class="item-actions">' + controls +
        '</div></div></article>';
    });
  }

  async function loadAudit() {
    const { events = [] } = await api("/api/admin/audit?limit=150");
    rows("audit", events, x =>
      '<article class="item"><div><b>' + esc(x.action) + ' · ' +
      esc(x.target_type || "") + ' ' + esc(x.target_id || "") +
      '</b><small>Администратор ' + esc(x.admin_user_id) +
      ' · ' + esc(x.created_at) + '</small><small>' +
      esc(x.reason || "") + '</small></div></article>'
    );
  }

  async function loadSystem() {
    const health = await api("/health");
    const checks = [
      ["HTTP API", health.status === "ok" ? "Работает" : "Проблема"],
      ["Сеть TON", health.network || "не определена"],
      ["Публичный адрес эскроу", health.escrow_wallet || "не задан"]
    ];
    rows("system-health", checks, x =>
      '<div class="item"><span>' + esc(x[0]) + '</span><b>' + esc(x[1]) + '</b></div>'
    );
    $("system-note").textContent =
      "Этот статус подтверждает доступность API, но не гарантирует работу Telegram polling, базы данных или подписывающего worker.";
  }

  loaders.overview = loadOverview;
  loaders.users = loadUsers;
  loaders.deals = loadDeals;
  loaders.finance = loadFinance;
  loaders.disputes = loadDisputes;
  loaders.audit = loadAudit;
  loaders.system = loadSystem;

  async function openView(view) {
    document.querySelectorAll(".view").forEach(el =>
      el.classList.toggle("hidden", el.id !== "view-" + view)
    );
    document.querySelectorAll("#nav button").forEach(el =>
      el.classList.toggle("active", el.dataset.view === view)
    );
    try { await loaders[view](); }
    catch (error) { toast(error.message); }
  }

  async function runAction(button, key, path, payload, success, refreshView) {
    if (busyActions.has(key)) return;
    if (!window.confirm("Подтвердите действие. Оно будет записано в журнал операций.")) return;
    busyActions.add(key);
    button.disabled = true;
    try {
      const result = await api(path, { method: "POST", body: payload ? JSON.stringify(payload) : "{}" });
      toast(result.status === "awaiting_second_approval"
        ? "Первое подтверждение записано. Требуется второй администратор."
        : success);
      await loaders[refreshView]();
    } catch (error) {
      toast(error.message);
      button.disabled = false;
    } finally {
      busyActions.delete(key);
    }
  }

  document.body.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-action]");
    if (!button) return;
    const id = button.dataset.id;
    const actionName = button.dataset.action;
    if (actionName === "approve-withdrawal" || actionName === "reject-withdrawal") {
      const note = window.prompt("Укажите обязательное основание решения:");
      if (!note || note.trim().length < 3) return toast("Нужно указать основание");
      const approve = actionName === "approve-withdrawal";
      await runAction(button, actionName + id,
        "/api/admin/withdrawals/" + encodeURIComponent(id) + (approve ? "/approve" : "/reject"),
        { note: note.trim() }, approve ? "Заявка одобрена" : "Заявка отклонена", "finance");
    } else if (actionName === "mark-withdrawal-paid") {
      const tx = window.prompt("Вставьте подтверждённый hash транзакции TON:");
      if (!tx || tx.trim().length < 16) return toast("Hash транзакции должен содержать не менее 16 символов");
      await runAction(button, actionName + id,
        "/api/admin/withdrawals/" + encodeURIComponent(id) + "/paid",
        { tx_hash: tx.trim() }, "TX передан на сверку", "finance");
    } else if (actionName === "confirm-wallet-payout") {
      await runAction(button, actionName + id,
        "/api/admin/payouts/" + encodeURIComponent(id) + "/confirm-nft-sent",
        null, "NFT receipt подтверждён в сети", "finance");
    } else if (actionName === "reconcile-chain-payout") {
      await runAction(button, actionName + id,
        "/api/admin/chain-payouts/" + encodeURIComponent(id) + "/reconcile",
        null, "Все выплаты подтверждены on-chain", "finance");
    } else if (actionName === "reconcile-refund") {
      await runAction(button, actionName + id,
        "/api/admin/refunds/" + encodeURIComponent(id) + "/reconcile",
        null, "Возврат NFT подтверждён on-chain", "finance");
    } else if (actionName === "dispute-messages") {
      try {
        const { messages = [] } = await api("/api/admin/disputes/" + encodeURIComponent(id) + "/messages");
        const text = messages.map(m =>
          (m.created_at || "") + " · " + (m.username || m.sender_id || "участник") + ": " + (m.body || "")
        ).join("\n\n");
        window.alert(text || "Сообщений пока нет");
      } catch (error) { toast(error.message); }
    } else if (actionName === "resolve-dispute" || actionName === "return-dispute") {
      const resolution = window.prompt("Опишите решение и основание (не менее 10 символов):");
      if (!resolution || resolution.trim().length < 10) return toast("Нужно подробное основание решения");
      const decision = actionName === "resolve-dispute" ? "continue" : "return_to_seller";
      await runAction(button, actionName + id,
        "/api/admin/disputes/" + encodeURIComponent(id) + "/resolve",
        { decision, resolution: resolution.trim() },
        "Решение по спору сохранено", "disputes");
    }
  });

  document.querySelectorAll("#nav button").forEach(button =>
    button.addEventListener("click", () => openView(button.dataset.view))
  );
  $("refresh-overview").addEventListener("click", () => openView("overview"));
  $("users-search").addEventListener("click", loadUsers);
  $("deals-search").addEventListener("click", loadDeals);
  $("users-query").addEventListener("keydown", event => { if (event.key === "Enter") loadUsers(); });
  $("deals-query").addEventListener("keydown", event => { if (event.key === "Enter") loadDeals(); });

  (async () => {
    if (!initData) {
      $("access-error").classList.remove("hidden");
      $("admin-status").textContent = "Нет Telegram-сессии";
      return;
    }
    try {
      const session = await api("/api/admin/session");
      const permissions = new Set(session.permissions || []);
      const can = (permission) => session.is_superadmin || permissions.has(permission);
      const required = {
        overview: "finance", users: "read", deals: "read",
        finance: "finance", disputes: "disputes", audit: "finance", system: "read"
      };
      let firstView = "";
      document.querySelectorAll("#nav button").forEach((button) => {
        const allowed = can(required[button.dataset.view] || "read");
        button.classList.toggle("hidden", !allowed);
        if (allowed && !firstView) firstView = button.dataset.view;
      });
      if (!firstView) throw new Error("У вашей роли нет доступных разделов");
      $("admin-app").classList.remove("hidden");
      $("admin-status").textContent = session.is_superadmin
        ? "Суперадминистратор"
        : "Доступ подтверждён · " + (session.permissions || []).join(", ");
      await openView(firstView);
    } catch (error) {
      $("access-error").classList.remove("hidden");
      $("admin-status").textContent = "Доступ запрещён";
      toast(error.message);
    }
  })();
})();
