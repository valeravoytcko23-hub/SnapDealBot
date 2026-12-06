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
  chatPollInterval: null,
  activeTab: "create",
  returnTab: "list",
  dealRequestId: 0,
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

let walletProofChallengeReady = false;
let walletProofChallengePromise = null;

async function prepareWalletProof() {
  if (walletProofChallengePromise) return walletProofChallengePromise;
  walletProofChallengePromise = (async () => {
    try {
      tonConnectUI.setConnectRequestParameters({ state: "loading" });
      const result = await api("/api/wallet/proof/challenge", { method: "POST", body: "{}" });
      await tonConnectUI.setConnectRequestParameters({
        state: "ready",
        value: { tonProof: result.proof.payload },
      });
      walletProofChallengeReady = true;
    } catch (error) {
      console.error("Unable to prepare TON wallet proof", error);
      walletProofChallengeReady = false;
      await tonConnectUI.setConnectRequestParameters(null);
      showToast("Не удалось подготовить подтверждение TON-кошелька");
    }
  })();
  try {
    await walletProofChallengePromise;
  } finally {
    walletProofChallengePromise = null;
  }
}

prepareWalletProof();

tonConnectUI.onStatusChange(async (wallet) => {
  if (wallet?.account?.address) {
    walletProofChallengeReady = false;
    const proofItem = wallet.connectItems?.tonProof;
    const proof = proofItem && "proof" in proofItem ? proofItem.proof : null;
    if (!proof) {
      state.walletAddress = "";
      showToast("Кошелёк не предоставил TON Proof. Переподключите его.");
      await tonConnectUI.disconnect();
      await prepareWalletProof();
      return;
    }
    try {
      const result = await api("/api/wallet/proof/verify", {
        method: "POST",
        body: JSON.stringify({
          wallet_address: wallet.account.address,
          network: wallet.account.chain,
          payload: proof.payload,
          timestamp: proof.timestamp,
          domain: proof.domain,
          signature: proof.signature,
        }),
      });
      if (!result.verified) throw new Error("TON wallet ownership was not verified");
      state.walletAddress = wallet.account.address;
      document.getElementById("prof-wallet").textContent =
        state.walletAddress.slice(0, 6) + "..." + state.walletAddress.slice(-6);
      showToast("TON-кошелёк подтверждён");
    } catch (error) {
      state.walletAddress = "";
      document.getElementById("prof-wallet").textContent = "Не подтверждён";
      showToast(error.message || "Не удалось подтвердить TON-кошелёк");
      await tonConnectUI.disconnect();
      await prepareWalletProof();
    }
  } else {
    state.walletAddress = "";
    document.getElementById("prof-wallet").textContent = "Не подключён";
    if (!walletProofChallengeReady) await prepareWalletProof();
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
  document.body.classList.toggle("deal-room-open", tab === "deal");
  if (tab !== "deal") state.activeTab = tab;
  if (tab === "list") loadMyDeals();
  if (tab === "wallet") loadWallet();
}

function closeDealRoom() {
  if (state.timerInterval) clearInterval(state.timerInterval);
  if (state.chatPollInterval) clearInterval(state.chatPollInterval);
  state.timerInterval = null;
  state.chatPollInterval = null;
  state.currentDeal = null;
  switchTab(state.returnTab || "list");
}

function safeImageUrl(value) {
  if (!value) return "/static/icon.svg";
  try {
    const url = new URL(String(value), window.location.origin);
    return ["https:", "http:"].includes(url.protocol) ? url.href : "/static/icon.svg";
  } catch (_) {
    return "/static/icon.svg";
  }
}

function tonToNano(value) {
  const match = /^(\d+)(?:\.(\d{1,9}))?$/.exec(String(value ?? "").trim());
  if (!match) throw new Error("Некорректная сумма TON");
  const whole = BigInt(match[1]);
  const fraction = BigInt((match[2] || "").padEnd(9, "0"));
  return (whole * 1000000000n + fraction).toString();
}

function dealStatusLabel(status, payoutState) {
  if (status === "paid" && payoutState === "manual_review") return "Выплата на сверке";
  if (status === "paid" && ["sending", "nft_sent", "seller_paid", "fee_paid"].includes(payoutState)) return "Исполнение сделки";
  return ({
    created: "Ожидает участника",
    awaiting_nft: "Ожидает NFT",
    nft_deposited: "NFT в эскроу",
    paid: "Оплата подтверждена",
    completed: "Завершена",
    refund_requested: "Возврат в очереди",
    refund_processing: "Возврат выполняется",
    refund_review: "Ручная проверка возврата",
    disputed: "Открыт спор",
    awaiting_nft_return: "Ожидает возврата NFT",
    refunded: "NFT возвращён",
    cancelled: "Отменена",
  })[status] || "Статус уточняется";
}

function renderDealGuide(deal, myId) {
  const root = document.getElementById("deal-guide");
  const title = document.getElementById("deal-guide-title");
  const intro = document.getElementById("deal-guide-intro");
  const list = document.getElementById("deal-guide-steps");
  const note = document.getElementById("deal-guide-note");
  list.replaceChildren();
  const isSeller = Number(deal.seller_id) === Number(myId);
  const isBuyer = Number(deal.buyer_id) === Number(myId);
  const role = isSeller ? "продавец" : isBuyer ? "покупатель" : "наблюдатель";
  const guides = {
    created: {
      title: "Ожидаем второго участника",
      intro: `Ваша роль: ${role}. Отправьте ссылку на эту P2P-сделку контрагенту.`,
      steps: ["Скопируйте или отправьте ссылку на сделку.", "Второй участник открывает её в Telegram и подключает свой TON-кошелёк.", "После присоединения продавец сможет передать NFT в эскроу."],
      note: "Не отправляйте NFT или TON напрямую другому пользователю. Все действия выполняются только в комнате сделки."
    },
    awaiting_nft: {
      title: isSeller ? "Действие продавца: передайте NFT в эскроу" : "Ожидаем депозит NFT от продавца",
      intro: isSeller ? "Проверьте название и адрес NFT, затем отправьте именно этот NFT на адрес эскроу ниже." : "Пока NFT не поступил и не подтверждён сетью, не отправляйте оплату.",
      steps: isSeller ? ["Сверьте NFT и адрес эскроу в блоке действий сделки.", "Откройте свой кошелёк и отправьте выбранный NFT на адрес эскроу.", "Дождитесь, пока статус изменится на «NFT в эскроу». Не закрывайте сделку до подтверждения."] : ["Дождитесь депозита от продавца.", "Проверьте, что NFT и коллекция соответствуют договорённости.", "Платёжная кнопка появится после подтверждения NFT."],
      note: "Отправляйте NFT только на адрес эскроу, показанный в этой комнате. Проверяйте адрес целиком перед подтверждением транзакции."
    },
    nft_deposited: {
      title: isBuyer ? "Действие покупателя: оплатите сделку" : "NFT принят эскроу",
      intro: isBuyer ? "NFT поступил на эскроу. Сверьте предмет, продавца, условия и итоговую сумму перед оплатой." : "NFT находится на эскроу. Не переводите его покупателю самостоятельно — дождитесь оплаты и завершения сделки.",
      steps: isBuyer ? ["Проверьте NFT по ссылкам на обозреватели и прочитайте условия.", "Сверьте итоговую сумму: цена + комиссия + резерв сети.", "Нажмите «Оплатить» и подтвердите транзакцию в TON Connect либо используйте внутренний баланс, если он доступен.", "Дождитесь подтверждения оплаты и завершения передачи NFT."] : ["Проверьте, что в карточке отображается правильный NFT.", "Дождитесь оплаты покупателем внутри SnapDeal.", "После оплаты система выполнит передачу NFT и расчёт. Не отправляйте NFT вручную."],
      note: "Никому не сообщайте seed-фразу. Не подтверждайте транзакции, которые не открывали сами из комнаты сделки."
    },
    paid: {
      title: deal.payout_state === "manual_review" ? "Выплата требует ручной сверки" : "Оплата получена — идёт исполнение сделки",
      intro: deal.payout_state === "manual_review" ? "Оплата подтверждена, но один из этапов передачи требует проверки оператором." : "Платёж зафиксирован. Передача NFT и расчёт могут выполняться отдельными подтверждаемыми операциями.",
      steps: deal.payout_state === "manual_review" ? ["Не отправляйте повторную оплату и не создавайте новую сделку.", "Не просите контрагента переводить активы напрямую.", "Сохраните код сделки и дождитесь сверки транзакций оператором."] : ["Не отправляйте повторную оплату и не создавайте дубликат сделки.", "Следите за обновлением статуса в комнате.", "Если статус долго не меняется, обратитесь в поддержку и укажите код сделки."],
      note: "При неопределённом результате блокчейн-перевода сделка может потребовать ручной сверки. Не пытайтесь инициировать повторный перевод самостоятельно."
    },
    completed: {
      title: "Сделка успешно завершена",
      intro: "Сделка закрыта. Проверьте NFT или TON в подключённом кошельке и сохраните код сделки.",
      steps: ["Откройте историю своего кошелька.", "При необходимости проверьте транзакции в Tonviewer.", "Сохраните код сделки для обращения в поддержку."],
      note: "ИИ-проверка носит информационный характер и не является гарантией подлинности NFT."
    },
    refund_processing: {
      title: "Возврат NFT выполняется",
      intro: "Запрос возврата уже принят. Повторно нажимать возврат или отправлять транзакции не нужно.",
      steps: ["Дождитесь обновления статуса.", "Проверьте входящую транзакцию NFT в кошельке после подтверждения.", "Если статус не обновился, обратитесь в поддержку с кодом сделки."],
      note: "Не повторяйте перевод: при задержке подтверждения операция может уже находиться в блокчейне."
    },
    refund_review: {
      title: "Возврат отправлен на ручную сверку",
      intro: "Система не смогла безопасно подтвердить результат перевода. Это не означает, что NFT точно не отправлен.",
      steps: ["Не запускайте повторный возврат.", "Сохраните код сделки.", "Дождитесь проверки транзакции оператором."],
      note: "Повторная отправка до сверки может привести к ошибочной или дублирующей операции."
    },
    awaiting_nft_return: {
      title: "Ожидается возврат NFT",
      intro: "Возврат предусмотрен текущим этапом сделки. Следите за статусом и не отправляйте NFT повторно.",
      steps: ["Ожидайте подтверждения возврата.", "Проверяйте кошелёк продавца и статус сделки.", "Если возникла проблема, откройте спор или обратитесь в поддержку."],
      note: "Не переводите NFT вручную по просьбе контрагента."
    },
    refunded: {
      title: "NFT возвращён продавцу",
      intro: "Возврат отмечен как завершённый.",
      steps: ["Проверьте NFT в кошельке продавца.", "Сохраните хеш транзакции и код сделки."],
      note: "Если актив не отображается, проверьте транзакцию в обозревателе сети."
    },
    cancelled: {
      title: "Сделка отменена",
      intro: "Новые действия по этой сделке недоступны.",
      steps: ["Не отправляйте активы на адрес эскроу по отменённой сделке.", "Если NFT уже был отправлен до отмены, обратитесь в поддержку."],
      note: "Всегда сверяйте текущий статус в комнате сделки."
    }
  };
  const guide = guides[deal.status] || {
    title: dealStatusLabel(deal.status),
    intro: "Текущий статус сделки требует проверки.",
    steps: ["Не отправляйте повторные платежи или NFT.", "Сохраните код сделки.", "Обратитесь в поддержку, если статус не обновляется."],
    note: "Проверяйте операции только по данным блокчейна и статусу в SnapDeal."
  };
  title.textContent = guide.title;
  intro.textContent = guide.intro;
  guide.steps.forEach((step, index) => {
    const item = document.createElement("li");
    const number = document.createElement("span");
    number.className = "guide-step-number";
    number.textContent = String(index + 1);
    const copy = document.createElement("span");
    copy.textContent = step;
    item.append(number, copy);
    list.appendChild(item);
  });
  note.textContent = guide.note;
  root.dataset.role = role;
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

document.getElementById("btn-back-list").addEventListener("click", closeDealRoom);
document.getElementById("btn-refresh-deal").addEventListener("click", async () => {
  if (!state.currentDeal) return;
  const button = document.getElementById("btn-refresh-deal");
  button.disabled = true;
  try {
    const refreshed = await openDealRoom(state.currentDeal.deal_code);
    if (refreshed) showToast("Статус сделки обновлён");
  } finally {
    button.disabled = false;
  }
});

function renderDealMessages(messages) {
  const box = document.getElementById("chat-box");
  box.replaceChildren();
  const participantMessages = (messages || []).filter((message) =>
    ["seller", "buyer", "participant"].includes(message.sender_role)
  );
  if (!participantMessages.length) {
    const empty = document.createElement("div");
    empty.className = "chat-empty";
    empty.textContent = "Пока нет сообщений. Напишите контрагенту, чтобы согласовать детали.";
    box.appendChild(empty);
    return;
  }
  participantMessages.forEach((message) => {
    const item = document.createElement("div");
    item.className = `chat-msg deal-chat-msg ${message.sender_role === "seller" ? "seller" : "buyer"}`;
    const meta = document.createElement("small");
    meta.textContent = message.sender_role === "seller" ? "Продавец" : message.sender_role === "buyer" ? "Покупатель" : "Участник";
    const body = document.createElement("span");
    body.textContent = message.message;
    item.append(meta, body);
    box.appendChild(item);
  });
  box.scrollTop = box.scrollHeight;
}

function renderAIChatMessages(messages) {
  const box = document.getElementById("ai-chat-box");
  box.replaceChildren();
  (messages || []).filter((message) => ["ai", "seller_ai", "buyer_ai", "participant_ai"].includes(message.sender_role)).forEach((message) => {
    const item = document.createElement("div");
    item.className = `chat-msg ${message.sender_role === "ai" ? "ai" : ""}`;
    item.textContent = message.sender_role === "ai" ? `🤖 ИИ: ${message.message}` : `Вы: ${message.message}`;
    box.appendChild(item);
  });
  box.scrollTop = box.scrollHeight;
}

async function refreshDealMessages(dealCode) {
  if (!state.currentDeal || state.currentDeal.deal_code !== dealCode) return;
  try {
    const data = await api(`/api/deals/${encodeURIComponent(dealCode)}`);
    if (!state.currentDeal || state.currentDeal.deal_code !== dealCode) return;
    const disputePanel = document.getElementById("dispute-room");
    disputePanel.classList.toggle("hidden", deal.status !== "disputed");
    if (deal.status === "disputed") {
      const disputeList = document.getElementById("dispute-message-list");
      const disputeCompose = document.getElementById("dispute-message-compose");
      const disputeInput = document.getElementById("dispute-message-input");
      const disputeSend = document.getElementById("btn-dispute-message-send");
      disputeList.replaceChildren();
      try {
        const disputeData = await api(`/api/deals/${deal.deal_code}/dispute/messages`);
        (disputeData.messages || []).forEach((item) => {
          const line = document.createElement("div");
          line.className = "chat-message";
          const author = document.createElement("strong");
          author.textContent = Number(item.sender_id) === Number(state.user?.id) ? "Вы" : (item.username || "Участник");
          const body = document.createElement("p");
          body.textContent = item.body;
          const time = document.createElement("small");
          time.textContent = new Date(item.created_at).toLocaleString();
          line.append(author, body, time);
          disputeList.appendChild(line);
        });
      } catch (error) {
        const note = document.createElement("p");
        note.textContent = error.message || "Не удалось загрузить обсуждение спора.";
        disputeList.appendChild(note);
      }
      disputeCompose.classList.toggle("hidden", !isParticipant);
      disputeSend.onclick = async () => {
        const message = disputeInput.value.trim();
        if (!message) return;
        disputeSend.disabled = true;
        try {
          await api(`/api/deals/${deal.deal_code}/dispute/messages`, {
            method: "POST", body: JSON.stringify({ message })
          });
          disputeInput.value = "";
          await openDealRoom(deal.deal_code);
        } catch (error) {
          showToast(error.message);
        } finally {
          disputeSend.disabled = false;
        }
      };
    }

    renderDealMessages(data.messages || []);
    renderAIChatMessages(data.messages || []);
  } catch (_) {
    // A transient poll failure should not interrupt the deal room.
  }
}

function renderTimer(expiresIso) {
  if (state.timerInterval) clearInterval(state.timerInterval);
  const box = document.getElementById("deal-timer");
  if (!expiresIso) {
    box.classList.add("hidden");
    return;
  }
  const target = new Date(expiresIso).getTime();
  if (!Number.isFinite(target)) {
    box.classList.add("hidden");
    return;
  }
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
  const requestId = ++state.dealRequestId;
  if (state.timerInterval) clearInterval(state.timerInterval);
  if (state.chatPollInterval) clearInterval(state.chatPollInterval);
  state.timerInterval = null;
  state.chatPollInterval = null;
  try {
    const data = await api(`/api/deals/${encodeURIComponent(dealCode)}`);
    if (requestId !== state.dealRequestId) return;
    const deal = data.deal;
    if (state.activeTab !== "deal") state.returnTab = state.activeTab || "list";
    state.currentDeal = deal;
    switchTab("deal");

    document.getElementById("deal-code-badge").textContent = deal.deal_code;
    document.getElementById("deal-status-badge").textContent = dealStatusLabel(deal.status, deal.payout_state);
    document.getElementById("deal-img").src = safeImageUrl(deal.nft_image);
    document.getElementById("deal-room-title").textContent = `P2P-сделка ${deal.deal_code}`;
    document.getElementById("deal-terms").textContent = deal.terms_note || "Дополнительные условия не указаны. Ориентируйтесь на цену и подтверждённые действия в комнате сделки.";
    const sellerLabel = deal.seller_wallet ? `${String(deal.seller_wallet).slice(0, 7)}…${String(deal.seller_wallet).slice(-5)}` : "Ожидает продавца";
    const buyerLabel = deal.buyer_wallet ? `${String(deal.buyer_wallet).slice(0, 7)}…${String(deal.buyer_wallet).slice(-5)}` : "Ожидает покупателя";
    document.getElementById("deal-seller-wallet").textContent = sellerLabel;
    document.getElementById("deal-buyer-wallet").textContent = buyerLabel;
    document.getElementById("deal-seller-wallet").title = deal.seller_wallet || "";
    document.getElementById("deal-buyer-wallet").title = deal.buyer_wallet || "";
    renderDealGuide(deal, state.user?.id);
    const isParticipant = [deal.creator_id, deal.seller_id, deal.buyer_id]
      .some((participantId) => participantId != null && Number(participantId) === Number(state.user?.id));
    document.getElementById("deal-chat-compose").classList.toggle("hidden", !isParticipant);
    document.getElementById("ai-chat-compose").classList.toggle("hidden", !isParticipant);
    document.getElementById("deal-chat-access-note").classList.toggle("hidden", isParticipant);
    document.getElementById("deal-nft-name").textContent = deal.nft_name;
    document.getElementById("deal-col-name").textContent = deal.nft_collection_name || "TON NFT";
    renderNFTLinks("deal-nft-links", deal.nft_address);

    const aiBadge = document.getElementById("deal-ai-badge");
    aiBadge.replaceChildren();
    const aiLabel = document.createElement("span");
    aiLabel.className = deal.nft_verified ? "badge badge-gold" : "badge badge-danger";
    aiLabel.textContent = `${deal.nft_verified ? "Проверка пройдена" : "Нет подтверждения"} • ИИ ${Number(deal.ai_risk_score ?? 0)}/100`;
    aiBadge.appendChild(aiLabel);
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
        try {
          await api(`/api/deals/${deal.deal_code}/join`, {
            method: "POST",
            body: JSON.stringify({ wallet_address: state.walletAddress }),
          });
          await openDealRoom(deal.deal_code);
        } catch (error) {
          showToast(error.message);
        }
      };
      actionsEl.appendChild(joinBtn);
    }

    if (deal.status === "awaiting_nft" && isSeller) {
      const info = document.createElement("div");
      info.style.cssText = "font-size:12px; color:var(--gold); padding:8px; background:var(--surface-2); border-radius:10px;";
      const label = document.createElement("div");
      label.textContent = "Отправьте выбранный NFT на адрес эскроу:";
      const address = document.createElement("code");
      address.className = "escrow-address";
      address.textContent = deal.escrow_wallet || "Адрес эскроу не получен";
      const copyAddress = document.createElement("button");
      copyAddress.type = "button";
      copyAddress.className = "btn btn-ghost";
      copyAddress.textContent = "Скопировать адрес эскроу";
      copyAddress.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(deal.escrow_wallet);
          showToast("Адрес эскроу скопирован");
        } catch (_) {
          showToast("Не удалось скопировать адрес");
        }
      });
      info.append(label, address, copyAddress);
      actionsEl.appendChild(info);
    }

    if (deal.status === "nft_deposited" && isBuyer) {
      const payBtn = document.createElement("button");
      payBtn.className = "btn btn-gold";
      payBtn.textContent = `💳 Оплатить ${deal.total_buyer_ton} TON через TON Connect`;
      payBtn.onclick = async () => {
        if (!state.walletAddress) return tonConnectUI.openModal();
        let nanoAmount;
        try { nanoAmount = tonToNano(deal.total_buyer_ton); }
        catch (error) { return showToast(error.message); }
        payBtn.disabled = true;
        try {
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
          showToast("Запрос отправлен в кошелёк. Ожидаем подтверждение сети...");
        } catch (error) {
          showToast(error?.message || "Кошелёк не подтвердил транзакцию");
        } finally {
          payBtn.disabled = false;
        }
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
        if (!window.confirm("Запросить возврат NFT? Не отправляйте повторную транзакцию, пока операция выполняется.")) return;
        refundBtn.disabled = true;
        try {
          await api(`/api/deals/${deal.deal_code}/refund-nft`, { method: "POST" });
          showToast("Запрос возврата принят. Проверяем результат в сети.");
          await openDealRoom(deal.deal_code);
        } catch (error) {
          showToast(error.message);
        } finally {
          refundBtn.disabled = false;
        }
      };
      actionsEl.appendChild(refundBtn);
    }

    if (["created", "awaiting_nft"].includes(deal.status)) {
      const cancelBtn = document.createElement("button");
      cancelBtn.className = "btn btn-danger";
      cancelBtn.textContent = "✖️ Отменить сделку";
      cancelBtn.onclick = async () => {
        if (!window.confirm("Отменить эту сделку? Это действие нельзя отменить.")) return;
        cancelBtn.disabled = true;
        try {
          await api(`/api/deals/${deal.deal_code}/cancel`, { method: "POST" });
          showToast("Сделка отменена");
          await openDealRoom(deal.deal_code);
        } catch (error) {
          showToast(error.message);
        } finally {
          cancelBtn.disabled = false;
        }
      };
      actionsEl.appendChild(cancelBtn);
    }

    if (["nft_deposited", "awaiting_nft_return"].includes(deal.status) || (deal.status === "paid" && ["wallet", "chain"].includes(deal.payment_source) && deal.payout_state === "pending")) {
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

    renderDealMessages(data.messages || []);
    renderAIChatMessages(data.messages || []);
    if (state.chatPollInterval) clearInterval(state.chatPollInterval);
    state.chatPollInterval = setInterval(() => refreshDealMessages(deal.deal_code), 7000);
    return true;
  } catch (e) {
    showToast(e.message);
    return false;
  }
}

