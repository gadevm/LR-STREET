document.documentElement.classList.add("with-js");

const menu = document.querySelector('.menu-toggle');
const navigation = document.querySelector('.navigation');
const mobile = window.matchMedia('(max-width: 680px)');

function closeMenu(restoreFocus = false) {
  menu.setAttribute('aria-expanded', 'false');
  if (restoreFocus) menu.focus();
}
menu.addEventListener('click', () => {
  menu.setAttribute('aria-expanded', String(menu.getAttribute('aria-expanded') !== 'true'));
});
navigation.addEventListener('click', event => {
  if (event.target.closest('a, button') && mobile.matches) closeMenu();
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && menu.getAttribute('aria-expanded') === 'true') closeMenu(true);
});
mobile.addEventListener('change', () => closeMenu());

function openModal(dialog, trigger) {
  dialog.showModal();
  document.documentElement.classList.add('dialog-open');
  dialog.addEventListener('close', () => {
    document.documentElement.classList.remove('dialog-open');
    trigger?.focus({preventScroll: true});
  }, {once: true});
}
for (const trigger of document.querySelectorAll('[data-dialog]')) {
  trigger.addEventListener('click', event => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const dialog = document.getElementById(trigger.dataset.dialog);
    if (!dialog?.showModal) return;
    event.preventDefault();
    openModal(dialog, trigger);
  });
}
if (document.querySelector('[data-open-cart]')) {
  document.querySelector('[data-dialog="cart-drawer"]')?.click();
}

if ('IntersectionObserver' in window && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (entry.isIntersecting) {
        entry.target.classList.add('reveal');
        observer.unobserve(entry.target);
      }
    }
  }, {threshold: 0.08});
  for (const section of document.querySelectorAll('[data-reveal]')) observer.observe(section);
}

try {
  if (location.pathname === '/catalog/') {
    const key = 'catalog-location';
    const last = JSON.parse(sessionStorage.getItem(key) || 'null');
    if (last?.path === location.pathname + location.search && new URL(document.referrer || location.href).pathname.startsWith('/catalog/product/')) {
      requestAnimationFrame(() => scrollTo(0, last.y));
    }
    window.addEventListener('pagehide', () => {
      sessionStorage.setItem(key, JSON.stringify({path: location.pathname + location.search, y: scrollY}));
    });
  }
  const back = document.querySelector('[data-catalog-back]');
  if (back) {
    const last = JSON.parse(sessionStorage.getItem('catalog-location') || 'null');
    if (last?.path.startsWith('/catalog/?') || last?.path === '/catalog/') back.href = last.path;
  }
} catch {
  // Navigation also works with sessionStorage disabled.
}

