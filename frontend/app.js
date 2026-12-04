const tg = window.Telegram?.WebApp;
if (tg) {
  tg.ready();
  tg.expand();
}

const state = {
  initData: tg?.initData || "",
  user: null,
  config: null,
  walletAddress: "",
  selectedRole: "seller",
  currentDeal: null,
  timerInterval: null,
};

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  setTimeout(() => el.classList.add("hidden"), 3500);
}

async function api(path, options = {}) {
  const headers = {
    "Content-Type": "application/json",
    "X-Telegram-Init-Data": state.initData,
    ...(options.headers || {}),
  };
  const res = await fetch(path, { ...options, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || "Ошибка запроса");
  }
  return data;
}

const tonConnectUI = new TON_CONNECT_UI.TonConnectUI({
  manifestUrl: `${window.location.origin}/tonconnect-manifest.json`,
  buttonRootId: "ton-connect-btn",
});

tonConnectUI.onStatusChange(async (wallet) => {
  if (wallet?.account?.address) {
    state.walletAddress = wallet.account.address;
    document.getElementById("prof-wallet").textContent =
      state.walletAddress.slice(0, 6) + "..." + state.walletAddress.slice(-6);
    try {
      await api("/api/wallet", {
        method: "POST",
        body: JSON.stringify({ wallet_address: state.walletAddress }),
      });
    } catch (_) {}
  } else {
    state.walletAddress = "";
    document.getElementById("prof-wallet").textContent = "Не подключён";
  }
});

function stringToBase64Comment(text) {
  const encoder = new TextEncoder();
  const textBytes = encoder.encode(text);
  const dataBytes = new Uint8Array(4 + textBytes.length);
  dataBytes.set(textBytes, 4);

  const d1 = 0;
  const d2 = dataBytes.length * 2;
  const cellBody = new Uint8Array(2 + dataBytes.length);
  cellBody[0] = d1;
  cellBody[1] = d2;
  cellBody.set(dataBytes, 2);

  const header = new Uint8Array([
    0xb5, 0xee, 0x9c, 0x72,
    0x01,
    0x01,
    0x01,
    0x01,
    0x00,
    cellBody.length,
    0x00,
  ]);

  const boc = new Uint8Array(header.length + cellBody.length);
  boc.set(header, 0);
  boc.set(cellBody, header.length);
  let binary = "";
  for (let i = 0; i < boc.length; i++) binary += String.fromCharCode(boc[i]);
  return btoa(binary);
}

function nftExplorerLinks(address) {
  const clean = String(address || "").trim();
  if (!clean) return [];
  const encoded = encodeURIComponent(clean);
  return [
    { label: "↗ Tonviewer", url: `https://tonviewer.com/nft/${encoded}` },
    { label: "↗ Getgems", url: `https://getgems.io/nft/${encoded}` },
  ];
}

function renderNFTLinks(containerId, address) {
  const container = document.getElementById(containerId);
  if (!container) return;
  container.replaceChildren();
  if (!address) return;
  const label = document.createElement("span");
  label.className = "nft-address-label";
  label.textContent = `NFT: ${address.slice(0, 9)}…${address.slice(-7)}`;
  container.appendChild(label);
  for (const item of nftExplorerLinks(address)) {
    const link = document.createElement("a");
    link.className = "btn btn-ghost nft-link-btn";
    link.href = item.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = item.label;
    container.appendChild(link);
  }
  const copy = document.createElement("button");
  copy.type = "button";
  copy.className = "btn btn-ghost nft-link-btn";
  copy.textContent = "📋 Адрес NFT";
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(address);
      showToast("Адрес NFT скопирован");
    } catch (_) {
      showToast("Не удалось скопировать — откройте ссылку обозревателя");
    }
  });
  container.appendChild(copy);
}

