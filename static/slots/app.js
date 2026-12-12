"use strict";

const app = window.Telegram?.WebApp;
const body = document.body;

function csrfToken() {
  const match = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
  return match ? decodeURIComponent(match[1]) : "";
}

async function startTelegram() {
  if (!app?.initData) return;
  app.ready();
  app.expand();
  const root = document.documentElement;
  function setInsets() {
    const top = Math.max(app.safeAreaInset?.top ?? 0, app.contentSafeAreaInset?.top ?? 0);
    const bottom = Math.max(app.safeAreaInset?.bottom ?? 0, app.contentSafeAreaInset?.bottom ?? 0);
    root.style.setProperty("--mini-top", top + "px");
    root.style.setProperty("--mini-bottom", bottom + "px");
  }
  setInsets();
  app.onEvent("safeAreaChanged", setInsets);
  app.onEvent("contentSafeAreaChanged", setInsets);
  const telegramId = String(app.initDataUnsafe?.user?.id ?? "");
  let didLogin = false;
  if (!body.dataset.telegramId || (telegramId && telegramId !== body.dataset.telegramId)) {
    try {
      const response = await fetch(body.dataset.authUrl, {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-CSRFToken": csrfToken()},
        body: JSON.stringify({initData: app.initData}),
      });
      if (!response.ok) throw new Error("Telegram login failed.");
      didLogin = true;
    } catch {
      const note = document.querySelector("[data-auth-error]");
      note.textContent = "Не удалось войти. Закройте приложение и откройте его заново из Telegram.";
      note.hidden = false;
      return;
    }
  }

  const start = app.initDataUnsafe?.start_param;
  const entryKey = "entry:" + app.initDataUnsafe?.auth_date + ":" + start;
  if (body.dataset.page === "feed" && start && !sessionStorage.getItem(entryKey)) {
    sessionStorage.setItem(entryKey, "1");
    if (start === "business") {
      window.location.replace("/business/");
      return;
    }
    const match = /^slot_([a-f0-9]{32})$/.exec(start);
    if (match) {
      const id = match[1].replace(/^(.{8})(.{4})(.{4})(.{4})(.{12})$/, "$1-$2-$3-$4-$5");
      window.location.replace("/windows/" + id + "/");
      return;
    }
  }
  if (body.dataset.next) window.location.replace(body.dataset.next);
  else if (didLogin) window.location.reload();
}
startTelegram();

document.querySelectorAll("[data-auto-submit]").forEach((input) => {
  input.addEventListener("change", () => input.form.requestSubmit());
});

const liveFeed = document.querySelector("[data-live-feed]");
if (liveFeed) {
  const url = new URL(window.location.href);
  url.searchParams.set("partial", "1");
  let updating = false;
  let previousHTML = liveFeed.innerHTML.trim();
  async function refreshFeed() {
    if (updating || document.visibilityState === "hidden" || liveFeed.contains(document.activeElement)) return;
    updating = true;
    try {
      const response = await fetch(url);
      if (response.ok && !liveFeed.contains(document.activeElement)) {
        const html = (await response.text()).trim();
        if (html !== previousHTML && !liveFeed.contains(document.activeElement)) {
          liveFeed.innerHTML = html;
          previousHTML = html;
        }
      }
    } catch {
      // Keep the currently visible list when a refresh fails.
    } finally {
      updating = false;
    }
  }
  setInterval(refreshFeed, 20000);
  document.addEventListener("visibilitychange", refreshFeed);
}

document.querySelectorAll("[data-prevent-repeat]").forEach((form) => {
  form.addEventListener("submit", (event) => {
    if (event.submitter) event.submitter.disabled = true;
  });
  window.addEventListener("pageshow", () => {
    for (const button of form.querySelectorAll("button[type=submit]")) button.disabled = false;
  });
});

const priceForm = document.querySelector("[data-price-form]");
if (priceForm) {
  const prices = JSON.parse(document.getElementById("service-prices").textContent);
  const feePercent = Number(priceForm.dataset.fee);
  const service = priceForm.elements.service;
  const discount = priceForm.elements.discount;
  const money = new Intl.NumberFormat("ru-RU", {style: "currency", currency: "RUB", minimumFractionDigits: 0});
  function updatePrice() {
    const amount = prices[service.value];
    const valid = discount.validity.valid && Number.isInteger(amount);
    const clientPrice = valid ? amount * (100 - Number(discount.value)) : 0;
    const fee = Math.trunc((clientPrice * feePercent + 50) / 100);
    priceForm.querySelector("[data-client-price]").textContent = valid ? money.format(clientPrice / 100) : "—";
    priceForm.querySelector("[data-fee-price]").textContent = valid ? money.format(fee / 100) : "—";
    priceForm.querySelector("[data-net-price]").textContent = valid ? money.format((clientPrice - fee) / 100) : "—";
  }
  service.addEventListener("change", updatePrice);
  discount.addEventListener("input", updatePrice);
  updatePrice();
}

const notificationForm = document.querySelector("[data-notification-form]");
if (notificationForm) {
  const permissionNote = notificationForm.querySelector("[data-permission-note]");
  const enable = notificationForm.querySelector("[data-write-access]");
  let permissionHandled = false;
  let requestingPermission = false;
  notificationForm.addEventListener("submit", (event) => {
    if (!enable.checked || enable.defaultChecked || permissionHandled || !app?.initData ||
        app.initDataUnsafe?.user?.allows_write_to_pm) return;
    event.preventDefault();
    if (requestingPermission) return;
    if (!app.requestWriteAccess || !app.isVersionAtLeast("6.9")) {
      permissionNote.textContent = "Обновите Telegram, чтобы включить сообщения от бота.";
      permissionNote.hidden = false;
      return;
    }
    requestingPermission = true;
    app.requestWriteAccess((granted) => {
      requestingPermission = false;
      if (!granted) {
        enable.checked = false;
        permissionNote.textContent = "Разрешение не выдано. Выбранные категории можно сохранить отдельно.";
        permissionNote.hidden = false;
        return;
      }
      permissionHandled = true;
      notificationForm.requestSubmit();
    });
  });
}

const share = document.querySelector("[data-share]");
if (share) {
  share.addEventListener("click", async () => {
    const url = share.dataset.share;
    if (app?.initData && url.startsWith("https://t.me/")) {
      app.openTelegramLink("https://t.me/share/url?url=" + encodeURIComponent(url));
      return;
    }
    try {
      if (navigator.share) await navigator.share({title: share.dataset.shareTitle, url});
      else {
        await navigator.clipboard.writeText(url);
        share.lastChild.textContent = " Ссылка скопирована";
      }
    } catch (error) {
      if (error.name !== "AbortError") document.querySelector("[data-share-fallback]").hidden = false;
    }
  });
}


document.addEventListener("click", (event) => {
  const link = event.target.closest("[data-map-link]");
  if (link && app?.initData && app.openLink && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
    event.preventDefault();
    app.openLink(link.href);
  }
});
