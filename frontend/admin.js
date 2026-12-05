(() => {
  const tg = window.Telegram?.WebApp;
  tg?.ready(); tg?.expand();
  const initData = tg?.initData || "";
  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v ?? "—").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const money = (v) => v == null ? "—" : esc(v) + " TON";
  async function api(path, options={}) {
    const response = await fetch(path, { ...options, headers: { "Content-Type":"application/json", "X-Telegram-Init-Data":initData, ...(options.headers||{}) }});
    const body = await response.json().catch(()=>({}));
    if (!response.ok) throw new Error(body.detail || "Ошибка запроса");
    return body;
  }
  function toast(message) { $("toast").textContent=message; $("toast").classList.add("show"); setTimeout(()=>$("toast").classList.remove("show"),3000); }
  function rows(target, items, render, empty="Нет записей") {
    $(target).innerHTML = items?.length ? items.map(render).join("") : '<div class="empty">'+esc(empty)+'</div>';
  }
  async function loadOverview() {
    const {overview:o={}}=await api("/api/admin/overview");
    const fields=[["Пользователи",o.total_users],["Всего сделок",o.total_deals],["Активные сделки",o.active_deals],["Завершено",o.completed_deals],["Объём сделок",money(o.gross_volume_ton)],["Комиссии",money(o.fees_ton)],["Баланс пользователей",money(o.wallet_liability_ton)],["Открытые споры",o.open_disputes]];
    $("metrics").innerHTML=fields.map(([k,v])=>'<article class="metric"><span>'+esc(k)+'</span><strong>'+esc(v)+'</strong></article>').join("");
    const q=[["Депозиты на проверке",o.pending_deposits],["Выводы на проверке",o.pending_withdrawals],["Выплаты на сверке",o.pending_payouts],["Споры",o.open_disputes]];
    rows("queues",q,(x)=>'<div class="item"><span>'+esc(x[0])+'</span><b>'+esc(x[1])+'</b></div>');
  }
  async function loadUsers() {
    const q=encodeURIComponent($("users-query").value.trim());
    const {users=[]}=await api("/api/admin/users?q="+q);
    rows("users-results",users,u=>'<article class="item"><div><b>'+esc(u.first_name||u.username||u.id)+'</b><small>ID '+esc(u.id)+' · @'+esc(u.username||"—")+'</small><small>'+esc(u.wallet_address||"Кошелёк не привязан")+'</small></div><span>'+esc(u.vip_tier||"standard")+'</span></article>');
  }
  async function loadDeals() {
    const q=encodeURIComponent($("deals-query").value.trim());
    const {deals=[]}=await api("/api/admin/deals?q="+q);
    rows("deals-results",deals,d=>'<article class="item"><div><b>'+esc(d.deal_code)+' · '+esc(d.status)+'</b><small>'+esc(d.seller_id||"—")+' → '+esc(d.buyer_id||"—")+'</small><small>NFT '+esc(d.nft_address)+'</small></div><strong>'+money(d.price_ton)+'</strong></article>');
  }
  async function loadFinance() {
    const [dr,w,cp,wp,rf]=await Promise.all([api("/api/admin/deposit-reviews"),api("/api/admin/withdrawals"),api("/api/admin/chain-payouts"),api("/api/admin/payouts"),api("/api/admin/refunds")]);
    rows("deposit-reviews",dr.reviews,x=>'<article class="item"><div><b>Депозит #'+esc(x.id)+' · '+money(x.received_ton)+'</b><small>'+esc(x.reason)+' · '+esc(x.memo)+'</small></div><span>'+esc(x.status)+'</span></article>');
    rows("withdrawals",w.withdrawals,x=>'<article class="item"><div><b>Вывод #'+esc(x.id)+' · '+money(x.amount_ton)+'</b><small>'+esc(x.destination_wallet)+'</small></div><span>'+esc(x.status)+'</span></article>');
    rows("chain-payouts",cp.payouts,x=>'<article class="item"><div><b>'+esc(x.deal_code)+' · '+esc(x.payout_state)+'</b><small>'+esc(x.payout_error||"")+'</small><small>NFT '+esc(x.nft_payout_tx||"—")+' · TON '+esc(x.ton_payout_tx||"—")+' · fee '+esc(x.fee_payout_tx||"—")+'</small></div><strong>'+money(x.price_ton)+'</strong></article>');
    rows("wallet-payouts",wp.payouts,x=>'<article class="item"><div><b>'+esc(x.deal_code)+' · '+esc(x.payout_state)+'</b><small>'+esc(x.nft_address)+'</small></div><strong>'+money(x.price_ton)+'</strong></article>');
    rows("refunds",rf.refunds,x=>'<article class="item"><div><b>'+esc(x.deal_code)+' · '+esc(x.status)+'</b><small>'+esc(x.refund_error||"")+'</small></div></article>');
  }
  async function loadDisputes() {
    const {disputes=[]}=await api("/api/admin/disputes");
    rows("disputes",disputes,x=>'<article class="item"><div><b>'+esc(x.deal_code)+' · '+esc(x.status)+'</b><small>'+esc(x.reason)+'</small><small>Открыл: '+esc(x.opened_by)+'</small></div></article>');
  }
  async function loadAudit() {
    const {events=[]}=await api("/api/admin/audit");
    rows("audit",events,x=>'<article class="item"><div><b>'+esc(x.action)+' · '+esc(x.target_type||"")+' '+esc(x.target_id||"")+'</b><small>Администратор '+esc(x.admin_user_id)+' · '+esc(x.created_at)+'</small><small>'+esc(x.reason||"")+'</small></div></article>');
  }
  const loaders={overview:loadOverview,users:loadUsers,deals:loadDeals,finance:loadFinance,disputes:loadDisputes,audit:loadAudit};
  async function openView(view) {
    document.querySelectorAll(".view").forEach(el=>el.classList.toggle("hidden",el.id!=="view-"+view));
    document.querySelectorAll("#nav button").forEach(el=>el.classList.toggle("active",el.dataset.view===view));
    try { await loaders[view](); } catch(e) { toast(e.message); }
  }
  document.querySelectorAll("#nav button").forEach(b=>b.addEventListener("click",()=>openView(b.dataset.view)));
  $("refresh-overview").addEventListener("click",()=>openView("overview"));
  $("users-search").addEventListener("click",loadUsers);
  $("deals-search").addEventListener("click",loadDeals);
  $("users-query").addEventListener("keydown",e=>{if(e.key==="Enter")loadUsers();});
  $("deals-query").addEventListener("keydown",e=>{if(e.key==="Enter")loadDeals();});
  (async()=>{
    if(!initData){$("access-error").classList.remove("hidden");$("admin-status").textContent="Нет Telegram-сессии";return;}
    try { await api("/api/admin/overview"); $("admin-app").classList.remove("hidden"); $("admin-status").textContent="Доступ подтверждён"; await openView("overview"); }
    catch(e){ $("access-error").classList.remove("hidden"); $("admin-status").textContent="Доступ запрещён"; toast(e.message); }
  })();
})();