function recalcPrice() {
  const raw = parseFloat(document.getElementById("price-input").value || "0");
  if (!raw || raw <= 0) {
    document.getElementById("calc-seller").textContent = "0 TON";
    document.getElementById("calc-fee").textContent = "0.2 TON";
    document.getElementById("calc-total").textContent = "0 TON";
    return;
  }
  const pct = parseFloat(state.config?.commission_percent || "5");
  const minFee = parseFloat(state.config?.min_commission_ton || "0.2");
  const gas = parseFloat(state.config?.gas_reserve_ton || "0.15");
  const baseFee = Math.max(Math.ceil(raw * pct * 100) / 10000, minFee);
  const vipDiscount = parseFloat(state.config?.vip_discount_percent || "0");
  const fee = +(baseFee * (100 - vipDiscount) / 100).toFixed(4);
  const total = +(raw + fee + gas).toFixed(4);

  document.getElementById("calc-seller").textContent = `${raw} TON`;
  document.getElementById("calc-fee").textContent = `${fee} TON`;
  document.getElementById("calc-gas").textContent = `${gas} TON`;
  document.getElementById("calc-total").textContent = `${total} TON`;
}

function switchTab(tab) {
  ["create", "list", "wallet", "profile", "deal"].forEach((id) => {
    document.getElementById(`view-${id}`).classList.add("hidden");
  });
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tab);
  });
  document.getElementById(`view-${tab}`).classList.remove("hidden");
  if (tab === "list") loadMyDeals();
  if (tab === "wallet") loadWallet();
}

document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

document.querySelectorAll(".role-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".role-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.selectedRole = btn.dataset.role;
  });
});

document.getElementById("price-input").addEventListener("input", recalcPrice);

document.getElementById("btn-paste-nft").addEventListener("click", async () => {
  try {
    const value = await navigator.clipboard.readText();
    if (!value) return showToast("Буфер обмена пуст");
    document.getElementById("nft-input").value = value.trim();
    showToast("Ссылка или адрес NFT вставлены");
  } catch (_) {
    showToast("Разрешите доступ к буферу обмена или вставьте вручную");
  }
});

document.getElementById("btn-check-nft").addEventListener("click", async () => {
  const addr = document.getElementById("nft-input").value.trim();
  const price = document.getElementById("price-input").value || "1";
  if (!addr) return showToast("Вставьте адрес или ссылку на NFT");
  try {
    const data = await api(`/api/nft/check?address=${encodeURIComponent(addr)}&price_ton=${encodeURIComponent(price)}`);
    const card = document.getElementById("nft-check-card");
    card.classList.remove("hidden");
    document.getElementById("preview-img").src = data.nft.image || "/static/icon.svg";
    document.getElementById("preview-name").textContent = data.nft.nft_name;
    document.getElementById("preview-col").textContent = data.nft.collection_name;
    renderNFTLinks("nft-preview-links", data.nft.nft_address);
    const badge = document.getElementById("preview-badge");
    if (data.nft.verified) {
      badge.className = "badge badge-gold";
      badge.textContent = `Верифицирован • ИИ ${data.ai.risk_score}/100`;
    } else {
      badge.className = "badge badge-danger";
      badge.textContent = `Без верификации • ИИ ${data.ai.risk_score}/100`;
    }
    document.getElementById("preview-ai-text").textContent = data.ai.summary;
  } catch (e) {
    showToast(e.message);
  }
});

document.getElementById("btn-create-deal").addEventListener("click", async () => {
  if (!state.walletAddress) {
    tonConnectUI.openModal();
    return showToast("Сначала подключите TON-кошелёк");
  }
  const nft_address = document.getElementById("nft-input").value.trim();
  const price_ton = parseFloat(document.getElementById("price-input").value || "0");
  const terms_note = document.getElementById("terms-input").value.trim();
  if (!nft_address || price_ton <= 0) {
    return showToast("Укажите NFT и цену в TON");
  }
  try {
    const res = await api("/api/deals", {
      method: "POST",
      body: JSON.stringify({
        creator_role: state.selectedRole,
        creator_wallet: state.walletAddress,
        nft_address,
        price_ton,
        terms_note: terms_note || null,
      }),
    });
    showToast(`Сделка ${res.deal.deal_code} создана!`);
    openDealRoom(res.deal.deal_code);
  } catch (e) {
    showToast(e.message);
  }
});