const rubles = new Intl.NumberFormat('ru-RU', {style: 'currency', currency: 'RUB', minimumFractionDigits: 0});
function initProduct(product) {
  const variants = JSON.parse(document.getElementById('variants-data').textContent);
  const photos = JSON.parse(document.getElementById('photos-data').textContent);
  const select = product.querySelector('[data-variant]');
  const color = product.querySelector('[data-color]');
  const size = product.querySelector('[data-size]');
  const mainPhoto = product.querySelector('[data-main-photo]');
  const stage = product.querySelector('.gallery-stage');
  const thumbs = product.querySelector('[data-gallery-thumbs]');
  const controls = [...product.querySelectorAll('[data-gallery-step]')];
  let activePhotos = photos;
  let index = 0;
  let currentColor;
  let touchStart;

  function setPhoto(next) {
    if (!activePhotos.length) return;
    index = (next + activePhotos.length) % activePhotos.length;
    mainPhoto.src = activePhotos[index].url;
    mainPhoto.alt = activePhotos[index].alt;
    [...thumbs.children].forEach((thumb, id) => {
      if (id === index) thumb.setAttribute('aria-current', 'true');
      else thumb.removeAttribute('aria-current');
    });
  }

  function showColorPhotos(value) {
    if (!mainPhoto || currentColor === value) return;
    currentColor = value;
    const matching = photos.filter(photo => photo.color === value);
    const shared = photos.filter(photo => photo.color === '');
    activePhotos = [...matching, ...shared];
    if (!activePhotos.length) activePhotos = photos;
    thumbs.replaceChildren();
    for (const [id, photo] of activePhotos.entries()) {
      if (activePhotos.length <= 1) break;
      const button = document.createElement('button');
      button.type = 'button';
      button.setAttribute('aria-label', `Фотография ${id + 1}`);
      const img = document.createElement('img');
      img.alt = '';
      img.src = photo.url;
      button.append(img);
      button.addEventListener('click', () => setPhoto(id));
      thumbs.append(button);
    }
    controls.forEach(button => button.hidden = activePhotos.length <= 1);
    setPhoto(0);
  }

  function selectVariant(variant) {
    if (!variant) return;
    select.value = String(variant.id);
    product.querySelector('[data-price]').textContent = rubles.format(variant.price / 100);
    const old = product.querySelector('[data-old-price]');
    const sale = product.querySelector('[data-sale]');
    old.hidden = sale.hidden = variant.old === null;
    if (variant.old !== null) old.textContent = rubles.format(variant.old / 100);
    product.querySelector('[data-stock]').textContent = variant.stock ? `В наличии ${variant.stock} шт.` : 'Нет в наличии';
    product.querySelector('[data-sku]').textContent = variant.sku;
    product.querySelectorAll('[data-buy]').forEach(button => button.disabled = !variant.stock);
    const subscribe = product.querySelector('[data-subscribe]');
    if (subscribe) {
      subscribe.hidden = Boolean(variant.stock);
      product.querySelector('[data-subscribe-variant]').value = variant.id;
    }
    showColorPhotos(variant.color);
  }

  function setSizes(preferred) {
    const matches = variants.filter(variant => variant.color === color.value);
    const selected = matches.find(variant => variant.size === preferred && variant.stock)
      || matches.find(variant => variant.stock) || matches[0];
    size.replaceChildren(...matches.map(variant => new Option(
      variant.stock ? variant.size : `${variant.size} — нет в наличии`, variant.size,
    )));
    size.value = selected.size;
    selectVariant(selected);
  }

  if (select && variants.length) {
    const initial = variants.find(variant => String(variant.id) === select.value) || variants[0];
    color.replaceChildren(...[...new Set(variants.map(variant => variant.color))].map(value => new Option(value)));
    color.value = initial.color;
    setSizes(initial.size);
    product.querySelector('[data-select-fallback]').hidden = true;
    product.querySelector('[data-select-enhanced]').hidden = false;
    color.addEventListener('change', () => setSizes(size.value));
    size.addEventListener('change', () => selectVariant(variants.find(variant => variant.color === color.value && variant.size === size.value)));
  } else {
    showColorPhotos('');
  }
  controls.forEach(button => button.addEventListener('click', () => setPhoto(index + Number(button.dataset.galleryStep))));
  stage?.addEventListener('keydown', event => {
    if (['ArrowLeft', 'ArrowRight'].includes(event.key) && activePhotos.length > 1) {
      event.preventDefault();
      setPhoto(index + (event.key === 'ArrowLeft' ? -1 : 1));
    }
  });
  stage?.addEventListener('touchstart', event => touchStart = event.changedTouches[0].clientX, {passive: true});
  stage?.addEventListener('touchend', event => {
    const offset = event.changedTouches[0].clientX - touchStart;
    if (Math.abs(offset) > 40 && activePhotos.length > 1) setPhoto(index + (offset > 0 ? -1 : 1));
  }, {passive: true});
}
document.querySelectorAll('[data-product]').forEach(initProduct);

