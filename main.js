const menu = document.querySelector('.menu-toggle');
const navigation = document.querySelector('.navigation');
const mobile = window.matchMedia('(max-width: 680px)');

function closeMenu(restoreFocus = false) {
  menu.setAttribute('aria-expanded', 'false');
  if (restoreFocus) menu.focus();
}

menu.addEventListener('click', () => {
  const isOpen = menu.getAttribute('aria-expanded') === 'true';
  menu.setAttribute('aria-expanded', String(!isOpen));
});

navigation.addEventListener('click', event => {
  if (event.target.closest('a, button') && mobile.matches) closeMenu(true);
});

document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && menu.getAttribute('aria-expanded') === 'true') {
    closeMenu(true);
  }
});
mobile.addEventListener('change', () => closeMenu());

for (const trigger of document.querySelectorAll('[data-dialog]')) {
  trigger.addEventListener('click', () => {
    document.getElementById(trigger.dataset.dialog).showModal();
  });
}

const categories = document.querySelectorAll('[data-category]');
const products = document.querySelectorAll('[data-categories]');
const results = document.querySelector('#results');

for (const link of categories) {
  link.addEventListener('click', () => {
    const category = link.hasAttribute('aria-current') ? null : link.dataset.category;

    for (const item of categories) {
      if (item.dataset.category === category) item.setAttribute('aria-current', 'true');
      else item.removeAttribute('aria-current');
    }

    let visibleCount = 0;
    for (const product of products) {
      product.hidden = Boolean(category && !product.dataset.categories.split(' ').includes(category));
      if (!product.hidden) visibleCount += 1;
    }
    results.textContent = `Показано товаров: ${visibleCount}`;
  });
}

if ('IntersectionObserver' in window && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (entry.isIntersecting) {
        entry.target.classList.add('reveal');
        observer.unobserve(entry.target);
      }
    }
  }, { threshold: 0.08 });

  for (const section of document.querySelectorAll('[data-reveal]')) observer.observe(section);
}