document.getElementById("btn-open-code").addEventListener("click", () => {
  const code = document.getElementById("open-code-input").value.trim().toUpperCase();
  if (!code) return showToast("Введите код сделки");
  openDealRoom(code);
});

document.getElementById("btn-back-list").addEventListener("click", () => switchTab("list"));

function renderTimer(expiresIso) {
  if (state.timerInterval) clearInterval(state.timerInterval);
  const box = document.getElementById("deal-timer");
  if (!expiresIso) {
    box.classList.add("hidden");
    return;
  }
  const target = new Date(expiresIso).getTime();
  const update = () => {
    const diff = Math.max(0, Math.floor((target - Date.now()) / 1000));
    const m = String(Math.floor(diff / 60)).padStart(2, "0");
    const s = String(diff % 60).padStart(2, "0");
    box.textContent = `Таймер этапа: ${m}:${s}`;
    box.classList.remove("hidden");
    if (diff === 0) clearInterval(state.timerInterval);
  };
  update();
  state.timerInterval = setInterval(update, 1000);
}

async function openDealRoom(dealCode) {
  try {
    const data = await api(`/api/deals/${encodeURIComponent(dealCode)}`);
    const deal = data.deal;
    state.currentDeal = deal;
    switchTab("deal");

    document.getElementById("deal-code-badge").textContent = deal.deal_code;
    document.getElementById("deal-status-badge").textContent = deal.status;
    document.getElementById("deal-img").src = deal.nft_image || "/static/icon.svg";
    document.getElementById("deal-nft-name").textContent = deal.nft_name;
    document.getElementById("deal-col-name").textContent = deal.nft_collection_name || "TON NFT";
    renderNFTLinks("deal-nft-links", deal.nft_address);

    const aiBadge = document.getElementById("deal-ai-badge");
    aiBadge.innerHTML = deal.nft_verified
      ? `<span class="badge badge-gold">Верифицирована • ИИ ${deal.ai_risk_score}/100</span>`
      : `<span class="badge badge-danger">Не верифицирована • ИИ ${deal.ai_risk_score}/100</span>`;
    document.getElementById("deal-ai-summary").textContent = deal.ai_summary || "";

    document.getElementById("deal-price").textContent = `${deal.price_ton} TON`;
    document.getElementById("deal-fee").textContent = `${deal.fee_ton} TON`;
    document.getElementById("deal-total").textContent = `${deal.total_buyer_ton} TON`;

    const s1 = document.getElementById("step-1");
    const s2 = document.getElementById("step-2");
    const s3 = document.getElementById("step-3");
    [s1, s2, s3].forEach((el) => (el.className = "step-pill"));
    if (["nft_deposited", "paid", "completed"].includes(deal.status)) s1.classList.add("done");
    if (["paid", "completed"].includes(deal.status)) s2.classList.add("done");
    if (deal.status === "completed") s3.classList.add("gold");

    if (["created", "awaiting_nft", "nft_deposited"].includes(deal.status)) {
      renderTimer(deal.step_expires_at);
    } else {
      document.getElementById("deal-timer").classList.add("hidden");
    }

    const actionsEl = document.getElementById("deal-actions");
    actionsEl.innerHTML = "";
    const myId = state.user?.id;
    const isSeller = myId && deal.seller_id === myId;
    const isBuyer = myId && deal.buyer_id === myId;

    const shareBtn = document.createElement("button");
    shareBtn.className = "btn btn-ghost";
    shareBtn.textContent = "🔗 Поделиться ссылкой на сделку";
    shareBtn.onclick = () => {
      const link = `https://t.me/${deal.bot_username}?start=deal_${deal.deal_code}`;
      if (tg?.openTelegramLink) {
        tg.openTelegramLink(`https://t.me/share/url?url=${encodeURIComponent(link)}&text=${encodeURIComponent("Безопасная NFT-сделка в SnapDeal: " + deal.deal_code)}`);
      } else {
        navigator.clipboard?.writeText(link);
        showToast("Ссылка скопирована!");
      }
    };
    actionsEl.appendChild(shareBtn);

    if (deal.status === "created" && myId !== deal.creator_id) {
      const joinBtn = document.createElement("button");
      joinBtn.className = "btn btn-cyan";
      joinBtn.textContent = "🤝 Присоединиться к сделке";
      joinBtn.onclick = async () => {
        if (!state.walletAddress) return tonConnectUI.openModal();
        await api(`/api/deals/${deal.deal_code}/join`, {
          method: "POST",
          body: JSON.stringify({ wallet_address: state.walletAddress }),
        });
        openDealRoom(deal.deal_code);
      };
      actionsEl.appendChild(joinBtn);
    }

    if (deal.status === "awaiting_nft" && isSeller) {
      const info = document.createElement("div");
      info.style.cssText = "font-size:12px; color:var(--gold); padding:8px; background:var(--surface-2); border-radius:10px;";
      info.innerHTML = `Отправьте выбранный NFT на сейф-адрес гаранта:<br/><code style="word-break:break-all;">${deal.escrow_wallet}</code>`;
      actionsEl.appendChild(info);
    }

    if (deal.status === "nft_deposited" && isBuyer) {
      const payBtn = document.createElement("button");
      payBtn.className = "btn btn-gold";
      payBtn.textContent = `💳 Оплатить ${deal.total_buyer_ton} TON через TON Connect`;
      payBtn.onclick = async () => {
        if (!state.walletAddress) return tonConnectUI.openModal();
        const nanoAmount = BigInt(Math.round(parseFloat(deal.total_buyer_ton) * 1e9)).toString();
        await tonConnectUI.sendTransaction({
          validUntil: Math.floor(Date.now() / 1000) + 600,
          messages: [
            {
              address: deal.escrow_wallet,
              amount: nanoAmount,
              payload: stringToBase64Comment(deal.deal_code),
            },
          ],
        });
        showToast("Транзакция отправлена! Ожидаем подтверждение сети...");
      };
      actionsEl.appendChild(payBtn);

      const walletPayBtn = document.createElement("button");
      walletPayBtn.className = "btn btn-ghost";
      walletPayBtn.textContent = "💎 Оплатить из внутреннего баланса";
      walletPayBtn.onclick = async () => {
        if (!window.confirm(`Зарезервировать ${deal.total_buyer_ton} TON из доступного баланса?`)) return;
        try {
          await api(`/api/deals/${deal.deal_code}/pay-from-wallet`, { method: "POST" });
          showToast("Средства зарезервированы. Передаём NFT...");
          openDealRoom(deal.deal_code);
        } catch (e) { showToast(e.message); }
      };
      actionsEl.appendChild(walletPayBtn);
    }

    if (["nft_deposited", "awaiting_nft_return"].includes(deal.status) && isSeller) {
      const refundBtn = document.createElement("button");
      refundBtn.className = "btn btn-danger";
      refundBtn.textContent = "↩️ Забрать NFT обратно на кошелёк";
      refundBtn.onclick = async () => {
        await api(`/api/deals/${deal.deal_code}/refund-nft`, { method: "POST" });
        showToast("NFT возвращён на ваш кошелёк");
        openDealRoom(deal.deal_code);
      };
      actionsEl.appendChild(refundBtn);
    }

    if (["created", "awaiting_nft"].includes(deal.status)) {
      const cancelBtn = document.createElement("button");
      cancelBtn.className = "btn btn-danger";
      cancelBtn.textContent = "✖️ Отменить сделку";
      cancelBtn.onclick = async () => {
        await api(`/api/deals/${deal.deal_code}/cancel`, { method: "POST" });
        openDealRoom(deal.deal_code);
      };
      actionsEl.appendChild(cancelBtn);
    }

    if (["nft_deposited", "awaiting_nft_return"].includes(deal.status)) {
      const disputeBtn = document.createElement("button");
      disputeBtn.className = "btn btn-danger";
      disputeBtn.textContent = "⚖️ Открыть спор";
      disputeBtn.onclick = async () => {
        const reason = window.prompt("Опишите проблему (минимум 10 символов):");
        if (!reason || reason.trim().length < 10) return;
        try {
          await api(`/api/deals/${deal.deal_code}/dispute`, {
            method: "POST", body: JSON.stringify({ reason: reason.trim() })
          });
          showToast("Спор открыт. Сделка приостановлена.");
          openDealRoom(deal.deal_code);
        } catch (e) { showToast(e.message); }
      };
      actionsEl.appendChild(disputeBtn);
    }

    const chatBox = document.getElementById("chat-box");
    chatBox.innerHTML = "";
    (data.messages || []).forEach((m) => {
      const div = document.createElement("div");
      div.className = `chat-msg ${m.sender_role === "ai" ? "ai" : ""}`;
      div.textContent = `${m.sender_role === "ai" ? "🤖 ИИ: " : ""}${m.message}`;
      chatBox.appendChild(div);
    });
  } catch (e) {
    showToast(e.message);
  }
}