document.getElementById("btn-deal-message-send").addEventListener("click", async () => {
  if (!state.currentDeal) return;
  const input = document.getElementById("deal-message-input");
  const message = input.value.trim();
  if (!message) return;
  const button = document.getElementById("btn-deal-message-send");
  button.disabled = true;
  try {
    await api(`/api/deals/${state.currentDeal.deal_code}/messages`, {
      method: "POST",
      body: JSON.stringify({ message }),
    });
    input.value = "";
    await refreshDealMessages(state.currentDeal.deal_code);
  } catch (error) {
    showToast(error.message);
  } finally {
    button.disabled = false;
  }
});

document.getElementById("deal-message-input").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    document.getElementById("btn-deal-message-send").click();
  }
});

document.getElementById("btn-ai-send").addEventListener("click", async () => {
  if (!state.currentDeal) return;
  const input = document.getElementById("ai-chat-input");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  try {
    const dealCode = state.currentDeal.deal_code;
    await api(`/api/deals/${dealCode}/ai-chat`, {
      method: "POST",
      body: JSON.stringify({ message: text }),
    });
    await refreshDealMessages(dealCode);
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
    container.replaceChildren();
    data.deals.forEach((d) => {
      const row = document.createElement("button");
      row.type = "button";
      row.className = "nft-preview deal-list-row";
      const image = document.createElement("img");
      image.src = safeImageUrl(d.nft_image);
      image.alt = "NFT";
      const content = document.createElement("span");
      content.className = "deal-list-content";
      const heading = document.createElement("span");
      heading.className = "deal-list-heading";
      const name = document.createElement("strong");
      name.textContent = d.nft_name || "TON NFT";
      const price = document.createElement("span");
      price.className = "badge badge-gold";
      price.textContent = `${d.price_ton} TON`;
      heading.append(name, price);
      const meta = document.createElement("span");
      meta.className = "deal-list-meta";
      meta.textContent = `${d.deal_code} • ${dealStatusLabel(d.status)}`;
      content.append(heading, meta);
      row.append(image, content);
      row.addEventListener("click", () => openDealRoom(d.deal_code));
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
    document.getElementById("wallet-vip-info").textContent = `Скидка VIP: ${Number(w.vip_discount_percent || 0)}% · ${w.deals_completed} завершённых сделок · оборот ${Number(w.volume_ton || 0).toFixed(2)} TON`;
    document.getElementById("wallet-deposit-amount").min = w.minimum_deposit_ton || "10";
    document.getElementById("wallet-withdraw-amount").min = w.minimum_withdraw_ton || "1";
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
      const availableDelta = Number(tx.available_delta);
      const lockedDelta = Number(tx.locked_delta);
      amount.textContent = `доступно ${availableDelta > 0 ? "+" : ""}${availableDelta.toFixed(3)} · резерв ${lockedDelta > 0 ? "+" : ""}${lockedDelta.toFixed(3)} TON`;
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
    [["Пользователи",o.users],["Открытые споры",o.open_disputes],["Заявки на вывод",o.pending_withdrawals],["Пополнения на сверке",o.pending_deposit_reviews],["Платежи на сверке",o.pending_wallet_payouts],["Баланс пользователей",Number(o.user_available_ton).toFixed(3)+" TON"],["Резерв платформы",Number(o.platform_reserve_ton).toFixed(3)+" TON"]].forEach(([k,v]) => {
      const item = document.createElement("div");
      const label = document.createElement("span"); label.textContent = k;
      const value = document.createElement("strong"); value.textContent = v;
      item.append(label,value); overview.appendChild(item);
    });
    const reconciliation = await api("/api/admin/finance/reconciliation");
    const reconciliationEl = document.getElementById("admin-finance-reconciliation");
    reconciliationEl.replaceChildren();
    const rec = reconciliation.reconciliation;
    const recStatus = document.createElement("strong");
    recStatus.textContent = rec.status === "balanced" ? "Счета совпадают с ledger" : "Обнаружены расхождения — требуется проверка";
    reconciliationEl.appendChild(recStatus);
    const recSummary = document.createElement("p");
    recSummary.textContent = `Доступно: ${rec.totals.available_ton} TON · Заблокировано: ${rec.totals.locked_ton} TON · Зависшие выводы: ${rec.stuck_operations.withdrawals} · Выплаты сделок: ${rec.stuck_operations.deal_payouts} · Возвраты NFT: ${rec.stuck_operations.nft_refunds}`;
    reconciliationEl.appendChild(recSummary);
    if (rec.platform) {
      const platform = document.createElement("p");
      platform.textContent = `Резерв платформы: ${rec.platform.balance_ton} TON · ledger: ${rec.platform.ledger_balance_ton} TON`;
      reconciliationEl.appendChild(platform);
    }
    (rec.user_mismatches || []).forEach((m) => {
      const line = document.createElement("p");
      line.textContent = `User ${m.user_id}: available ${m.available_ton} / ledger ${m.ledger_available_ton}; locked ${m.locked_ton} / ledger ${m.ledger_locked_ton}`;
      reconciliationEl.appendChild(line);
    });

    const audit = await api("/api/admin/audit-log");
    const auditEl = document.getElementById("admin-audit-log");
    auditEl.replaceChildren();
    (audit.events || []).forEach((event) => {
      const line = document.createElement("div");
      line.className = "wallet-history-row";
      const info = document.createElement("span");
      info.textContent = `${new Date(event.created_at).toLocaleString()} · ${event.username || event.admin_user_id} · ${event.action} · ${event.target_type} #${event.target_id}`;
      line.appendChild(info);
      auditEl.appendChild(line);
    });
    if (!audit.events?.length) auditEl.textContent = "Записей пока нет.";

    const depositReviews = await api("/api/admin/deposit-reviews");
    const drEl = document.getElementById("admin-deposit-reviews"); drEl.replaceChildren();
    depositReviews.reviews.forEach((r) => {
      const row = document.createElement("div"); row.className = "wallet-history-row";
      const info = document.createElement("span");
      info.textContent = `#${r.id} · user ${r.user_id ?? "не определён"} · ${r.received_ton} TON (ожидалось ${r.expected_ton ?? "неизвестно"}) · ${r.reason} · tx ${r.chain_tx_id}`;
      row.appendChild(info);
      if (r.user_id) {
        const credit = document.createElement("button"); credit.className = "btn btn-gold"; credit.textContent = "Зачислить после сверки";
        credit.onclick = async () => {
          if (!window.confirm("Сверили перевод в TON Explorer и подтверждаете зачисление этой суммы?")) return;
          try { await api(`/api/admin/deposit-reviews/${r.id}/credit`,{method:"POST"}); showToast("Пополнение зачислено"); loadWallet(); }
          catch(e){showToast(e.message);}
        };
        row.appendChild(credit);
      }
      drEl.appendChild(row);
    });
    if (!depositReviews.reviews.length) drEl.textContent = "Пополнений на сверке нет.";

    const withdrawals = await api("/api/admin/withdrawals");
    const wEl = document.getElementById("admin-withdrawals"); wEl.replaceChildren();
    withdrawals.withdrawals.forEach((w) => {
      const row = document.createElement("div"); row.className = "wallet-history-row";
      const info = document.createElement("span");
      info.textContent = `#${w.id} · ${w.username || w.user_id} · ${w.amount_ton} TON · ${w.status}${Number(w.approval_count) > 0 ? ` · подтверждения: ${w.approval_count}/2` : ""} · ${w.destination_wallet}`;
      row.appendChild(info);
      if (w.status === "pending_review") {
        const approve = document.createElement("button"); approve.className = "btn btn-gold"; approve.textContent = "Одобрить";
        approve.onclick = async () => {
          if (!window.confirm("Одобрить вывод? При включённой автоматизации TON будет отправлен автоматически.")) return;
          try { const result = await api(`/api/admin/withdrawals/${w.id}/approve`,{method:"POST",body:JSON.stringify({note:"Одобрено администратором"})}); showToast(result.status === "awaiting_second_approval" ? "Первое подтверждение записано. Требуется другой администратор." : "Заявка одобрена"); loadWallet(); }
          catch(e){showToast(e.message);}
        };
        row.appendChild(approve);
        const reject = document.createElement("button"); reject.className = "btn btn-danger"; reject.textContent = "Отклонить";
        reject.onclick = async () => {
          try { await api(`/api/admin/withdrawals/${w.id}/reject`,{method:"POST",body:JSON.stringify({note:"Отклонено администратором"})}); showToast("Заявка отклонена, резерв возвращён"); loadWallet(); }
          catch(e){showToast(e.message);}
        };
        row.appendChild(reject);
      } else if (w.status === "manual_review" || (w.status === "approved" && !state.config?.payout_automation_enabled)) {
        const paid = document.createElement("button"); paid.className = "btn btn-ghost"; paid.textContent = "Зафиксировать ручную выплату";
        paid.onclick = async () => {
          const tx_hash = window.prompt("Сначала отправьте TON и проверьте адрес/сумму в TON Explorer. Вставьте hash:");
          if (!tx_hash) return;
          try { const result = await api(`/api/admin/withdrawals/${w.id}/paid`,{method:"POST",body:JSON.stringify({tx_hash})}); showToast(result.status === "awaiting_second_approval" ? "Первое подтверждение записано. Требуется другой администратор." : "Выплата зафиксирована"); loadWallet(); }
          catch(e){showToast(e.message);}
        };
        row.appendChild(paid);
      }
      wEl.appendChild(row);
    });
    if (!withdrawals.withdrawals.length) wEl.textContent = "Активных заявок нет.";
    const payouts = await api("/api/admin/payouts");
    const pEl = document.getElementById("admin-payouts"); pEl.replaceChildren();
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

    const chainPayouts = await api("/api/admin/chain-payouts");
    const chainEl = document.getElementById("admin-chain-payouts");
    chainEl.replaceChildren();
    chainPayouts.payouts.forEach((p) => {
      const row = document.createElement("div");
      row.className = "wallet-history-row";
      const info = document.createElement("span");
      info.textContent = `${p.deal_code} · ${p.payout_state} · NFT: ${p.nft_payout_tx || "—"} · TON: ${p.ton_payout_tx || "—"} · fee: ${p.fee_payout_tx || "—"} · ${p.payout_error || "нужна сверка"}`;
      row.appendChild(info);
      chainEl.appendChild(row);
    });
    if (!chainPayouts.payouts.length) chainEl.textContent = "Незавершённых on-chain выплат нет.";

    const refunds = await api("/api/admin/refunds");
    const refundsEl = document.getElementById("admin-refunds");
    refundsEl.replaceChildren();
    refunds.refunds.forEach((r) => {
      const row = document.createElement("div");
      row.className = "wallet-history-row";
      const info = document.createElement("span");
      info.textContent = `${r.deal_code} · ${r.status} · NFT: ${r.nft_address} · tx: ${r.refund_tx || "не сохранён"} · ${r.payout_error || "ожидает сверки"}`;
      row.appendChild(info);
      refundsEl.appendChild(row);
    });
    if (!refunds.refunds.length) refundsEl.textContent = "Возвратов на ручной проверке нет.";

    const disputes = await api("/api/admin/disputes");
    const dEl = document.getElementById("admin-disputes"); dEl.innerHTML = "";
    disputes.disputes.forEach((d) => {
      const row = document.createElement("div"); row.className = "wallet-history-row";
      const info = document.createElement("span"); info.textContent = `${d.deal_code} · ${d.username || d.opened_by}: ${d.reason}`;
      const continueBtn = document.createElement("button"); continueBtn.className = "btn btn-gold"; continueBtn.textContent = "Продолжить сделку";
      continueBtn.onclick = async () => {
        const resolution = window.prompt("Причина решения (минимум 10 символов):");
        if (!resolution || resolution.trim().length < 10) return;
        try { await api(`/api/admin/disputes/${d.id}/resolve`,{method:"POST",body:JSON.stringify({decision:"continue",resolution})}); showToast("Сделка разблокирована"); loadWallet(); }
        catch(e){showToast(e.message);}
      };
      const returnBtn = document.createElement("button"); returnBtn.className = "btn btn-danger"; returnBtn.textContent = "Вернуть NFT продавцу";
      returnBtn.onclick = async () => {
        const resolution = window.prompt("Объясните возврат (минимум 10 символов):");
        if (!resolution || resolution.trim().length < 10) return;
        if (!window.confirm("Подтвердить? При внутренней оплате баланс покупателя будет возвращён, а NFT можно будет отправить продавцу.")) return;
        try { await api(`/api/admin/disputes/${d.id}/resolve`,{method:"POST",body:JSON.stringify({decision:"return_to_seller",resolution})}); showToast("Спор разрешён; NFT ожидает возврата продавцу"); loadWallet(); }
        catch(e){showToast(e.message);}
      };
      const evidenceBtn = document.createElement("button");
      evidenceBtn.className = "btn btn-ghost";
      evidenceBtn.textContent = "Переписка";
      evidenceBtn.onclick = async () => {
        evidenceBtn.disabled = true;
        try {
          const result = await api("/api/admin/disputes/" + d.id + "/messages");
          const transcript = (result.messages || []).map((m) =>
            new Date(m.created_at).toLocaleString() + " · " + (m.username || m.sender_id) + ": " + m.body
          ).join("\n\n");
          window.alert(transcript || "В споре пока нет сообщений.");
        } catch (error) {
          showToast(error.message);
        } finally {
          evidenceBtn.disabled = false;
        }
      };
      row.append(info,evidenceBtn,continueBtn,returnBtn); dEl.appendChild(row);
    });
    if (!disputes.disputes.length) dEl.textContent = "Открытых споров нет.";
  } catch (_) { panel.classList.add("hidden"); }
}

document.getElementById("btn-wallet-refresh").addEventListener("click", loadWallet);
document.getElementById("btn-wallet-deposit").addEventListener("click", async () => {
  const amount = document.getElementById("wallet-deposit-amount").value.trim();
  if (!amount || Number(amount) < 10) return showToast("Минимальное пополнение — 10 TON");
  try {
    const data = await api("/api/wallet/deposit-intent",{method:"POST",body:JSON.stringify({amount_ton:amount})});
    const intent = data.intent;
    const box = document.getElementById("wallet-deposit-instructions");
    box.classList.remove("hidden");
    box.textContent = `Сеть: ${intent.network.toUpperCase()} · Отправьте ровно ${intent.expected_ton} TON на адрес ${intent.address} с комментарием ${intent.memo}. Комиссия сервиса: ${intent.fee_percent}%. Реквизиты действуют до ${new Date(intent.expires_at).toLocaleTimeString("ru-RU")}.`;
    showToast("Реквизиты созданы. Не забудьте комментарий.");
  } catch(e) { showToast(e.message); }
});
document.getElementById("btn-wallet-withdraw").addEventListener("click", async () => {
  const amount_ton = document.getElementById("wallet-withdraw-amount").value.trim();
  const destination_wallet = document.getElementById("wallet-withdraw-address").value.trim();
  if (!amount_ton || Number(amount_ton) < 1) return showToast("Минимальный вывод — 1 TON");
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

document.getElementById("btn-admin-wallet-history")?.addEventListener("click", async () => {
  const userId = Number(document.getElementById("admin-wallet-user-id")?.value || 0);
  const target = document.getElementById("admin-wallet-history");
  if (!userId) return showToast("Введите Telegram user ID");
  try {
    const data = await api(`/api/admin/wallets/${userId}/history`);
    target.replaceChildren();
    if (!data.transactions.length) target.textContent = "Записей нет.";
    data.transactions.forEach((tx) => {
      const row = document.createElement("div"); row.className = "wallet-history-row";
      const title = document.createElement("strong"); title.textContent = `#${tx.id} · ${tx.type} · ${tx.reference_id || ""}`;
      const amount = document.createElement("span"); amount.textContent = `available ${tx.available_delta} / locked ${tx.locked_delta} TON`;
      const date = document.createElement("small"); date.textContent = new Date(tx.created_at).toLocaleString("ru-RU");
      row.append(title,amount,date); target.appendChild(row);
    });
  } catch(e) { showToast(e.message); }
});

bootstrap();