function initCheckout(form) {
  const city = form.elements.city;
  const pickup = form.elements.pickup;
  const label = form.elements.pickup_label;
  const opener = form.querySelector('[data-pickup-open]');
  const modal = form.querySelector('[data-pickup-modal]');
  const results = form.querySelector('[data-pickup-results]');
  const recipient = form.querySelector('[data-recipient]');
  const pay = form.querySelector('[data-pay]');
  const error = form.querySelector('[data-pickup-error]');
  const address = form.querySelector('[data-picked-address]');
  let widget;
  let loadId = 0;

  function setPickup(point) {
    pickup.value = point?.code || '';
    label.value = point ? `${point.code} · ${point.address}` : '';
    address.textContent = label.value;
    opener.textContent = point ? 'Изменить пункт выдачи' : 'Выбрать пункт СДЭК';
    recipient.hidden = !pickup.value;
    pay.disabled = !pickup.value;
  }

  function complaint(message) {
    error.textContent = message;
    error.hidden = !message;
  }

  async function getJSON(url, params) {
    const response = await fetch(`${url}?${new URLSearchParams(params)}`, {headers: {'Accept': 'application/json'}});
    const data = await response.json();
    if (!response.ok) throw new Error(data.message || 'Сервис временно недоступен. Повторите попытку.');
    return data;
  }

  async function choose(code, chosenCity, id) {
    try {
      const confirmed = await getJSON(form.dataset.pickupVerify, {code, city: chosenCity});
      if (id !== loadId || !modal.open) return;
      city.value = confirmed.city;
      setPickup(confirmed);
      modal.close();
    } catch (problem) {
      if (id !== loadId || !modal.open) return;
      modal.close();
      complaint(problem.message);
    }
  }

  city.addEventListener('input', () => {
    loadId += 1;
    setPickup(null);
    complaint('');
  });
  modal.addEventListener('close', () => {
    loadId += 1;
    widget?.destroy();
    widget = undefined;
    document.getElementById('cdek-map').replaceChildren();
  });
  form.querySelector('[data-pickup-close]').addEventListener('click', () => modal.close());
  opener.addEventListener('click', async () => {
    const cityName = city.value.trim();
    if (!cityName) {
      complaint('Укажите город доставки.');
      city.focus();
      return;
    }
    complaint('');
    const id = ++loadId;
    results.textContent = 'Загружаем пункты выдачи…';
    openModal(modal, opener);
    try {
      if (form.dataset.demo === '1') {
        const data = await getJSON(form.dataset.pickupList, {city: cityName});
        if (id !== loadId || !modal.open) return;
        results.classList.add('pickup-results-list');
        results.replaceChildren();
        for (const point of data.points) {
          const button = document.createElement('button');
          button.type = 'button';
          button.className = 'ghost';
          button.textContent = `${point.code} · ${point.address}`;
          button.addEventListener('click', () => choose(point.code, point.city, id));
          results.append(button);
        }
        if (!data.points.length) results.textContent = 'Учебные ПВЗ доступны в Москве и Санкт-Петербурге.';
      } else {
        const Widget = window.CDEKWidget?.default || window.CDEKWidget;
        if (!Widget || !form.dataset.mapsKey) throw new Error('Карта недоступна. Повторите попытку позже.');
        const watchdog = setTimeout(() => {
          if (modal.open && id === loadId) results.textContent = 'Карта не загрузилась. Закройте окно и повторите попытку.';
        }, 12000);
        widget = new Widget({
          root: 'cdek-map',
          from: null,
          goods: [],
          apiKey: form.dataset.mapsKey,
          servicePath: form.dataset.widgetService,
          defaultLocation: `${cityName}, Россия`,
          fixBounds: 'country',
          hideDeliveryOptions: {door: true, office: false},
          forceFilters: {type: 'PVZ'},
          hideFilters: {type: true},
          onReady: () => { clearTimeout(watchdog); results.replaceChildren(); },
          onChoose: (type, tariff, target) => {
            if (target?.code) choose(target.code, cityName, id);
          },
        });
      }
    } catch (problem) {
      if (id !== loadId) return;
      modal.close();
      complaint('Карта недоступна. Повторите попытку позже.');
    }
  });

  if (pickup.value && label.value) {
    opener.textContent = 'Изменить пункт выдачи';
  } else {
    setPickup(null);
  }
}
document.querySelectorAll('[data-checkout]').forEach(initCheckout);

const copyTrack = document.querySelector('[data-copy-track]');
copyTrack?.addEventListener('click', async () => {
  const tracking = document.querySelector('[data-tracking]');
  try {
    await navigator.clipboard.writeText(tracking.textContent);
    copyTrack.textContent = 'Скопировано';
  } catch {
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(tracking);
    selection.removeAllRanges();
    selection.addRange(range);
  }
});