document.getElementById("btn-ai-send").addEventListener("click", async () => {
  if (!state.currentDeal) return;
  const input = document.getElementById("ai-chat-input");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  try {
    await api(`/api/deals/${state.currentDeal.deal_code}/ai-chat`, {
      method: "POST",
      body: JSON.stringify({ message: text }),
    });
    openDealRoom(state.currentDeal.deal_code);
  } catch (e) {
    showToast(e.message);
  }
});

async function loadMyDeals() {
  const container = document.getElementById("deals-list-container");
  try {
    const data = await api("/api/deals");
    if (!data.deals.length) {
      container.textContent = "У вас пока нет сделок.";
      return;
    }
    container.innerHTML = "";
    data.deals.forEach((d) => {
      const row = document.createElement("div");
      row.className = "nft-preview";
      row.style.cursor = "pointer";
      row.innerHTML = `
        <img src="${d.nft_image || "/static/icon.svg"}" alt="NFT"/>
        <div style="flex:1;">
          <div style="display:flex; justify-content:space-between;">
            <strong style="color:var(--text);">${d.nft_name}</strong>
            <span class="badge badge-gold">${d.price_ton} TON</span>
          </div>
          <div style="font-size:11px; color:var(--muted); margin-top:4px;">${d.deal_code} • ${d.status}</div>
        </div>
      `;
      row.onclick = () => openDealRoom(d.deal_code);
      container.appendChild(row);
    });
  } catch (e) {
    container.textContent = e.message;
  }
}

async function loadWallet() {
  try {
    const data = await api("/api/wallet");
    const w = data.wallet;
    document.getElementById("wallet-available").textContent = `${Number(w.available_ton).toFixed(3)} TON`;
    document.getElementById("wallet-locked").textContent = `${Number(w.locked_ton).toFixed(3)} TON`;
    document.getElementById("wallet-total").textContent = `${Number(w.total_ton).toFixed(3)} TON`;
    document.getElementById("wallet-vip").textContent = String(w.vip_tier || "standard").toUpperCase();
    document.getElementById("wallet-deposit-amount").min = w.minimum_deposit_ton || "10";
    const history = await api("/api/wallet/history");
    const historyEl = document.getElementById("wallet-history");
    historyEl.innerHTML = "";
    if (!history.transactions.length) historyEl.textContent = "Операций пока нет.";
    history.transactions.forEach((tx) => {
      const row = document.createElement("div");
      row.className = "wallet-history-row";
      const title = document.createElement("strong");
      title.textContent = tx.type.replaceAll("_", " ");
      const amount = document.createElement("span");
      const totalDelta = Number(tx.available_delta) + Number(tx.locked_delta);
      amount.textContent = `${totalDelta > 0 ? "+" : ""}${totalDelta.toFixed(3)} TON`;
      const date = document.createElement("small");
      date.textContent = new Date(tx.created_at).toLocaleString("ru-RU");
      row.append(title, amount, date);
      historyEl.appendChild(row);
    });
    const referrals = await api("/api/referrals");
    document.getElementById("referral-link").textContent = referrals.referrals.link;
    document.getElementById("referral-count").textContent = referrals.referrals.count;
    document.getElementById("referral-earned").textContent = `${Number(referrals.referrals.earned_ton).toFixed(3)} TON`;
    await loadAdminPanel();
  } catch (e) { showToast(e.message); }
}

async function loadAdminPanel() {
  const panel = document.getElementById("admin-panel");
  try {
    const data = await api("/api/admin/overview");
    panel.classList.remove("hidden");
    const o = data.overview;
    const overview = document.getElementById("admin-overview");
    overview.innerHTML = "";
    [["Пользователи",o.users],["Открытые споры",o.open_disputes],["Заявки на вывод",o.pending_withdrawals],["Платежи на сверке",o.pending_wallet_payouts],["Баланс пользователей",Number(o.user_available_ton).toFixed(3)+" TON"],["Резерв платформы",Number(o.platform_reserve_ton).toFixed(3)+" TON"]].forEach(([k,v]) => {
      const item = document.createElement("div");
      const label = document.createElement("span"); label.textContent = k;
      const value = document.createElement("strong"); value.textContent = v;
      item.append(label,value); overview.appendChild(item);
    });
    const withdrawals = await api("/api/admin/withdrawals");
    const wEl = document.getElementById("admin-withdrawals"); wEl.innerHTML = "";
    withdrawals.withdrawals.forEach((w) => {
      const row = document.createElement("div"); row.className = "wallet-history-row";
      const info = document.createElement("span");
      info.textContent = `#${w.id} · ${w.username || w.user_id} · ${w.amount_ton} TON · ${w.status} · ${w.destination_wallet}`;
      const paid = document.createElement("button"); paid.className = "btn btn-ghost"; paid.textContent = "✓ Отмечено выплаченным";
      paid.onclick = async () => {
        const tx_hash = window.prompt("Вставьте hash уже отправленной TON-транзакции:");
        if (!tx_hash) return;
        try { await api(`/api/admin/withdrawals/${w.id}/paid`,{method:"POST",body:JSON.stringify({tx_hash})}); showToast("Выплата зафиксирована"); loadWallet(); }
        catch(e){showToast(e.message);}
      };
      const reject = document.createElement("button"); reject.className = "btn btn-danger"; reject.textContent = "Отклонить";
      reject.onclick = async () => {
        try { await api(`/api/admin/withdrawals/${w.id}/reject`,{method:"POST",body:JSON.stringify({note:"Отклонено администратором"})}); showToast("Заявка отклонена"); loadWallet(); }
        catch(e){showToast(e.message);}
      };
      row.append(info,paid,reject); wEl.appendChild(row);
    });
    if (!withdrawals.withdrawals.length) wEl.textContent = "Активных заявок нет.";
    const payouts = await api("/api/admin/payouts");
    const pEl = document.getElementById("admin-payouts"); pEl.innerHTML = "";
    payouts.payouts.forEach((p) => {
      const row = document.createElement("div"); row.className = "wallet-history-row";
      const info = document.createElement("span");
      info.textContent = `${p.deal_code} · ${p.payout_state} · NFT recipient ${p.buyer_wallet} · ${p.payout_error || "нужна сверка"}`;
      const confirm = document.createElement("button"); confirm.className = "btn btn-gold"; confirm.textContent = "Подтвердить передачу NFT";
      confirm.onclick = async () => {
        const tx_hash = window.prompt("После проверки TON Explorer вставьте hash NFT-перевода на указанный кошелёк:");
        if (!tx_hash) return;
        try {
          await api(`/api/admin/payouts/${p.deal_code}/confirm-nft-sent`,{method:"POST",body:JSON.stringify({tx_hash})});
          showToast("Сверка записана; завершаем внутренний расчёт");
          loadWallet();
        } catch(e) { showToast(e.message); }
      };
      row.append(info,confirm); pEl.appendChild(row);
    });
    if (!payouts.payouts.length) pEl.textContent = "Незавершённых выплат нет.";
    const disputes = await api("/api/admin/disputes");
    const dEl = document.getElementById("admin-disputes"); dEl.innerHTML = "";
    disputes.disputes.forEach((d) => {
      const row = document.createElement("div"); row.className = "wallet-history-row";
      const info = document.createElement("span"); info.textContent = `${d.deal_code} · ${d.username || d.opened_by}: ${d.reason}`;
      const resolve = document.createElement("button"); resolve.className = "btn btn-gold"; resolve.textContent = "Закрыть спор";
      resolve.onclick = async () => {
        const resolution = window.prompt("Опишите решение. Перевод активов выполняется отдельно:");
        if (!resolution || resolution.trim().length < 10) return;
        try { await api(`/api/admin/disputes/${d.id}/resolve`,{method:"POST",body:JSON.stringify({resolution})}); showToast("Решение сохранено"); loadWallet(); }
        catch(e){showToast(e.message);}
      };
      row.append(info,resolve); dEl.appendChild(row);
    });
    if (!disputes.disputes.length) dEl.textContent = "Открытых споров нет.";
  } catch (_) { panel.classList.add("hidden"); }
}

document.getElementById("btn-wallet-refresh").addEventListener("click", loadWallet);
document.getElementById("btn-wallet-deposit").addEventListener("click", async () => {
  const amount = Number(document.getElementById("wallet-deposit-amount").value || 0);
  if (amount < 10) return showToast("Минимальное пополнение — 10 TON");
  try {
    const data = await api("/api/wallet/deposit-intent",{method:"POST"});
    const intent = data.intent;
    const box = document.getElementById("wallet-deposit-instructions");
    box.classList.remove("hidden");
    box.textContent = `Сеть: ${intent.network.toUpperCase()} · Отправьте ${amount} TON (минимум ${intent.minimum_ton} TON) на адрес ${intent.address} с комментарием ${intent.memo}. Комиссия сервиса: ${intent.fee_percent}%. Реквизиты действуют до ${new Date(intent.expires_at).toLocaleTimeString("ru-RU")}.`;
    showToast("Реквизиты созданы. Не забудьте комментарий.");
  } catch(e) { showToast(e.message); }
});
document.getElementById("btn-wallet-withdraw").addEventListener("click", async () => {
  const amount_ton = Number(document.getElementById("wallet-withdraw-amount").value || 0);
  const destination_wallet = document.getElementById("wallet-withdraw-address").value.trim();
  try {
    const data = await api("/api/wallet/withdraw",{method:"POST",body:JSON.stringify({amount_ton,destination_wallet})});
    showToast(`Заявка #${data.withdrawal.id} отправлена на проверку`);
    loadWallet();
  } catch(e) { showToast(e.message); }
});
document.getElementById("btn-referral-copy").addEventListener("click", () => {
  const link = document.getElementById("referral-link").textContent;
  if (link.startsWith("https://")) navigator.clipboard?.writeText(link).then(() => showToast("Ссылка скопирована"));
});

async function bootstrap() {
  try {
    const me = await api("/api/me");
    state.user = me.user;
    state.config = me.config;
    const networkPill = document.querySelector(".network-pill");
    if (networkPill) networkPill.innerHTML = `<i></i> TON ${String(me.config.network || "testnet").toUpperCase()}`;
    document.getElementById("prof-user").textContent = me.user.username ? `@${me.user.username}` : me.user.id;
    document.getElementById("prof-count").textContent = me.user.deals_completed || 0;
    document.getElementById("prof-escrow").textContent = me.config.escrow_wallet || "Не настроен";
    recalcPrice();

    const params = new URLSearchParams(window.location.search);
    const dealParam = params.get("deal");
    if (dealParam) {
      openDealRoom(dealParam);
    }
  } catch (e) {
    console.warn("Bootstrap warning:", e.message);
  }
}

bootstrap();
